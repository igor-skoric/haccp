"""B8C: append-only audit konfiguracije ColdSpot mernih pozicija."""

from __future__ import annotations

from decimal import Decimal

from django.utils import timezone

from ops.models import ColdSpot, ColdSpotConfigurationEvent

# Polja koja ulaze u snapshot / diff konfiguracije.
CONFIG_FIELDS = (
    'label',
    'description',
    'device_id',
    'room_id',
    'group_name',
    'is_active',
    'temp_min_c',
    'temp_max_c',
    'monitoring_enabled',
    'expected_interval_minutes',
    'alarm_tolerance_minutes',
    'recovery_good_readings',
    'missing_reading_threshold_minutes',
)

# Promene koje zahtevaju razlog (korisnička akcija).
REASON_REQUIRED_FIELDS = frozenset({
    'temp_min_c',
    'temp_max_c',
    'monitoring_enabled',
    'is_active',
})

FIELD_LABELS_SR = {
    'label': 'Naziv pozicije',
    'description': 'Opis',
    'device_id': 'ID uređaja',
    'room_id': 'Prostorija',
    'room_name': 'Prostorija',
    'group_name': 'Grupa',
    'is_active': 'Aktivnost',
    'temp_min_c': 'Minimalna temperatura',
    'temp_max_c': 'Maksimalna temperatura',
    'monitoring_enabled': 'Automatski monitoring',
    'expected_interval_minutes': 'Očekivani interval (min)',
    'alarm_tolerance_minutes': 'Tolerancija pre alarma (min)',
    'recovery_good_readings': 'Dobra merenja za oporavak',
    'missing_reading_threshold_minutes': 'Prag nedostajućih (min)',
}


def _jsonable(value):
    if isinstance(value, Decimal):
        return str(value)
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    return value


def snapshot_cold_spot(cold_spot) -> dict:
    data = {}
    for name in CONFIG_FIELDS:
        data[name] = _jsonable(getattr(cold_spot, name))
    room_name = ''
    if cold_spot.room_id:
        room_name = cold_spot.room.name
    elif cold_spot.group_name:
        room_name = cold_spot.group_name
    data['room_name'] = room_name
    return data


def diff_snapshots(before: dict, after: dict) -> dict:
    """Vrati samo promenjena polja: {field: {previous, new}}."""
    changes = {}
    keys = set(before) | set(after)
    # room_name prati room_id — ako se menja room, uključi čitljiv naziv.
    for key in keys:
        if key == 'room_name' and before.get('room_id') == after.get('room_id'):
            continue
        old = before.get(key)
        new = after.get(key)
        if old != new:
            changes[key] = {'previous': old, 'new': new}
    # Ako je room_id promenjen, uvek dodaj room_name za UI.
    if 'room_id' in changes and 'room_name' not in changes:
        changes['room_name'] = {
            'previous': before.get('room_name'),
            'new': after.get('room_name'),
        }
    return changes


def reason_required_for_changes(changes: dict) -> bool:
    return bool(REASON_REQUIRED_FIELDS.intersection(changes))


def record_configuration_event(
    *,
    organization,
    cold_spot,
    event_type,
    actor=None,
    changes=None,
    reason='',
    source=ColdSpotConfigurationEvent.Source.USER,
    when=None,
):
    """Upiši append-only događaj. Pozivati unutar iste transakcije kao promena."""
    when = when or timezone.now()
    return ColdSpotConfigurationEvent.objects.create(
        organization=organization,
        cold_spot=cold_spot,
        event_type=event_type,
        actor=actor,
        occurred_at=when,
        changes=changes or {},
        reason=(reason or '').strip(),
        source=source,
    )


def format_change_lines(changes: dict) -> list[dict]:
    """Priprema redova za UI (srpski label + previous/new)."""
    rows = []
    # Prefer room_name over room_id for display.
    skip = set()
    if 'room_name' in changes:
        skip.add('room_id')
    for key, pair in changes.items():
        if key in skip:
            continue
        label = FIELD_LABELS_SR.get(key, key)
        prev = pair.get('previous')
        new = pair.get('new')
        rows.append({
            'field': key,
            'label': label,
            'previous': _display_value(key, prev),
            'new': _display_value(key, new),
        })
    return rows


def _display_value(field, value):
    if value is None or value == '':
        return '—'
    if field in {'temp_min_c', 'temp_max_c'}:
        return f'{value} °C'
    if field == 'is_active':
        return 'Aktivna' if value else 'Neaktivna'
    if field == 'monitoring_enabled':
        return 'Uključeno' if value else 'Isključeno'
    return str(value)


def list_configuration_events(organization, cold_spot, *, limit=50):
    return list(
        ColdSpotConfigurationEvent.objects.filter(
            organization=organization,
            cold_spot=cold_spot,
        )
        .select_related('actor')
        .order_by('-occurred_at', '-pk')[:limit]
    )
