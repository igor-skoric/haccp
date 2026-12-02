"""Ručni unos temperatura (OB-10) i alerti iz stvarnih merenja."""

from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.permissions import can_configure, can_operate
from organizations.models import OrganizationSettings
from organizations.rooms import ensure_room

from .models import (
    ColdSpot,
    ColdSpotConfigurationEvent,
    ColdSpotThresholdAudit,
    TemperatureReading,
    task_clock_date,
)

DEFAULT_SPOTS = (
    ('Vitrina 1', 'Gornja polica', 10),
    ('Vitrina 1', 'Donja polica', 20),
    ('Vitrina 2', 'Gornja polica', 30),
    ('Vitrina 2', 'Donja polica', 40),
)

# Dnevna obaveza t1 ostaje confirm u katalogu (istorijske potvrde ne menjamo kind-om).
# B2: obaveze i dokaz žive u ops.temperature_duty (TemperatureDutyObligation).
from ops.temperature_duty import TEMPERATURE_DUTY_CODE  # noqa: E402
from ops.temperature_duty import (  # noqa: E402
    close_temperature_duty_if_complete,
    temperature_duty_progress,
)


def organization_uses_manual_temperature_duty(organization):
    """Zastarelo: više nema org-wide IoT bypass.

    Zadržano radi starih import-a. Uvek True — režim je per-obligation.
    """
    return organization is not None


def create_measurement_position(
    organization,
    user,
    name,
    description='',
    device_id='',
    room=None,
    temp_min_c=None,
    temp_max_c=None,
    *,
    reason='',
    when=None,
):
    """Nova merna pozicija. Radi bez uređaja; ID uređaja je opciona veza za kasniji prijem."""
    if organization is None or not can_configure(user, organization):
        raise PermissionDenied('Nemaš pravo podešavanja na ovom objektu.')
    from organizations.archiving import assert_organization_operational
    assert_organization_operational(organization, now=when)
    name = ' '.join((name or '').split())
    description = (description or '').strip()
    device_id = (device_id or '').strip()
    if room is None:
        raise ValidationError({'room': 'Izaberite prostoriju.'})
    if getattr(room, 'organization_id', None) != organization.pk:
        raise ValidationError({'room': 'Prostorija ne pripada ovoj lokaciji.'})
    if not name:
        raise ValidationError({'name': 'Upiši ime merne pozicije.'})
    if ColdSpot.objects.filter(
        organization=organization,
        label__iexact=name,
        room=room,
    ).exists():
        raise ValidationError({'name': 'Već postoji merna pozicija sa tim imenom u toj prostoriji.'})
    if device_id and ColdSpot.objects.filter(
        organization=organization,
        device_id__iexact=device_id,
    ).exists():
        raise ValidationError({'device_id': 'Ovaj ID uređaja je već vezan za drugu poziciju.'})
    if (temp_min_c is None) != (temp_max_c is None):
        raise ValidationError('Unesi obe granice (od i do) ili ostavi obe prazne.')
    if temp_min_c is not None and temp_max_c is not None and temp_min_c >= temp_max_c:
        raise ValidationError({'temp_max_c': 'Gornja granica (do) mora biti viša od donje (od).'})
    last = (
        ColdSpot.objects.filter(organization=organization)
        .order_by('-sort_order', '-pk')
        .first()
    )
    when = when or timezone.now()
    from ops.cold_spot_config import record_configuration_event, snapshot_cold_spot
    from ops.temperature_duty import sync_temperature_duty_obligation_for_spot

    with transaction.atomic():
        spot = ColdSpot(
            organization=organization,
            room=room,
            group_name=room.name,
            label=name,
            description=description,
            device_id=device_id,
            sort_order=(last.sort_order + 10) if last else 10,
            is_active=True,
            monitoring_enabled=False,
            temp_min_c=temp_min_c,
            temp_max_c=temp_max_c,
        )
        spot.full_clean()
        spot.save()
        after = snapshot_cold_spot(spot)
        changes = {
            key: {'previous': None, 'new': value}
            for key, value in after.items()
            if key != 'room_id' or value is not None
        }
        record_configuration_event(
            organization=organization,
            cold_spot=spot,
            event_type=ColdSpotConfigurationEvent.EventType.CREATED,
            actor=user,
            changes=changes,
            reason=reason,
            source=ColdSpotConfigurationEvent.Source.USER,
            when=when,
        )
        sync_temperature_duty_obligation_for_spot(organization, spot)
    return spot


def seed_default_cold_spots(organization):
    """Eksplicitni seed 4 podrazumevane pozicije — samo za testove/demo, ne za runtime."""
    if organization is None:
        return []
    from ops.cold_spot_config import (
        diff_snapshots,
        record_configuration_event,
        snapshot_cold_spot,
    )
    for group_name, label, sort_order in DEFAULT_SPOTS:
        room = ensure_room(organization, group_name)
        with transaction.atomic():
            spot, was_created = ColdSpot.objects.get_or_create(
                organization=organization,
                group_name=group_name,
                label=label,
                defaults={
                    'sort_order': sort_order,
                    'is_active': True,
                    'room': room,
                },
            )
            if was_created:
                record_configuration_event(
                    organization=organization,
                    cold_spot=spot,
                    event_type=ColdSpotConfigurationEvent.EventType.CREATED,
                    actor=None,
                    changes={
                        key: {'previous': None, 'new': value}
                        for key, value in snapshot_cold_spot(spot).items()
                    },
                    reason='Podrazumevana merna pozicija',
                    source=ColdSpotConfigurationEvent.Source.SYSTEM,
                )
            elif room is not None and spot.room_id != room.pk:
                before = snapshot_cold_spot(spot)
                spot.room = room
                spot.group_name = room.name
                spot.save(update_fields=['room', 'group_name'])
                after = snapshot_cold_spot(spot)
                changes = diff_snapshots(before, after)
                if changes:
                    record_configuration_event(
                        organization=organization,
                        cold_spot=spot,
                        event_type=ColdSpotConfigurationEvent.EventType.UPDATED,
                        actor=None,
                        changes=changes,
                        reason='Usklađivanje prostorije podrazumevane pozicije',
                        source=ColdSpotConfigurationEvent.Source.SYSTEM,
                    )
    return ensure_cold_spots(organization)


def ensure_cold_spots(organization):
    """Vrati aktivne merne pozicije. Ne kreira podrazumevane — objekat kreće od nule."""
    if organization is None:
        return []
    spots = list(
        ColdSpot.objects
        .filter(organization=organization, is_active=True)
        .select_related('room')
        .order_by('sort_order', 'pk')
    )
    if getattr(organization, 'is_archived', False):
        return spots
    from ops.temperature_duty import ensure_temperature_duty_obligations
    ensure_temperature_duty_obligations(organization)
    return spots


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


_OPEN_ALARM_LIMIT_CHANGE_MSG = (
    'Promena temperaturnih granica nije dozvoljena dok na ovoj poziciji '
    'postoji otvorena alarmna epizoda (ručna ili senzorska). '
    'Nove granice važe samo za buduća merenja i ne zatvaraju postojeći alarm — '
    'prvo razrešite alarm (npr. normalizacija merenjem).'
)

_OPEN_ALARM_DEACTIVATE_MSG = (
    'Deaktivacija merne pozicije nije dozvoljena dok postoji otvorena '
    'alarmna epizoda. Deaktivacija ne zatvara alarm, ne briše istoriju '
    'i ne predstavlja oporavak temperature — prvo razrešite alarm.'
)


def _open_unrecovered_episodes_for_spot(organization, cold_spot):
    """Operativno otvorene epizode na poziciji — svi izvori. FOR UPDATE."""
    from ops.models import AlarmEpisode
    return list(
        AlarmEpisode.objects.select_for_update()
        .filter(
            organization=organization,
            cold_spot_id=cold_spot.pk,
            recovered_at__isnull=True,
            administratively_closed_at__isnull=True,
        )
        .order_by('started_at', 'pk')
    )


def set_cold_spot_active(organization, user, cold_spot, *, is_active, when=None, reason=''):
    """Aktiviraj / deaktiviraj mernu poziciju uz zaštitu današnjeg t1 snimka.

    Pre deaktivacije formira današnji snapshot da obaveza ne nestane ako je
    scheduler još nije stigao. Deaktivacija ne briše postojeću dnevnu obavezu.
    Ponovna aktivacija ubacuje poziciju u današnji snapshot ako je period OPEN.

    A2e: deaktivacija je blokirana dok postoji otvorena AlarmEpisode — ne zatvara
    alarm, ne simulira oporavak i ne dira reakciju / OB-01 / istoriju.
    """
    if organization is None or not can_configure(user, organization):
        raise PermissionDenied('Nemaš pravo podešavanja na ovom objektu.')
    if cold_spot.organization_id != organization.pk:
        raise ValidationError('Merna tačka ne pripada objektu.')
    from organizations.archiving import assert_organization_operational
    assert_organization_operational(organization, now=when)

    from ops.cold_spot_config import (
        diff_snapshots,
        record_configuration_event,
        snapshot_cold_spot,
    )
    from ops.scheduling import BELGRADE
    from ops.temperature_duty import (
        ensure_temperature_duty_obligations,
        sync_temperature_duty_obligation_for_spot,
    )

    when = when or timezone.now()
    today = timezone.localtime(when, BELGRADE).date()
    want = bool(is_active)
    if not want and not (reason or '').strip():
        raise ValidationError({'reason': 'Upiši razlog deaktivacije merne pozicije.'})

    with transaction.atomic():
        qs = ColdSpot.objects.filter(pk=cold_spot.pk)
        from django.db import connection
        if connection.features.has_select_for_update:
            # PostgreSQL: FOR UPDATE ne sme na nullable OUTER JOIN (room).
            if connection.features.has_select_for_update_of:
                qs = qs.select_for_update(of=('self',))
            else:
                qs = qs.select_for_update()
        locked = qs.select_related('room').first()
        if locked is None:
            raise ValidationError('Merna tačka nije pronađena.')
        # Ne oslanjaj se na stale in-memory is_active (npr. posle admin zatvaranja).
        if locked.is_active == want:
            cold_spot.is_active = locked.is_active
            return locked
        if locked.is_active and not want:
            open_eps = _open_unrecovered_episodes_for_spot(organization, locked)
            if open_eps:
                raise ValidationError({'is_active': _OPEN_ALARM_DEACTIVATE_MSG})
            ensure_temperature_duty_obligations(
                organization, today, today=today, now=when,
            )
        before = snapshot_cold_spot(locked)
        locked.is_active = want
        locked.save(update_fields=['is_active'])
        after = snapshot_cold_spot(locked)
        changes = diff_snapshots(before, after)
        record_configuration_event(
            organization=organization,
            cold_spot=locked,
            event_type=(
                ColdSpotConfigurationEvent.EventType.ACTIVATED
                if want
                else ColdSpotConfigurationEvent.EventType.DEACTIVATED
            ),
            actor=user,
            changes=changes,
            reason=reason,
            source=ColdSpotConfigurationEvent.Source.USER,
            when=when,
        )
        if want:
            sync_temperature_duty_obligation_for_spot(
                organization, locked, today=today, now=when,
            )
        else:
            ensure_temperature_duty_obligations(
                organization, today, today=today, now=when,
            )
        cold_spot.is_active = locked.is_active
    return locked


def update_cold_spot_config(organization, user, cold_spot, *, reason='', when=None, source=None, **fields):
    """Ažuriraj konfiguraciju pozicije uz B8C audit. Bez promene — bez događaja."""
    if organization is None or not can_configure(user, organization):
        raise PermissionDenied('Nemaš pravo podešavanja na ovom objektu.')
    if cold_spot.organization_id != organization.pk:
        raise ValidationError('Merna tačka ne pripada objektu.')
    from organizations.archiving import assert_organization_operational
    assert_organization_operational(organization, now=when)

    allowed = {
        'room',
        'label',
        'description',
        'device_id',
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

    from django.db import connection
    from ops.cold_spot_config import (
        diff_snapshots,
        reason_required_for_changes,
        record_configuration_event,
        snapshot_cold_spot,
    )

    when = when or timezone.now()
    source = source or ColdSpotConfigurationEvent.Source.USER

    with transaction.atomic():
        qs = ColdSpot.objects.filter(pk=cold_spot.pk)
        if connection.features.has_select_for_update:
            # PostgreSQL: FOR UPDATE ne sme na nullable OUTER JOIN (room).
            if connection.features.has_select_for_update_of:
                qs = qs.select_for_update(of=('self',))
            else:
                qs = qs.select_for_update()
        locked = qs.select_related('room').first()
        if locked is None:
            raise ValidationError('Merna tačka nije pronađena.')
        before = snapshot_cold_spot(locked)
        old_min = locked.temp_min_c
        old_max = locked.temp_max_c

        if 'room' in fields:
            room = fields['room']
            if room is None:
                raise ValidationError({'room': 'Izaberite prostoriju.'})
            if getattr(room, 'organization_id', None) != organization.pk:
                raise ValidationError({'room': 'Prostorija ne pripada ovoj lokaciji.'})
            locked.room = room
            locked.group_name = room.name
        if 'label' in fields:
            locked.label = ' '.join((fields['label'] or '').split())
        if 'description' in fields:
            locked.description = (fields['description'] or '').strip()
        if 'device_id' in fields:
            locked.device_id = (fields['device_id'] or '').strip()
        if 'temp_min_c' in fields:
            locked.temp_min_c = fields['temp_min_c']
        if 'temp_max_c' in fields:
            locked.temp_max_c = fields['temp_max_c']
        for name in (
            'monitoring_enabled',
            'expected_interval_minutes',
            'alarm_tolerance_minutes',
            'recovery_good_readings',
            'missing_reading_threshold_minutes',
        ):
            if name in fields:
                setattr(locked, name, fields[name])

        after_preview = snapshot_cold_spot(locked)
        changes = diff_snapshots(before, after_preview)
        if not changes:
            return locked

        # A2e: promena granica blokirana dok postoji otvorena epizoda (manual/sensor).
        # Ne dira istorijska merenja, t1 dokaze ni postojeće epizode; nije oporavak.
        if 'temp_min_c' in changes or 'temp_max_c' in changes:
            open_eps = _open_unrecovered_episodes_for_spot(organization, locked)
            if open_eps:
                raise ValidationError({
                    'temp_min_c': _OPEN_ALARM_LIMIT_CHANGE_MSG,
                    'temp_max_c': _OPEN_ALARM_LIMIT_CHANGE_MSG,
                })

        if (
            source == ColdSpotConfigurationEvent.Source.USER
            and reason_required_for_changes(changes)
            and not (reason or '').strip()
        ):
            raise ValidationError({
                'reason': 'Upiši razlog promene granica ili monitoringa.',
            })

        locked.full_clean()
        locked.save()
        after = snapshot_cold_spot(locked)
        changes = diff_snapshots(before, after)
        if not changes:
            return locked

        record_configuration_event(
            organization=organization,
            cold_spot=locked,
            event_type=ColdSpotConfigurationEvent.EventType.UPDATED,
            actor=user,
            changes=changes,
            reason=reason,
            source=source,
            when=when,
        )
        if old_min != locked.temp_min_c or old_max != locked.temp_max_c:
            # Zadrži postojeći threshold audit radi kompatibilnosti.
            ColdSpotThresholdAudit.objects.create(
                organization=organization,
                cold_spot=locked,
                old_min_c=old_min,
                old_max_c=old_max,
                new_min_c=locked.temp_min_c,
                new_max_c=locked.temp_max_c,
                changed_by=user,
            )
        for attr in CONFIG_SYNC_ATTRS:
            setattr(cold_spot, attr, getattr(locked, attr))
    return locked


CONFIG_SYNC_ATTRS = (
    'room_id', 'group_name', 'label', 'description', 'device_id',
    'temp_min_c', 'temp_max_c', 'monitoring_enabled',
    'expected_interval_minutes', 'alarm_tolerance_minutes',
    'recovery_good_readings', 'missing_reading_threshold_minutes', 'is_active',
)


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
    from organizations.archiving import assert_organization_operational
    assert_organization_operational(organization)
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
        close_temperature_duty_if_complete(
            organization,
            user,
            moment,
            day=work_date,
            source=reading_source,
        )
        if reading_source == TemperatureReading.Source.MANUAL:
            from ops.alarm_episodes import process_temperature_reading
            process_temperature_reading(organization, reading)
        return reading


def add_corrective_action(organization, user, reading, action, *, when=None):
    if organization is None or not can_operate(user, organization):
        raise PermissionDenied('Nemaš pravo rada na ovom objektu.')
    if reading.organization_id != organization.pk:
        raise ValidationError('Merenje ne pripada objektu.')
    note = (action or '').strip()
    if not note:
        raise ValidationError({'corrective_action': 'Upiši reakciju.'})
    if reading.is_within_limits:
        raise ValidationError('Reakcija važi samo za merenje van granica.')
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

    Aktivni = temperatura još van granica (sa ili bez reakcije) → Aktivan alarm.
    Potrebna reakcija = temperatura normalizovana, nema dokumentovane reakcije.
    Istorija / Rešeno = temperatura normalizovana + reakcija.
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
                    'Rešeno' if has_reaction else 'Potrebna reakcija'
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
            status = 'Aktivan alarm'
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
        status = 'Aktivan alarm'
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
            'action': 'Evidentiraj reakciju',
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
