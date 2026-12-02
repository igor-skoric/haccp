"""B1: TemperatureDutyObligation snapshot lifecycle (bez dokaza / auto-DONE)."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from unittest import skipUnless
from unittest.mock import patch

from django.db import connection
from django.test import TestCase, TransactionTestCase

from accounts.models import User
from ops.models import ColdSpot, TaskOccurrence, TemperatureDutyObligation
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.temperature_duty import (
    TEMPERATURE_DUTY_SENSOR_EVIDENCE_WINDOW,
    ensure_temperature_duty_obligations,
    evidence_mode_for_spot,
    list_temperature_duty_obligations,
    sync_temperature_duty_obligation_for_spot,
)
from ops.temperatures import (
    create_measurement_position,
    ensure_cold_spots,
    seed_default_cold_spots,
)
from organizations.models import Industry, Organization
from organizations.rooms import ensure_room

NOW = datetime(2026, 11, 18, 13, 30, tzinfo=BELGRADE)
TODAY = NOW.date()
YESTERDAY = TODAY - timedelta(days=1)


class TemperatureDutyObligationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        self.org = Organization.objects.create(
            name='Duty Snapshot A',
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.other = Organization.objects.create(
            name='Duty Snapshot B',
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.owner = User.objects.create_user(
            username='duty-snap-owner',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
        )
        self.other_owner = User.objects.create_user(
            username='duty-snap-other',
            password='test-pass',
            organization=self.other,
            role=User.Role.OWNER,
        )
        assign_organization_tasks(self.org, on_date=TODAY)
        assign_organization_tasks(self.other, on_date=TODAY)
        # Ne pozivaj ensure_cold_spots ovde — eksplicitno kontrolišemo seed u testovima.

    def at(self, when=NOW):
        return patch('django.utils.timezone.now', return_value=when)

    def ensure(self, org=None, work_date=TODAY, when=NOW):
        with self.at(when):
            return ensure_temperature_duty_obligations(
                org or self.org,
                work_date,
                today=when.date(),
                now=when,
            )

    def t1(self, org=None, day=TODAY):
        return TaskOccurrence.objects.get(
            organization=org or self.org,
            organization_task__definition__code='t1',
            period_start=day,
        )

    def make_spots(self, org, n, *, monitoring=False):
        room = ensure_room(org, 'Test sala')
        spots = []
        for i in range(n):
            spot = ColdSpot.objects.create(
                organization=org,
                room=room,
                group_name=room.name,
                label=f'Pozicija {i + 1}',
                sort_order=(i + 1) * 10,
                is_active=True,
                monitoring_enabled=monitoring,
            )
            spots.append(spot)
        return spots

    def test_central_sensor_window_constant(self):
        self.assertEqual(TEMPERATURE_DUTY_SENSOR_EVIDENCE_WINDOW, timedelta(minutes=30))

    def test_snapshot_zero_spots_stays_empty(self):
        ensure_occurrences(self.org, today=TODAY)
        rows = self.ensure()
        self.assertEqual(rows, [])
        self.assertEqual(list_temperature_duty_obligations(self.org, TODAY), [])
        # B6.1: 0 aktivnih pozicija → CANCELLED N/A (nije OPEN actionable).
        t1 = self.t1()
        self.assertEqual(t1.status, TaskOccurrence.Status.CANCELLED)
        self.assertEqual(t1.result, TaskOccurrence.Result.NOT_APPLICABLE)

    def test_snapshot_one_and_five_spots(self):
        self.make_spots(self.org, 1)
        rows = self.ensure()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].evidence_mode, TemperatureDutyObligation.EvidenceMode.MANUAL)

        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        ColdSpot.objects.filter(organization=self.org).delete()
        self.make_spots(self.org, 5)
        rows = self.ensure()
        self.assertEqual(len(rows), 5)

    def test_deactivation_keeps_obligation(self):
        spots = self.make_spots(self.org, 2)
        self.ensure()
        spots[1].is_active = False
        spots[1].save(update_fields=['is_active'])
        sync_temperature_duty_obligation_for_spot(self.org, spots[1], today=TODAY, now=NOW)
        rows = self.ensure()
        self.assertEqual(len(rows), 2)
        self.assertTrue(
            TemperatureDutyObligation.objects.filter(
                organization=self.org,
                work_date=TODAY,
                cold_spot=spots[1],
            ).exists()
        )

    def test_reactivation_of_included_spot_is_noop(self):
        spots = self.make_spots(self.org, 1)
        first = self.ensure()
        included_at = first[0].included_at
        mode = first[0].evidence_mode
        spots[0].is_active = False
        spots[0].save(update_fields=['is_active'])
        spots[0].is_active = True
        spots[0].monitoring_enabled = True
        spots[0].save(update_fields=['is_active', 'monitoring_enabled'])
        later = NOW + timedelta(hours=1)
        rows = self.ensure(when=later)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].included_at, included_at)
        self.assertEqual(rows[0].evidence_mode, mode)
        self.assertEqual(mode, TemperatureDutyObligation.EvidenceMode.MANUAL)

    def test_new_spot_while_open_adds_obligation(self):
        self.make_spots(self.org, 1)
        self.ensure()
        ensure_occurrences(self.org, today=TODAY)
        self.assertEqual(self.t1().status, TaskOccurrence.Status.OPEN)
        room = ensure_room(self.org, 'Test sala')
        with self.at(NOW):
            with patch('ops.temperature_duty.task_clock_date', return_value=TODAY):
                extra = create_measurement_position(
                    self.org,
                    self.owner,
                    'Nova tokom dana',
                    room=room,
                )
        rows = list_temperature_duty_obligations(self.org, TODAY)
        self.assertEqual(len(rows), 2)
        self.assertTrue(any(row.cold_spot_id == extra.pk for row in rows))

    def test_new_spot_after_done_does_not_add_today(self):
        spots = self.make_spots(self.org, 1)
        ensure_occurrences(self.org, today=TODAY)
        self.ensure()
        occurrence = self.t1()
        occurrence.status = TaskOccurrence.Status.DONE
        occurrence.done_by = self.owner
        occurrence.done_at = NOW
        occurrence.save(update_fields=['status', 'done_by', 'done_at'])
        room = ensure_room(self.org, 'Test sala')
        extra = ColdSpot.objects.create(
            organization=self.org,
            room=room,
            group_name=room.name,
            label='Posle DONE',
            sort_order=99,
            is_active=True,
        )
        sync_temperature_duty_obligation_for_spot(self.org, extra, today=TODAY, now=NOW)
        rows = self.ensure()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].cold_spot_id, spots[0].pk)

        # Naredni dan prima novu poziciju.
        tomorrow = TODAY + timedelta(days=1)
        tomorrow_at = NOW + timedelta(days=1)
        self.org.tasks_started_on = TODAY
        next_rows = ensure_temperature_duty_obligations(
            self.org,
            tomorrow,
            today=tomorrow,
            now=tomorrow_at,
        )
        self.assertEqual(len(next_rows), 2)

    def test_evidence_mode_frozen_at_include(self):
        spots = self.make_spots(self.org, 1, monitoring=True)
        self.assertEqual(evidence_mode_for_spot(spots[0]), 'sensor')
        rows = self.ensure()
        self.assertEqual(rows[0].evidence_mode, TemperatureDutyObligation.EvidenceMode.SENSOR)
        spots[0].monitoring_enabled = False
        spots[0].save(update_fields=['monitoring_enabled'])
        rows = self.ensure()
        self.assertEqual(rows[0].evidence_mode, TemperatureDutyObligation.EvidenceMode.SENSOR)

    def test_tenant_isolation(self):
        self.make_spots(self.org, 2)
        self.make_spots(self.other, 3)
        ensure_occurrences(self.org, today=TODAY)
        ensure_occurrences(self.other, today=TODAY)
        a = self.ensure(self.org)
        b = self.ensure(self.other)
        self.assertEqual(len(a), 2)
        self.assertEqual(len(b), 3)
        self.assertTrue(all(row.organization_id == self.org.pk for row in a))
        self.assertTrue(all(row.organization_id == self.other.pk for row in b))

    def test_duplicate_ensure_is_idempotent(self):
        self.make_spots(self.org, 3)
        first = self.ensure()
        second = self.ensure()
        self.assertEqual(len(first), 3)
        self.assertEqual(len(second), 3)
        self.assertEqual(
            TemperatureDutyObligation.objects.filter(organization=self.org, work_date=TODAY).count(),
            3,
        )
        self.assertEqual(
            {row.pk for row in first},
            {row.pk for row in second},
        )

    def test_previous_day_empty_not_backfilled_from_today_config(self):
        self.make_spots(self.org, 2)
        # Jučerašnji dan bez snimka — ne izmišljati iz današnjih spotova.
        past_rows = ensure_temperature_duty_obligations(
            self.org,
            YESTERDAY,
            today=TODAY,
            now=NOW,
        )
        self.assertEqual(past_rows, [])
        today_rows = self.ensure()
        self.assertEqual(len(today_rows), 2)
        self.assertEqual(
            TemperatureDutyObligation.objects.filter(
                organization=self.org,
                work_date=YESTERDAY,
            ).count(),
            0,
        )

    def test_midnight_boundary_starts_new_day_snapshot(self):
        self.make_spots(self.org, 2)
        self.ensure(when=NOW)
        next_midnight = datetime(2026, 11, 19, 0, 5, tzinfo=BELGRADE)
        next_day = next_midnight.date()
        rows = ensure_temperature_duty_obligations(
            self.org,
            next_day,
            today=next_day,
            now=next_midnight,
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            TemperatureDutyObligation.objects.filter(organization=self.org, work_date=TODAY).count(),
            2,
        )
        self.assertEqual(
            TemperatureDutyObligation.objects.filter(organization=self.org, work_date=next_day).count(),
            2,
        )

    def test_historical_done_obligations_untouched(self):
        spots = self.make_spots(self.org, 1)
        ensure_occurrences(self.org, today=TODAY)
        self.ensure()
        occurrence = self.t1()
        occurrence.status = TaskOccurrence.Status.DONE
        occurrence.done_by = self.owner
        occurrence.done_at = NOW
        occurrence.save(update_fields=['status', 'done_by', 'done_at'])
        before = list_temperature_duty_obligations(self.org, TODAY)
        # Novi spot + ensure ne sme menjati postojeći DONE snapshot.
        room = ensure_room(self.org, 'Test sala')
        ColdSpot.objects.create(
            organization=self.org,
            room=room,
            group_name=room.name,
            label='Kasni spot',
            sort_order=50,
            is_active=True,
        )
        after = self.ensure()
        self.assertEqual([row.pk for row in before], [row.pk for row in after])
        self.assertEqual(after[0].cold_spot_id, spots[0].pk)

    def test_ensure_cold_spots_does_not_seed(self):
        ensure_occurrences(self.org, today=TODAY)
        with self.at(NOW):
            with patch('ops.temperatures.timezone.now', return_value=NOW):
                with patch('ops.temperature_duty.timezone.now', return_value=NOW):
                    spots = ensure_cold_spots(self.org)
        self.assertEqual(spots, [])
        self.assertEqual(list_temperature_duty_obligations(self.org, TODAY), [])

    def test_seed_default_cold_spots_seeds_obligations(self):
        ensure_occurrences(self.org, today=TODAY)
        with self.at(NOW):
            with patch('ops.temperatures.timezone.now', return_value=NOW):
                with patch('ops.temperature_duty.timezone.now', return_value=NOW):
                    spots = seed_default_cold_spots(self.org)
        self.assertEqual(len(spots), 4)
        rows = list_temperature_duty_obligations(self.org, TODAY)
        self.assertEqual(len(rows), 4)


@skipUnless(connection.vendor == 'postgresql', 'Paralelni ensure zahteva PostgreSQL')
class TemperatureDutyObligationConcurrencyTests(TransactionTestCase):
    def setUp(self):
        industry, _ = Industry.objects.get_or_create(
            code='kafic',
            defaults={'name': 'Kafić'},
        )
        self.org = Organization.objects.create(
            name='Duty Race Org',
            industry=industry,
            tasks_started_on=TODAY,
        )
        assign_organization_tasks(self.org, on_date=TODAY)
        room = ensure_room(self.org, 'Race')
        for i in range(3):
            ColdSpot.objects.create(
                organization=self.org,
                room=room,
                group_name=room.name,
                label=f'Race {i}',
                sort_order=i,
                is_active=True,
            )

    def test_parallel_ensure_does_not_duplicate(self):
        def run():
            connection.close()
            try:
                ensure_temperature_duty_obligations(
                    self.org,
                    TODAY,
                    today=TODAY,
                    now=NOW,
                )
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: run(), range(8)))

        self.assertEqual(
            TemperatureDutyObligation.objects.filter(
                organization=self.org,
                work_date=TODAY,
            ).count(),
            3,
        )
