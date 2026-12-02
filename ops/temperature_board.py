"""Pregled mernih pozicija za /temperature/.

Semantika statusa (međusobno isključivo po poziciji + parametru):

1. ``alarm`` — aktivna potvrđena AlarmEpisode (triggered, nije recovered).
2. ``ok`` — pouzdan tekući podatak u granicama, bez aktivne epizode.
3. ``out_of_range`` — pouzdan tekući podatak van granica, bez aktivne epizode
   (tipično ručni OB-10). Nije isto što i automatski alarm.
4. ``missing`` — nema dovoljno podataka za tekuće stanje:
   - ručno / monitoring isključen → „Nema današnjeg merenja“;
   - monitoring uključen → „Bez podataka“ (nema svežeg očitavanja).

Summary kartice (3):
- Normalno = ok
- U alarmu = alarm (samo epizode)
- Nema merenja / Bez podataka = missing

``out_of_range`` se vidi na kartici („Van granica“) i u counts.out_of_range;
ne ulazi u „U alarmu“ da se ne mešaju OB-10 i AlarmEpisode.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

from ops.alarm_episodes import parameter_label, parameter_unit
from ops.models import (
    AlarmEpisode,
    AlarmObservation,
    ColdSpot,
    MeasurementParameter,
    TemperatureReading,
)
from ops.models import task_clock_date
from ops.temperatures import ensure_cold_spots, limits_for_spot


def _fmt_value(value) -> str | None:
    if value is None:
        return None
    number = float(value)
    text = f'{number:.1f}'.replace('.', ',')
    return text


def _fresh_enough(spot: ColdSpot, measured_at, *, now) -> bool:
    if measured_at is None:
        return False
    threshold = timedelta(minutes=int(spot.missing_reading_threshold_minutes))
    return measured_at >= (now - threshold)


def _observation_source(obs: AlarmObservation) -> str:
    external = (obs.external_measurement_id or '').strip().lower()
    if external.startswith('sim-') or external.startswith('sim_'):
        return 'simulation'
    return 'observation'


def _source_label(source: str) -> str:
    return {
        'manual': 'Ručno',
        'observation': 'Automatski',
        'simulation': 'Simulacija',
    }.get(source, source)


def org_has_humidity_data(organization) -> bool:
    if organization is None:
        return False
    if AlarmObservation.objects.filter(
        organization=organization,
        parameter=MeasurementParameter.HUMIDITY,
    ).exists():
        return True
    return AlarmEpisode.objects.filter(
        organization=organization,
        parameter=MeasurementParameter.HUMIDITY,
    ).exists()


def _active_episodes_by_spot(organization, parameter: str):
    """Aktivne triggered epizode (manual + sensor). Po spotu jedna kartica."""
    rows = (
        AlarmEpisode.objects
        .filter(
            organization=organization,
            parameter=parameter,
            triggered_at__isnull=False,
            recovered_at__isnull=True,
            administratively_closed_at__isnull=True,
        )
        .select_related('cold_spot')
        .order_by('started_at', 'pk')
    )
    by_spot = {}
    for episode in rows:
        by_spot.setdefault(episode.cold_spot_id, episode)
    return by_spot


def _latest_observations(organization, parameter: str, spot_ids):
    if not spot_ids:
        return {}
    rows = (
        AlarmObservation.objects
        .filter(
            organization=organization,
            parameter=parameter,
            cold_spot_id__in=spot_ids,
        )
        .order_by('cold_spot_id', '-measured_at', '-pk')
    )
    latest = {}
    for obs in rows:
        latest.setdefault(obs.cold_spot_id, obs)
    return latest


def _today_manual_readings(organization, today, spot_ids):
    if not spot_ids:
        return {}
    rows = (
        TemperatureReading.objects
        .filter(
            organization=organization,
            work_date=today,
            cold_spot_id__in=spot_ids,
        )
        .order_by('cold_spot_id', '-recorded_at', '-pk')
    )
    latest = {}
    for reading in rows:
        latest.setdefault(reading.cold_spot_id, reading)
    return latest


def _card_for_spot(
    organization,
    spot: ColdSpot,
    *,
    parameter: str,
    today,
    now,
    active_episode: AlarmEpisode | None,
    latest_obs: AlarmObservation | None,
    today_reading: TemperatureReading | None,
):
    min_c, max_c, _alarms = limits_for_spot(organization, spot)
    unit = parameter_unit(parameter)
    history_url = (
        reverse('temperature_spot_history', args=[spot.pk])
        + f'?period=24h&parameter={parameter}'
    )
    room_name = spot.room.name if spot.room_id else (spot.group_name or '')
    room_key = str(spot.room_id) if spot.room_id else _group_key(spot.group_name)
    base = {
        'id': spot.pk,
        'name': str(spot),
        'group_name': room_name,
        'group_key': room_key,
        'room_id': spot.room_id,
        'label': spot.label,
        'parameter': parameter,
        'parameter_label': parameter_label(parameter),
        'unit': unit,
        'min_c': float(min_c) if parameter == MeasurementParameter.TEMPERATURE else None,
        'max_c': float(max_c) if parameter == MeasurementParameter.TEMPERATURE else None,
        'range_label': (
            f'{float(min_c):g}–{float(max_c):g} {unit}'.replace('.', ',')
            if parameter == MeasurementParameter.TEMPERATURE
            else f'Opseg nije podešen · {unit}'
        ),
        'history_url': history_url,
        'monitoring_enabled': spot.monitoring_enabled,
        'episode_id': None,
        'episode_url': '',
        'value': None,
        'value_label': None,
        'measured_at': None,
        'source': None,
        'source_label': '',
    }

    if active_episode is not None:
        value = active_episode.last_value_c
        measured_at = active_episode.last_reading_at or active_episode.triggered_at
        if active_episode.source == AlarmEpisode.Source.MANUAL:
            source = 'manual'
            # Ručno: poslednje merenje epizode već u agregatu; observation nije izvor.
        else:
            source = 'observation'
            if latest_obs is not None:
                source = _observation_source(latest_obs)
                if value is None:
                    value = latest_obs.value
                if measured_at is None:
                    measured_at = latest_obs.measured_at
        return {
            **base,
            'status': 'alarm',
            'status_label': 'Aktivan alarm',
            'value': float(value) if value is not None else None,
            'value_label': _fmt_value(value),
            'measured_at': measured_at,
            'source': source,
            'source_label': _source_label(source),
            'episode_id': active_episode.pk,
            'episode_url': reverse('alarm_episode_detail', args=[active_episode.pk]),
            'summary_bucket': 'alarm',
        }

    # Automatski monitoring: pouzdanost = sveže AlarmObservation.
    if spot.monitoring_enabled and parameter == MeasurementParameter.TEMPERATURE:
        if latest_obs is not None and _fresh_enough(spot, latest_obs.measured_at, now=now):
            source = _observation_source(latest_obs)
            value = latest_obs.value
            within = Decimal(str(min_c)) <= value <= Decimal(str(max_c))
            if within:
                status, status_label, bucket = 'ok', 'Normalno', 'ok'
            else:
                status, status_label, bucket = 'out_of_range', 'Van granica', 'out_of_range'
            return {
                **base,
                'status': status,
                'status_label': status_label,
                'value': float(value),
                'value_label': _fmt_value(value),
                'measured_at': latest_obs.measured_at,
                'source': source,
                'source_label': _source_label(source),
                'summary_bucket': bucket,
            }
        return {
            **base,
            'status': 'missing',
            'status_label': 'Bez podataka',
            'summary_bucket': 'missing',
        }

    # Ručni OB-10 (ili vlažnost bez ručnog izvora): samo današnje TemperatureReading za °C.
    if parameter == MeasurementParameter.TEMPERATURE:
        if today_reading is not None:
            value = today_reading.value_c
            if today_reading.is_within_limits:
                status, status_label, bucket = 'ok', 'Normalno', 'ok'
            else:
                status, status_label, bucket = 'out_of_range', 'Van granica (ručno)', 'out_of_range'
            return {
                **base,
                'status': status,
                'status_label': status_label,
                'value': float(value),
                'value_label': _fmt_value(value),
                'measured_at': today_reading.recorded_at,
                'source': 'manual',
                'source_label': _source_label('manual'),
                'summary_bucket': bucket,
            }
        return {
            **base,
            'status': 'missing',
            'status_label': 'Nema današnjeg merenja',
            'summary_bucket': 'missing',
        }

    # Vlažnost: samo observation ledger (nema ručnog OB-10).
    if latest_obs is not None and _fresh_enough(spot, latest_obs.measured_at, now=now):
        source = _observation_source(latest_obs)
        return {
            **base,
            'status': 'ok',
            'status_label': 'Normalno',
            'value': float(latest_obs.value),
            'value_label': _fmt_value(latest_obs.value),
            'measured_at': latest_obs.measured_at,
            'source': source,
            'source_label': _source_label(source),
            'summary_bucket': 'ok',
            'range_label': f'Poslednje očitavanje · {unit}',
        }
    return {
        **base,
        'status': 'missing',
        'status_label': 'Bez podataka',
        'summary_bucket': 'missing',
    }


def _group_key(group_name: str) -> str:
    text = (group_name or '').strip()
    return text.casefold() if text else '_'


def _group_label(group_name: str) -> str:
    text = (group_name or '').strip()
    return text or 'Bez prostorije'


def _group_sections(cards, *, active_group='', known_keys=None):
    """Filtriraj i grupiši kartice po prostoriji (Room / group_key).

    ``known_keys`` — dozvoljeni ključevi filtera (npr. pk prostorija objekta).
    Omogućava filter na praznu prostoriju (0 pozicija) bez pada na „Sve“.
    """
    active = (active_group or '').strip()
    known = set(known_keys or ())
    ordered = []
    buckets = {}
    for card in cards:
        key = card.get('group_key') or _group_key(card.get('group_name') or '')
        label = _group_label(card.get('group_name') or '')
        if key not in buckets:
            section = {'key': key, 'label': label, 'cards': []}
            buckets[key] = section
            ordered.append(section)
        buckets[key]['cards'].append(card)

    groups = [
        {'key': item['key'], 'label': item['label'], 'count': len(item['cards'])}
        for item in ordered
    ]
    if active and active in buckets:
        sections = [buckets[active]]
    elif active and active in known:
        sections = []
    else:
        sections = ordered
        active = ''
    return groups, sections, active


def room_filter_options(organization, board):
    """Opcije filtera: Sve + prostorije objekta + Bez prostorije / legacy grupe."""
    count_map = {g['key']: g['count'] for g in board.get('groups') or []}
    total = (board.get('counts') or {}).get('total', 0)
    options = [{'key': '', 'label': 'Sve prostorije', 'count': total}]
    seen = set()
    if organization is not None:
        for room in organization.rooms.order_by('sort_order', 'name', 'pk'):
            key = str(room.pk)
            options.append({
                'key': key,
                'label': room.name,
                'count': count_map.get(key, 0),
            })
            seen.add(key)
    for group in board.get('groups') or []:
        key = group['key']
        if key in seen:
            continue
        options.append({
            'key': key,
            'label': group['label'],
            'count': group['count'],
        })
        seen.add(key)
    return options


def temperature_board(organization, *, parameter=None, group=None, known_group_keys=None, today=None, now=None):
    """Kartice + summary za ekran Temperature."""
    if today is None:
        today = task_clock_date()
    if now is None:
        now = timezone.now()

    show_humidity_tab = org_has_humidity_data(organization)
    param = (parameter or MeasurementParameter.TEMPERATURE).strip().lower()
    if param not in ('all', MeasurementParameter.TEMPERATURE, MeasurementParameter.HUMIDITY):
        param = MeasurementParameter.TEMPERATURE
    if param == 'all':
        param = MeasurementParameter.TEMPERATURE
    if param == MeasurementParameter.HUMIDITY and not show_humidity_tab:
        param = MeasurementParameter.TEMPERATURE

    empty = {
        'parameter': param,
        'show_humidity_tab': show_humidity_tab,
        'cards': [],
        'groups': [],
        'sections': [],
        'active_group': '',
        'counts': {'ok': 0, 'alarm': 0, 'missing': 0, 'out_of_range': 0, 'total': 0},
        'summary': [
            {'key': 'ok', 'label': 'Normalno', 'count': 0},
            {'key': 'alarm', 'label': 'U alarmu', 'count': 0},
            {'key': 'missing', 'label': 'Nema merenja', 'count': 0},
        ],
        'missing_label': 'Nema današnjeg merenja',
    }
    if organization is None:
        return empty

    spots = list(ensure_cold_spots(organization))
    if param == MeasurementParameter.HUMIDITY:
        humid_ids = set(
            AlarmObservation.objects.filter(
                organization=organization,
                parameter=MeasurementParameter.HUMIDITY,
            ).values_list('cold_spot_id', flat=True)
        ) | set(
            AlarmEpisode.objects.filter(
                organization=organization,
                parameter=MeasurementParameter.HUMIDITY,
            ).values_list('cold_spot_id', flat=True)
        )
        spots = [spot for spot in spots if spot.pk in humid_ids]

    spot_ids = [spot.pk for spot in spots]
    episodes = _active_episodes_by_spot(organization, param)
    observations = _latest_observations(organization, param, spot_ids)
    manuals = (
        _today_manual_readings(organization, today, spot_ids)
        if param == MeasurementParameter.TEMPERATURE
        else {}
    )

    cards = []
    counts = {'ok': 0, 'alarm': 0, 'missing': 0, 'out_of_range': 0, 'total': 0}
    for spot in spots:
        card = _card_for_spot(
            organization,
            spot,
            parameter=param,
            today=today,
            now=now,
            active_episode=episodes.get(spot.pk),
            latest_obs=observations.get(spot.pk),
            today_reading=manuals.get(spot.pk),
        )
        cards.append(card)
        counts[card['summary_bucket']] = counts.get(card['summary_bucket'], 0) + 1
        counts['total'] += 1

    # Ručni objekat → „Nema današnjeg merenja“; inače kraće „Nema merenja“.
    any_monitoring = any(spot.monitoring_enabled for spot in spots)
    missing_label = 'Nema merenja' if any_monitoring else 'Nema današnjeg merenja'
    known = set(known_group_keys or ())
    groups, sections, active_group = _group_sections(
        cards,
        active_group=group or '',
        known_keys=known,
    )

    return {
        'parameter': param,
        'show_humidity_tab': show_humidity_tab,
        'cards': cards,
        'groups': groups,
        'sections': sections,
        'active_group': active_group,
        'counts': counts,
        'summary': [
            {'key': 'ok', 'label': 'Normalno', 'count': counts['ok']},
            {'key': 'alarm', 'label': 'U alarmu', 'count': counts['alarm']},
            {'key': 'missing', 'label': missing_label, 'count': counts['missing']},
        ],
        'missing_label': missing_label,
        'out_of_range_count': counts['out_of_range'],
    }
