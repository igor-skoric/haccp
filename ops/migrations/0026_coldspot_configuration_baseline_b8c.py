"""B8C: početni baseline snapshot postojećih ColdSpot pozicija (nije kreiranje)."""

from django.db import migrations
from django.utils import timezone


def seed_baselines(apps, schema_editor):
    ColdSpot = apps.get_model('ops', 'ColdSpot')
    ColdSpotConfigurationEvent = apps.get_model('ops', 'ColdSpotConfigurationEvent')
    now = timezone.now()
    events = []
    for spot in ColdSpot.objects.select_related('room').iterator():
        room_name = ''
        if spot.room_id:
            room_name = spot.room.name
        elif spot.group_name:
            room_name = spot.group_name
        snapshot = {
            'label': spot.label,
            'description': spot.description,
            'device_id': spot.device_id,
            'room_id': spot.room_id,
            'room_name': room_name,
            'group_name': spot.group_name,
            'is_active': spot.is_active,
            'temp_min_c': str(spot.temp_min_c) if spot.temp_min_c is not None else None,
            'temp_max_c': str(spot.temp_max_c) if spot.temp_max_c is not None else None,
            'monitoring_enabled': spot.monitoring_enabled,
            'expected_interval_minutes': spot.expected_interval_minutes,
            'alarm_tolerance_minutes': spot.alarm_tolerance_minutes,
            'recovery_good_readings': spot.recovery_good_readings,
            'missing_reading_threshold_minutes': spot.missing_reading_threshold_minutes,
        }
        changes = {
            key: {'previous': None, 'new': value}
            for key, value in snapshot.items()
        }
        events.append(
            ColdSpotConfigurationEvent(
                organization_id=spot.organization_id,
                cold_spot_id=spot.pk,
                event_type='baseline',
                actor_id=None,
                occurred_at=now,
                changes=changes,
                reason='Početno stanje zabeleženo uvođenjem audita konfiguracije (B8C)',
                source='system',
            )
        )
    if events:
        ColdSpotConfigurationEvent.objects.bulk_create(events, batch_size=500)


def unseed_baselines(apps, schema_editor):
    ColdSpotConfigurationEvent = apps.get_model('ops', 'ColdSpotConfigurationEvent')
    ColdSpotConfigurationEvent.objects.filter(event_type='baseline').delete()


class Migration(migrations.Migration):

    dependencies = [
        ('ops', '0025_coldspot_configuration_event_b8c'),
    ]

    operations = [
        migrations.RunPython(seed_baselines, unseed_baselines),
    ]
