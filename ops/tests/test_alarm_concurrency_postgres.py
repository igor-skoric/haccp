"""PostgreSQL concurrency za AlarmObservation / AlarmEpisode.

Izvršava se samo na django.db.backends.postgresql.
SQLite rezultati se NE koriste kao dokaz zaključavanja.

Svaki worker zatvara/otvara sopstvenu DB konekciju.
Sinhronizovani start (Barrier) + hard timeout na join.
"""

from __future__ import annotations

import threading
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db import connection
from django.test import TransactionTestCase

from accounts.models import User
from ops.alarm_episodes import (
    ObservationInput,
    acknowledge_alarm,
    process_observations,
    record_alarm_reaction,
)
from ops.models import (
    AlarmEpisode,
    AlarmEpisodeReaction,
    AlarmObservation,
    ColdSpot,
    MeasurementParameter,
)
from ops.temperatures import seed_default_cold_spots, update_cold_spot_config
from organizations.models import Industry, Organization, OrganizationSettings

BELGRADE = ZoneInfo('Europe/Belgrade')


def _is_postgres() -> bool:
    return connection.vendor == 'postgresql'


@unittest.skipUnless(
    _is_postgres(),
    'SQLite ne garantuje row-level locking; konkurentnost se meri na PostgreSQL.',
)
class AlarmConcurrencyPostgresTests(TransactionTestCase):
    """Paralelni workeri — isključivo PostgreSQL test baza."""

    def setUp(self):
        industry, _ = Industry.objects.get_or_create(
            code='alarm-conc', defaults={'name': 'Alarm Conc'},
        )
        self.org = Organization.objects.create(name='Conc Org', industry=industry)
        OrganizationSettings.objects.create(
            organization=self.org,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        self.owner = User.objects.create_user(
            username=f'conc-owner-{self.org.pk}',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
        )
        self.staff = User.objects.create_user(
            username=f'conc-staff-{self.org.pk}',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        seed_default_cold_spots(self.org)
        spots = list(ColdSpot.objects.filter(organization=self.org).order_by('pk'))
        self.assertGreaterEqual(len(spots), 2, 'Potrebne najmanje 2 ColdSpot pozicije')
        self.spot = spots[0]
        self.spot_b = spots[1]
        for spot in (self.spot, self.spot_b):
            update_cold_spot_config(
                self.org, self.owner, spot,
                alarm_tolerance_minutes=10,
                recovery_good_readings=2,
                monitoring_enabled=False,
                reason='test',
            )
        self.t0 = datetime(2026, 11, 17, 9, 0, tzinfo=BELGRADE)

    def obs(self, spot, value, minutes, *, external_id='', parameter=None, t0=None,
            min_limit=None, max_limit=None):
        return ObservationInput(
            cold_spot=spot,
            value=Decimal(str(value)),
            measured_at=(t0 or self.t0) + timedelta(minutes=minutes),
            parameter=parameter or MeasurementParameter.TEMPERATURE,
            external_measurement_id=external_id,
            min_limit=min_limit,
            max_limit=max_limit,
        )

    def _run_parallel(self, jobs, *, barrier_timeout=5, join_timeout=30):
        """jobs: list[callable]. Svaki dobija sopstvenu DB konekciju."""
        errors = []
        barrier = threading.Barrier(len(jobs))

        def wrap(fn):
            def run():
                connection.close()
                try:
                    barrier.wait(timeout=barrier_timeout)
                    fn()
                except Exception as exc:  # noqa: BLE001 — sakupljamo za assert
                    errors.append(exc)
                finally:
                    connection.close()

            return run

        threads = [threading.Thread(target=wrap(fn)) for fn in jobs]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=join_timeout)
        still_alive = [t for t in threads if t.is_alive()]
        self.assertEqual(still_alive, [], 'Worker thread nije završio u roku (mogući deadlock)')
        return errors

    def test_backend_is_postgresql(self):
        self.assertEqual(connection.vendor, 'postgresql')
        with connection.cursor() as cursor:
            cursor.execute('SHOW server_version')
            version = cursor.fetchone()[0]
        self.assertTrue(version)

    def test_two_different_readings_same_spot_parameter(self):
        errors = self._run_parallel([
            lambda: process_observations(self.org, [
                self.obs(self.spot, 12, 0, external_id='diff-a'),
            ]),
            lambda: process_observations(self.org, [
                self.obs(self.spot, 13, 10, external_id='diff-b'),
            ]),
        ])
        self.assertEqual(errors, [])
        self.assertEqual(AlarmObservation.objects.filter(organization=self.org).count(), 2)
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.org, cold_spot=self.spot,
                parameter=MeasurementParameter.TEMPERATURE,
            ).count(),
            1,
        )
        ep = AlarmEpisode.objects.get(organization=self.org, cold_spot=self.spot)
        self.assertEqual(ep.violating_reading_count, 2)
        self.assertIsNotNone(ep.triggered_at)

    def test_same_external_measurement_id_concurrent(self):
        errors = self._run_parallel([
            lambda: process_observations(self.org, [
                self.obs(self.spot, 12, 0, external_id='same-ext'),
            ]),
            lambda: process_observations(self.org, [
                self.obs(self.spot, 12, 0, external_id='same-ext'),
            ]),
        ])
        self.assertEqual(errors, [])
        self.assertEqual(
            AlarmObservation.objects.filter(
                organization=self.org, external_measurement_id='same-ext',
            ).count(),
            1,
        )
        self.assertEqual(
            AlarmEpisode.objects.filter(organization=self.org, cold_spot=self.spot).count(),
            1,
        )
        ep = AlarmEpisode.objects.get(organization=self.org, cold_spot=self.spot)
        self.assertEqual(ep.violating_reading_count, 1)

    def test_duplicate_and_new_reading_concurrent(self):
        process_observations(self.org, [
            self.obs(self.spot, 12, 0, external_id='dup-seed'),
        ])
        errors = self._run_parallel([
            lambda: process_observations(self.org, [
                self.obs(self.spot, 12, 0, external_id='dup-seed'),
            ]),
            lambda: process_observations(self.org, [
                self.obs(self.spot, 13, 10, external_id='dup-new'),
            ]),
        ])
        self.assertEqual(errors, [])
        self.assertEqual(AlarmObservation.objects.filter(organization=self.org).count(), 2)
        self.assertEqual(
            AlarmObservation.objects.filter(external_measurement_id='dup-seed').count(),
            1,
        )
        ep = AlarmEpisode.objects.get(organization=self.org, cold_spot=self.spot)
        self.assertEqual(ep.violating_reading_count, 2)

    def test_late_and_new_reading_concurrent(self):
        process_observations(self.org, [
            self.obs(self.spot, 12, 0, external_id='late-seed-a'),
            self.obs(self.spot, 13, 10, external_id='late-seed-b'),
        ])
        ep = AlarmEpisode.objects.get(organization=self.org, cold_spot=self.spot)
        episode_id = ep.pk
        when = self.t0 + timedelta(minutes=15)
        acknowledge_alarm(self.org, self.staff, ep, when=when)
        r1 = record_alarm_reaction(
            self.org, self.staff, ep, 'Conc reaction',
            when=self.t0 + timedelta(minutes=16),
        )
        reaction_id = r1.pk

        errors = self._run_parallel([
            lambda: process_observations(self.org, [
                self.obs(self.spot, 11, 5, external_id='late-mid'),
            ]),
            lambda: process_observations(self.org, [
                self.obs(self.spot, 14, 20, external_id='late-new'),
            ]),
        ])
        self.assertEqual(errors, [])
        self.assertEqual(
            AlarmObservation.objects.filter(organization=self.org).count(),
            4,
        )
        self.assertTrue(AlarmEpisode.objects.filter(pk=episode_id).exists())
        ep = AlarmEpisode.objects.get(pk=episode_id)
        self.assertIsNone(ep.recovered_at)
        self.assertEqual(ep.acknowledged_by_id, self.staff.pk)
        self.assertEqual(ep.acknowledged_at, when)
        self.assertTrue(AlarmEpisodeReaction.objects.filter(pk=reaction_id).exists())
        self.assertEqual(
            AlarmEpisodeReaction.objects.get(pk=reaction_id).episode_id,
            episode_id,
        )
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.org, cold_spot=self.spot,
                parameter=MeasurementParameter.TEMPERATURE,
            ).count(),
            1,
        )
        self.assertEqual(ep.violating_reading_count, 4)

    def test_two_parameters_same_spot_concurrent(self):
        errors = self._run_parallel([
            lambda: process_observations(self.org, [
                self.obs(self.spot, 12, 0, external_id='param-temp'),
                self.obs(self.spot, 13, 10, external_id='param-temp-2'),
            ]),
            lambda: process_observations(self.org, [
                self.obs(
                    self.spot, 90, 0, external_id='param-hum',
                    parameter=MeasurementParameter.HUMIDITY,
                    min_limit=Decimal('30'), max_limit=Decimal('60'),
                ),
                self.obs(
                    self.spot, 91, 10, external_id='param-hum-2',
                    parameter=MeasurementParameter.HUMIDITY,
                    min_limit=Decimal('30'), max_limit=Decimal('60'),
                ),
            ]),
        ])
        self.assertEqual(errors, [])
        self.assertEqual(AlarmObservation.objects.filter(organization=self.org).count(), 4)
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.org, cold_spot=self.spot,
                parameter=MeasurementParameter.TEMPERATURE,
            ).count(),
            1,
        )
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.org, cold_spot=self.spot,
                parameter=MeasurementParameter.HUMIDITY,
            ).count(),
            1,
        )

    def test_two_cold_spots_concurrent(self):
        errors = self._run_parallel([
            lambda: process_observations(self.org, [
                self.obs(self.spot, 12, 0, external_id='spot-a1'),
                self.obs(self.spot, 13, 10, external_id='spot-a2'),
            ]),
            lambda: process_observations(self.org, [
                self.obs(self.spot_b, 12, 0, external_id='spot-b1'),
                self.obs(self.spot_b, 13, 10, external_id='spot-b2'),
            ]),
        ])
        self.assertEqual(errors, [])
        self.assertEqual(AlarmObservation.objects.filter(organization=self.org).count(), 4)
        self.assertEqual(
            AlarmEpisode.objects.filter(organization=self.org, cold_spot=self.spot).count(),
            1,
        )
        self.assertEqual(
            AlarmEpisode.objects.filter(organization=self.org, cold_spot=self.spot_b).count(),
            1,
        )
        ids = set(
            AlarmEpisode.objects.filter(organization=self.org).values_list('pk', flat=True)
        )
        self.assertEqual(len(ids), 2)
