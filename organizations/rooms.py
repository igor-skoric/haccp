"""Prostorije lokacije — katalog za merne pozicije."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.permissions import can_configure

from .models import Room


def list_rooms(organization):
    if organization is None:
        return []
    from django.db.models import Count
    return list(
        organization.rooms
        .annotate(spot_count=Count('cold_spots'))
        .order_by('sort_order', 'name', 'pk')
    )


def create_room(organization, user, name):
    if organization is None or not can_configure(user, organization):
        raise PermissionDenied('Nemaš pravo podešavanja na ovom objektu.')
    text = ' '.join((name or '').split())
    if not text:
        raise ValidationError({'name': 'Upiši naziv prostorije.'})
    last = organization.rooms.order_by('-sort_order', '-pk').first()
    room = Room(
        organization=organization,
        name=text,
        sort_order=(last.sort_order + 10) if last else 10,
    )
    room.full_clean()
    room.save()
    return room


def update_room(organization, user, room, name):
    if organization is None or not can_configure(user, organization):
        raise PermissionDenied('Nemaš pravo podešavanja na ovom objektu.')
    room_id = room.pk if hasattr(room, 'pk') else room
    locked = Room.objects.filter(pk=room_id, organization=organization).first()
    if locked is None:
        raise ValidationError('Prostorija nije dostupna.')
    text = ' '.join((name or '').split())
    if not text:
        raise ValidationError({'name': 'Upiši naziv prostorije.'})
    if locked.name == text:
        return locked
    locked.name = text
    with transaction.atomic():
        locked.full_clean()
        locked.save(update_fields=['name'])
        # group_name na pozicijama ostaje usklađen sa nazivom prostorije
        locked.cold_spots.update(group_name=text)
    return locked


def delete_room(organization, user, room):
    if organization is None or not can_configure(user, organization):
        raise PermissionDenied('Nemaš pravo podešavanja na ovom objektu.')
    room_id = room.pk if hasattr(room, 'pk') else room
    locked = Room.objects.filter(pk=room_id, organization=organization).first()
    if locked is None:
        raise ValidationError('Prostorija nije dostupna.')
    if locked.cold_spots.exists():
        raise ValidationError(
            'Prostorija se ne briše dok ima merne pozicije. '
            'Prvo promeni prostoriju na pozicijama.',
        )
    locked.delete()


def ensure_room(organization, name):
    """Vrati / kreiraj prostoriju po imenu (za seed / migraciju)."""
    text = ' '.join((name or '').split())
    if not text or organization is None:
        return None
    existing = organization.rooms.filter(name__iexact=text).first()
    if existing is not None:
        return existing
    last = organization.rooms.order_by('-sort_order', '-pk').first()
    room = Room(
        organization=organization,
        name=text,
        sort_order=(last.sort_order + 10) if last else 10,
    )
    with transaction.atomic():
        room.full_clean()
        room.save()
    return room
