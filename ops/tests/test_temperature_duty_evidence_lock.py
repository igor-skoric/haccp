"""B5: trajni / nepromenljivi dokaz TemperatureDutyObligation."""

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from unittest import skipUnless

from django.core.exceptions import ValidationError
from django.db import connection
from django.db.models.deletion import ProtectedError
from django.test import TestCase, TransactionTestCase

from accounts.models import User
from ops.models import ColdSpot, TaskOccurrence, TemperatureDutyObligation, TemperatureReading
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.temperature_duty import (
    accept_obligation_evidence,
    close_temperature_duty_if_complete,
    ensure_temperature_duty_obligations,
    find_obligation_evidence,
    temperature_duty_progress,
)
from ops.temperatures import seed_default_cold_spots, record_temperature
from organizations.models import Industry, Organization

NOW = datetime(2026, 11, 18, 13, 30, tzinfo=BELGRADE)
TODAY = NOW.date()
DUE = datetime(2026, 11, 18, 10, 0, tzinfo=BELGRADE)
EARLY = datetime(2026, 11, 18, 9, 15, tzinfo=BELGRADE)


class TemperatureDutyEvidenceLockTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        self.org = Organization.objects.create(
            name='Lock Evidence Org',
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.other = Organization.objects.create(
            name='Other Lock Org',
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.staff = User.objects.create_user(
            username='lock-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        self.other_staff = User.objects.create_user(
            username='lock-other',
            password='test-pass',
            organization=self.other,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=TODAY)
        assign_organization_tasks(self.other, on_date=TODAY)
        with patch('django.utils.timezone.now', return_value=NOW):
            seed_default_cold_spots(self.org)
            seed_default_cold_spots(self.other)
        ensure_occurrences(self.org, today=TODAY)
        ensure_occurrences(self.other, today=TODAY)
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)

    def spots(self):
        return list(
            ColdSpot.objects.filter(organization=self.org, is_active=True)
            .order_by('sort_order', 'pk')
        )

    def occurrence(self):
        return TaskOccurrence.objects.get(
            organization=self.org,
            organization_task__definition__code='t1',
            period_start=TODAY,
        )

    def test_first_manual_evidence_is_locked(self):
        spot = self.spots()[0]
        reading = record_temperature(self.org, self.staff, spot, '5.2', when=EARLY)
        row = TemperatureDutyObligation.objects.get(cold_spot=spot, work_date=TODAY)
        self.assertEqual(row.satisfied_reading_id, reading.pk)
        self.assertEqual(row.evidence_kind, 'manual')
        self.assertEqual(row.evidence_value_c, Decimal('5.2'))
        self.assertIsNotNone(row.accepted_at)

    def test_first_evidence_stable_after_later_readings(self):
        spot = self.spots()[0]
        first = record_temperature(self.org, self.staff, spot, '5.2', when=EARLY)
        record_temperature(self.org, self.staff, spot, '11.0', when=NOW)
        record_temperature(
            self.org, self.staff, spot, '4.8', when=NOW + timedelta(minutes=30),
        )
        row = TemperatureDutyObligation.objects.get(cold_spot=spot, work_date=TODAY)
        self.assertEqual(row.satisfied_reading_id, first.pk)
        self.assertEqual(row.evidence_value_c, Decimal('5.2'))
        progress_item = next(
            i for i in temperature_duty_progress(self.org, TODAY, now=NOW, ensure=False)['items']
            if i['cold_spot_id'] == spot.pk
        )
        self.assertEqual(progress_item['value_c'], Decimal('5.2'))
        self.assertTrue(progress_item['evidence_locked'])

    def test_oor_counts_as_locked_evidence(self):
        spot = self.spots()[0]
        reading = record_temperature(self.org, self.staff, spot, '12.0', when=EARLY)
        row = TemperatureDutyObligation.objects.get(cold_spot=spot, work_date=TODAY)
        self.assertEqual(row.satisfied_reading_id, reading.pk)
        self.assertTrue(row.evidence_is_oor)

    def test_sensor_and_backup_kinds(self):
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        for spot in self.spots():
            spot.monitoring_enabled = True
            spot.save(update_fields=['monitoring_enabled'])
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        spots = self.spots()
        in_window = DUE - timedelta(minutes=5)
        sensor = record_temperature(
            self.org, self.staff, spots[0], '4.0',
            when=in_window, source=TemperatureReading.Source.SENSOR, measured_at=in_window,
        )
        row0 = TemperatureDutyObligation.objects.get(cold_spot=spots[0], work_date=TODAY)
        self.assertEqual(row0.evidence_kind, 'sensor')
        self.assertEqual(row0.satisfied_reading_id, sensor.pk)
        from ops.temperature_duty import _period_end_at
        self.assertEqual(row0.evidence_window_end, _period_end_at(TODAY))

        backup = record_temperature(
            self.org, self.staff, spots[1], '4.0',
            when=NOW, manual_context='power_outage',
        )
        row1 = TemperatureDutyObligation.objects.get(cold_spot=spots[1], work_date=TODAY)
        self.assertEqual(row1.evidence_kind, 'backup_manual')
        self.assertEqual(row1.satisfied_reading_id, backup.pk)

    def test_done_requires_locked_evidence_and_is_idempotent(self):
        for spot in self.spots():
            record_temperature(self.org, self.staff, spot, '4.0', when=EARLY)
        occ = self.occurrence()
        self.assertEqual(occ.status, TaskOccurrence.Status.DONE)
        done_at = occ.done_at
        self.assertTrue(
            all(
                row.satisfied_reading_id
                for row in TemperatureDutyObligation.objects.filter(
                    organization=self.org, work_date=TODAY,
                )
            )
        )
        close_temperature_duty_if_complete(self.org, self.staff, NOW, day=TODAY)
        occ.refresh_from_db()
        self.assertEqual(occ.done_at, done_at)

    def test_new_measurement_after_done_does_not_replace_evidence(self):
        for spot in self.spots():
            record_temperature(self.org, self.staff, spot, '4.0', when=EARLY)
        first_ids = {
            row.cold_spot_id: row.satisfied_reading_id
            for row in TemperatureDutyObligation.objects.filter(organization=self.org)
        }
        record_temperature(self.org, self.staff, self.spots()[0], '9.0', when=NOW)
        for row in TemperatureDutyObligation.objects.filter(organization=self.org):
            self.assertEqual(row.satisfied_reading_id, first_ids[row.cold_spot_id])

    def test_monitoring_and_limits_change_do_not_unlock(self):
        spot = self.spots()[0]
        record_temperature(self.org, self.staff, spot, '4.0', when=EARLY)
        row = TemperatureDutyObligation.objects.get(cold_spot=spot, work_date=TODAY)
        reading_id = row.satisfied_reading_id
        spot.monitoring_enabled = True
        spot.temp_min_c = Decimal('0.0')
        spot.temp_max_c = Decimal('2.0')
        spot.save()
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        row.refresh_from_db()
        self.assertEqual(row.satisfied_reading_id, reading_id)
        self.assertEqual(row.evidence_mode, 'manual')
        self.assertEqual(row.evidence_min_c, Decimal('2.0'))  # snimak sa reading-a

    def test_cannot_edit_or_delete_locked_reading(self):
        spot = self.spots()[0]
        reading = record_temperature(self.org, self.staff, spot, '4.0', when=EARLY)
        reading.value_c = Decimal('9.0')
        with self.assertRaises(ValidationError):
            reading.save()
        with self.assertRaises(ValidationError):
            reading.delete()

    def test_missed_stays_missed_and_legacy_unlocked_compatible(self):
        occ = self.occurrence()
        occ.status = TaskOccurrence.Status.MISSED
        occ.save(update_fields=['status'])
        for spot in self.spots():
            record_temperature(self.org, self.staff, spot, '4.0', when=EARLY)
        occ.refresh_from_db()
        self.assertEqual(occ.status, TaskOccurrence.Status.MISSED)
        # Nasleđena obaveza bez FK: prezentacija ne pada.
        row = TemperatureDutyObligation.objects.filter(organization=self.org).first()
        # Test setup: namerno skinuti lock (zaobilazi ORM zaštitu).
        from django.db import models as dj_models
        dj_models.QuerySet.update(
            TemperatureDutyObligation.objects.filter(pk=row.pk),
            satisfied_reading=None,
            evidence_kind='',
            accepted_at=None,
            evidence_value_c=None,
            evidence_recorded_at=None,
            evidence_measured_at=None,
            evidence_manual_context='',
            evidence_window_start=None,
            evidence_window_end=None,
            evidence_min_c=None,
            evidence_max_c=None,
            evidence_is_oor=None,
        )
        row.refresh_from_db()
        found = find_obligation_evidence(row, now=NOW)
        self.assertIsNotNone(found)
        self.assertFalse(found.get('locked'))

    def test_tenant_isolation(self):
        for spot in self.spots():
            record_temperature(self.org, self.staff, spot, '4.0', when=EARLY)
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.DONE)
        other_occ = TaskOccurrence.objects.get(
            organization=self.other,
            organization_task__definition__code='t1',
            period_start=TODAY,
        )
        self.assertEqual(other_occ.status, TaskOccurrence.Status.OPEN)

    def test_accept_is_idempotent(self):
        spot = self.spots()[0]
        reading = record_temperature(self.org, self.staff, spot, '4.0', when=EARLY)
        row = TemperatureDutyObligation.objects.get(cold_spot=spot, work_date=TODAY)
        self.assertTrue(accept_obligation_evidence(row, now=NOW, when=NOW))
        self.assertTrue(accept_obligation_evidence(row, now=NOW, when=NOW + timedelta(hours=1)))
        row.refresh_from_db()
        self.assertEqual(row.satisfied_reading_id, reading.pk)
        self.assertEqual(row.accepted_at, EARLY)  # close/accept from record_temperature when=EARLY


@skipUnless(connection.vendor == 'postgresql', 'Paralelni accept zahteva PostgreSQL')
class TemperatureDutyEvidenceLockConcurrencyTests(TransactionTestCase):
    def setUp(self):
        industry, _ = Industry.objects.get_or_create(
            code='kafic',
            defaults={'name': 'Kafić'},
        )
        self.org = Organization.objects.create(
            name='Lock Race Org',
            industry=industry,
            tasks_started_on=TODAY,
        )
        self.staff = User.objects.create_user(
            username='lock-race',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=TODAY)
        seed_default_cold_spots(self.org)
        ensure_occurrences(self.org, today=TODAY)
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)

    def test_parallel_accept_keeps_single_evidence(self):
        from concurrent.futures import ThreadPoolExecutor

        spot = ColdSpot.objects.filter(organization=self.org, is_active=True).first()
        reading = record_temperature(self.org, self.staff, spot, '4.0', when=EARLY)
        from django.db import models as dj_models
        dj_models.QuerySet.update(
            TemperatureDutyObligation.objects.filter(organization=self.org),
            satisfied_reading=None,
            evidence_kind='',
            accepted_at=None,
            evidence_value_c=None,
            evidence_recorded_at=None,
            evidence_measured_at=None,
            evidence_manual_context='',
            evidence_window_start=None,
            evidence_window_end=None,
            evidence_min_c=None,
            evidence_max_c=None,
            evidence_is_oor=None,
        )
        row_id = TemperatureDutyObligation.objects.get(cold_spot=spot, work_date=TODAY).pk

        def run():
            connection.close()
            try:
                row = TemperatureDutyObligation.objects.get(pk=row_id)
                accept_obligation_evidence(row, now=NOW, when=NOW)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: run(), range(8)))

        row = TemperatureDutyObligation.objects.get(pk=row_id)
        self.assertEqual(row.satisfied_reading_id, reading.pk)
