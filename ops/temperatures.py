"""Ručni unos temperatura (OB-10) i alerti iz stvarnih merenja."""

from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.permissions import can_configure, can_operate
from organizations.models import OrganizationSettings

from .models import ColdSpot, ColdSpotThresholdAudit, TemperatureReading, task_clock_date

DEFAULT_SPOTS = (
    ('Vitrina 1', 'Gornja polica', 10),
    ('Vitrina 1', 'Donja polica', 20),
    ('Vitrina 2', 'Gornja polica', 30),
    ('Vitrina 2', 'Donja polica', 40),
)

# Dnevna obaveza t1 ostaje confirm u katalogu (istorijske potvrde ne menjamo kind-om).
# Bez aktivnog IoT-a završetak ide preko OB-10 merenja; senzori ovde ne zatvaraju t1.
TEMPERATURE_DUTY_CODE = 't1'


def organization_uses_manual_temperature_duty(organization):
    """Ručni režim dok nijedna aktivna pozicija nema monitoring_enabled.

    Budući automatski režim (IoT): bar jedna aktivna pozicija sa monitoringom —
    t1 se ne zatvara senzorskim unosom; auto-završavanje nije implementirano.
    """
    if organization is None:
        return False
    active = ColdSpot.objects.filter(organization=organization, is_active=True)
    if not active.exists():
        return True
    return not active.filter(monitoring_enabled=True).exists()


def temperature_duty_progress(organization, day=None, *, sources=None):
    """Koliko aktivnih pozicija ima današnje merenje.

    Za ručni t1 podrazumevano broji samo Source.MANUAL — senzorski unos
    ne zatvara obavezu dok IoT auto-završavanje nije uvedeno.
    """
    day = day or task_clock_date()
    if organization is None:
        return {'measured': 0, 'total': 0, 'complete': False, 'spots': []}
    spots = list(
        ColdSpot.objects
        .filter(organization=organization, is_active=True)
        .order_by('sort_order', 'pk')
    )
    if not spots:
        return {'measured': 0, 'total': 0, 'complete': False, 'spots': []}
    if sources is None:
        sources = (TemperatureReading.Source.MANUAL,)
    measured_ids = set(
        TemperatureReading.objects
        .filter(
            organization=organization,
            work_date=day,
            cold_spot_id__in=[spot.pk for spot in spots],
            source__in=sources,
        )
        .values_list('cold_spot_id', flat=True)
    )
    measured = sum(1 for spot in spots if spot.pk in measured_ids)
    return {
        'measured': measured,
        'total': len(spots),
        'complete': measured == len(spots),
        'spots': spots,
    }


def ensure_cold_spots(organization):
    if organization is None:
        return []
    created = []
    for group_name, label, sort_order in DEFAULT_SPOTS:
        spot, was_created = ColdSpot.objects.get_or_create(
            organization=organization,
            group_name=group_name,
            label=label,
            defaults={'sort_order': sort_order, 'is_active': True},
        )
        if was_created:
            created.append(spot)
    return list(
        ColdSpot.objects.filter(organization=organization, is_active=True).order_by('sort_order', 'pk')
    )


def _org_limits(organization):
    min_c = Decimal('2.0')
    max_c = Decimal('8.0')
    alarms_enabled = True
    if organization is None:
        return min_c, max_c, alarms_enabled
    try:
        cfg = organization.settings
    except OrganizationSettings.DoesNotExist:
        return min_c, max_c, alarms_enabled
    return cfg.temp_min_c, cfg.temp_max_c, cfg.alarms_enabled


def _limits(organization):
    """Podrazumevane org granice (za kompatibilnost)."""
    return _org_limits(organization)


def limits_for_spot(organization, cold_spot):
    """Efektivne granice pozicije: sopstvene ako postoje, inače OrganizationSettings."""
    org_min, org_max, alarms_enabled = _org_limits(organization)
    if cold_spot is not None and cold_spot.temp_min_c is not None and cold_spot.temp_max_c is not None:
        return cold_spot.temp_min_c, cold_spot.temp_max_c, alarms_enabled
    return org_min, org_max, alarms_enabled


def update_cold_spot_config(organization, user, cold_spot, **fields):
    """Ažuriraj granice/nadzor pozicije. Audit samo za promenu pragova."""
    if organization is None or not can_configure(user, organization):
        raise PermissionDenied('Nemaš pravo podešavanja na ovom objektu.')
    if cold_spot.organization_id != organization.pk:
        raise ValidationError('Merna tačka ne pripada objektu.')

    allowed = {
        'temp_min_c',
        'temp_max_c',
        'monitoring_enabled',
        'expected_interval_minutes',
        'alarm_tolerance_minutes',
        'recovery_good_readings',
        'missing_reading_threshold_minutes',
    }
    unknown = set(fields) - allowed
    if unknown:
        raise ValidationError(f'Nepoznata polja: {", ".join(sorted(unknown))}.')

    old_min = cold_spot.temp_min_c
    old_max = cold_spot.temp_max_c

    if 'temp_min_c' in fields:
        cold_spot.temp_min_c = fields['temp_min_c']
    if 'temp_max_c' in fields:
        cold_spot.temp_max_c = fields['temp_max_c']
    for name in (
        'monitoring_enabled',
        'expected_interval_minutes',
        'alarm_tolerance_minutes',
        'recovery_good_readings',
        'missing_reading_threshold_minutes',
    ):
        if name in fields:
            setattr(cold_spot, name, fields[name])

    with transaction.atomic():
        cold_spot.full_clean()
        cold_spot.save()
        if old_min != cold_spot.temp_min_c or old_max != cold_spot.temp_max_c:
            ColdSpotThresholdAudit.objects.create(
                organization=organization,
                cold_spot=cold_spot,
                old_min_c=old_min,
                old_max_c=old_max,
                new_min_c=cold_spot.temp_min_c,
                new_max_c=cold_spot.temp_max_c,
                changed_by=user,
            )
    return cold_spot


def record_temperature(
    organization,
    user,
    cold_spot,
    value_c,
    *,
    corrective_action='',
    when=None,
    source=None,
    manual_context='',
    measured_at=None,
):
    """Ručni unos OB-10.

    work_date i t1 i dalje slede recorded_at (`when`).
    Opcioni measured_at ide u alarmni tok; ne menja work_date.
    Novo ručno merenje se grupiše u AlarmEpisode (source=manual) preko
    process_temperature_reading — senzorske epizode se ne zatvaraju.
    """
    if organization is None or not can_operate(user, organization):
        raise PermissionDenied('Nemaš pravo rada na ovom objektu.')
    if cold_spot.organization_id != organization.pk:
        raise ValidationError('Merna tačka ne pripada objektu.')
    if not cold_spot.is_active:
        raise ValidationError('Merna tačka nije aktivna.')

    moment = when or timezone.now()
    work_date = timezone.localtime(moment).date()
    min_c, max_c, _alarms = limits_for_spot(organization, cold_spot)
    value = Decimal(str(value_c))
    within = min_c <= value <= max_c
    note = (corrective_action or '').strip()
    context = (manual_context or '').strip()
    valid_contexts = {c for c, _ in TemperatureReading.ManualContext.choices}
    if context and context not in valid_contexts:
        raise ValidationError({'manual_context': 'Nepoznat kontekst ručnog unosa.'})
    reading_source = source or TemperatureReading.Source.MANUAL

    with transaction.atomic():
        reading = TemperatureReading(
            organization=organization,
            cold_spot=cold_spot,
            work_date=work_date,
            value_c=value,
            min_c=min_c,
            max_c=max_c,
            is_within_limits=within,
            source=reading_source,
            manual_context=context,
            recorded_by=user,
            recorded_at=moment,
            measured_at=measured_at,
        )
        if note and not within:
            reading.corrective_action = note
            reading.corrective_by = user
            reading.corrective_at = moment
        reading.save()
        if reading_source == TemperatureReading.Source.MANUAL:
            from ops.task_board import close_temperature_duty_if_complete
            from ops.alarm_episodes import process_temperature_reading

            close_temperature_duty_if_complete(
                organization,
                user,
                moment,
                day=work_date,
                source=reading_source,
            )
            process_temperature_reading(organization, reading)
        return reading


def add_corrective_action(organization, user, reading, action, *, when=None):
    if organization is None or not can_operate(user, organization):
        raise PermissionDenied('Nemaš pravo rada na ovom objektu.')
    if reading.organization_id != organization.pk:
        raise ValidationError('Merenje ne pripada objektu.')
    note = (action or '').strip()
    if not note:
        raise ValidationError({'corrective_action': 'Upiši korektivnu meru.'})
    if reading.is_within_limits:
        raise ValidationError('Korektivna mera važi samo za merenje van granica.')
    if (reading.corrective_action or '').strip():
        return reading

    moment = when or timezone.now()
    reading.corrective_action = note
    reading.corrective_by = user
    reading.corrective_at = moment
    reading.save()
    return reading


def sensor_cards(organization, today=None):
    day = today or task_clock_date()
    spots = ensure_cold_spots(organization)
    latest = {}
    rows = (
        TemperatureReading.objects
        .filter(organization=organization, work_date=day)
        .select_related('cold_spot')
        .order_by('cold_spot_id', '-recorded_at', '-pk')
    )
    for reading in rows:
        latest.setdefault(reading.cold_spot_id, reading)

    cards = []
    for spot in spots:
        reading = latest.get(spot.pk)
        if reading is None:
            min_c, max_c, _alarms = limits_for_spot(organization, spot)
            cards.append({
                'id': spot.pk,
                'vitrine': spot.group_name,
                'label': spot.label,
                'temp': None,
                'unit': '°C',
                'min_c': float(min_c),
                'max_c': float(max_c),
                'status': 'missing',
                'updated': None,
                'reading': None,
            })
            continue
        status = 'ok' if reading.is_within_limits else 'alert'
        cards.append({
            'id': spot.pk,
            'vitrine': spot.group_name,
            'label': spot.label,
            'temp': float(reading.value_c),
            'unit': '°C',
            'min_c': float(reading.min_c),
            'max_c': float(reading.max_c),
            'status': status,
            'updated': reading.recorded_at,
            'reading': reading,
        })
    return cards


def _manual_deviation_title(reading):
    if reading.value_c > reading.max_c:
        return 'Temperatura iznad granice'
    return 'Temperatura ispod granice'


def _manual_deviation_detail(reading, *, extra=''):
    base = (
        f'{reading.cold_spot.group_name} · {reading.cold_spot.label} — '
        f'{reading.value_c} °C (granica {reading.min_c}–{reading.max_c} °C)'
    )
    if extra:
        return f'{base} · {extra}'
    return base


def _later_within_limits(reading, day_readings):
    """Prvo kasnije merenje u granicama na istoj poziciji (bez FK / nove epizode)."""
    for other in day_readings:
        if other.cold_spot_id != reading.cold_spot_id:
            continue
        if other.pk == reading.pk:
            continue
        if (other.recorded_at, other.pk) <= (reading.recorded_at, reading.pk):
            continue
        if other.is_within_limits:
            return other
    return None


def _manual_board_tab(phase, *, has_reaction):
    """Mapiranje ručne faze na zajedničke /alerti/ tabove.

    Aktivni = temperatura još van granica (sa ili bez reakcije).
    Čeka obradu = temperatura oporavljena, nema dokumentovane reakcije.
    Istorija = temperatura oporavljena + reakcija.
    missing nije temperaturno odstupanje — van objedinjenih tabova.
    """
    if phase in ('needs_reaction', 'awaiting_verification'):
        return 'active'
    if phase == 'recovered':
        return 'history' if has_reaction else 'needs'
    return None


def open_alerts(organization, today=None):
    """Ručni OB-10 alerti za danas.

    Reakcija (corrective_action) nije dokaz oporavka. Oporavak je tek novo
    merenje u granicama na istoj poziciji. AlarmEpisode se ovde ne dira.

    Svako odstupanje je jedna kartica (po TemperatureReading), bez novog modela.
    Obuhvat je isti radni dan (work_date).
    """
    day = today or task_clock_date()
    _min_c, _max_c, alarms_enabled = _org_limits(organization)
    if not alarms_enabled:
        return []

    alerts = []
    day_readings = list(
        TemperatureReading.objects
        .filter(organization=organization, work_date=day)
        .select_related('cold_spot', 'corrective_by')
        .order_by('recorded_at', 'pk')
    )
    deviations = [row for row in day_readings if not row.is_within_limits]
    # Etapa 2: merenja već u manual AlarmEpisode ne idu u legacy kartice (bez dupliranja).
    from ops.models import AlarmEpisode, AlarmObservation

    episode_backed = set(
        AlarmObservation.objects.filter(
            organization=organization,
            temperature_reading_id__in=[row.pk for row in deviations],
            source=AlarmEpisode.Source.MANUAL,
            applied=True,
            episode_id__isnull=False,
        ).values_list('temperature_reading_id', flat=True)
    )

    for reading in deviations:
        if reading.pk in episode_backed:
            continue
        recovery = _later_within_limits(reading, day_readings)
        has_reaction = bool((reading.corrective_action or '').strip())
        spot = reading.cold_spot_id
        spot_name = str(reading.cold_spot)
        value_c = float(reading.value_c)

        if recovery is not None:
            reaction = (reading.corrective_action or '').strip()
            extra = f'provera {recovery.value_c} °C'
            if reaction:
                extra = f'{reaction} · {extra}'
            phase = 'recovered'
            alerts.append({
                'id': f'recovered-{reading.pk}',
                'kind': 'manual',
                'reading_id': reading.pk,
                'recovery_reading_id': recovery.pk,
                'cold_spot_id': spot,
                'spot_name': spot_name,
                'value_c': value_c,
                'unit': '°C',
                'phase': phase,
                'board_tab': _manual_board_tab(phase, has_reaction=has_reaction),
                'has_reaction': has_reaction,
                'status_label': 'Temperatura ponovo u granicama',
                'board_status_label': (
                    'Oporavljeno · obrađeno' if has_reaction
                    else 'Oporavljeno — čeka obradu'
                ),
                'level': 'info' if has_reaction else 'warn',
                'title': 'Temperatura ponovo u granicama',
                'detail': _manual_deviation_detail(reading, extra=extra),
                'since': recovery.recorded_at,
                'action': '' if has_reaction else 'Evidentiraj reakciju',
                'open': False,
                'can_correct': not has_reaction,
                'source': 'manual',
                'source_label': 'Ručno OB-10',
            })
            continue

        if has_reaction:
            phase = 'awaiting_verification'
            status = 'Reakcija evidentirana · čeka proveru'
            alerts.append({
                'id': f'awaiting-{reading.pk}',
                'kind': 'manual',
                'reading_id': reading.pk,
                'recovery_reading_id': None,
                'cold_spot_id': spot,
                'spot_name': spot_name,
                'value_c': value_c,
                'unit': '°C',
                'phase': phase,
                'board_tab': _manual_board_tab(phase, has_reaction=True),
                'has_reaction': True,
                'status_label': status,
                'board_status_label': status,
                'level': 'critical',
                'title': _manual_deviation_title(reading),
                'detail': _manual_deviation_detail(
                    reading,
                    extra=reading.corrective_action.strip(),
                ),
                'since': reading.corrective_at or reading.recorded_at,
                'action': 'Unesi novo merenje radi provere',
                'open': True,
                'can_correct': False,
                'source': 'manual',
                'source_label': 'Ručno OB-10',
            })
            continue

        phase = 'needs_reaction'
        status = 'Čeka reakciju'
        alerts.append({
            'id': f'reading-{reading.pk}',
            'kind': 'manual',
            'reading_id': reading.pk,
            'recovery_reading_id': None,
            'cold_spot_id': spot,
            'spot_name': spot_name,
            'value_c': value_c,
            'unit': '°C',
            'phase': phase,
            'board_tab': _manual_board_tab(phase, has_reaction=False),
            'has_reaction': False,
            'status_label': status,
            'board_status_label': status,
            'level': 'critical',
            'title': _manual_deviation_title(reading),
            'detail': _manual_deviation_detail(reading),
            'since': reading.recorded_at,
            'action': 'Unesi korektivnu meru',
            'open': True,
            'can_correct': True,
            'source': 'manual',
            'source_label': 'Ručno OB-10',
        })

    for card in sensor_cards(organization, today=day):
        if card['status'] == 'missing':
            alerts.append({
                'id': f'missing-{card["id"]}',
                'kind': 'manual',
                'reading_id': None,
                'recovery_reading_id': None,
                'cold_spot_id': card['id'],
                'spot_name': f'{card["vitrine"]} · {card["label"]}',
                'value_c': None,
                'unit': '°C',
                'phase': 'missing',
                'board_tab': None,
                'has_reaction': False,
                'status_label': 'Čeka merenje',
                'level': 'warn',
                'title': 'Nema današnjeg merenja',
                'detail': f'{card["vitrine"]} · {card["label"]}',
                'since': timezone.now(),
                'action': 'Unesi temperaturu na stranici Temperature',
                'open': True,
                'can_correct': False,
                'source': 'manual',
                'source_label': 'Ručno OB-10',
            })

    return alerts


def unified_alerts_board(organization, *, episode_board=None):
    """Objedinjeni /alerti/: AlarmEpisode (manual+sensor) + legacy open_alerts.

    Brojači = broj incidenata (epizoda) + legacy kartice koje nisu vezane za epizodu.
    Missing nije u tabovima.
    """
    from ops.alarm_episodes import alarm_episode_board

    episodes = episode_board if episode_board is not None else alarm_episode_board(organization)
    manuals = open_alerts(organization)

    def tag_episode(card):
        return {
            **card,
            'kind': 'episode',
            'source': card.get('source') or 'sensor',
            'source_label': card.get('source_label') or 'Automatski senzor',
        }

    buckets = {'active': [], 'needs': [], 'history': []}
    for alert in manuals:
        tab = alert.get('board_tab')
        if tab in buckets:
            buckets[tab].append({**alert, 'kind': 'legacy'})

    active = [tag_episode(c) for c in episodes['active']] + buckets['active']
    needs = [tag_episode(c) for c in episodes['needs_handling']] + buckets['needs']
    history = [tag_episode(c) for c in episodes['history']] + buckets['history']

    def _sort_key(item, *, newest_first=False):
        moment = item.get('started_at') if item.get('kind') == 'episode' else item.get('since')
        stamp = moment.timestamp() if moment is not None else 0
        return -stamp if newest_first else stamp

    active.sort(key=_sort_key)
    needs.sort(key=lambda item: _sort_key(item, newest_first=True))
    history.sort(key=lambda item: _sort_key(item, newest_first=True))

    counts = {
        'active': len(active),
        'needs_handling': len(needs),
        'history': episodes['counts']['history'] + len(buckets['history']),
        'open_total': len(active) + len(needs),
    }
    return {
        'active': active,
        'needs_handling': needs,
        'history': history,
        'counts': counts,
        'manual_alerts': manuals,
        'manual_open_count': sum(
            1 for a in manuals if a.get('open') and a.get('phase') != 'missing'
        ),
        'episode_counts': episodes['counts'],
    }


def recent_history(organization, spot=None, limit=12):
    qs = (
        TemperatureReading.objects
        .filter(organization=organization)
        .select_related('cold_spot')
        .order_by('-recorded_at')
    )
    if spot is not None:
        qs = qs.filter(cold_spot=spot)
    rows = list(qs[:limit])
    rows.reverse()
    history = []
    for reading in rows:
        history.append({
            'at': reading.recorded_at,
            'temp': float(reading.value_c),
            'hot': not reading.is_within_limits,
            'bar': min(100, max(12, round((float(reading.value_c) / 12) * 100))),
            'label': f'{reading.cold_spot.group_name} · {reading.cold_spot.label}',
        })
    return history


def measured_today_count(organization, today=None):
    day = today or task_clock_date()
    spots = ensure_cold_spots(organization)
    if not spots:
        return 0, 0
    measured = (
        TemperatureReading.objects
        .filter(organization=organization, work_date=day, cold_spot__in=spots)
        .values('cold_spot_id')
        .distinct()
        .count()
    )
    return measured, len(spots)
