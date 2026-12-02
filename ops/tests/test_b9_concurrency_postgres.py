"""B9: PostgreSQL concurrency za t1 Task Engine.

Izvršava se isključivo sa --settings=haccp.settings_postgres_test.
SQLite se preskače — nije zamena za row-level locking.
"""

from __future__ import annotations

import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal

from django.apps import apps
from django.db import connection
from django.test import TransactionTestCase

from accounts.models import User
from ops.models import (
    ColdSpot,
    ColdSpotConfigurationEvent,
    TaskOccurrence,
    TemperatureDutyObligation,
    TemperatureReading,
)
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.task_catalog import seed_task_catalog
from ops.task_scheduler import sync_organization_tasks, try_acquire_scheduler_lock
from ops.temperatures import seed_default_cold_spots, record_temperature, update_cold_spot_config
from ops.temperature_duty import (
    accept_obligation_evidence,
    close_temperature_duty_if_complete,
    ensure_temperature_duty_obligations,
    exempt_obligation,
)
from organizations.models import Industry, Organization

NOW = datetime(2026, 11, 18, 10, 0, tzinfo=BELGRADE)
TODAY = NOW.date()


def _is_postgres() -> bool:
    return connection.vendor == 'postgresql'


@unittest.skipUnless(_is_postgres(), 'B9 concurrency zahteva PostgreSQL')
class B9T1ConcurrencyPostgresTests(TransactionTestCase):
    def setUp(self):
        # TransactionTestCase flush briše data-migration seed; vrati katalog.
        seed_task_catalog(apps)
        self.industry, _ = Industry.objects.get_or_create(
            code='kafic',
            defaults={'name': 'Kafić'},
        )
        self.org = Organization.objects.create(
            name='B9 Conc Org',
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.owner = User.objects.create_user(
            username='b9-conc-owner',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
        )
        self.staff = User.objects.create_user(
            username='b9-conc-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=TODAY)
        seed_default_cold_spots(self.org)
        ensure_occurrences(self.org, today=TODAY)
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        self.spots = list(
            ColdSpot.objects.filter(organization=self.org, is_active=True).order_by('pk')
        )

    def test_backend_is_postgresql(self):
        self.assertEqual(connection.vendor, 'postgresql')

    def _parallel(self, fns, *, workers=4):
        """Pokreće fns u thread-ovima; uvek zatvara thread-local DB konekciju.

        Bez close() PostgreSQL backend ostaje idle posle smrti niti i
        destroy_test_db pada sa ObjectInUse na test_hasap_pg_concurrency.
        """
        errors = []

        def wrap(fn):
            def run():
                connection.close()
                try:
                    fn()
                except Exception as exc:  # noqa: BLE001 — sakupi sve za assert
                    errors.append(exc)
                finally:
                    connection.close()

            return run

        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(lambda f: wrap(f)(), fns))
        return errors

    def _run_threads(self, targets, *, join_timeout=30):
        """targets: list[(callable, args_tuple)]. Zatvara konekciju u finally."""
        errors = []

        def wrap(fn, args):
            def run():
                connection.close()
                try:
                    fn(*args)
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)
                finally:
                    connection.close()

            return run

        threads = [
            threading.Thread(target=wrap(fn, args))
            for fn, args in targets
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=join_timeout)
        still_alive = [t for t in threads if t.is_alive()]
        self.assertEqual(still_alive, [], 'Worker thread nije završio u roku')
        return errors

    def test_parallel_ensure_occurrences_no_duplicate_t1(self):
        def run():
            ensure_occurrences(self.org, today=TODAY)

        errors = self._parallel([run] * 8)
        self.assertEqual(errors, [])
        self.assertEqual(
            TaskOccurrence.objects.filter(
                organization=self.org,
                organization_task__definition__code='t1',
                period_start=TODAY,
            ).count(),
            1,
        )

    def test_parallel_ensure_obligations_no_duplicate(self):
        def run():
            ensure_temperature_duty_obligations(
                self.org, TODAY, today=TODAY, now=NOW,
            )

        errors = self._parallel([run] * 8)
        self.assertEqual(errors, [])
        self.assertEqual(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=TODAY,
            ).count(),
            len(self.spots),
        )

    def test_two_simultaneous_manual_readings_same_spot(self):
        spot = self.spots[0]
        barrier = threading.Barrier(2)
        readings = []

        def worker(value):
            barrier.wait(timeout=5)
            reading = record_temperature(
                self.org, self.staff, spot, value, when=NOW,
            )
            readings.append(reading.pk)

        errors = self._run_threads([
            (worker, ('4.0',)),
            (worker, ('4.5',)),
        ])
        self.assertEqual(errors, [])
        self.assertEqual(len(readings), 2)
        self.assertEqual(
            TemperatureReading.objects.filter(
                organization=self.org, cold_spot=spot, work_date=TODAY,
            ).count(),
            2,
        )
        row = TemperatureDutyObligation.objects.get(cold_spot=spot, work_date=TODAY)
        self.assertIsNotNone(row.satisfied_reading_id)
        self.assertIn(row.satisfied_reading_id, readings)

    def test_parallel_accept_keeps_first_evidence(self):
        spot = self.spots[0]
        r1 = record_temperature(self.org, self.staff, spot, '4.0', when=NOW)
        record_temperature(self.org, self.staff, spot, '4.2', when=NOW)
        from django.db import models as dj_models
        dj_models.QuerySet.update(
            TemperatureDutyObligation.objects.filter(cold_spot=spot, work_date=TODAY),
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
        row_id = TemperatureDutyObligation.objects.get(
            cold_spot=spot, work_date=TODAY,
        ).pk

        def run():
            row = TemperatureDutyObligation.objects.get(pk=row_id)
            accept_obligation_evidence(row, now=NOW, when=NOW)

        errors = self._parallel([run] * 6)
        self.assertEqual(errors, [])
        row = TemperatureDutyObligation.objects.get(pk=row_id)
        self.assertEqual(row.satisfied_reading_id, r1.pk)
        self.assertIsNotNone(row.accepted_at)

    def test_parallel_refresh_completion_idempotent_done(self):
        for spot in self.spots:
            record_temperature(self.org, self.staff, spot, '4.0', when=NOW)

        def run():
            close_temperature_duty_if_complete(self.org, self.staff, NOW, day=TODAY)

        errors = self._parallel([run] * 6)
        self.assertEqual(errors, [])
        occ = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task__definition__code='t1',
            period_start=TODAY,
        )
        self.assertEqual(occ.status, TaskOccurrence.Status.DONE)
        done_at = occ.done_at
        close_temperature_duty_if_complete(self.org, self.staff, NOW, day=TODAY)
        occ.refresh_from_db()
        self.assertEqual(occ.done_at, done_at)

    def test_measure_vs_exempt_race(self):
        spot = self.spots[-1]
        row = TemperatureDutyObligation.objects.get(cold_spot=spot, work_date=TODAY)
        barrier = threading.Barrier(2)
        outcomes = []

        def measure():
            barrier.wait(timeout=5)
            reading = record_temperature(self.org, self.staff, spot, '4.0', when=NOW)
            outcomes.append(('measure', reading.pk))

        def exempt():
            barrier.wait(timeout=5)
            try:
                exempt_obligation(row, self.owner, reason='temporarily_unused', when=NOW)
                outcomes.append(('exempt', True))
            except Exception as exc:  # noqa: BLE001
                outcomes.append(('exempt', type(exc).__name__))

        errors = self._run_threads([(measure, ()), (exempt, ())])
        self.assertEqual(errors, [])
        row.refresh_from_db()
        # Meranje ili izuzeće — ne oba kao konkurentni uspeh nad istim dokazom.
        if row.satisfied_reading_id:
            self.assertIsNone(row.exempted_at)
        else:
            self.assertIsNotNone(row.exempted_at)

    def test_parallel_scheduler_lock_single_winner(self):
        results = []
        barrier = threading.Barrier(2)

        def worker():
            barrier.wait(timeout=5)
            ok, holder = try_acquire_scheduler_lock(now=NOW, ttl_minutes=30)
            results.append((ok, holder))

        errors = self._run_threads([(worker, ()), (worker, ())])
        self.assertEqual(errors, [])
        wins = [r for r in results if r[0]]
        self.assertEqual(len(wins), 1)
        from ops.task_scheduler import release_scheduler_lock
        release_scheduler_lock(wins[0][1])

    def test_parallel_config_updates_audit_consistency(self):
        spot = self.spots[0]
        before_count = ColdSpotConfigurationEvent.objects.filter(cold_spot=spot).count()
        barrier = threading.Barrier(2)

        def worker(max_c, reason):
            barrier.wait(timeout=5)
            update_cold_spot_config(
                self.org,
                self.owner,
                spot,
                temp_min_c=Decimal('0.0'),
                temp_max_c=Decimal(max_c),
                reason=reason,
                when=NOW,
            )

        errors = self._run_threads([
            (worker, ('5.0', 'A')),
            (worker, ('6.0', 'B')),
        ])
        self.assertEqual(errors, [])
        spot.refresh_from_db()
        self.assertIn(spot.temp_max_c, {Decimal('5.0'), Decimal('6.0')})
        events = list(
            ColdSpotConfigurationEvent.objects.filter(
                cold_spot=spot,
                event_type=ColdSpotConfigurationEvent.EventType.UPDATED,
            ).order_by('pk')
        )
        self.assertGreaterEqual(len(events), 1)
        # Svaki event ima before/after par za promenjena polja.
        for ev in events[before_count:]:
            for pair in (ev.changes or {}).values():
                self.assertIn('previous', pair)
                self.assertIn('new', pair)

    def test_scheduler_and_request_sync_no_duplicate_obligations(self):
        def sched():
            sync_organization_tasks(self.org, as_of=TODAY, now=NOW)

        def request_driven():
            ensure_temperature_duty_obligations(
                self.org, TODAY, today=TODAY, now=NOW,
            )

        errors = self._parallel([sched, request_driven, sched, request_driven])
        self.assertEqual(errors, [])
        self.assertEqual(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=TODAY,
            ).count(),
            len(self.spots),
        )
