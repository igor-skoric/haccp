"""Legacy wipe — isključen iz redovnog toka (B8B/B8B.1).

Koristi organizations.archiving za arhiviranje lokacija/firmi.
Wipe je dozvoljen samo uz eksplicitnu development/test konfiguraciju
i nije dostupan iz view-ova.
"""

from __future__ import annotations

import sys
from pathlib import Path

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.models import User
from ops.models import (
    AlarmEpisode,
    AlarmObservation,
    ColdSpot,
    ColdSpotConfigurationEvent,
    ColdSpotThresholdAudit,
    CorrectiveAction,
    GoodsReceipt,
    HygieneCheck,
    OrganizationTask,
    TaskMissedEvent,
    TaskMissedHandling,
    TaskOccurrence,
    TemperatureDutyObligation,
    TemperatureReading,
)
from organizations.models import Membership, Organization


def _is_test_runtime() -> bool:
    if getattr(settings, 'HASAP_TESTING', False):
        return True
    argv = ' '.join(sys.argv).lower()
    if 'pytest' in argv or ' test' in f' {argv}' or argv.endswith(' test'):
        return True
    name = str(settings.DATABASES.get('default', {}).get('NAME', ''))
    return ':memory:' in name or 'file:memorydb' in name


def _wipe_environment_ok() -> bool:
    """Više uslova: flag + (DEBUG ili test) + SQLite + nije produkcioni HASAP_ENV."""
    if not bool(getattr(settings, 'HASAP_ALLOW_DESTRUCTIVE_WIPE', False)):
        return False
    env = (getattr(settings, 'HASAP_ENV', None) or '').strip().lower()
    if not env:
        import os
        env = os.environ.get('HASAP_ENV', '').strip().lower()
    if env in {'production', 'prod'}:
        return False
    if not settings.DEBUG and not _is_test_runtime():
        return False
    engine = settings.DATABASES.get('default', {}).get('ENGINE', '')
    if 'sqlite3' not in engine:
        return False
    return True


def _wipe_allowed():
    return _wipe_environment_ok()


def _assert_wipe_allowed():
    if not bool(getattr(settings, 'HASAP_ALLOW_DESTRUCTIVE_WIPE', False)):
        raise PermissionDenied(
            'Destruktivni wipe je onemogućen. Koristi arhiviranje objekta '
            '(organizations.archiving). Za test cleanup postavi '
            'HASAP_ALLOW_DESTRUCTIVE_WIPE=1 i eksplicitnu potvrdu.'
        )
    if not _wipe_environment_ok():
        raise PermissionDenied(
            'Wipe nije dozvoljen u ovom okruženju '
            '(zahteva DEBUG ili test runtime, SQLite, i nije production).'
        )


def _wipe_location_data(location):
    """Skloni zapise lokacije. Samo uz potpunu development/test zaštitu."""
    _assert_wipe_allowed()
    from django.db import models as dj_models

    def _force_delete(qs):
        return dj_models.QuerySet.delete(qs)

    CorrectiveAction.objects.filter(organization=location).unsafe_hard_delete()
    _force_delete(AlarmObservation.objects.filter(organization=location))
    _force_delete(AlarmEpisode.objects.filter(organization=location))
    TemperatureDutyObligation.objects.filter(organization=location).unsafe_hard_delete()
    _force_delete(TemperatureReading.objects.filter(organization=location))
    ColdSpotConfigurationEvent.objects.filter(organization=location).unsafe_hard_delete()
    _force_delete(ColdSpotThresholdAudit.objects.filter(organization=location))
    _force_delete(ColdSpot.objects.filter(organization=location))
    _force_delete(TaskMissedEvent.objects.filter(organization=location))
    _force_delete(TaskMissedHandling.objects.filter(organization=location))
    _force_delete(GoodsReceipt.objects.filter(organization=location))
    _force_delete(TaskOccurrence.objects.filter(organization=location))
    _force_delete(HygieneCheck.objects.filter(organization=location))
    _force_delete(OrganizationTask.objects.filter(organization=location))


def _company_users(company):
    user_ids = set(
        Membership.objects.filter(company=company).values_list('user_id', flat=True)
    )
    user_ids.update(
        User.objects.filter(organization__company=company).values_list('pk', flat=True)
    )
    return User.objects.filter(pk__in=user_ids).exclude(role=User.Role.PLATFORM_ADMIN)


@transaction.atomic
def delete_company(company):
    """ZASTARELO (B8B): hard-delete zabranjen. Koristi archive_company."""
    raise ValidationError(
        'Trajno brisanje firme je onemogućeno. Koristi arhiviranje firme/lokacija.'
    )


@transaction.atomic
def delete_location(location):
    """ZASTARELO (B8B): hard-delete zabranjen. Koristi archive_organization."""
    raise ValidationError(
        'Trajno brisanje lokacije je onemogućeno. Koristi arhiviranje objekta.'
    )


@transaction.atomic
def destructive_wipe_location_for_tests(location, *, confirm_slug=''):
    """Namenski test/dev wipe. Nije za view-ove."""
    _assert_wipe_allowed()
    if not location or (confirm_slug or '').strip() != (location.slug or ''):
        raise ValidationError('Potvrda slug-a lokacije nije tačna.')
    _wipe_location_data(location)
