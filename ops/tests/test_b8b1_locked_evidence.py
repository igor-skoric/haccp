"""B8B.1: ORM zaštita zaključanih TemperatureReading i TemperatureDutyObligation."""

from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

from django.contrib.admin.sites import AdminSite
from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase

from accounts.models import User
from ops.admin import TemperatureReadingAdmin
from ops.models import TemperatureDutyObligation, TemperatureReading
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.temperatures import seed_default_cold_spots, record_temperature
from organizations.models import Industry, Organization

NOW = datetime(2026, 11, 18, 13, 0, tzinfo=BELGRADE)
TODAY = NOW.date()


class B8B1LockedEvidenceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        self.org = Organization.objects.create(
            name='B8B1 Lock Org',
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.owner = User.objects.create_user(
            username='b8b1-lock-owner',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
        )
        assign_organization_tasks(self.org, on_date=TODAY)
        with patch('django.utils.timezone.now', return_value=NOW):
            seed_default_cold_spots(self.org)
        ensure_occurrences(self.org, today=TODAY)
        for spot in self.org.cold_spots.filter(is_active=True):
            record_temperature(self.org, self.owner, spot, '4.0', when=NOW)
        self.obl = TemperatureDutyObligation.objects.filter(
            organization=self.org, satisfied_reading__isnull=False,
        ).first()
        self.assertIsNotNone(self.obl)
        self.reading = self.obl.satisfied_reading

    def test_save_blocked(self):
        self.reading.value_c = Decimal('99.0')
        with self.assertRaises(ValidationError):
            self.reading.save()

    def test_queryset_update_blocked(self):
        with self.assertRaises(ValidationError):
            TemperatureReading.objects.filter(pk=self.reading.pk).update(
                value_c=Decimal('99.0'),
            )

    def test_bulk_update_blocked(self):
        self.reading.value_c = Decimal('99.0')
        with self.assertRaises(ValidationError):
            TemperatureReading.objects.bulk_update([self.reading], ['value_c'])
        self.reading.refresh_from_db()
        self.assertEqual(self.reading.value_c, Decimal('4.0'))

    def test_model_delete_blocked(self):
        with self.assertRaises(ValidationError):
            self.reading.delete()

    def test_queryset_delete_blocked(self):
        with self.assertRaises(ValidationError):
            TemperatureReading.objects.filter(pk=self.reading.pk).delete()

    def test_admin_delete_permission_denied_for_locked(self):
        admin = TemperatureReadingAdmin(TemperatureReading, AdminSite())
        request = RequestFactory().get('/')
        request.user = self.owner
        self.assertFalse(admin.has_delete_permission(request, self.reading))

    def test_obligation_evidence_update_blocked(self):
        with self.assertRaises(ValidationError):
            TemperatureDutyObligation.objects.filter(pk=self.obl.pk).update(
                evidence_value_c=Decimal('1.0'),
            )

    def test_obligation_bulk_update_blocked(self):
        self.obl.evidence_value_c = Decimal('1.0')
        with self.assertRaises(ValidationError):
            TemperatureDutyObligation.objects.bulk_update(
                [self.obl], ['evidence_value_c'],
            )

    def test_obligation_delete_blocked(self):
        with self.assertRaises(ValidationError):
            self.obl.delete()
        with self.assertRaises(ValidationError):
            TemperatureDutyObligation.objects.filter(pk=self.obl.pk).delete()

    def test_unlocked_reading_still_updatable(self):
        unlocked = TemperatureReading.objects.create(
            organization=self.org,
            cold_spot=self.reading.cold_spot,
            work_date=TODAY,
            value_c=Decimal('5.0'),
            min_c=Decimal('2.0'),
            max_c=Decimal('8.0'),
            is_within_limits=True,
            source=TemperatureReading.Source.MANUAL,
            recorded_at=NOW,
            recorded_by=self.owner,
        )
        TemperatureReading.objects.filter(pk=unlocked.pk).update(value_c=Decimal('5.5'))
        unlocked.refresh_from_db()
        self.assertEqual(unlocked.value_c, Decimal('5.5'))
        unlocked.value_c = Decimal('6.0')
        TemperatureReading.objects.bulk_update([unlocked], ['value_c'])
        unlocked.refresh_from_db()
        self.assertEqual(unlocked.value_c, Decimal('6.0'))
