"""Etapa 1: ručna TemperatureReading → stabilan AlarmEpisode (source=manual)."""

from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db import connection
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature

from accounts.models import User
from ops.alarm_episodes import (
    ObservationInput,
    process_observations,
    process_temperature_reading,
    record_alarm_reaction,
)
from ops.models import AlarmEpisode, AlarmEpisodeReaction, AlarmObservation, ColdSpot, TemperatureReading
from ops.scheduling import assign_organization_tasks, ensure_occurrences
from ops.temperatures import seed_default_cold_spots, record_temperature, update_cold_spot_config
from organizations.models import Industry, Organization, OrganizationSettings

BELGRADE = ZoneInfo('Europe/Belgrade')
NOW = datetime(2026, 11, 18, 15, 0, tzinfo=BELGRADE)


class ManualAlarmEpisodeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.get(code='kafic')
        cls.org = Organization.objects.create(
            name='Manual Ep Org',
            industry=industry,
            tasks_started_on=NOW.date(),
        )
        cls.other = Organization.objects.create(
            name='Manual Ep Other',
            industry=industry,
            tasks_started_on=NOW.date(),
        )
        OrganizationSettings.objects.create(
            organization=cls.org,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        OrganizationSettings.objects.create(
            organization=cls.other,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        cls.staff = User.objects.create_user(
            username='man-ep-staff',
            password='test-pass',
            organization=cls.org,
            role=User.Role.STAFF,
        )
        cls.owner = User.objects.create_user(
            username='man-ep-owner',
            password='test-pass',
            organization=cls.org,
            role=User.Role.OWNER,
        )
        cls.other_staff = User.objects.create_user(
            username='man-ep-other',
            password='test-pass',
            organization=cls.other,
            role=User.Role.STAFF,
        )
        seed_default_cold_spots(cls.org)
        seed_default_cold_spots(cls.other)
        assign_organization_tasks(cls.org, on_date=NOW.date())
        ensure_occurrences(cls.org, today=NOW.date())
        cls.spot_a, cls.spot_b = list(
            ColdSpot.objects.filter(organization=cls.org).order_by('sort_order', 'pk')[:2]
        )
        cls.other_spot = ColdSpot.objects.filter(organization=cls.other).first()

    def setUp(self):
        update_cold_spot_config(
            self.org,
            self.owner,
            self.spot_a,
            alarm_tolerance_minutes=10,
            recovery_good_readings=2,
        )
        update_cold_spot_config(
            self.org,
            self.owner,
            self.spot_b,
            alarm_tolerance_minutes=10,
            recovery_good_readings=2,
        )

    def _manual(self, spot, value, when, **kwargs):
        return record_temperature(self.org, self.staff, spot, value, when=when, **kwargs)

    def test_one_oor_creates_triggered_manual_episode(self):
        reading = self._manual(self.spot_a, '9.0', NOW)
        ep = AlarmEpisode.objects.get(organization=self.org, source=AlarmEpisode.Source.MANUAL)
        self.assertEqual(ep.cold_spot_id, self.spot_a.pk)
        self.assertIsNotNone(ep.triggered_at)
        self.assertIsNone(ep.recovered_at)
        self.assertEqual(ep.violating_reading_count, 1)
        self.assertEqual(ep.triggered_at, reading.recorded_at)
        obs = AlarmObservation.objects.get(temperature_reading=reading)
        self.assertTrue(obs.applied)
        self.assertEqual(obs.episode_id, ep.pk)
        self.assertEqual(obs.source, AlarmEpisode.Source.MANUAL)

    def test_ten_oor_same_episode(self):
        first = None
        for i in range(10):
            reading = self._manual(
                self.spot_a, '9.0', NOW + timedelta(minutes=i),
            )
            if first is None:
                first = AlarmEpisode.objects.get(pk=AlarmObservation.objects.get(
                    temperature_reading=reading,
                ).episode_id)
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.org, source=AlarmEpisode.Source.MANUAL,
            ).count(),
            1,
        )
        first.refresh_from_db()
        self.assertEqual(first.violating_reading_count, 10)
        self.assertIsNone(first.recovered_at)
        self.assertEqual(
            AlarmObservation.objects.filter(episode=first, applied=True).count(),
            10,
        )

    def test_ten_oor_then_one_good_recovers(self):
        for i in range(10):
            self._manual(self.spot_a, '9.5', NOW + timedelta(minutes=i))
        ep = AlarmEpisode.objects.get(source=AlarmEpisode.Source.MANUAL, organization=self.org)
        ep_id = ep.pk
        good = self._manual(self.spot_a, '5.0', NOW + timedelta(minutes=20))
        ep.refresh_from_db()
        self.assertEqual(ep.pk, ep_id)
        self.assertEqual(ep.recovered_at, good.recorded_at)
        self.assertEqual(ep.recovery_value_c, Decimal('5.00'))
        # Sensor recovery_good_readings=2 ne važi za manual
        self.assertEqual(ep.consecutive_good_count, 1)

    def test_new_oor_after_recovery_opens_new_episode(self):
        self._manual(self.spot_a, '9.0', NOW)
        self._manual(self.spot_a, '5.0', NOW + timedelta(minutes=10))
        first = AlarmEpisode.objects.get(
            organization=self.org,
            source=AlarmEpisode.Source.MANUAL,
            recovered_at__isnull=False,
        )
        self._manual(self.spot_a, '10.0', NOW + timedelta(minutes=30))
        open_ep = AlarmEpisode.objects.get(
            organization=self.org,
            source=AlarmEpisode.Source.MANUAL,
            recovered_at__isnull=True,
        )
        self.assertNotEqual(first.pk, open_ep.pk)
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.org, source=AlarmEpisode.Source.MANUAL,
            ).count(),
            2,
        )

    def test_incident_crosses_midnight(self):
        evening = datetime(2026, 11, 18, 23, 30, tzinfo=BELGRADE)
        morning = datetime(2026, 11, 19, 0, 30, tzinfo=BELGRADE)
        self._manual(self.spot_a, '9.0', evening)
        self._manual(self.spot_a, '9.2', morning)
        eps = AlarmEpisode.objects.filter(
            organization=self.org, source=AlarmEpisode.Source.MANUAL,
        )
        self.assertEqual(eps.count(), 1)
        ep = eps.get()
        self.assertIsNone(ep.recovered_at)
        self.assertEqual(ep.violating_reading_count, 2)
        self.assertEqual(ep.started_at.date(), evening.date())

    def test_different_spots_and_tenant_isolation(self):
        self._manual(self.spot_a, '9.0', NOW)
        self._manual(self.spot_b, '1.0', NOW + timedelta(minutes=1))
        record_temperature(
            self.other, self.other_staff, self.other_spot, '11.0', when=NOW,
        )
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.org, source=AlarmEpisode.Source.MANUAL,
            ).count(),
            2,
        )
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.other, source=AlarmEpisode.Source.MANUAL,
            ).count(),
            1,
        )
        foreign_ids = set(
            AlarmEpisode.objects.filter(organization=self.other).values_list('pk', flat=True)
        )
        own_ids = set(
            AlarmEpisode.objects.filter(organization=self.org).values_list('pk', flat=True)
        )
        self.assertFalse(foreign_ids & own_ids)

    def test_manual_and_sensor_parallel_same_spot(self):
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot_a,
                value=Decimal('12'),
                measured_at=NOW,
                external_measurement_id='par-0',
            ),
            ObservationInput(
                cold_spot=self.spot_a,
                value=Decimal('13'),
                measured_at=NOW + timedelta(minutes=10),
                external_measurement_id='par-10',
            ),
        ])
        sensor_ep = AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.SENSOR, cold_spot=self.spot_a,
        )
        self._manual(self.spot_a, '9.0', NOW + timedelta(minutes=15))
        manual_ep = AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.MANUAL, cold_spot=self.spot_a,
        )
        self.assertNotEqual(sensor_ep.pk, manual_ep.pk)
        self.assertIsNone(sensor_ep.recovered_at)
        self.assertIsNone(manual_ep.recovered_at)

        # Ručno dobro merenje ne zatvara senzor
        self._manual(self.spot_a, '5.0', NOW + timedelta(minutes=20))
        sensor_ep.refresh_from_db()
        manual_ep.refresh_from_db()
        self.assertIsNone(sensor_ep.recovered_at)
        self.assertIsNotNone(manual_ep.recovered_at)

        # Senzor oporavak ne dira ručnu (već recovered) — nova ručna ostaje odvojena
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot_a,
                value=Decimal('4'),
                measured_at=NOW + timedelta(minutes=21),
                external_measurement_id='par-21',
            ),
            ObservationInput(
                cold_spot=self.spot_a,
                value=Decimal('4'),
                measured_at=NOW + timedelta(minutes=22),
                external_measurement_id='par-22',
            ),
        ])
        sensor_ep.refresh_from_db()
        self.assertIsNotNone(sensor_ep.recovered_at)

    def test_stable_episode_and_reaction_pk(self):
        self._manual(self.spot_a, '9.0', NOW)
        ep = AlarmEpisode.objects.get(source=AlarmEpisode.Source.MANUAL, organization=self.org)
        reaction = record_alarm_reaction(self.org, self.staff, ep, 'Proizvodi premešteni')
        ep_id, reaction_id = ep.pk, reaction.pk
        self._manual(self.spot_a, '9.5', NOW + timedelta(minutes=5))
        ep.refresh_from_db()
        self.assertEqual(ep.pk, ep_id)
        self.assertTrue(AlarmEpisodeReaction.objects.filter(pk=reaction_id).exists())
        self.assertEqual(ep.violating_reading_count, 2)

    def test_idempotent_reprocess_same_reading(self):
        reading = self._manual(self.spot_a, '9.0', NOW)
        ep = AlarmEpisode.objects.get(source=AlarmEpisode.Source.MANUAL, organization=self.org)
        process_temperature_reading(self.org, reading)
        process_temperature_reading(self.org, reading)
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.org, source=AlarmEpisode.Source.MANUAL,
            ).count(),
            1,
        )
        self.assertEqual(
            AlarmObservation.objects.filter(temperature_reading=reading).count(),
            1,
        )
        ep.refresh_from_db()
        self.assertEqual(ep.violating_reading_count, 1)

    def test_optional_measured_at_does_not_change_work_date(self):
        recorded = datetime(2026, 11, 19, 0, 10, tzinfo=BELGRADE)
        measured = datetime(2026, 11, 18, 23, 50, tzinfo=BELGRADE)
        reading = self._manual(
            self.spot_a, '9.0', recorded, measured_at=measured,
        )
        self.assertEqual(reading.work_date, recorded.date())
        self.assertEqual(reading.recorded_at, recorded)
        self.assertEqual(reading.measured_at, measured)
        ep = AlarmEpisode.objects.get(source=AlarmEpisode.Source.MANUAL, organization=self.org)
        self.assertEqual(ep.started_at, measured)
        self.assertEqual(ep.triggered_at, measured)

    def test_late_manual_not_replayed_into_recovered_stream(self):
        self._manual(self.spot_a, '9.0', NOW)
        self._manual(self.spot_a, '5.0', NOW + timedelta(minutes=30))
        ep = AlarmEpisode.objects.get(
            organization=self.org,
            source=AlarmEpisode.Source.MANUAL,
            recovered_at__isnull=False,
        )
        ep_id = ep.pk
        # Backdated OOR tokom već recovered intervala — ledger, bez nove agregacije
        late = self._manual(
            self.spot_a,
            '11.0',
            NOW + timedelta(hours=2),
            measured_at=NOW + timedelta(minutes=10),
        )
        obs = AlarmObservation.objects.get(temperature_reading=late)
        self.assertFalse(obs.applied)
        self.assertIsNone(obs.episode_id)
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.org, source=AlarmEpisode.Source.MANUAL,
            ).count(),
            1,
        )
        ep.refresh_from_db()
        self.assertEqual(ep.pk, ep_id)
        self.assertEqual(ep.violating_reading_count, 1)

    def test_t1_still_auto_completes(self):
        from ops.models import TaskOccurrence

        spots = list(
            ColdSpot.objects.filter(organization=self.org, is_active=True).order_by(
                'sort_order', 'pk',
            )
        )
        occurrence = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task__definition__code='t1',
            period_start=NOW.date(),
        )
        self.assertEqual(occurrence.status, TaskOccurrence.Status.OPEN)
        for spot in spots:
            self._manual(spot, '4.0', NOW)
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.status, TaskOccurrence.Status.DONE)

    def test_sensor_algorithm_unchanged_tolerance(self):
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot_a,
                value=Decimal('12'),
                measured_at=NOW,
                external_measurement_id='tol-0',
            ),
        ])
        ep = AlarmEpisode.objects.get(source=AlarmEpisode.Source.SENSOR, cold_spot=self.spot_a)
        self.assertIsNone(ep.triggered_at)  # tolerancija 10 min
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot_a,
                value=Decimal('12.5'),
                measured_at=NOW + timedelta(minutes=10),
                external_measurement_id='tol-10',
            ),
        ])
        ep.refresh_from_db()
        self.assertIsNotNone(ep.triggered_at)
        self.assertEqual(ep.source, AlarmEpisode.Source.SENSOR)


@skipUnlessDBFeature('has_select_for_update')
class ManualAlarmEpisodeConcurrencyTests(TransactionTestCase):
    def setUp(self):
        if connection.vendor != 'postgresql':
            self.skipTest('PostgreSQL concurrency only')
        industry, _ = Industry.objects.get_or_create(
            code='manual-ep-conc',
            defaults={'name': 'Manual Episode Concurrency'},
        )
        self.org = Organization.objects.create(
            name='Manual Conc Org',
            industry=industry,
            tasks_started_on=NOW.date(),
        )
        OrganizationSettings.objects.create(
            organization=self.org,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        self.staff = User.objects.create_user(
            username='man-conc-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        seed_default_cold_spots(self.org)
        self.spot = ColdSpot.objects.filter(organization=self.org).order_by('pk').first()

    def test_parallel_manual_inserts_one_episode(self):
        import threading

        # Isti measured_at: paralelni redosled obrade ne sme da označi
        # jednog kao late (manual rebuild_if_late=False).
        when = NOW
        readings = []
        for _ in (0, 1):
            reading = TemperatureReading(
                organization=self.org,
                cold_spot=self.spot,
                work_date=when.date(),
                value_c=Decimal('9.0'),
                min_c=Decimal('2.0'),
                max_c=Decimal('8.0'),
                is_within_limits=False,
                source=TemperatureReading.Source.MANUAL,
                recorded_by=self.staff,
                recorded_at=when,
            )
            reading.save()
            readings.append(reading)

        errors = []
        barrier = threading.Barrier(2)

        def process(reading):
            connection.close()
            try:
                barrier.wait(timeout=10)
                process_temperature_reading(self.org, reading)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                connection.close()

        threads = [threading.Thread(target=process, args=(row,)) for row in readings]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        self.assertEqual(errors, [])
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.org, source=AlarmEpisode.Source.MANUAL,
            ).count(),
            1,
        )
        ep = AlarmEpisode.objects.get(source=AlarmEpisode.Source.MANUAL, organization=self.org)
        self.assertEqual(ep.violating_reading_count, 2)
        self.assertEqual(
            AlarmObservation.objects.filter(episode=ep, applied=True).count(),
            2,
        )
