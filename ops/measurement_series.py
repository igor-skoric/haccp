"""
Vremenske serije merenja za grafikone.

Izvori se ne mešaju bez eksplicitnog izbora:
- observation → AlarmObservation (IoT / simulacija), measured_at
- manual → TemperatureReading (OB-10), recorded_at kao measured_at; samo temperatura

Nedostajuća očitavanja se ne interpoliraju.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils import timezone

from ops.alarm_episodes import parameter_label, parameter_unit
from ops.models import (
    AlarmEpisode,
    AlarmObservation,
    ColdSpot,
    MeasurementParameter,
    TemperatureReading,
)
from ops.temperatures import limits_for_spot

PERIODS = {
    '24h': timedelta(hours=24),
    '7d': timedelta(days=7),
    '30d': timedelta(days=30),
}


@dataclass(frozen=True)
class SeriesPoint:
    measured_at: datetime
    value: Decimal
    source: str  # manual | observation | simulation
    within_limits: bool | None = None
    episode_id: int | None = None


def _observation_source(obs: AlarmObservation) -> str:
    external = (obs.external_measurement_id or '').strip().lower()
    if external.startswith('sim-') or external.startswith('sim_'):
        return 'simulation'
    return 'observation'


def resolve_period(period: str = '24h', *, start=None, end=None, now=None):
    """Vrati (start, end) za period ili prilagođeni opseg."""
    moment = now or timezone.now()
    if start is not None and end is not None:
        if start >= end:
            raise ValidationError('Početak perioda mora biti pre kraja.')
        return start, end
    delta = PERIODS.get(period)
    if delta is None:
        raise ValidationError(f'Nepoznat period: {period}.')
    return moment - delta, moment


def _gap_threshold(spot: ColdSpot, parameter: str) -> timedelta:
    if parameter == MeasurementParameter.TEMPERATURE:
        minutes = max(int(spot.expected_interval_minutes) * 3, int(spot.missing_reading_threshold_minutes))
    else:
        minutes = max(int(spot.expected_interval_minutes) * 3, 15)
    return timedelta(minutes=minutes)


def load_measurement_series(
    organization,
    cold_spot: ColdSpot,
    parameter: str,
    *,
    start,
    end,
    sources=('observation',),
):
    """
    Učitaj tačke sortirane po measured_at.
    sources: 'observation', 'manual' — eksplicitno; bez tihog spajanja.
    """
    if organization is None:
        raise ValidationError('Objekat je obavezan.')
    if cold_spot.organization_id != organization.pk:
        raise ValidationError('Merna pozicija ne pripada objektu.')
    allowed = {'observation', 'manual'}
    chosen = tuple(sources)
    if not chosen or any(s not in allowed for s in chosen):
        raise ValidationError('Izvori moraju biti observation i/ili manual.')
    if parameter != MeasurementParameter.TEMPERATURE and 'manual' in chosen:
        raise ValidationError('Ručni OB-10 izvor važi samo za temperaturu.')

    points: list[SeriesPoint] = []

    if 'observation' in chosen:
        rows = (
            AlarmObservation.objects
            .filter(
                organization=organization,
                cold_spot=cold_spot,
                parameter=parameter,
                measured_at__gte=start,
                measured_at__lte=end,
            )
            # Ručni ledger (source=manual) već dolazi iz TemperatureReading kao 'manual'.
            .exclude(source=AlarmEpisode.Source.MANUAL)
            .order_by('measured_at', 'pk')
        )
        for obs in rows:
            within = None
            if obs.episode_id:
                ep = obs.episode
                if ep is not None:
                    within = ep.snapshot_min_c <= obs.value <= ep.snapshot_max_c
            points.append(
                SeriesPoint(
                    measured_at=obs.measured_at,
                    value=obs.value,
                    source=_observation_source(obs),
                    within_limits=within,
                    episode_id=obs.episode_id,
                )
            )

    if 'manual' in chosen:
        rows = (
            TemperatureReading.objects
            .filter(
                organization=organization,
                cold_spot=cold_spot,
                recorded_at__gte=start,
                recorded_at__lte=end,
            )
            .select_related('alarm_observation')
            .order_by('recorded_at', 'pk')
        )
        for reading in rows:
            obs = getattr(reading, 'alarm_observation', None)
            points.append(
                SeriesPoint(
                    measured_at=reading.measured_at or reading.recorded_at,
                    value=reading.value_c,
                    source='manual',
                    within_limits=reading.is_within_limits,
                    episode_id=obs.episode_id if obs is not None else None,
                )
            )

    points.sort(key=lambda p: (p.measured_at, p.source, str(p.value)))
    return points


def detect_gaps(points: list[SeriesPoint], threshold: timedelta) -> list[dict]:
    """Intervali bez očitavanja duži od praga (ne interpoliraju se)."""
    gaps = []
    for prev, nxt in zip(points, points[1:]):
        delta = nxt.measured_at - prev.measured_at
        if delta > threshold:
            gaps.append({
                'from': prev.measured_at,
                'to': nxt.measured_at,
                'minutes': int(delta.total_seconds() // 60),
            })
    return gaps


def aggregate_series(points: list[SeriesPoint], *, bucket: str = 'hour') -> list[dict]:
    """
    Agregacija za duže periode — čuva min/max ekstremе po bucket-u.
    bucket: hour | day
    """
    if bucket not in ('hour', 'day'):
        raise ValidationError('Bucket mora biti hour ili day.')
    buckets: dict[datetime, list[Decimal]] = {}
    for point in points:
        local = timezone.localtime(point.measured_at)
        if bucket == 'hour':
            key = local.replace(minute=0, second=0, microsecond=0)
        else:
            key = local.replace(hour=0, minute=0, second=0, microsecond=0)
        buckets.setdefault(key, []).append(point.value)

    rows = []
    for key in sorted(buckets):
        vals = buckets[key]
        rows.append({
            'bucket_start': key,
            'min': min(vals),
            'max': max(vals),
            'last': vals[-1],
            'count': len(vals),
        })
    return rows


def chart_payload_for_spot(
    organization,
    cold_spot: ColdSpot,
    parameter: str = MeasurementParameter.TEMPERATURE,
    *,
    period: str = '24h',
    start=None,
    end=None,
    sources=('observation',),
    episode: AlarmEpisode | None = None,
):
    """JSON-spreman payload za Chart.js (jedan parametar, jedna osa)."""
    range_start, range_end = resolve_period(period, start=start, end=end)
    points = load_measurement_series(
        organization,
        cold_spot,
        parameter,
        start=range_start,
        end=range_end,
        sources=sources,
    )
    unit = parameter_unit(parameter)
    min_limit, max_limit, _alarms = (
        limits_for_spot(organization, cold_spot)
        if parameter == MeasurementParameter.TEMPERATURE
        else (None, None, True)
    )
    if episode is not None:
        min_limit = episode.snapshot_min_c
        max_limit = episode.snapshot_max_c

    gap_threshold = _gap_threshold(cold_spot, parameter)
    gaps = detect_gaps(points, gap_threshold)

    # Chart.js: null gde ima prekid (spanGaps: false) — ubaci null između tačaka sa gap-om
    labels = []
    values = []
    for i, point in enumerate(points):
        if i > 0:
            delta = point.measured_at - points[i - 1].measured_at
            if delta > gap_threshold:
                labels.append(None)
                values.append(None)
        labels.append(point.measured_at.isoformat())
        values.append(float(point.value))

    span = range_end - range_start
    use_agg = span >= timedelta(days=7) and len(points) > 200
    aggregated = None
    if use_agg:
        bucket = 'day' if span >= timedelta(days=14) else 'hour'
        aggregated = [
            {
                'bucket_start': row['bucket_start'].isoformat(),
                'min': float(row['min']),
                'max': float(row['max']),
                'last': float(row['last']),
                'count': row['count'],
            }
            for row in aggregate_series(points, bucket=bucket)
        ]

    episodes = []
    if episode is not None:
        episodes.append({
            'id': episode.pk,
            'started_at': episode.started_at.isoformat() if episode.started_at else None,
            'triggered_at': episode.triggered_at.isoformat() if episode.triggered_at else None,
            'recovered_at': episode.recovered_at.isoformat() if episode.recovered_at else None,
        })
    else:
        qs = AlarmEpisode.objects.filter(
            organization=organization,
            cold_spot=cold_spot,
            parameter=parameter,
            triggered_at__isnull=False,
            started_at__lte=range_end,
        ).filter(
            # preklapa period
        )
        for ep in qs.order_by('started_at')[:20]:
            if ep.recovered_at and ep.recovered_at < range_start:
                continue
            episodes.append({
                'id': ep.pk,
                'started_at': ep.started_at.isoformat() if ep.started_at else None,
                'triggered_at': ep.triggered_at.isoformat() if ep.triggered_at else None,
                'recovered_at': ep.recovered_at.isoformat() if ep.recovered_at else None,
            })

    source_counts = {}
    for point in points:
        source_counts[point.source] = source_counts.get(point.source, 0) + 1

    return {
        'spot_id': cold_spot.pk,
        'spot_name': str(cold_spot),
        'parameter': parameter,
        'parameter_label': parameter_label(parameter),
        'unit': unit,
        'period': period,
        'start': range_start.isoformat(),
        'end': range_end.isoformat(),
        'sources': list(sources),
        'source_counts': source_counts,
        'has_points': bool(points),
        'point_count': len(points),
        'limit_min': float(min_limit) if min_limit is not None else None,
        'limit_max': float(max_limit) if max_limit is not None else None,
        'labels': labels,
        'values': values,
        'points': [
            asdict(p) | {'measured_at': p.measured_at.isoformat(), 'value': float(p.value)}
            for p in points
        ],
        'gaps': [
            {'from': g['from'].isoformat(), 'to': g['to'].isoformat(), 'minutes': g['minutes']}
            for g in gaps
        ],
        'aggregated': aggregated,
        'episodes': episodes,
    }
