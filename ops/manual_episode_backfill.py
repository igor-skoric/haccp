"""
Etapa 3A/3B — plan i kontrolisani apply legacy OB-10 → AlarmEpisode.

plan_* je read-only. apply_* upisuje samo uz eksplicitni --apply na lokalnoj
razvojnoj bazi (management komanda dodatno štiti od produkcije).

Rekonstrukcija (po org + cold_spot, parametar temperature):
  prvo OOR → novi incident; naredna OOR → isti; prvo within → oporavak;
  naredno OOR → novi; ponoć ne prekida; bez within → ostaje otvoren.

Vremenska osa: measured_at ako postoji, inače recorded_at. Ne izmišlja se
fizičko vreme merenja. work_date se ignoriše za grupisanje.

Episode-backed merenja (AlarmObservation source=manual, applied, episode set)
se ne dupliraju i ne prepisuju. Legacy OOR streak koji naiđe na episode-backed
ili bi otvorio drugu open manual epizodu → konflikt (ručni pregled).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from ops.models import (
    AlarmEpisode,
    AlarmEpisodeReaction,
    AlarmObservation,
    ColdSpot,
    MeasurementParameter,
    TemperatureReading,
)
from organizations.models import Organization

# Baseline Etapa 3A (lokalni dry-run pre 3B) — komanda poredi pre apply.
STAGE_3A_BASELINE = {
    'total_manual_readings': 32,
    'oor_readings': 12,
    'episode_backed_skipped': 5,
    'planned_incidents': 5,
    'planned_recovered': 5,
    'planned_open': 0,
    'reactions_to_preserve': 8,
    'conflicts': 0,
}


class BackfillConflictError(ValidationError):
    """Apply zabranjen dok postoje nerešeni konflikti."""


def reading_timeline_at(reading: TemperatureReading):
    """Vreme za alarmni tok: ne izmišlja measured_at."""
    return reading.measured_at or reading.recorded_at


def plan_matches_baseline(plan: BackfillPlan, baseline: dict | None = None) -> list[str]:
    """Vrati listu odstupanja od očekivanog dry-run rezultata (prazno = OK)."""
    expected = baseline or STAGE_3A_BASELINE
    actual = {
        'total_manual_readings': plan.total_manual_readings,
        'oor_readings': plan.oor_readings,
        'episode_backed_skipped': plan.episode_backed_skipped,
        'planned_incidents': plan.planned_incidents,
        'planned_recovered': plan.planned_recovered,
        'planned_open': plan.planned_open,
        'reactions_to_preserve': plan.reactions_to_preserve,
        'conflicts': len(plan.conflicts),
    }
    diffs = []
    for key, want in expected.items():
        got = actual.get(key)
        if got != want:
            diffs.append(f'{key}: očekivano {want}, dobijeno {got}')
    return diffs


def _episode_type_for(value: Decimal, min_c: Decimal, max_c: Decimal) -> str:
    if value > max_c:
        return AlarmEpisode.Type.TEMP_HIGH
    if value < min_c:
        return AlarmEpisode.Type.TEMP_LOW
    return AlarmEpisode.Type.TEMP_HIGH


@dataclass(frozen=True)
class PlannedReaction:
    reading_id: int
    note: str
    reacted_by_id: int | None
    reacted_at: object | None
    skip_reason: str = ''


@dataclass
class PlannedIncident:
    organization_id: int
    cold_spot_id: int
    oor_reading_ids: list[int]
    recovery_reading_id: int | None
    started_at: object
    triggered_at: object
    recovered_at: object | None
    recovery_value: Decimal | None
    last_value: Decimal
    last_reading_at: object
    min_c_seen: Decimal
    max_c_seen: Decimal
    min_violation_c: Decimal
    max_violation_c: Decimal
    snapshot_min_c: Decimal
    snapshot_max_c: Decimal
    episode_type: str
    reactions: list[PlannedReaction] = field(default_factory=list)
    status: str = 'planned'  # planned | conflict | already_migrated
    conflict_code: str = ''
    conflict_detail: str = ''

    @property
    def is_open(self) -> bool:
        return self.recovered_at is None

    @property
    def violating_reading_count(self) -> int:
        return len(self.oor_reading_ids)


@dataclass(frozen=True)
class ConflictCase:
    organization_id: int
    cold_spot_id: int
    code: str
    detail: str
    reading_ids: tuple[int, ...] = ()


@dataclass
class OrgBackfillReport:
    organization_id: int
    organization_name: str
    total_manual_readings: int = 0
    oor_readings: int = 0
    episode_backed_skipped: int = 0
    planned_incidents: int = 0
    planned_recovered: int = 0
    planned_open: int = 0
    reactions_to_preserve: int = 0
    reactions_skipped: int = 0
    conflicts: list[ConflictCase] = field(default_factory=list)
    incidents: list[PlannedIncident] = field(default_factory=list)

    def add_incident(self, incident: PlannedIncident):
        self.incidents.append(incident)
        if incident.status == 'conflict':
            self.conflicts.append(
                ConflictCase(
                    organization_id=incident.organization_id,
                    cold_spot_id=incident.cold_spot_id,
                    code=incident.conflict_code,
                    detail=incident.conflict_detail,
                    reading_ids=tuple(incident.oor_reading_ids),
                )
            )
            return
        self.planned_incidents += 1
        if incident.is_open:
            self.planned_open += 1
        else:
            self.planned_recovered += 1
        for reaction in incident.reactions:
            if reaction.skip_reason:
                self.reactions_skipped += 1
            else:
                self.reactions_to_preserve += 1


@dataclass
class BackfillPlan:
    organizations: list[OrgBackfillReport] = field(default_factory=list)

    @property
    def total_manual_readings(self) -> int:
        return sum(o.total_manual_readings for o in self.organizations)

    @property
    def oor_readings(self) -> int:
        return sum(o.oor_readings for o in self.organizations)

    @property
    def episode_backed_skipped(self) -> int:
        return sum(o.episode_backed_skipped for o in self.organizations)

    @property
    def planned_incidents(self) -> int:
        return sum(o.planned_incidents for o in self.organizations)

    @property
    def planned_recovered(self) -> int:
        return sum(o.planned_recovered for o in self.organizations)

    @property
    def planned_open(self) -> int:
        return sum(o.planned_open for o in self.organizations)

    @property
    def reactions_to_preserve(self) -> int:
        return sum(o.reactions_to_preserve for o in self.organizations)

    @property
    def reactions_skipped(self) -> int:
        return sum(o.reactions_skipped for o in self.organizations)

    @property
    def conflicts(self) -> list[ConflictCase]:
        out: list[ConflictCase] = []
        for org in self.organizations:
            out.extend(org.conflicts)
        return out


def _backed_reading_ids(organization_id: int, reading_ids: list[int]) -> set[int]:
    if not reading_ids:
        return set()
    return set(
        AlarmObservation.objects.filter(
            organization_id=organization_id,
            temperature_reading_id__in=reading_ids,
            source=AlarmEpisode.Source.MANUAL,
            applied=True,
            episode_id__isnull=False,
        ).values_list('temperature_reading_id', flat=True)
    )


def _existing_open_manual_episode(organization_id: int, cold_spot_id: int):
    return (
        AlarmEpisode.objects.filter(
            organization_id=organization_id,
            cold_spot_id=cold_spot_id,
            parameter=MeasurementParameter.TEMPERATURE,
            source=AlarmEpisode.Source.MANUAL,
            recovered_at__isnull=True,
        )
        .order_by('started_at', 'pk')
        .first()
    )


def _build_reactions(oor_readings: list[TemperatureReading]) -> list[PlannedReaction]:
    reactions: list[PlannedReaction] = []
    for reading in oor_readings:
        note = (reading.corrective_action or '').strip()
        if not note:
            continue
        if reading.corrective_by_id is None:
            reactions.append(
                PlannedReaction(
                    reading_id=reading.pk,
                    note=note,
                    reacted_by_id=None,
                    reacted_at=reading.corrective_at,
                    skip_reason='missing_author',
                )
            )
            continue
        if reading.corrective_at is None:
            reactions.append(
                PlannedReaction(
                    reading_id=reading.pk,
                    note=note,
                    reacted_by_id=reading.corrective_by_id,
                    reacted_at=None,
                    skip_reason='missing_time',
                )
            )
            continue
        reactions.append(
            PlannedReaction(
                reading_id=reading.pk,
                note=note,
                reacted_by_id=reading.corrective_by_id,
                reacted_at=reading.corrective_at,
            )
        )
    return reactions


def _finalize_segment(
    organization_id: int,
    cold_spot_id: int,
    oor_readings: list[TemperatureReading],
    recovery: TemperatureReading | None,
    *,
    status: str = 'planned',
    conflict_code: str = '',
    conflict_detail: str = '',
) -> PlannedIncident:
    first = oor_readings[0]
    last_oor = oor_readings[-1]
    values = [r.value_c for r in oor_readings]
    min_v = min(values)
    max_v = max(values)
    started = reading_timeline_at(first)
    if recovery is not None:
        all_values = values + [recovery.value_c]
        last_value = recovery.value_c
        last_at = reading_timeline_at(recovery)
        recovered_at = last_at
        recovery_value = recovery.value_c
        recovery_id = recovery.pk
        min_seen = min(all_values)
        max_seen = max(all_values)
    else:
        last_value = last_oor.value_c
        last_at = reading_timeline_at(last_oor)
        recovered_at = None
        recovery_value = None
        recovery_id = None
        min_seen = min_v
        max_seen = max_v

    return PlannedIncident(
        organization_id=organization_id,
        cold_spot_id=cold_spot_id,
        oor_reading_ids=[r.pk for r in oor_readings],
        recovery_reading_id=recovery_id,
        started_at=started,
        triggered_at=started,
        recovered_at=recovered_at,
        recovery_value=recovery_value,
        last_value=last_value,
        last_reading_at=last_at,
        min_c_seen=min_seen,
        max_c_seen=max_seen,
        min_violation_c=min_v,
        max_violation_c=max_v,
        snapshot_min_c=last_oor.min_c,
        snapshot_max_c=last_oor.max_c,
        episode_type=_episode_type_for(first.value_c, first.min_c, first.max_c),
        reactions=_build_reactions(oor_readings),
        status=status,
        conflict_code=conflict_code,
        conflict_detail=conflict_detail,
    )


def _plan_spot(
    organization: Organization,
    cold_spot_id: int,
    readings: list[TemperatureReading],
    backed: set[int],
    open_episode: AlarmEpisode | None,
    report: OrgBackfillReport,
):
    """Hronološki walk jedne pozicije; samo plan, bez upisa."""
    segment: list[TemperatureReading] = []

    def flush(*, recovery=None, status='planned', conflict_code='', conflict_detail=''):
        nonlocal segment
        if not segment:
            return
        incident = _finalize_segment(
            organization.pk,
            cold_spot_id,
            segment,
            recovery,
            status=status,
            conflict_code=conflict_code,
            conflict_detail=conflict_detail,
        )
        if (
            status == 'planned'
            and incident.is_open
            and open_episode is not None
        ):
            incident.status = 'conflict'
            incident.conflict_code = 'open_conflict_existing_episode'
            incident.conflict_detail = (
                f'Postoji otvorena manual epizoda pk={open_episode.pk} '
                f'(started_at={open_episode.started_at}); legacy open streak '
                f'ne sme kreirati drugu open epizodu.'
            )
        report.add_incident(incident)
        segment = []

    for reading in readings:
        if reading.pk in backed:
            report.episode_backed_skipped += 1
            if segment:
                flush(
                    status='conflict',
                    conflict_code='legacy_open_before_episode_backed',
                    conflict_detail=(
                        'Legacy OOR streak prethodi episode-backed merenju na '
                        'istoj poziciji; spajanje nije pouzdano bez ručnog pregleda.'
                    ),
                )
            continue

        if not reading.is_within_limits:
            segment.append(reading)
            continue

        # within
        if segment:
            flush(recovery=reading)
        # within van incidenta se ne planira kao epizoda

    if segment:
        flush()


def plan_organization_manual_episode_backfill(organization: Organization) -> OrgBackfillReport:
    """Dry-run plan za jedan tenant. Ne menja bazu."""
    report = OrgBackfillReport(
        organization_id=organization.pk,
        organization_name=str(organization),
    )
    qs = (
        TemperatureReading.objects.filter(
            organization=organization,
            source=TemperatureReading.Source.MANUAL,
        )
        .select_related('cold_spot', 'corrective_by')
        .order_by('cold_spot_id', 'recorded_at', 'pk')
    )
    readings = list(qs)
    report.total_manual_readings = len(readings)
    report.oor_readings = sum(1 for r in readings if not r.is_within_limits)

    # Sort key koristi measured_at|recorded_at; Python sort po (spot, time, pk).
    readings_sorted = sorted(
        readings,
        key=lambda r: (r.cold_spot_id, reading_timeline_at(r), r.pk),
    )
    backed = _backed_reading_ids(organization.pk, [r.pk for r in readings_sorted])

    by_spot: dict[int, list[TemperatureReading]] = {}
    for reading in readings_sorted:
        by_spot.setdefault(reading.cold_spot_id, []).append(reading)

    for spot_id, spot_readings in by_spot.items():
        open_ep = _existing_open_manual_episode(organization.pk, spot_id)
        _plan_spot(organization, spot_id, spot_readings, backed, open_ep, report)

    return report


def plan_manual_episode_backfill(*, organization: Organization | None = None) -> BackfillPlan:
    """
    Dry-run plan migracije. organization=None → sve organizacije, odvojeno.
    Nikad ne upisuje epizode / observation / reakcije.
    """
    plan = BackfillPlan()
    if organization is not None:
        orgs = [organization]
    else:
        orgs = list(Organization.objects.order_by('pk'))
    for org in orgs:
        plan.organizations.append(plan_organization_manual_episode_backfill(org))
    return plan


@dataclass
class ApplyResult:
    created_episodes: int = 0
    created_observations: int = 0
    created_reactions: int = 0
    skipped_incidents: int = 0
    episode_ids: list[int] = field(default_factory=list)


def _upsert_observation_for_reading(
    reading: TemperatureReading,
    episode: AlarmEpisode,
    *,
    applied: bool,
) -> tuple[AlarmObservation, bool]:
    """Idempotentno: postojeći observation se ne prepisuje (episode_id ostaje)."""
    existing = AlarmObservation.objects.filter(temperature_reading=reading).first()
    if existing is not None:
        return existing, False
    obs = AlarmObservation(
        organization_id=reading.organization_id,
        cold_spot_id=reading.cold_spot_id,
        parameter=MeasurementParameter.TEMPERATURE,
        source=AlarmEpisode.Source.MANUAL,
        value=reading.value_c,
        measured_at=reading_timeline_at(reading),
        received_at=reading.recorded_at,
        temperature_reading=reading,
        episode=episode if applied else None,
        applied=applied,
    )
    obs.full_clean()
    obs.save()
    return obs, True


def _apply_one_incident(incident: PlannedIncident) -> tuple[AlarmEpisode | None, int, int]:
    """Upis jednog planiranog incidenta. None ako je sve već migrirano / konflikt."""
    if incident.status != 'planned':
        return None, 0, 0

    reading_ids = list(incident.oor_reading_ids)
    if incident.recovery_reading_id:
        reading_ids.append(incident.recovery_reading_id)
    readings = {
        r.pk: r
        for r in TemperatureReading.objects.filter(
            pk__in=reading_ids,
            organization_id=incident.organization_id,
        ).select_related('corrective_by')
    }
    if len(readings) != len(set(reading_ids)):
        return None, 0, 0

    # Ne diraj TemperatureReading sadržaj — samo čitamo.
    corrective_snapshot = {
        rid: (
            readings[rid].corrective_action,
            readings[rid].corrective_by_id,
            readings[rid].corrective_at,
        )
        for rid in incident.oor_reading_ids
    }

    backed = _backed_reading_ids(incident.organization_id, reading_ids)
    if all(rid in backed for rid in incident.oor_reading_ids):
        return None, 0, 0
    if any(rid in backed for rid in incident.oor_reading_ids):
        return None, 0, 0

    if incident.is_open:
        existing_open = _existing_open_manual_episode(
            incident.organization_id, incident.cold_spot_id,
        )
        if existing_open is not None:
            return None, 0, 0

    ColdSpot.objects.select_for_update().filter(pk=incident.cold_spot_id).first()

    episode = AlarmEpisode(
        organization_id=incident.organization_id,
        cold_spot_id=incident.cold_spot_id,
        parameter=MeasurementParameter.TEMPERATURE,
        source=AlarmEpisode.Source.MANUAL,
        type=incident.episode_type,
        started_at=incident.started_at,
        triggered_at=incident.triggered_at,
        recovered_at=incident.recovered_at,
        min_c_seen=incident.min_c_seen,
        max_c_seen=incident.max_c_seen,
        min_violation_c=incident.min_violation_c,
        max_violation_c=incident.max_violation_c,
        last_value_c=incident.last_value,
        recovery_value_c=incident.recovery_value,
        last_reading_at=incident.last_reading_at,
        violating_reading_count=incident.violating_reading_count,
        snapshot_min_c=incident.snapshot_min_c,
        snapshot_max_c=incident.snapshot_max_c,
        consecutive_good_count=1 if incident.recovered_at else 0,
    )
    episode.full_clean()
    episode.save()

    obs_created = 0
    for rid in incident.oor_reading_ids:
        _obs, created = _upsert_observation_for_reading(
            readings[rid], episode, applied=True,
        )
        if created:
            obs_created += 1
    if incident.recovery_reading_id:
        _obs, created = _upsert_observation_for_reading(
            readings[incident.recovery_reading_id], episode, applied=True,
        )
        if created:
            obs_created += 1

    reactions_created = 0
    first_reaction_set = False
    for planned in incident.reactions:
        if planned.skip_reason:
            continue
        exists = AlarmEpisodeReaction.objects.filter(
            episode=episode,
            note=planned.note,
            reacted_by_id=planned.reacted_by_id,
            reacted_at=planned.reacted_at,
        ).exists()
        if exists:
            continue
        reaction = AlarmEpisodeReaction.objects.create(
            episode=episode,
            note=planned.note,
            reacted_by_id=planned.reacted_by_id,
        )
        AlarmEpisodeReaction.objects.filter(pk=reaction.pk).update(
            reacted_at=planned.reacted_at,
        )
        reactions_created += 1
        if not first_reaction_set and episode.reacted_at is None:
            episode.reaction_note = planned.note
            episode.reacted_by_id = planned.reacted_by_id
            episode.reacted_at = planned.reacted_at
            episode.save(
                update_fields=['reaction_note', 'reacted_by', 'reacted_at', 'updated_at'],
            )
            first_reaction_set = True

    # Auditorski: TemperatureReading.corrective_* mora ostati netaknut.
    for rid, snap in corrective_snapshot.items():
        reading = TemperatureReading.objects.get(pk=rid)
        if (
            reading.corrective_action,
            reading.corrective_by_id,
            reading.corrective_at,
        ) != snap:
            raise ValidationError(
                f'TemperatureReading #{rid} corrective_* izmenjen tokom backfill — rollback.'
            )

    return episode, obs_created, reactions_created


def apply_manual_episode_backfill(
    plan: BackfillPlan,
    *,
    dry_run: bool = True,
    allow_conflicts: bool = False,
) -> ApplyResult:
    """
    Primena plana. Podrazumevano dry_run=True (rollback u atomic bloku po org).

    Nerešeni konflikti u planu → BackfillConflictError (osim allow_conflicts za test).
    Po organizaciji: jedan transaction.atomic; bez delimičnog upisa pri grešci.
    Ne dira sensor epizode ni TemperatureReading sadržaj.
    """
    if plan.conflicts and not allow_conflicts:
        codes = sorted({c.code for c in plan.conflicts})
        raise BackfillConflictError(
            f'Apply zabranjen: {len(plan.conflicts)} konflikt(a) ({", ".join(codes)}).'
        )

    result = ApplyResult()
    for org_report in plan.organizations:
        if org_report.conflicts and not allow_conflicts:
            raise BackfillConflictError(
                f'Org #{org_report.organization_id}: nerešeni konflikti — bez upisa.'
            )
        incidents = [i for i in org_report.incidents if i.status == 'planned']
        with transaction.atomic():
            # Zaključaj pogođene pozicije (PG); na SQLite je no-op / transakcioni.
            spot_ids = sorted({i.cold_spot_id for i in incidents})
            if spot_ids:
                list(
                    ColdSpot.objects.select_for_update()
                    .filter(
                        organization_id=org_report.organization_id,
                        pk__in=spot_ids,
                    )
                    .order_by('pk')
                )
            for incident in incidents:
                episode, obs_n, rx_n = _apply_one_incident(incident)
                if episode is None:
                    result.skipped_incidents += 1
                    continue
                result.created_episodes += 1
                result.created_observations += obs_n
                result.created_reactions += rx_n
                result.episode_ids.append(episode.pk)
            if dry_run:
                transaction.set_rollback(True)
    return result


def format_backfill_plan(plan: BackfillPlan) -> str:
    """Tekstualni dry-run izveštaj po organizaciji."""
    lines = [
        '=== Dry-run: legacy OB-10 → AlarmEpisode ===',
        f'Ukupno ručnih merenja:     {plan.total_manual_readings}',
        f'OOR merenja:               {plan.oor_readings}',
        f'Preskočeno (episode-backed): {plan.episode_backed_skipped}',
        f'Procenjeni novi incidenti: {plan.planned_incidents}',
        f'  — oporavljeni:           {plan.planned_recovered}',
        f'  — otvoreni:              {plan.planned_open}',
        f'Reakcije za očuvanje:      {plan.reactions_to_preserve}',
        f'Reakcije preskočene:       {plan.reactions_skipped}',
        f'Konflikti:                 {len(plan.conflicts)}',
        '',
    ]
    for org in plan.organizations:
        lines.append(f'--- Org #{org.organization_id} · {org.organization_name} ---')
        lines.append(
            f'  readings={org.total_manual_readings} oor={org.oor_readings} '
            f'skipped_backed={org.episode_backed_skipped} '
            f'planned={org.planned_incidents} '
            f'(recovered={org.planned_recovered} open={org.planned_open}) '
            f'reactions={org.reactions_to_preserve} conflicts={len(org.conflicts)}'
        )
        for conflict in org.conflicts:
            lines.append(
                f'  CONFLICT [{conflict.code}] spot={conflict.cold_spot_id} '
                f'readings={list(conflict.reading_ids)} · {conflict.detail}'
            )
        for incident in org.incidents:
            if incident.status != 'planned':
                continue
            state = 'OPEN' if incident.is_open else 'RECOVERED'
            lines.append(
                f'  PLAN {state} spot={incident.cold_spot_id} '
                f'oor={incident.violating_reading_count} '
                f'start={incident.started_at} recover={incident.recovered_at} '
                f'reactions={sum(1 for r in incident.reactions if not r.skip_reason)}'
            )
        lines.append('')
    return '\n'.join(lines).rstrip() + '\n'
