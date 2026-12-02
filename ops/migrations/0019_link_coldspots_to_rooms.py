from django.db import migrations


def forwards(apps, schema_editor):
    ColdSpot = apps.get_model('ops', 'ColdSpot')
    Room = apps.get_model('organizations', 'Room')
    pairs = (
        ColdSpot.objects
        .exclude(group_name='')
        .values_list('organization_id', 'group_name')
        .distinct()
    )
    room_map = {}
    for org_id, group_name in pairs:
        name = ' '.join((group_name or '').split())
        if not name:
            continue
        room, _created = Room.objects.get_or_create(
            organization_id=org_id,
            name=name,
            defaults={'sort_order': 10},
        )
        room_map[(org_id, name.casefold())] = room.pk

    for spot in ColdSpot.objects.exclude(group_name='').iterator():
        key = (spot.organization_id, ' '.join(spot.group_name.split()).casefold())
        room_id = room_map.get(key)
        if room_id and spot.room_id != room_id:
            ColdSpot.objects.filter(pk=spot.pk).update(room_id=room_id)


def backwards(apps, schema_editor):
    ColdSpot = apps.get_model('ops', 'ColdSpot')
    ColdSpot.objects.filter(room_id__isnull=False).update(room_id=None)


class Migration(migrations.Migration):
    dependencies = [
        ('ops', '0018_room_catalog'),
        ('organizations', '0008_room_catalog'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
