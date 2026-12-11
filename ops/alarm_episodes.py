"""
Alarmne epizode (etapa 2).

Vremenska osnova obrade: measured_at (vreme merenja na senzoru / u evidenciji).
received_at je samo meta (zakašnjenje prijema) i ne pokreće toleranciju/oporavak.
work_date ručne evidencije nije zamena za measured_at.

Idempotentnost: AlarmObservation ledger (OneToOne na TemperatureReading i/ili
unique external_measurement_id). Ponovna obrada istog ključa ne uvećava brojače.

Redosled: očitavanja se sortiraju po measured_at, zatim id.

Zakašnjela očitavanja (measured_at stariji od kursora toka) — kategorije:
  A) bezbedno dopunjuje OTVORENU epizodu → in-place rebuild agregata (isti PK);
  B) pada u period već OPORAVLJENE epizode → ledger, applied=False, bez agregata;
  C) rupa/granica između epizoda → ledger, applied=False, bez agregata.
Oporavljene epizode, potvrde i AlarmEpisodeReaction redovi se ne brišu.
AlarmEpisode.id i Reaction.id ostaju stabilni.

Offline / sensor_fault se u ovoj etapi ne generišu automatski.
monitoring_enabled=False blokira samo offline putanju.

A2e: deaktivirana ColdSpot pozicija — Observation ledger se i dalje upisuje
(sirovi audit), ali se ne pokreće operativna obrada alarma (bez novih epizoda,
bez rebuild-a otvorenog toka). Ručni unos već odbija neaktivnu poziciju.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from django.db.models import Q

from accounts.permissions import can_configure, can_operate
from ops.models import (
    AlarmEpisode,
    AlarmEpisodeReaction,
    AlarmObservation,
    ColdSpot,
    MeasurementParameter,
    TemperatureReading,
)
from ops.temperatures import limits_for_spot


def _operationally_open_q():
    """Operativno otvoreno: nije oporavljeno i nije administrativno zatvoreno."""
    return Q(recovered_at__isnull=True, administratively_closed_at__isnull=True)


@dataclass(frozen=True)
class ObservationInput:
    """Kontrolisano očitavanje za alarmni servis (ručno ili budući IoT)."""

    cold_spot: ColdSpot
    value: Decimal
    measured_at: object
    parameter: str = MeasurementParameter.TEMPERATURE
    source: str = AlarmEpisode.Source.SENSOR
    received_at: object | None = None
    temperature_reading: TemperatureReading | None = None
    external_device_id: str = ''
    external_sensor_id: str = ''
    external_measurement_id: str = ''
    min_limit: Decimal | None = None
    max_limit: Decimal | None = None


def _normalize_source(source) -> str:
    if source in (AlarmEpisode.Source.MANUAL, AlarmEpisode.Source.SENSOR):
        return source
    return AlarmEpisode.Source.SENSOR


def _recovery_needed(episode: AlarmEpisode, spot: ColdSpot) -> int:
    """Ručno: jedno dobro merenje. Senzor: ColdSpot.recovery_good_readings."""
    if episode.source == AlarmEpisode.Source.MANUAL:
        return 1
    return max(1, int(spot.recovery_good_readings))


def _as_decimal(value) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _limits_for(organization, spot, parameter, *, min_limit=None, max_limit=None):
    if min_limit is not None and max_limit is not None:
        return _as_decimal(min_limit), _as_decimal(max_limit)
    if parameter != MeasurementParameter.TEMPERATURE:
        raise ValidationError('Za ovaj parametar granice moraju biti prosleđene eksplicitno.')
    min_c, max_c, _alarms = limits_for_spot(organization, spot)
    return _as_decimal(min_c), _as_decimal(max_c)


def _episode_type_for(parameter: str, value: Decimal, min_c: Decimal, max_c: Decimal):
    if value > max_c:
        if parameter == MeasurementParameter.TEMPERATURE:
            return AlarmEpisode.Type.TEMP_HIGH
        if parameter == MeasurementParameter.HUMIDITY:
            return AlarmEpisode.Type.HUMIDITY_HIGH
    if value < min_c:
        if parameter == MeasurementParameter.TEMPERATURE:
            return AlarmEpisode.Type.TEMP_LOW
        if parameter == MeasurementParameter.HUMIDITY:
            return AlarmEpisode.Type.HUMIDITY_LOW
    return None


def _lock_spot(cold_spot: ColdSpot) -> ColdSpot:
    return ColdSpot.objects.select_for_update().get(pk=cold_spot.pk)


def _open_episode(organization, spot, parameter, episode_type, *, source=AlarmEpisode.Source.SENSOR):
    source = _normalize_source(source)
    return (
        AlarmEpisode.objects.select_for_update()
        .filter(
            _operationally_open_q(),
            organization=organization,
            cold_spot=spot,
            parameter=parameter,
            source=source,
            type=episode_type,
        )
        .first()
    )


def _any_open_temp_episode(organization, spot, parameter, *, source=AlarmEpisode.Source.SENSOR):
    """Otvorene temp/humidity epizode samo za dati izvor (ručno ≠ senzor)."""
    source = _normalize_source(source)
    return list(
        AlarmEpisode.objects.select_for_update()
        .filter(
            _operationally_open_q(),
            organization=organization,
            cold_spot=spot,
            parameter=parameter,
            source=source,
            type__in=(
                AlarmEpisode.Type.TEMP_HIGH,
                AlarmEpisode.Type.TEMP_LOW,
                AlarmEpisode.Type.HUMIDITY_HIGH,
                AlarmEpisode.Type.HUMIDITY_LOW,
            ),
        )
        .order_by('started_at', 'pk')
    )


def _upsert_observation(organization, item: ObservationInput) -> tuple[AlarmObservation, bool]:
    """Vrati (observation, created). created=False → već viđeno (idempotentno)."""
    if item.cold_spot.organization_id != organization.pk:
        raise ValidationError('Merna pozicija ne pripada objektu.')
    if item.temperature_reading is not None:
        if item.temperature_reading.organization_id != organization.pk:
            raise ValidationError('Merenje ne pripada objektu.')
        existing = AlarmObservation.objects.filter(
            temperature_reading=item.temperature_reading,
        ).first()
        if existing is not None:
            return existing, False

    external_id = (item.external_measurement_id or '').strip()
    if external_id:
        existing = AlarmObservation.objects.filter(
            organization=organization,
            external_measurement_id=external_id,
        ).first()
        if existing is not None:
            return existing, False

    obs = AlarmObservation(
        organization=organization,
        cold_spot=item.cold_spot,
        parameter=item.parameter,
        source=_normalize_source(item.source),
        value=_as_decimal(item.value),
        measured_at=item.measured_at,
        received_at=item.received_at,
        temperature_reading=item.temperature_reading,
        external_device_id=(item.external_device_id or '').strip(),
        external_sensor_id=(item.external_sensor_id or '').strip(),
        external_measurement_id=external_id,
    )
    obs.full_clean()
    obs.save()
    return obs, True


def _touch_all_extrema(episode: AlarmEpisode, value: Decimal, measured_at):
    """Ažuriraj min/max svih očitavanja + poslednju vrednost."""
    if episode.min_c_seen is None or value < episode.min_c_seen:
        episode.min_c_seen = value
    if episode.max_c_seen is None or value > episode.max_c_seen:
        episode.max_c_seen = value
    episode.last_value_c = value
    episode.last_reading_at = measured_at


def _touch_violation_extrema(episode: AlarmEpisode, value: Decimal):
    """Ažuriraj min/max samo odstupajućih očitavanja."""
    if episode.min_violation_c is None or value < episode.min_violation_c:
        episode.min_violation_c = value
    if episode.max_violation_c is None or value > episode.max_violation_c:
        episode.max_violation_c = value


def _touch_extrema(episode: AlarmEpisode, value: Decimal, measured_at, *, violating=False):
    """Kompatibilni helper: all extrema; violating=True i za odstupanja."""
    _touch_all_extrema(episode, value, measured_at)
    if violating:
        _touch_violation_extrema(episode, value)


def _maybe_trigger(episode: AlarmEpisode, spot: ColdSpot, measured_at):
    if episode.triggered_at is not None:
        return
    # Ručno OB-10: prvo OOR odmah potvrđuje epizodu (bez tolerancije).
    if episode.source == AlarmEpisode.Source.MANUAL:
        episode.triggered_at = measured_at
        return
    tolerance = timedelta(minutes=int(spot.alarm_tolerance_minutes))
    if measured_at - episode.started_at >= tolerance:
        episode.triggered_at = measured_at


def _apply_violation(episode, spot, value, measured_at, min_c, max_c, obs):
    _touch_extrema(episode, value, measured_at, violating=True)
    episode.violating_reading_count += 1
    episode.consecutive_good_count = 0
    episode.snapshot_min_c = min_c
    episode.snapshot_max_c = max_c
    _maybe_trigger(episode, spot, measured_at)
    episode.save()
    obs.episode = episode
    obs.applied = True
    obs.save(update_fields=['episode', 'applied'])
    return episode


def _start_episode(
    organization, spot, parameter, episode_type, value, measured_at, min_c, max_c, obs,
    *, source=AlarmEpisode.Source.SENSOR,
):
    source = _normalize_source(source)
    episode = AlarmEpisode(
        organization=organization,
        cold_spot=spot,
        parameter=parameter,
        source=source,
        type=episode_type,
        started_at=measured_at,
        triggered_at=None,
        min_c_seen=value,
        max_c_seen=value,
        min_violation_c=value,
        max_violation_c=value,
        last_value_c=value,
        last_reading_at=measured_at,
        violating_reading_count=1,
        snapshot_min_c=min_c,
        snapshot_max_c=max_c,
        consecutive_good_count=0,
    )
    _maybe_trigger(episode, spot, measured_at)
    episode.full_clean()
    episode.save()
    obs.episode = episode
    obs.applied = True
    obs.save(update_fields=['episode', 'applied'])
    return episode


def _apply_good_reading(organization, spot, parameter, value, measured_at, obs, *, source):
    open_eps = _any_open_temp_episode(organization, spot, parameter, source=source)
    if not open_eps:
        obs.applied = True
        obs.save(update_fields=['applied'])
        return None

    result = None
    for episode in open_eps:
        if episode.type in (
            AlarmEpisode.Type.OFFLINE,
            AlarmEpisode.Type.SENSOR_FAULT,
        ):
            continue
        needed = _recovery_needed(episode, spot)
        _touch_extrema(episode, value, measured_at, violating=False)
        episode.consecutive_good_count += 1
        if episode.consecutive_good_count >= needed:
            episode.recovered_at = measured_at
            episode.recovery_value_c = value
        episode.save()
        obs.episode = episode
        result = episode
    obs.applied = True
    obs.save(update_fields=['episode', 'applied'])
    return result


def _discard_candidate_without_trigger(episode: AlarmEpisode):
    """Kratko odstupanje ispod tolerancije — ostaje u bazi kao neaktiviran kandidat, zatvoren."""
    if episode.triggered_at is not None:
        return episode
    if episode.recovered_at is None:
        episode.recovered_at = episode.last_reading_at or timezone.now()
        episode.save(update_fields=['recovered_at', 'updated_at'])
    return episode


def _apply_one_observation(organization, spot, obs: AlarmObservation, min_c: Decimal, max_c: Decimal):
    value = obs.value
    measured_at = obs.measured_at
    parameter = obs.parameter
    source = _normalize_source(obs.source)
    episode_type = _episode_type_for(parameter, value, min_c, max_c)

    if episode_type is None:
        open_eps = _any_open_temp_episode(organization, spot, parameter, source=source)
        if open_eps:
            # Dobra vrednost tokom kandidata ispod tolerancije → zatvori kandidata bez alarma
            for ep in list(open_eps):
                if ep.is_candidate:
                    _touch_extrema(ep, value, measured_at)
                    ep.consecutive_good_count += 1
                    # Jedno dobro merenje prekida kandidata (nije još aktivni alarm)
                    _discard_candidate_without_trigger(ep)
                    obs.episode = ep
                    obs.applied = True
                    obs.save(update_fields=['episode', 'applied'])
                    return ep
            return _apply_good_reading(
                organization, spot, parameter, value, measured_at, obs, source=source,
            )
        obs.applied = True
        obs.save(update_fields=['applied'])
        return None

    # Odstupanje: ako postoji otvorena epizoda drugog smera, nastavi je (pogoršanje)
    open_eps = _any_open_temp_episode(organization, spot, parameter, source=source)
    if open_eps:
        episode = open_eps[0]
        # Promena smera (high↔low) pre oporavka: ista otvorena epizoda menja tip samo ako
        # nije potvrđen alarm drugog tipa — držimo jednu otvorenu neusaglašenost parametra.
        if episode.type != episode_type and episode.triggered_at is None:
            episode.type = episode_type
            episode.started_at = measured_at
            episode.violating_reading_count = 0
            episode.min_c_seen = value
            episode.max_c_seen = value
            episode.min_violation_c = value
            episode.max_violation_c = value
            episode.recovery_value_c = None
        elif episode.type != episode_type and episode.triggered_at is not None:
            # Aktivni alarm: zadrži tip; broji kao nastavak iste neusaglašenosti parametra
            pass
        return _apply_violation(episode, spot, value, measured_at, min_c, max_c, obs)

    return _start_episode(
        organization, spot, parameter, episode_type, value, measured_at, min_c, max_c, obs,
        source=source,
    )


def _stream_cursor(organization, spot, parameter, *, source=AlarmEpisode.Source.SENSOR):
    source = _normalize_source(source)
    last = (
        AlarmObservation.objects.filter(
            organization=organization,
            cold_spot=spot,
            parameter=parameter,
            source=source,
            applied=True,
        )
        .order_by('-measured_at', '-pk')
        .values_list('measured_at', flat=True)
        .first()
    )
    return last


def _recovered_episodes(organization, spot, parameter, *, source=AlarmEpisode.Source.SENSOR):
    source = _normalize_source(source)
    return list(
        AlarmEpisode.objects.filter(
            organization=organization,
            cold_spot=spot,
            parameter=parameter,
            source=source,
            recovered_at__isnull=False,
        ).order_by('started_at', 'pk')
    )


def _observation_in_recovered_window(obs, recovered_eps):
    for ep in recovered_eps:
        if ep.recovered_at is None:
            continue
        if ep.started_at <= obs.measured_at <= ep.recovered_at:
            return ep
    return None


def classify_stream_observation(obs, recovered_eps, *, has_open: bool) -> str:
    """Vrati 'A' | 'B' | 'C' za očitavanje u odnosu na tok epizoda.

    A — bezbedno za otvorenu epizodu (posle poslednjeg oporavka).
    B — unutar [started_at, recovered_at] oporavljene epizode.
    C — rupa/granica; nije bezbedno autododeliti agregatima.
    """
    if _observation_in_recovered_window(obs, recovered_eps) is not None:
        return 'B'
    last_cutoff = None
    if recovered_eps:
        last_cutoff = max(ep.recovered_at for ep in recovered_eps if ep.recovered_at is not None)
    if has_open:
        if last_cutoff is None or obs.measured_at > last_cutoff:
            return 'A'
        return 'C'
    if last_cutoff is not None and obs.measured_at <= last_cutoff:
        return 'C'
    return 'A'


def _reset_open_episode_technical_fields(episode: AlarmEpisode):
    """Reset tehničkih agregata. Ne dira acknowledged_* ni reaction_* polja."""
    episode.triggered_at = None
    episode.min_c_seen = None
    episode.max_c_seen = None
    episode.min_violation_c = None
    episode.max_violation_c = None
    episode.last_value_c = None
    episode.last_reading_at = None
    episode.violating_reading_count = 0
    episode.consecutive_good_count = 0
    episode.recovery_value_c = None
    episode.save(
        update_fields=[
            'triggered_at',
            'min_c_seen',
            'max_c_seen',
            'min_violation_c',
            'max_violation_c',
            'last_value_c',
            'last_reading_at',
            'violating_reading_count',
            'consecutive_good_count',
            'recovery_value_c',
            'updated_at',
        ]
    )


def _apply_observation_onto_open_episode(organization, spot, episode, obs, min_c, max_c):
    """Primeni očitavanje na postojeću otvorenu epizodu (isti PK). Bez create/delete."""
    value = obs.value
    measured_at = obs.measured_at
    parameter = obs.parameter
    episode_type = _episode_type_for(parameter, value, min_c, max_c)
    seeded = episode.violating_reading_count > 0 or episode.min_c_seen is not None

    if episode_type is None:
        if not seeded:
            obs.applied = True
            obs.episode = None
            obs.save(update_fields=['applied', 'episode'])
            return episode
        _touch_extrema(episode, value, measured_at, violating=False)
        episode.consecutive_good_count += 1
        if episode.triggered_at is None:
            _discard_candidate_without_trigger(episode)
            obs.episode = episode
            obs.applied = True
            obs.save(update_fields=['episode', 'applied'])
            return episode
        needed = _recovery_needed(episode, spot)
        if episode.consecutive_good_count >= needed:
            episode.recovered_at = measured_at
            episode.recovery_value_c = value
        episode.save()
        obs.episode = episode
        obs.applied = True
        obs.save(update_fields=['episode', 'applied'])
        return episode

    if not seeded:
        episode.type = episode_type
        episode.started_at = measured_at
        episode.triggered_at = None
        episode.min_c_seen = value
        episode.max_c_seen = value
        episode.min_violation_c = value
        episode.max_violation_c = value
        episode.last_value_c = value
        episode.last_reading_at = measured_at
        episode.violating_reading_count = 1
        episode.snapshot_min_c = min_c
        episode.snapshot_max_c = max_c
        episode.consecutive_good_count = 0
        episode.recovery_value_c = None
        _maybe_trigger(episode, spot, measured_at)
        episode.full_clean()
        episode.save()
        obs.episode = episode
        obs.applied = True
        obs.save(update_fields=['episode', 'applied'])
        return episode

    if episode.type != episode_type and episode.triggered_at is None:
        episode.type = episode_type
        episode.started_at = measured_at
        episode.violating_reading_count = 0
        episode.min_c_seen = value
        episode.max_c_seen = value
        episode.min_violation_c = value
        episode.max_violation_c = value
        episode.recovery_value_c = None
    return _apply_violation(episode, spot, value, measured_at, min_c, max_c, obs)


def _rebuild_open_stream(
    organization, spot, parameter, default_min, default_max,
    *, source=AlarmEpisode.Source.SENSOR,
):
    """
    Nedestruktivno ponovo izračunaj agregate OTVORENE epizode iz ledgera.

    - Isti AlarmEpisode.pk i iste AlarmEpisodeReaction.pk.
    - acknowledged_* / reaction_* ostaju netaknuti.
    - Oporavljene epizode i njihova očitavanja se ne dira.
    - Kategorije B/C ostaju u ledgeru sa applied=False.
    - Tok je izolovan po source (ručno ≠ senzor).
    """
    source = _normalize_source(source)
    open_eps = list(
        AlarmEpisode.objects.select_for_update().filter(
            _operationally_open_q(),
            organization=organization,
            cold_spot=spot,
            parameter=parameter,
            source=source,
        ).order_by('started_at', 'pk')
    )
    recovered_eps = _recovered_episodes(organization, spot, parameter, source=source)
    # Administrativno zatvorene tretiraj kao zatvorene tokove (ne rebuild).
    admin_closed_ids = set(
        AlarmEpisode.objects.filter(
            organization=organization,
            cold_spot=spot,
            parameter=parameter,
            source=source,
            administratively_closed_at__isnull=False,
        ).values_list('pk', flat=True)
    )
    recovered_ids = {ep.pk for ep in recovered_eps} | admin_closed_ids
    open_ids = {ep.pk for ep in open_eps}

    all_obs = list(
        AlarmObservation.objects.filter(
            organization=organization,
            cold_spot=spot,
            parameter=parameter,
            source=source,
        ).order_by('measured_at', 'pk')
    )

    category_a = []
    for obs in all_obs:
        if obs.episode_id in recovered_ids:
            # Oporavljeni ledger — netaknut (uključujući applied=True).
            continue
        category = classify_stream_observation(obs, recovered_eps, has_open=bool(open_eps))
        if category in ('B', 'C'):
            # Ledger-only: nije bezbedno autododeliti agregatima.
            # applied=False dokumentuje da očitavanje nije ušlo u agregate epizode.
            if obs.episode_id not in recovered_ids and (
                obs.applied or obs.episode_id is not None
            ):
                AlarmObservation.objects.filter(pk=obs.pk).update(
                    applied=False, episode=None,
                )
            continue
        category_a.append(obs)

    if not open_eps:
        for obs in category_a:
            obs.refresh_from_db()
            if obs.applied:
                continue
            _apply_one_observation(organization, spot, obs, default_min, default_max)
        return

    primary = open_eps[0]
    AlarmObservation.objects.filter(episode_id__in=open_ids).update(
        episode=None, applied=False,
    )
    for ep in open_eps:
        _reset_open_episode_technical_fields(ep)

    primary.refresh_from_db()
    for obs in category_a:
        obs.refresh_from_db()
        primary.refresh_from_db()
        if not primary.is_open:
            _apply_one_observation(organization, spot, obs, default_min, default_max)
        else:
            _apply_observation_onto_open_episode(
                organization, spot, primary, obs, default_min, default_max,
            )


def process_observations(organization, observations, *, rebuild_if_late=True, dry_run=False):
    """
    Obradi kontrolisani niz očitavanja i izgradi/ažuriraj alarmne epizode.
    Ne dira postojeći open_alerts / UI.

    dry_run=True: ceo rad ide u jednoj atomic transakciji koja se na kraju
    označava za rollback — bez trajnog upisa (ne koristiti savepoint van atomic).
    """
    if organization is None:
        raise ValidationError('Objekat je obavezan.')
    items = list(observations)
    if not items:
        return []

    results = []
    with transaction.atomic():
        # Grupiši po spot+parameter; zaključaj spotove
        prepared = []
        for raw in items:
            if not isinstance(raw, ObservationInput):
                raise ValidationError('Očekivan ObservationInput.')
            spot = _lock_spot(raw.cold_spot)
            prepared.append((raw, spot))

        # Upsert ledger prvo
        upserted = []
        for raw, spot in prepared:
            obs, created = _upsert_observation(
                organization,
                ObservationInput(
                    cold_spot=spot,
                    value=raw.value,
                    measured_at=raw.measured_at,
                    parameter=raw.parameter,
                    source=_normalize_source(raw.source),
                    received_at=raw.received_at,
                    temperature_reading=raw.temperature_reading,
                    external_device_id=raw.external_device_id,
                    external_sensor_id=raw.external_sensor_id,
                    external_measurement_id=raw.external_measurement_id,
                    min_limit=raw.min_limit,
                    max_limit=raw.max_limit,
                ),
            )
            upserted.append((raw, spot, obs, created))

        # Sortiraj po measured_at za primenu
        upserted.sort(key=lambda row: (row[2].measured_at, row[2].pk))

        streams_rebuilt = set()
        seen_obs_ids = set()
        for raw, spot, obs, created in upserted:
            obs.refresh_from_db()
            if obs.pk in seen_obs_ids:
                results.append(obs.episode)
                continue
            seen_obs_ids.add(obs.pk)

            # A2e: neaktivna pozicija — zadrži ledger, bez operativnog alarma.
            if not spot.is_active:
                results.append(obs.episode if obs.applied else None)
                continue

            if obs.applied:
                results.append(obs.episode)
                continue

            min_c, max_c = _limits_for(
                organization,
                spot,
                obs.parameter,
                min_limit=raw.min_limit,
                max_limit=raw.max_limit,
            )
            source = _normalize_source(obs.source)
            stream_key = (spot.pk, obs.parameter, source)
            cursor = _stream_cursor(organization, spot, obs.parameter, source=source)
            late = cursor is not None and obs.measured_at < cursor
            if late and rebuild_if_late and stream_key not in streams_rebuilt:
                _rebuild_open_stream(
                    organization, spot, obs.parameter, min_c, max_c, source=source,
                )
                streams_rebuilt.add(stream_key)
                obs.refresh_from_db()
                results.append(obs.episode)
                continue

            if late and not rebuild_if_late:
                # Ručni / bezbedni režim: ne replay-uj late u već obrađeni tok.
                # Ledger ostaje (audit); applied=False dokumentuje ograničenje.
                if obs.applied or obs.episode_id is not None:
                    AlarmObservation.objects.filter(pk=obs.pk).update(
                        applied=False, episode=None,
                    )
                    obs.refresh_from_db()
                results.append(None)
                continue

            if stream_key in streams_rebuilt:
                obs.refresh_from_db()
                results.append(obs.episode)
                continue

            episode = _apply_one_observation(organization, spot, obs, min_c, max_c)
            results.append(episode)

        if dry_run:
            transaction.set_rollback(True)

    return results


def recompute_episode_value_stats(episode: AlarmEpisode):
    """
    Ponovo izračunaj ekstreme iz ledgera. Ne dira potvrdu, reakcije ni recovered_at.
    """
    rows = list(
        AlarmObservation.objects.filter(episode=episode).order_by('measured_at', 'pk')
    )
    if not rows:
        return episode

    lo_all = hi_all = None
    lo_v = hi_v = None
    last = None
    recovery_value = None
    for obs in rows:
        value = obs.value
        last = value
        if lo_all is None or value < lo_all:
            lo_all = value
        if hi_all is None or value > hi_all:
            hi_all = value
        violating = not (episode.snapshot_min_c <= value <= episode.snapshot_max_c)
        if violating and episode.type not in (
            AlarmEpisode.Type.OFFLINE,
            AlarmEpisode.Type.SENSOR_FAULT,
        ):
            if lo_v is None or value < lo_v:
                lo_v = value
            if hi_v is None or value > hi_v:
                hi_v = value
        if episode.recovered_at is not None and obs.measured_at == episode.recovered_at:
            recovery_value = value

    episode.min_c_seen = lo_all
    episode.max_c_seen = hi_all
    episode.min_violation_c = lo_v
    episode.max_violation_c = hi_v
    episode.last_value_c = last
    if recovery_value is not None:
        episode.recovery_value_c = recovery_value
    episode.save(
        update_fields=[
            'min_c_seen',
            'max_c_seen',
            'min_violation_c',
            'max_violation_c',
            'last_value_c',
            'recovery_value_c',
            'updated_at',
        ]
    )
    return episode


def process_temperature_reading(organization, reading: TemperatureReading):
    """Most: TemperatureReading → alarmni ledger (idempotentno po reading PK).

    Ručni source: odmah triggered, recovery na 1 dobrom merenju.
    Late/backdated ručni unos ne pokreće rebuild otvorenog toka — ostaje u
    ledgeru sa applied=False ako ugrožava kursora.
    """
    if reading.source == TemperatureReading.Source.MANUAL:
        source = AlarmEpisode.Source.MANUAL
        rebuild_if_late = False
    else:
        source = AlarmEpisode.Source.SENSOR
        rebuild_if_late = True
    measured = reading.measured_at or reading.recorded_at
    return process_observations(
        organization,
        [
            ObservationInput(
                cold_spot=reading.cold_spot,
                value=reading.value_c,
                measured_at=measured,
                parameter=MeasurementParameter.TEMPERATURE,
                source=source,
                received_at=reading.recorded_at,
                temperature_reading=reading,
                min_limit=reading.min_c,
                max_limit=reading.max_c,
            )
        ],
        rebuild_if_late=rebuild_if_late,
    )


def active_alarm_episodes(organization, *, include_candidates=False):
    """Potvrđeni aktivni alarmi (triggered, operativno otvoreni). Kandidati po želji."""
    qs = AlarmEpisode.objects.filter(
        _operationally_open_q(),
        organization=organization,
    ).exclude(type__in=(AlarmEpisode.Type.OFFLINE, AlarmEpisode.Type.SENSOR_FAULT))
    if not include_candidates:
        qs = qs.filter(triggered_at__isnull=False)
    return qs.select_related('cold_spot').order_by('started_at', 'pk')


def _triggered_qs(organization):
    """Samo potvrđeni alarmi (dostigli toleranciju). Kandidati nisu uključeni."""
    return AlarmEpisode.objects.filter(
        organization=organization,
        triggered_at__isnull=False,
    ).select_related(
        'cold_spot',
        'acknowledged_by',
        'reacted_by',
    )


def get_alarm_episode(organization, pk):
    """Vrati epizodu objekta ili None (za 404 u view-u)."""
    if organization is None:
        return None
    return (
        AlarmEpisode.objects
        .filter(organization=organization, pk=pk)
        .select_related('cold_spot', 'acknowledged_by', 'reacted_by')
        .prefetch_related('reactions__reacted_by')
        .first()
    )


def parameter_unit(parameter: str) -> str:
    if parameter == MeasurementParameter.HUMIDITY:
        return '%RH'
    if parameter == MeasurementParameter.TEMPERATURE:
        return '°C'
    return ''


def parameter_label(parameter: str) -> str:
    try:
        return MeasurementParameter(parameter).label
    except ValueError:
        return parameter


def episode_shows_numeric_values(episode: AlarmEpisode) -> bool:
    return episode.type not in (
        AlarmEpisode.Type.OFFLINE,
        AlarmEpisode.Type.SENSOR_FAULT,
    )


def format_duration(started_at, ended_at=None) -> str:
    end = ended_at or timezone.now()
    if started_at is None or end is None:
        return '—'
    total = int((end - started_at).total_seconds())
    if total < 0:
        total = 0
    hours, rem = divmod(total, 3600)
    minutes = rem // 60
    if hours:
        return f'{hours} h {minutes:02d} min'
    return f'{minutes} min'


def episode_human_flags(episode: AlarmEpisode) -> dict:
    # reacted_at je izvor istine za board (bez N+1 na reactions)
    has_reaction = (
        episode.reacted_at is not None
        or bool((episode.reaction_note or '').strip())
    )
    return {
        'acknowledged': episode.acknowledged_at is not None,
        'has_reaction': has_reaction,
        'technically_recovered': episode.recovered_at is not None,
        'is_administratively_closed': episode.is_administratively_closed,
        'is_active_alarm': episode.is_active_alarm,
        'is_candidate': episode.is_candidate,
    }


def episode_card(episode: AlarmEpisode) -> dict:
    """Podaci za karticu / listu — bez poslovne logike u template-u."""
    unit = parameter_unit(episode.parameter)
    show_values = episode_shows_numeric_values(episode)
    flags = episode_human_flags(episode)
    if flags['is_administratively_closed']:
        tech_status = 'Administrativno zatvoren'
        level = 'info'
    elif flags['is_active_alarm']:
        tech_status = 'Aktivan alarm'
        level = 'critical'
    elif flags['technically_recovered'] and not flags['has_reaction']:
        tech_status = 'Potrebna reakcija'
        level = 'warn'
    elif flags['technically_recovered']:
        tech_status = 'Rešeno'
        level = 'info'
    else:
        tech_status = 'Kandidat'
        level = 'info'

    value = None
    if show_values and episode.last_value_c is not None:
        value = episode.last_value_c

    ended_at = episode.administratively_closed_at or episode.recovered_at
    source = getattr(episode, 'source', None) or AlarmEpisode.Source.SENSOR
    return {
        'id': episode.pk,
        'episode': episode,
        'spot_name': str(episode.cold_spot),
        'parameter': episode.parameter,
        'parameter_label': parameter_label(episode.parameter),
        'source': source,
        'source_label': (
            'Ručno OB-10' if source == AlarmEpisode.Source.MANUAL else 'Automatski senzor'
        ),
        'type': episode.type,
        'type_label': episode.get_type_display(),
        'started_at': episode.started_at,
        'triggered_at': episode.triggered_at,
        'recovered_at': episode.recovered_at,
        'administratively_closed_at': episode.administratively_closed_at,
        'is_administratively_closed': flags['is_administratively_closed'],
        'last_value': value,
        'unit': unit if show_values else '',
        'show_values': show_values,
        'tech_status': tech_status,
        'level': level,
        'acknowledged': flags['acknowledged'],
        'has_reaction': flags['has_reaction'],
        'violating_reading_count': episode.violating_reading_count,
        'duration': format_duration(episode.started_at, ended_at),
    }


def episode_detail(episode: AlarmEpisode) -> dict:
    card = episode_card(episode)
    show_values = card['show_values']
    unit = card['unit']
    reactions = list(
        episode.reactions.select_related('reacted_by').order_by('reacted_at', 'pk')
    )
    return {
        **card,
        'snapshot_min': episode.snapshot_min_c if show_values else None,
        'snapshot_max': episode.snapshot_max_c if show_values else None,
        'min_seen': episode.min_c_seen if show_values else None,
        'max_seen': episode.max_c_seen if show_values else None,
        'min_violation': episode.min_violation_c if show_values else None,
        'max_violation': episode.max_violation_c if show_values else None,
        'recovery_value': episode.recovery_value_c if show_values else None,
        'violating_reading_count': episode.violating_reading_count,
        'last_reading_at': episode.last_reading_at,
        'acknowledged_by': episode.acknowledged_by,
        'acknowledged_at': episode.acknowledged_at,
        'administratively_closed_by': episode.administratively_closed_by,
        'administrative_closure_reason': episode.administrative_closure_reason,
        'administrative_food_disposition': episode.administrative_food_disposition,
        'administrative_actions_taken': episode.administrative_actions_taken,
        'reactions': reactions,
        'limits_label': (
            f'{episode.snapshot_min_c}–{episode.snapshot_max_c} {unit}'.strip()
            if show_values else '—'
        ),
    }


def alarm_episode_board(organization, *, history_limit=30):
    """
    Disjunktni skupovi za UI (bez dvostrukog brojanja), samo triggered epizode:
    - active: operativno otvoreno
    - needs_handling: temperaturno oporavljeno, nema reakcije
    - history: oporavljeno+reakcija ILI administrativno zatvoreno
    Kandidati (triggered_at null) se ne prikazuju.
    """
    if organization is None:
        empty = []
        return {
            'active': empty,
            'needs_handling': empty,
            'history': empty,
            'counts': {
                'active': 0,
                'needs_handling': 0,
                'history': 0,
                'open_total': 0,
            },
        }

    # Etapa 2: triggered epizode oba izvora (manual + sensor) u istom boardu.
    base = _triggered_qs(organization)
    active_qs = base.filter(_operationally_open_q()).order_by('started_at', 'pk')
    needs_qs = base.filter(
        recovered_at__isnull=False,
        administratively_closed_at__isnull=True,
        reacted_at__isnull=True,
    ).order_by('-recovered_at', '-pk')
    from django.db.models.functions import Coalesce

    history_qs = (
        base.filter(
            Q(administratively_closed_at__isnull=False)
            | Q(recovered_at__isnull=False, reacted_at__isnull=False)
        )
        .annotate(
            _closed_sort=Coalesce('administratively_closed_at', 'recovered_at'),
        )
        .order_by('-_closed_sort', '-pk')
    )

    active = [episode_card(ep) for ep in active_qs]
    needs_handling = [episode_card(ep) for ep in needs_qs]
    history_rows = list(history_qs[:history_limit])
    history = [episode_card(ep) for ep in history_rows]
    counts = {
        'active': len(active),
        'needs_handling': len(needs_handling),
        'history': history_qs.count(),
        'open_total': len(active) + len(needs_handling),
    }
    return {
        'active': active,
        'needs_handling': needs_handling,
        'history': history,
        'counts': counts,
    }


def acknowledge_alarm(organization, user, episode: AlarmEpisode, *, when=None):
    if organization is None or not can_operate(user, organization):
        raise PermissionDenied('Nemaš pravo rada na ovom objektu.')
    if user.organization_id is None and getattr(user, 'role', None):
        # platform_admin mora imati eksplicitno izabran objekat (organization prosleđen)
        from accounts.permissions import is_platform_admin
        if is_platform_admin(user) and organization is None:
            raise PermissionDenied('Izaberi objekat pre potvrde alarma.')
    if episode.organization_id != organization.pk:
        raise ValidationError('Epizoda ne pripada objektu.')

    with transaction.atomic():
        locked = AlarmEpisode.objects.select_for_update().get(pk=episode.pk)
        if locked.organization_id != organization.pk:
            raise ValidationError('Epizoda ne pripada objektu.')
        if locked.acknowledged_at is not None:
            return locked
        locked.acknowledged_by = user
        locked.acknowledged_at = when or timezone.now()
        locked.save(update_fields=['acknowledged_by', 'acknowledged_at', 'updated_at'])
        return locked


def record_alarm_reaction(organization, user, episode: AlarmEpisode, note: str, *, when=None):
    """Jedina obavezna ljudska akcija na alarmu: jedna reakcija/korektivna napomena.

    Oporavak (merenje u granicama) zatvara temperaturni deo; sa reakcijom epizoda
    ide u Rešeno. Potvrda alarma i OB-01 nisu deo ovog toka.
    """
    if organization is None or not can_operate(user, organization):
        raise PermissionDenied('Nemaš pravo rada na ovom objektu.')
    if episode.organization_id != organization.pk:
        raise ValidationError('Epizoda ne pripada objektu.')
    text = (note or '').strip()
    if not text:
        raise ValidationError({'note': 'Upiši reakciju.'})

    moment = when or timezone.now()
    with transaction.atomic():
        locked = AlarmEpisode.objects.select_for_update().get(pk=episode.pk)
        if locked.organization_id != organization.pk:
            raise ValidationError('Epizoda ne pripada objektu.')
        if locked.is_administratively_closed:
            raise ValidationError(
                'Administrativno zatvorena epizoda ne prima nove reakcije.'
            )
        if locked.reacted_at is not None or locked.has_reaction:
            raise ValidationError(
                {'note': 'Reakcija je već evidentirana. Dozvoljena je samo jedna.'}
            )
        reaction = AlarmEpisodeReaction.objects.create(
            episode=locked,
            note=text,
            reacted_by=user,
        )
        if when is not None:
            AlarmEpisodeReaction.objects.filter(pk=reaction.pk).update(reacted_at=moment)
            reaction.refresh_from_db()
        locked.reaction_note = text
        locked.reacted_by = user
        locked.reacted_at = moment
        locked.save(update_fields=['reaction_note', 'reacted_by', 'reacted_at', 'updated_at'])
        return reaction


def _validate_admin_closure_fields(*, reason, food_disposition, actions_taken):
    errors = {}
    reason = (reason or '').strip()
    food = (food_disposition or '').strip()
    actions = (actions_taken or '').strip()
    if not reason:
        errors['reason'] = 'Upiši razlog administrativnog zatvaranja.'
    if not food:
        errors['food_disposition'] = (
            'Upiši postupanje sa hranom (ili obrazloženje ako hrane nije bilo).'
        )
    if not actions:
        errors['actions_taken'] = 'Upiši preduzete aktivnosti.'
    if errors:
        raise ValidationError(errors)
    return reason, food, actions


def _apply_administrative_closure(locked: AlarmEpisode, user, *, reason, food, actions, when):
    if locked.is_administratively_closed:
        return locked
    if locked.recovered_at is not None:
        raise ValidationError(
            'Temperaturno oporavljena epizoda se ne zatvara administrativno.'
        )
    if locked.triggered_at is None:
        raise ValidationError('Kandidat (ispod tolerancije) nije potvrđen alarm.')
    locked.administratively_closed_at = when
    locked.administratively_closed_by = user
    locked.administrative_closure_reason = reason
    locked.administrative_food_disposition = food
    locked.administrative_actions_taken = actions
    locked.full_clean()
    locked.save(update_fields=[
        'administratively_closed_at',
        'administratively_closed_by',
        'administrative_closure_reason',
        'administrative_food_disposition',
        'administrative_actions_taken',
        'updated_at',
    ])
    return locked


def administratively_close_alarm_episode(
    organization,
    user,
    episode: AlarmEpisode,
    *,
    reason,
    food_disposition,
    actions_taken,
    when=None,
    deactivate_spot=False,
    deactivate_reason='',
):
    """A2f: zatvori alarm bez temperaturne normalizacije.

    Ne postavlja recovered_at i ne kreira fiktivno merenje.
    Ne zatvara OB-01 i ne izvršava t1.
    deactivate_spot=True: atomarno zatvara SVE otvorene epizode na poziciji
    (isti razlozi) pa deaktivira poziciju — sprečava nastavak rada na neispravnoj opremi.
    """
    if organization is None or not can_configure(user, organization):
        raise PermissionDenied(
            'Administrativno zatvaranje zahteva ovlašćenje za podešavanje objekta.'
        )
    from organizations.archiving import assert_organization_operational
    assert_organization_operational(organization, now=when)
    if episode.organization_id != organization.pk:
        raise ValidationError('Epizoda ne pripada objektu.')

    reason, food, actions = _validate_admin_closure_fields(
        reason=reason,
        food_disposition=food_disposition,
        actions_taken=actions_taken,
    )
    moment = when or timezone.now()
    deact_reason = (deactivate_reason or '').strip() or reason

    with transaction.atomic():
        # Isti redosled kao process_observations: ColdSpot pa epizoda.
        # Bez of=('self') + select_related Django zaključava i spot preko JOIN-a
        # (epizoda→spot), što sa observe (spot→epizoda) pravi deadlock.
        cold_spot_id = (
            AlarmEpisode.objects.filter(pk=episode.pk)
            .values_list('cold_spot_id', flat=True)
            .get()
        )
        spot = _lock_spot(ColdSpot(pk=cold_spot_id))
        ep_qs = AlarmEpisode.objects.filter(pk=episode.pk)
        from django.db import connection
        if connection.features.has_select_for_update:
            if connection.features.has_select_for_update_of:
                ep_qs = ep_qs.select_for_update(of=('self',))
            else:
                ep_qs = ep_qs.select_for_update()
        locked = ep_qs.get()
        if locked.organization_id != organization.pk:
            raise ValidationError('Epizoda ne pripada objektu.')

        primary = _apply_administrative_closure(
            locked, user, reason=reason, food=food, actions=actions, when=moment,
        )

        if deactivate_spot:
            sib_qs = AlarmEpisode.objects.filter(
                _operationally_open_q(),
                organization=organization,
                cold_spot=spot,
                triggered_at__isnull=False,
            ).exclude(pk=locked.pk).order_by('started_at', 'pk')
            if connection.features.has_select_for_update:
                if connection.features.has_select_for_update_of:
                    sib_qs = sib_qs.select_for_update(of=('self',))
                else:
                    sib_qs = sib_qs.select_for_update()
            siblings = list(sib_qs)
            for sibling in siblings:
                _apply_administrative_closure(
                    sibling, user, reason=reason, food=food, actions=actions, when=moment,
                )
            from ops.temperatures import set_cold_spot_active
            set_cold_spot_active(
                organization,
                user,
                spot,
                is_active=False,
                when=moment,
                reason=deact_reason,
            )

        return primary


def ensure_no_offline_without_iot(organization, spot: ColdSpot):
    """Zaštita: bez IoT izvora i uz monitoring_enabled=False ne sme biti offline epizoda."""
    if not spot.monitoring_enabled:
        exists = AlarmEpisode.objects.filter(
            _operationally_open_q(),
            organization=organization,
            cold_spot=spot,
            type=AlarmEpisode.Type.OFFLINE,
        ).exists()
        if exists:
            raise ValidationError('Offline alarm nije dozvoljen dok monitoring nije povezan.')
    return True
