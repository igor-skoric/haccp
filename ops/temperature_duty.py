"""Dnevni snapshot i završavanje t1 (TemperatureDutyObligation).

B1: lifecycle snimka.
B2: dokaz po obavezi + auto DONE. Nema Potvrdi bypass-a.
B5: trajni satisfied_reading.
B6: nula pozicija, izuzeće, senzor sa zakašnjenjem u istom danu.
"""

from __future__ import annotations

from contextvars import ContextVar
from datetime import datetime, time, timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

# Dedup ensure_temperature_duty_obligations po (org, work_date) u jednom requestu.
_duty_ensure_keys: ContextVar[set | None] = ContextVar(
    'haccp_duty_ensure_keys', default=None,
)

from accounts.permissions import can_configure
from ops.models import (
    ColdSpot,
    TaskOccurrence,
    TemperatureDutyObligation,
    TemperatureReading,
    task_clock_date,
)
from ops.scheduling import BELGRADE

TEMPERATURE_DUTY_CODE = 't1'

# Početak validnog senzorskog prozora: due_at − N. Kraj: kraj dnevnog perioda
# (23:59:59 Europe/Belgrade). Merenje posle due_at je validno uz zakašnjenje.
TEMPERATURE_DUTY_SENSOR_EVIDENCE_WINDOW = timedelta(minutes=30)

BACKUP_MANUAL_CONTEXTS = frozenset({
    TemperatureReading.ManualContext.SENSOR_OUTAGE,
    TemperatureReading.ManualContext.POWER_OUTAGE,
    TemperatureReading.ManualContext.COMMUNICATION,
})

# Trajni markeri u TaskOccurrence.note (ne lokalizovani UI tekst).
T1_NOTE_NO_SPOTS = 't1:no_configured_cold_spots'
T1_NOTE_ALL_EXEMPTED = 't1:all_obligations_exempted'
T1_NOTE_WITH_EXEMPTION = 't1:completed_with_exemption'


def evidence_mode_for_spot(spot) -> str:
    if spot is not None and spot.monitoring_enabled:
        return TemperatureDutyObligation.EvidenceMode.SENSOR
    return TemperatureDutyObligation.EvidenceMode.MANUAL


def _t1_occurrence(organization, work_date):
    return (
        TaskOccurrence.objects
        .select_related('organization_task__definition')
        .filter(
            organization=organization,
            organization_task__definition__code=TEMPERATURE_DUTY_CODE,
            period_start__lte=work_date,
            period_end__gte=work_date,
        )
        .order_by('period_start', 'pk')
        .first()
    )


def list_temperature_duty_obligations(organization, work_date):
    if organization is None or work_date is None:
        return []
    return list(
        TemperatureDutyObligation.objects
        .filter(organization=organization, work_date=work_date)
        .select_related(
            'cold_spot',
            'cold_spot__room',
            'satisfied_reading',
            'exempted_by',
        )
        .order_by('cold_spot__sort_order', 'cold_spot_id', 'pk')
    )


def _create_obligation(organization, work_date, spot, *, occurrence, when):
    existing = (
        TemperatureDutyObligation.objects
        .filter(
            organization=organization,
            work_date=work_date,
            cold_spot=spot,
        )
        .first()
    )
    if existing is not None:
        return existing
    row = TemperatureDutyObligation(
        organization=organization,
        work_date=work_date,
        cold_spot=spot,
        occurrence=occurrence,
        evidence_mode=evidence_mode_for_spot(spot),
        included_at=when,
    )
    try:
        with transaction.atomic():
            row.full_clean()
            row.save()
        return row
    except IntegrityError:
        return (
            TemperatureDutyObligation.objects
            .filter(
                organization=organization,
                work_date=work_date,
                cold_spot=spot,
            )
            .first()
        )
    except Exception as exc:
        if connection.vendor == 'sqlite' and 'locked' in str(exc).lower():
            return (
                TemperatureDutyObligation.objects
                .filter(
                    organization=organization,
                    work_date=work_date,
                    cold_spot=spot,
                )
                .first()
            )
        raise


def begin_duty_ensure_scope():
    return _duty_ensure_keys.set(set())


def end_duty_ensure_scope(token):
    _duty_ensure_keys.reset(token)


def duty_ensure_scope_active() -> bool:
    return _duty_ensure_keys.get() is not None


@transaction.atomic
def ensure_temperature_duty_obligations(
    organization,
    work_date=None,
    *,
    today=None,
    now=None,
):
    """Idempotentno održi dnevni snapshot obaveza za t1."""
    if organization is None:
        return []
    if now is None:
        now = timezone.now()
    if today is None:
        today = timezone.localtime(now, BELGRADE).date()
    if work_date is None:
        work_date = today

    cache = _duty_ensure_keys.get()
    cache_key = (organization.pk, work_date.isoformat())
    if cache is not None and cache_key in cache:
        return list_temperature_duty_obligations(organization, work_date)

    rows = _ensure_temperature_duty_obligations_body(
        organization,
        work_date,
        today=today,
        now=now,
    )
    if cache is not None:
        cache.add(cache_key)
    return rows


def _ensure_temperature_duty_obligations_body(
    organization,
    work_date,
    *,
    today,
    now,
):
    # Arhiviran objekat: samo postojeći snimak, bez novih obaveza.
    if getattr(organization, 'is_archived', False):
        return list_temperature_duty_obligations(organization, work_date)

    existing = list_temperature_duty_obligations(organization, work_date)
    if work_date > today:
        return existing

    occurrence = _t1_occurrence(organization, work_date)
    if occurrence is not None and occurrence.status == TaskOccurrence.Status.DONE:
        _link_occurrence_if_needed(existing, occurrence)
        return list_temperature_duty_obligations(organization, work_date)

    # CANCELLED zbog „nema pozicija“ / „sve izuzeto“ — dozvoli ponovno otvaranje
    # ako se pojave aktivne pozicije u aktivnom periodu.
    cancelled_na = (
        occurrence is not None
        and occurrence.status == TaskOccurrence.Status.CANCELLED
        and (occurrence.note or '') in {T1_NOTE_NO_SPOTS, T1_NOTE_ALL_EXEMPTED}
    )
    if (
        occurrence is not None
        and occurrence.status == TaskOccurrence.Status.CANCELLED
        and not cancelled_na
    ):
        return existing

    if work_date < today and not existing:
        return existing

    active_spots = list(
        ColdSpot.objects
        .filter(organization=organization, is_active=True)
        .order_by('sort_order', 'pk')
    )
    known = {row.cold_spot_id for row in existing}
    for spot in active_spots:
        if spot.pk in known:
            continue
        # Ako je bio N/A cancel, prvo vrati OPEN pa tek onda veži obaveze.
        if cancelled_na and work_date == today:
            _reopen_t1_not_applicable(occurrence)
            cancelled_na = False
            occurrence.refresh_from_db()
        row = _create_obligation(
            organization,
            work_date,
            spot,
            occurrence=occurrence,
            when=now,
        )
        if row is not None:
            known.add(spot.pk)

    rows = list_temperature_duty_obligations(organization, work_date)
    if occurrence is not None:
        _link_occurrence_if_needed(rows, occurrence)
        rows = list_temperature_duty_obligations(organization, work_date)
    _sync_t1_zero_spot_status(
        organization,
        work_date,
        today=today,
        now=now,
        rows=rows,
        occurrence=occurrence,
    )
    return list_temperature_duty_obligations(organization, work_date)


def _link_occurrence_if_needed(rows, occurrence):
    missing = [row for row in rows if row.occurrence_id is None]
    if not missing:
        return
    TemperatureDutyObligation.objects.filter(
        pk__in=[row.pk for row in missing],
        occurrence__isnull=True,
    ).update(occurrence=occurrence)


def _reopen_t1_not_applicable(occurrence):
    TaskOccurrence.objects.filter(
        pk=occurrence.pk,
        status=TaskOccurrence.Status.CANCELLED,
        note__in=[T1_NOTE_NO_SPOTS, T1_NOTE_ALL_EXEMPTED],
    ).update(
        status=TaskOccurrence.Status.OPEN,
        result=None,
        note='',
        done_by=None,
        done_at=None,
    )


def _sync_t1_zero_spot_status(organization, work_date, *, today, now, rows, occurrence):
    """Ako je ensure utvrdio 0 obaveza i 0 aktivnih pozicija → CANCELLED N/A.

    Ne dira MISSED (nedostajući snapshot ≠ pouzdano 0 pozicija).
    """
    if occurrence is None:
        occurrence = _t1_occurrence(organization, work_date)
    if occurrence is None:
        return
    if occurrence.status in {
        TaskOccurrence.Status.DONE,
        TaskOccurrence.Status.MISSED,
    }:
        return
    if work_date != today:
        return
    active = ColdSpot.objects.filter(organization=organization, is_active=True).count()
    if rows or active:
        return
    if occurrence.status == TaskOccurrence.Status.CANCELLED and occurrence.note == T1_NOTE_NO_SPOTS:
        return
    TaskOccurrence.objects.filter(
        pk=occurrence.pk,
        status__in=[TaskOccurrence.Status.OPEN, TaskOccurrence.Status.CANCELLED],
    ).update(
        status=TaskOccurrence.Status.CANCELLED,
        result=TaskOccurrence.Result.NOT_APPLICABLE,
        note=T1_NOTE_NO_SPOTS,
        done_by=None,
        done_at=None,
    )


def sync_temperature_duty_obligation_for_spot(organization, spot, *, today=None, now=None):
    """Pozovi posle kreiranja / (re)aktivacije pozicije. Deaktivacija ne radi ništa."""
    if organization is None or spot is None:
        return None
    if spot.organization_id != organization.pk:
        return None
    if not spot.is_active:
        return None
    if today is None:
        today = task_clock_date() if now is None else timezone.localtime(now, BELGRADE).date()
    rows = ensure_temperature_duty_obligations(
        organization,
        today,
        today=today,
        now=now,
    )
    return next((row for row in rows if row.cold_spot_id == spot.pk), None)


def _aware(dt):
    if dt is None:
        return None
    if timezone.is_naive(dt):
        return timezone.make_aware(dt, BELGRADE)
    return dt


def reading_event_time(reading):
    """Pouzdan trenutak merenja: measured_at ako postoji, inače recorded_at."""
    return _aware(reading.measured_at) or _aware(reading.recorded_at)


def _due_at_for_day(organization, work_date, occurrence=None):
    occurrence = occurrence or _t1_occurrence(organization, work_date)
    if occurrence is not None and occurrence.due_at is not None:
        return _aware(occurrence.due_at)
    return datetime.combine(work_date, time(23, 59, 59), tzinfo=BELGRADE)


def _period_end_at(work_date):
    return datetime.combine(work_date, time(23, 59, 59), tzinfo=BELGRADE)


def _sensor_window(due_at, work_date=None):
    """[due_at − 30min, kraj dana]. Zakašnjenje posle due_at dozvoljeno isti dan."""
    due_at = _aware(due_at)
    if work_date is None:
        work_date = timezone.localtime(due_at, BELGRADE).date()
    start = due_at - TEMPERATURE_DUTY_SENSOR_EVIDENCE_WINDOW
    end = _period_end_at(work_date)
    return start, end


def _is_future_event(event_time, *, now):
    if event_time is None or now is None:
        return True
    return event_time > now


def _kind_to_storage(kind: str) -> str:
    if kind == 'backup':
        return TemperatureDutyObligation.EvidenceKind.BACKUP_MANUAL
    if kind == 'sensor':
        return TemperatureDutyObligation.EvidenceKind.SENSOR
    return TemperatureDutyObligation.EvidenceKind.MANUAL


def _storage_to_kind(storage: str) -> str:
    if storage == TemperatureDutyObligation.EvidenceKind.BACKUP_MANUAL:
        return 'backup'
    if storage == TemperatureDutyObligation.EvidenceKind.SENSOR:
        return 'sensor'
    return 'manual'


def find_obligation_evidence_candidate(obligation, *, now=None, due_at=None, occurrence=None):
    """Prvi (najraniji) validan kandidat po B2 pravilima. Ne čita zaključani dokaz."""
    if obligation is None:
        return None
    now = now or timezone.now()
    due_at = due_at or _due_at_for_day(
        obligation.organization,
        obligation.work_date,
        occurrence=occurrence or obligation.occurrence,
    )
    # Najranije validno merenje — prvi dokaz ostaje dokaz (B5).
    readings = list(
        TemperatureReading.objects
        .filter(
            organization_id=obligation.organization_id,
            cold_spot_id=obligation.cold_spot_id,
            work_date=obligation.work_date,
        )
        .order_by('recorded_at', 'pk')
    )
    if obligation.evidence_mode == TemperatureDutyObligation.EvidenceMode.MANUAL:
        for reading in readings:
            if (
                reading.source == TemperatureReading.Source.MANUAL
                and not _is_future_event(reading_event_time(reading), now=now)
            ):
                return {'reading': reading, 'kind': 'manual'}
        return None

    window_start, window_end = _sensor_window(due_at, obligation.work_date)
    for reading in readings:
        if reading.source == TemperatureReading.Source.SENSOR:
            event_time = reading_event_time(reading)
            recorded_at = _aware(reading.recorded_at)
            if event_time is None or recorded_at is None:
                continue
            if _is_future_event(event_time, now=now) or _is_future_event(recorded_at, now=now):
                continue
            if (
                window_start <= event_time <= window_end
                and window_start <= recorded_at <= window_end
            ):
                return {'reading': reading, 'kind': 'sensor'}
            continue
        if reading.source == TemperatureReading.Source.MANUAL:
            event_time = reading_event_time(reading)
            if event_time is None or _is_future_event(event_time, now=now):
                continue
            context = (reading.manual_context or '').strip()
            if context in BACKUP_MANUAL_CONTEXTS:
                return {'reading': reading, 'kind': 'backup'}
    return None


def find_obligation_evidence(obligation, *, now=None, due_at=None, occurrence=None):
    """Zaključani dokaz ako postoji; inače kandidat (bez side-effect-a)."""
    if obligation is None:
        return None
    if obligation.satisfied_reading_id is not None:
        reading = obligation.satisfied_reading
        if reading is None:
            reading = TemperatureReading.objects.filter(pk=obligation.satisfied_reading_id).first()
        if reading is None:
            return None
        return {
            'reading': reading,
            'kind': _storage_to_kind(obligation.evidence_kind),
            'locked': True,
        }
    found = find_obligation_evidence_candidate(
        obligation, now=now, due_at=due_at, occurrence=occurrence,
    )
    if found is None:
        return None
    found = dict(found)
    found['locked'] = False
    return found


def obligation_has_locked_evidence(obligation) -> bool:
    return obligation is not None and obligation.satisfied_reading_id is not None


def obligation_is_exempted(obligation) -> bool:
    return obligation is not None and bool(obligation.exempted_at) and bool(obligation.exemption_reason)


def obligation_is_covered(obligation) -> bool:
    """Pokrito merenjem ili dokumentovanim izuzećem."""
    return obligation_has_locked_evidence(obligation) or obligation_is_exempted(obligation)


def obligation_has_evidence(obligation, *, now=None, due_at=None, occurrence=None):
    """True ako postoji zaključani dokaz, izuzeće, ili (privremeno) validan kandidat."""
    if obligation_is_covered(obligation):
        return True
    return find_obligation_evidence_candidate(
        obligation, now=now, due_at=due_at, occurrence=occurrence,
    ) is not None


@transaction.atomic
def accept_obligation_evidence(obligation, *, now=None, due_at=None, when=None, occurrence=None):
    """Trajno poveži prvi validan dokaz. Idempotentno; ne zamenjuje postojeći.

    Vraća True ako obaveza ima zaključani dokaz posle poziva.
    Ne zaključava dokaz na MISSED/CANCELLED/DONE pojavama (B6.5).
    """
    if obligation is None:
        return False
    if obligation_is_exempted(obligation):
        return False
    if obligation.satisfied_reading_id is not None:
        return True
    occurrence = occurrence or obligation.occurrence or _t1_occurrence(
        obligation.organization, obligation.work_date,
    )
    if occurrence is not None and occurrence.status != TaskOccurrence.Status.OPEN:
        return False
    when = when or now or timezone.now()
    now = now or when
    due_at = due_at or _due_at_for_day(
        obligation.organization,
        obligation.work_date,
        occurrence=occurrence,
    )
    candidate = find_obligation_evidence_candidate(
        obligation, now=now, due_at=due_at, occurrence=occurrence,
    )
    if candidate is None:
        return False

    reading = candidate['reading']
    kind = candidate['kind']
    window_start = window_end = None
    is_late = False
    if obligation.evidence_mode == TemperatureDutyObligation.EvidenceMode.SENSOR:
        window_start, window_end = _sensor_window(due_at, obligation.work_date)
        if kind == 'sensor':
            event_time = reading_event_time(reading)
            recorded_at = _aware(reading.recorded_at)
            is_late = bool(
                (event_time is not None and event_time > due_at)
                or (recorded_at is not None and recorded_at > due_at)
            )

    qs = TemperatureDutyObligation.objects.filter(pk=obligation.pk)
    if connection.features.has_select_for_update:
        qs = qs.select_for_update()
    locked_row = qs.first()
    if locked_row is None:
        return False
    if locked_row.exempted_at is not None:
        return False
    if locked_row.satisfied_reading_id is not None:
        obligation.satisfied_reading_id = locked_row.satisfied_reading_id
        obligation.evidence_kind = locked_row.evidence_kind
        obligation.accepted_at = locked_row.accepted_at
        obligation.evidence_is_late = locked_row.evidence_is_late
        return True

    event_at = reading_event_time(reading)
    updated = TemperatureDutyObligation.objects.filter(
        pk=locked_row.pk,
        satisfied_reading__isnull=True,
        exempted_at__isnull=True,
    ).update(
        satisfied_reading_id=reading.pk,
        evidence_kind=_kind_to_storage(kind),
        accepted_at=when,
        evidence_measured_at=event_at,
        evidence_recorded_at=_aware(reading.recorded_at),
        evidence_value_c=reading.value_c,
        evidence_manual_context=(reading.manual_context or '').strip(),
        evidence_window_start=window_start,
        evidence_window_end=window_end,
        evidence_min_c=reading.min_c,
        evidence_max_c=reading.max_c,
        evidence_is_oor=not reading.is_within_limits,
        evidence_is_late=is_late if window_start is not None else None,
    )
    if updated:
        locked_row.refresh_from_db()
        obligation.satisfied_reading_id = locked_row.satisfied_reading_id
        obligation.satisfied_reading = reading
        obligation.evidence_kind = locked_row.evidence_kind
        obligation.accepted_at = locked_row.accepted_at
        obligation.evidence_measured_at = locked_row.evidence_measured_at
        obligation.evidence_recorded_at = locked_row.evidence_recorded_at
        obligation.evidence_value_c = locked_row.evidence_value_c
        obligation.evidence_manual_context = locked_row.evidence_manual_context
        obligation.evidence_window_start = locked_row.evidence_window_start
        obligation.evidence_window_end = locked_row.evidence_window_end
        obligation.evidence_min_c = locked_row.evidence_min_c
        obligation.evidence_max_c = locked_row.evidence_max_c
        obligation.evidence_is_oor = locked_row.evidence_is_oor
        obligation.evidence_is_late = locked_row.evidence_is_late
        return True
    locked_row.refresh_from_db()
    return locked_row.satisfied_reading_id is not None


@transaction.atomic
def exempt_obligation(
    obligation,
    user,
    *,
    reason,
    detail='',
    when=None,
    occurrence=None,
):
    """Odobri dokumentovano izuzeće jedne dnevne obaveze (owner/configure).

    Nije merenje. Ne zatvara AlarmEpisode. Ne menja MISSED→DONE.
    """
    if obligation is None:
        raise ValidationError('Obaveza nije pronađena.')
    if user is None or not getattr(user, 'is_authenticated', False):
        raise PermissionDenied('Prijava je obavezna.')
    if not can_configure(user, obligation.organization):
        raise PermissionDenied('Samo vlasnik ili korisnik sa pravom konfiguracije može odobriti izuzeće.')

    when = when or timezone.now()
    reason = (reason or '').strip()
    detail = (detail or '').strip()
    valid_reasons = {c.value for c in TemperatureDutyObligation.ExemptionReason}
    if reason not in valid_reasons:
        raise ValidationError({'exemption_reason': 'Izaberi važeći razlog izuzeća.'})
    if reason == TemperatureDutyObligation.ExemptionReason.OTHER and not detail:
        raise ValidationError({'exemption_detail': 'Za drugi razlog upiši obrazloženje.'})

    occurrence = occurrence or obligation.occurrence or _t1_occurrence(
        obligation.organization, obligation.work_date,
    )
    if occurrence is not None and occurrence.status != TaskOccurrence.Status.OPEN:
        raise ValidationError(
            'Izuzeće se može odobriti samo dok je dnevna kontrola otvorena.'
        )

    qs = TemperatureDutyObligation.objects.filter(pk=obligation.pk)
    if connection.features.has_select_for_update:
        qs = qs.select_for_update()
    locked = qs.first()
    if locked is None:
        raise ValidationError('Obaveza nije pronađena.')
    if locked.exempted_at is not None:
        # Idempotentni ponovljeni POST — vrati postojeće.
        obligation.exempted_at = locked.exempted_at
        obligation.exempted_by_id = locked.exempted_by_id
        obligation.exemption_reason = locked.exemption_reason
        obligation.exemption_detail = locked.exemption_detail
        return locked
    if locked.satisfied_reading_id is not None:
        raise ValidationError('Obaveza je već izmerena i ne može se naknadno izuzeti.')

    updated = TemperatureDutyObligation.objects.filter(
        pk=locked.pk,
        satisfied_reading__isnull=True,
        exempted_at__isnull=True,
    ).update(
        exempted_at=when,
        exempted_by_id=user.pk,
        exemption_reason=reason,
        exemption_detail=detail,
    )
    if not updated:
        locked.refresh_from_db()
        if locked.satisfied_reading_id is not None:
            raise ValidationError('Obaveza je već izmerena i ne može se naknadno izuzeti.')
        if locked.exempted_at is not None:
            return locked
        raise ValidationError('Izuzeće nije sačuvano.')

    locked.refresh_from_db()
    obligation.exempted_at = locked.exempted_at
    obligation.exempted_by_id = locked.exempted_by_id
    obligation.exemption_reason = locked.exemption_reason
    obligation.exemption_detail = locked.exemption_detail

    close_temperature_duty_if_complete(
        obligation.organization,
        user,
        when,
        day=obligation.work_date,
    )
    return locked


def accept_day_evidence(organization, day, *, now=None, due_at=None, when=None, occurrence=None):
    """Prihvati dokaze za sve otvorene obaveze datog dana."""
    if organization is None or day is None:
        return 0
    when = when or now or timezone.now()
    now = now or when
    occurrence = occurrence or _t1_occurrence(organization, day)
    due_at = due_at or _due_at_for_day(organization, day, occurrence)
    accepted = 0
    rows = list_temperature_duty_obligations(organization, day)
    for row in rows:
        if accept_obligation_evidence(
            row, now=now, due_at=due_at, when=when, occurrence=occurrence,
        ):
            if row.satisfied_reading_id:
                accepted += 1
    return accepted


def _sensor_window_phase(due_at, now, work_date=None):
    """before / open (do due_at) / late (posle due_at isti dan) / after (sutra)."""
    due_at = _aware(due_at)
    window_start, window_end = _sensor_window(due_at, work_date)
    now = _aware(now)
    if now < window_start:
        return 'before'
    if now <= due_at:
        return 'open'
    if now <= window_end:
        return 'late'
    return 'after'


def t1_is_reliably_zero_configured(organization, work_date) -> bool:
    """True samo kad nema snapshot obaveza za dan I nema aktivnih pozicija sada.

    Ne koristi se da bi se sakrio MISSED zbog nedostajućeg snapshot-a dok
    objekat i dalje ima aktivne pozicije.
    """
    if organization is None or work_date is None:
        return False
    if TemperatureDutyObligation.objects.filter(
        organization=organization, work_date=work_date,
    ).exists():
        return False
    return not ColdSpot.objects.filter(organization=organization, is_active=True).exists()


def _room_label(spot):
    if spot is None:
        return ''
    room = getattr(spot, 'room', None)
    if room is not None and getattr(room, 'name', None):
        return room.name
    return (spot.group_name or '').strip() or 'Ostalo'


def present_obligation_item(obligation, *, now, due_at, evidence=None):
    """Read-only UI opis jedne dnevne obaveze.

    Za zaključan dokaz koristi snimak na obligation (stabilan).
    """
    spot = obligation.cold_spot
    locked = obligation_has_locked_evidence(obligation)
    exempted = obligation_is_exempted(obligation)
    if evidence is None and not locked and not exempted:
        evidence = find_obligation_evidence(
            obligation, now=now, due_at=due_at, occurrence=obligation.occurrence,
        )
    mode = obligation.evidence_mode
    mode_label = (
        'Automatsko očitavanje'
        if mode == TemperatureDutyObligation.EvidenceMode.SENSOR
        else 'Ručno merenje'
    )
    spot_active = bool(spot is not None and spot.is_active)
    reason_label = ''
    if exempted and obligation.exemption_reason:
        reason_label = dict(TemperatureDutyObligation.ExemptionReason.choices).get(
            obligation.exemption_reason, obligation.exemption_reason,
        )
    item = {
        'obligation_id': obligation.pk,
        'cold_spot_id': obligation.cold_spot_id,
        'spot_label': spot.label if spot is not None else '',
        'room_label': _room_label(spot),
        'display_name': spot.display_name if spot is not None else '',
        'evidence_mode': mode,
        'evidence_mode_label': mode_label,
        'has_evidence': locked,
        'is_covered': locked or exempted,
        'is_exempted': exempted,
        'evidence_locked': locked,
        'evidence_is_late': bool(obligation.evidence_is_late) if locked else False,
        'spot_active': spot_active,
        'status_key': '',
        'status_label': '',
        'value_c': None,
        'value_label': '',
        'event_at': None,
        'event_label': '',
        'is_oor': False,
        'sensor_phase': None,
        'action_key': '',
        'note': '',
        'exemption_reason': obligation.exemption_reason if exempted else '',
        'exemption_reason_label': reason_label,
        'exemption_detail': (obligation.exemption_detail or '') if exempted else '',
        'exempted_at': obligation.exempted_at if exempted else None,
        'exempted_by_label': '',
    }
    if exempted:
        actor = getattr(obligation, 'exempted_by', None)
        if actor is not None:
            item['exempted_by_label'] = (
                getattr(actor, 'get_full_name', lambda: '')()
                or getattr(actor, 'username', '')
                or str(actor)
            )
        local = timezone.localtime(obligation.exempted_at, BELGRADE) if obligation.exempted_at else None
        when_label = local.strftime('%H:%M') if local else ''
        item['status_key'] = 'exempted'
        item['status_label'] = 'Izuzeto'
        item['note'] = reason_label
        if when_label or item['exempted_by_label']:
            parts = [p for p in [item['exempted_by_label'], when_label] if p]
            item['note'] = f'{reason_label} · {" · ".join(parts)}' if reason_label else ' · '.join(parts)
        if obligation.exemption_detail:
            item['note'] = f'{item["note"]} — {obligation.exemption_detail}'.strip(' —')
        return item

    if locked:
        kind = _storage_to_kind(obligation.evidence_kind)
        event_at = _aware(obligation.evidence_measured_at) or _aware(
            obligation.evidence_recorded_at,
        )
        value = obligation.evidence_value_c
        item['value_c'] = value
        item['value_label'] = f'{value}°C' if value is not None else ''
        item['event_at'] = event_at
        if event_at is not None:
            local = timezone.localtime(event_at, BELGRADE)
            item['event_label'] = local.strftime('%H:%M')
        item['is_oor'] = bool(obligation.evidence_is_oor)
        late_suffix = ' (sa zakašnjenjem)' if item['evidence_is_late'] else ''
        if kind == 'backup':
            item['status_key'] = 'backup'
            item['status_label'] = f'Izmereno rezervnim ručnim unosom{late_suffix}'
        elif item['is_oor']:
            item['status_key'] = 'oor'
            item['status_label'] = f'Izmereno — van granica{late_suffix}'
        else:
            item['status_key'] = 'done'
            item['status_label'] = f'Izmereno{late_suffix}'
        return item

    if evidence is not None:
        # Privremeni kandidat (još nije zaključan) ili nasleđeni prikaz.
        reading = evidence['reading']
        kind = evidence['kind']
        event_at = reading_event_time(reading)
        item['value_c'] = reading.value_c
        item['value_label'] = f'{reading.value_c}°C'
        item['event_at'] = event_at
        if event_at is not None:
            local = timezone.localtime(event_at, BELGRADE)
            item['event_label'] = local.strftime('%H:%M')
        item['is_oor'] = not reading.is_within_limits
        item['note'] = 'Dokaz još nije trajno zaključan.'
        if kind == 'backup':
            item['status_key'] = 'backup'
            item['status_label'] = 'Izmereno rezervnim ručnim unosom'
        elif item['is_oor']:
            item['status_key'] = 'oor'
            item['status_label'] = 'Izmereno — van granica'
        else:
            item['status_key'] = 'done'
            item['status_label'] = 'Izmereno'
        return item

    if mode == TemperatureDutyObligation.EvidenceMode.SENSOR:
        phase = _sensor_window_phase(due_at, now, obligation.work_date)
        item['sensor_phase'] = phase
        item['status_key'] = 'wait_sensor'
        item['status_label'] = 'Čeka automatsko očitavanje'
        if phase == 'before':
            item['note'] = 'Vremenski prozor automatskog očitavanja još nije počeo.'
            item['action_key'] = ''
        elif phase == 'open':
            item['note'] = 'Čeka se odgovarajuće očitavanje senzora u roku kontrole.'
            item['action_key'] = ''
        elif phase == 'late':
            item['note'] = (
                'Rok je prošao; senzorsko merenje se još prihvata isti dan (sa zakašnjenjem). '
                'Možeš dokumentovati i rezervno ručno merenje.'
            )
            item['action_key'] = 'backup' if spot_active else 'blocked_inactive'
        else:
            item['note'] = (
                'Automatsko očitavanje nije stiglo u dnevnom periodu. '
                'Možeš dokumentovati rezervno ručno merenje (kvar senzora, napajanje ili komunikacija).'
            )
            item['action_key'] = 'backup' if spot_active else 'blocked_inactive'
    else:
        item['status_key'] = 'wait_manual'
        item['status_label'] = 'Čeka ručno merenje'
        item['action_key'] = 'measure' if spot_active else 'blocked_inactive'

    if not spot_active:
        item['note'] = (
            'Pozicija je deaktivirana, ali današnja obaveza nije uklonjena. '
            'Novi unos preko standardne forme nije dostupan. '
            'Ovlašćeni korisnik može dokumentovati izuzeće.'
        )
        if item['action_key'] in {'measure', 'backup'}:
            item['action_key'] = 'blocked_inactive'
        item['action_key'] = item['action_key'] or 'exempt'
    return item


def temperature_duty_progress(organization, day=None, *, now=None, ensure=True, accept=True):
    """Napredak t1 iz TemperatureDutyObligation snimka.

    complete=True kad total>0 i svaka obaveza ima zaključan dokaz ili izuzeće.
    0 obaveza → complete=False (nije DONE temperaturna kontrola).
    all_exempted=True kad su sve obaveze izuzete (nije „izvršena kontrola“).
    """
    empty = {
        'measured': 0,
        'exempted': 0,
        'remaining': 0,
        'total': 0,
        'complete': False,
        'all_exempted': False,
        'spots': [],
        'missing': [],
        'obligations': [],
        'items': [],
        'due_at': None,
    }
    day = day or task_clock_date()
    if organization is None:
        return empty
    now = now or timezone.now()
    if ensure:
        ensure_temperature_duty_obligations(
            organization,
            day,
            today=timezone.localtime(now, BELGRADE).date(),
            now=now,
        )
    obligations = list_temperature_duty_obligations(organization, day)
    occurrence = _t1_occurrence(organization, day)
    due_at = _due_at_for_day(organization, day, occurrence)
    if accept:
        accept_day_evidence(
            organization,
            day,
            now=now,
            due_at=due_at,
            when=now,
            occurrence=occurrence,
        )
        obligations = list_temperature_duty_obligations(organization, day)
    measured = 0
    exempted = 0
    missing = []
    items = []
    for row in obligations:
        evidence = None
        if not obligation_is_covered(row):
            evidence = find_obligation_evidence(
                row, now=now, due_at=due_at, occurrence=occurrence,
            )
        item = present_obligation_item(
            row, now=now, due_at=due_at, evidence=evidence,
        )
        items.append(item)
        if obligation_has_locked_evidence(row):
            measured += 1
        elif obligation_is_exempted(row):
            exempted += 1
        else:
            missing.append(row)
    total = len(obligations)
    remaining = len(missing)
    covered = measured + exempted
    return {
        'measured': measured,
        'exempted': exempted,
        'remaining': remaining,
        'total': total,
        'complete': total > 0 and covered == total,
        'all_exempted': total > 0 and exempted == total,
        'spots': [row.cold_spot for row in obligations],
        'missing': missing,
        'obligations': obligations,
        'items': items,
        'due_at': due_at,
        'occurrence': occurrence,
    }


def _pick_completer(organization, day, progress, fallback_user):
    spot_ids = [row.cold_spot_id for row in progress.get('obligations') or []]
    if spot_ids:
        last = (
            TemperatureReading.objects
            .filter(
                organization=organization,
                work_date=day,
                cold_spot_id__in=spot_ids,
            )
            .select_related('recorded_by')
            .order_by('-recorded_at', '-pk')
            .first()
        )
        if last is not None and last.recorded_by_id is not None:
            return last.recorded_by
    for row in reversed(progress.get('obligations') or []):
        if obligation_is_exempted(row) and row.exempted_by_id:
            return row.exempted_by
    return fallback_user


@transaction.atomic
def close_temperature_duty_if_complete(organization, user=None, when=None, *, day=None, source=None):
    """Zatvori OPEN t1 kad su sve dnevne obaveze pokrivene dokazom i/ili izuzećem.

    Sve izuzeto → CANCELLED + NOT_APPLICABLE (nije „izvršena kontrola“).
    Mešavina merenja i izuzeća → DONE uz marker t1:completed_with_exemption.
    source se zadržava radi kompatibilnosti; Ne dira AlarmEpisode/MISSED.
    """
    if organization is None:
        return None
    when = when or timezone.now()
    if day is None:
        day = timezone.localtime(when, BELGRADE).date()

    # Pre zaključavanja: osveži snimak (nova pozicija može ući dok je OPEN).
    ensure_temperature_duty_obligations(
        organization,
        day,
        today=timezone.localtime(when, BELGRADE).date(),
        now=when,
    )

    qs = (
        TaskOccurrence.objects
        .select_related('organization_task__definition')
        .filter(
            organization=organization,
            organization_task__definition__code=TEMPERATURE_DUTY_CODE,
            period_start__lte=day,
            period_end__gte=day,
        )
        .order_by('period_start', 'pk')
    )
    if connection.features.has_select_for_update:
        qs = qs.select_for_update()
    occurrence = qs.first()
    if occurrence is None:
        return None
    if occurrence.status == TaskOccurrence.Status.DONE and occurrence.done_at is not None:
        return occurrence
    if occurrence.status == TaskOccurrence.Status.CANCELLED and occurrence.note in {
        T1_NOTE_NO_SPOTS, T1_NOTE_ALL_EXEMPTED,
    }:
        return occurrence
    if occurrence.status != TaskOccurrence.Status.OPEN:
        return occurrence

    # Posle lock-a ponovo ensure + prihvatanje dokaza + provera.
    ensure_temperature_duty_obligations(
        organization,
        day,
        today=timezone.localtime(when, BELGRADE).date(),
        now=when,
    )
    due_at = _due_at_for_day(organization, day, occurrence)
    # Zaključaj obaveze pre prihvatanja (redosled: occurrence pa obligation).
    obl_qs = (
        TemperatureDutyObligation.objects
        .filter(organization=organization, work_date=day)
        .order_by('cold_spot_id', 'pk')
    )
    if connection.features.has_select_for_update:
        list(obl_qs.select_for_update())
    accept_day_evidence(
        organization,
        day,
        now=when,
        due_at=due_at,
        when=when,
        occurrence=occurrence,
    )
    progress = temperature_duty_progress(
        organization,
        day,
        now=when,
        ensure=False,
        accept=False,
    )
    if not progress['complete']:
        return None
    # Svaka obaveza mora biti pokrivena merenjem ili izuzećem.
    if any(not obligation_is_covered(row) for row in progress['obligations']):
        return None

    if progress.get('all_exempted'):
        updated = TaskOccurrence.objects.filter(
            pk=occurrence.pk,
            organization_id=organization.pk,
            status=TaskOccurrence.Status.OPEN,
        ).update(
            status=TaskOccurrence.Status.CANCELLED,
            result=TaskOccurrence.Result.NOT_APPLICABLE,
            note=T1_NOTE_ALL_EXEMPTED,
            done_by=None,
            done_at=None,
        )
        if updated:
            occurrence.refresh_from_db()
        return occurrence

    actor = _pick_completer(organization, day, progress, user)
    if actor is None:
        return None

    note = T1_NOTE_WITH_EXEMPTION if progress.get('exempted') else ''
    updated = TaskOccurrence.objects.filter(
        pk=occurrence.pk,
        organization_id=organization.pk,
        status=TaskOccurrence.Status.OPEN,
    ).update(
        status=TaskOccurrence.Status.DONE,
        done_by=actor,
        done_at=when,
        note=note,
        result=None,
    )
    if updated:
        occurrence.refresh_from_db()
    return occurrence


def reject_manual_t1_confirm():
    """Generički task_done / Potvrdi ne sme da završi t1."""
    raise ValidationError(
        'Dnevna kontrola temperatura se završava merenjima svih obaveznih pozicija, ne potvrdom.'
    )
