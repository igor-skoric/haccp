from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase

from accounts.models import User
from ops.alarm_episodes import (
    ObservationInput,
    acknowledge_alarm,
    active_alarm_episodes,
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
from ops.temperatures import seed_default_cold_spots, open_alerts, update_cold_spot_config
from organizations.models import Industry, Organization, OrganizationSettings

BELGRADE = ZoneInfo('Europe/Belgrade')


class AlarmEpisodeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.create(code='alarm-ep', name='Alarm Ep')
        cls.org_a = Organization.objects.create(name='Alarm Org A', industry=industry)
        cls.org_b = Organization.objects.create(name='Alarm Org B', industry=industry)
        OrganizationSettings.objects.create(
            organization=cls.org_a,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        OrganizationSettings.objects.create(
            organization=cls.org_b,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        cls.owner_a = User.objects.create_user(
            username='alarm-owner-a',
            password='test-pass',
            organization=cls.org_a,
            role=User.Role.OWNER,
        )
        cls.staff_a = User.objects.create_user(
            username='alarm-staff-a',
            password='test-pass',
            organization=cls.org_a,
            role=User.Role.STAFF,
        )
        cls.owner_b = User.objects.create_user(
            username='alarm-owner-b',
            password='test-pass',
            organization=cls.org_b,
            role=User.Role.OWNER,
        )
        cls.admin = User.objects.create_user(
            username='alarm-platform',
            password='test-pass',
            role=User.Role.PLATFORM_ADMIN,
        )
        seed_default_cold_spots(cls.org_a)
        seed_default_cold_spots(cls.org_b)
        cls.spot_a1, cls.spot_a2 = list(
            ColdSpot.objects.filter(organization=cls.org_a).order_by('sort_order', 'pk')[:2]
        )
        cls.spot_b1 = ColdSpot.objects.filter(organization=cls.org_b).order_by('pk').first()

    def setUp(self):
        update_cold_spot_config(
            self.org_a,
            self.owner_a,
            self.spot_a1,
            alarm_tolerance_minutes=10,
            recovery_good_readings=2,
            monitoring_enabled=False,
            reason='test',
        )
        update_cold_spot_config(
            self.org_a,
            self.owner_a,
            self.spot_a2,
            alarm_tolerance_minutes=10,
            recovery_good_readings=2,
            monitoring_enabled=False,
            reason='test',
        )
        self.t0 = datetime(2026, 11, 16, 10, 0, tzinfo=BELGRADE)

    def _obs(self, spot, value, minutes=0, *, external_id='', received_delay=None):
        measured = self.t0 + timedelta(minutes=minutes)
        received = None
        if received_delay is not None:
            received = measured + timedelta(minutes=received_delay)
        return ObservationInput(
            cold_spot=spot,
            value=Decimal(str(value)),
            measured_at=measured,
            parameter=MeasurementParameter.TEMPERATURE,
            received_at=received,
            external_measurement_id=external_id,
        )

    def test_short_deviation_below_tolerance_is_candidate_not_active(self):
        process_observations(self.org_a, [
            self._obs(self.spot_a1, 12, 0),
            self._obs(self.spot_a1, 11, 3),
            self._obs(self.spot_a1, 5, 5),
        ])
        episodes = AlarmEpisode.objects.filter(organization=self.org_a, cold_spot=self.spot_a1)
        self.assertEqual(episodes.count(), 1)
        ep = episodes.get()
        self.assertEqual(ep.type, AlarmEpisode.Type.TEMP_HIGH)
        self.assertIsNone(ep.triggered_at)
        self.assertIsNotNone(ep.recovered_at)
        self.assertEqual(list(active_alarm_episodes(self.org_a)), [])

    def test_long_deviation_triggers_alarm(self):
        process_observations(self.org_a, [
            self._obs(self.spot_a1, 12, 0),
            self._obs(self.spot_a1, 13, 10),
        ])
        ep = AlarmEpisode.objects.get(organization=self.org_a, cold_spot=self.spot_a1)
        self.assertIsNotNone(ep.triggered_at)
        self.assertIsNone(ep.recovered_at)
        self.assertEqual(ep.type, AlarmEpisode.Type.TEMP_HIGH)
        self.assertEqual(active_alarm_episodes(self.org_a).count(), 1)

    def test_thirty_bad_readings_one_episode(self):
        rows = [self._obs(self.spot_a1, 12 + (i % 3), i) for i in range(30)]
        process_observations(self.org_a, rows)
        self.assertEqual(
            AlarmEpisode.objects.filter(organization=self.org_a, cold_spot=self.spot_a1).count(),
            1,
        )
        ep = AlarmEpisode.objects.get(organization=self.org_a, cold_spot=self.spot_a1)
        self.assertEqual(ep.violating_reading_count, 30)
        self.assertIsNotNone(ep.triggered_at)
        self.assertEqual(ep.min_c_seen, Decimal('12'))
        self.assertEqual(ep.max_c_seen, Decimal('14'))

    def test_temp_high_and_temp_low(self):
        process_observations(self.org_a, [
            self._obs(self.spot_a1, 15, 0),
            self._obs(self.spot_a1, 16, 10),
        ])
        high = AlarmEpisode.objects.get(cold_spot=self.spot_a1)
        self.assertEqual(high.type, AlarmEpisode.Type.TEMP_HIGH)

        process_observations(self.org_a, [
            self._obs(self.spot_a2, -1, 0),
            self._obs(self.spot_a2, -2, 10),
        ])
        low = AlarmEpisode.objects.get(cold_spot=self.spot_a2)
        self.assertEqual(low.type, AlarmEpisode.Type.TEMP_LOW)
        self.assertEqual(low.parameter, MeasurementParameter.TEMPERATURE)

    def test_two_good_readings_for_recovery(self):
        process_observations(self.org_a, [
            self._obs(self.spot_a1, 12, 0),
            self._obs(self.spot_a1, 13, 10),
            self._obs(self.spot_a1, 5, 11),
            self._obs(self.spot_a1, 4, 12),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot_a1)
        self.assertIsNotNone(ep.triggered_at)
        self.assertIsNotNone(ep.recovered_at)
        self.assertEqual(ep.consecutive_good_count, 2)
        self.assertEqual(active_alarm_episodes(self.org_a).count(), 0)

    def test_worsening_before_recovery_continues_same_episode(self):
        process_observations(self.org_a, [
            self._obs(self.spot_a1, 12, 0),
            self._obs(self.spot_a1, 13, 10),
            self._obs(self.spot_a1, 5, 11),  # prvo dobro
            self._obs(self.spot_a1, 14, 12),  # pogoršanje
            self._obs(self.spot_a1, 5, 13),
            self._obs(self.spot_a1, 4, 14),
        ])
        self.assertEqual(AlarmEpisode.objects.filter(cold_spot=self.spot_a1).count(), 1)
        ep = AlarmEpisode.objects.get(cold_spot=self.spot_a1)
        self.assertIsNotNone(ep.recovered_at)
        self.assertGreaterEqual(ep.violating_reading_count, 3)

    def test_duplicate_observation_is_idempotent(self):
        first = self._obs(self.spot_a1, 12, 0, external_id='m-1')
        second = self._obs(self.spot_a1, 12, 0, external_id='m-1')
        third = self._obs(self.spot_a1, 13, 10, external_id='m-2')
        process_observations(self.org_a, [first, second, third])
        self.assertEqual(AlarmObservation.objects.filter(organization=self.org_a).count(), 2)
        ep = AlarmEpisode.objects.get(cold_spot=self.spot_a1)
        self.assertEqual(ep.violating_reading_count, 2)

    def test_late_observation_rebuilds_open_stream(self):
        process_observations(self.org_a, [
            self._obs(self.spot_a1, 12, 10, external_id='late-a'),
            self._obs(self.spot_a1, 13, 20, external_id='late-b'),
        ])
        process_observations(self.org_a, [
            self._obs(self.spot_a1, 11, 0, external_id='late-c'),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot_a1, recovered_at__isnull=True)
        self.assertEqual(ep.started_at, self.t0)
        self.assertEqual(ep.violating_reading_count, 3)

    def test_restart_reprocessing_same_batch(self):
        batch = [
            self._obs(self.spot_a1, 12, 0, external_id='r1'),
            self._obs(self.spot_a1, 13, 10, external_id='r2'),
            self._obs(self.spot_a1, 14, 15, external_id='r3'),
        ]
        process_observations(self.org_a, batch)
        process_observations(self.org_a, batch)
        self.assertEqual(AlarmObservation.objects.filter(organization=self.org_a).count(), 3)
        self.assertEqual(AlarmEpisode.objects.filter(cold_spot=self.spot_a1).count(), 1)
        ep = AlarmEpisode.objects.get(cold_spot=self.spot_a1)
        self.assertEqual(ep.violating_reading_count, 3)

    def test_multiple_spots_independent(self):
        process_observations(self.org_a, [
            self._obs(self.spot_a1, 12, 0),
            self._obs(self.spot_a1, 13, 10),
            self._obs(self.spot_a2, -1, 0),
            self._obs(self.spot_a2, -2, 10),
        ])
        self.assertEqual(AlarmEpisode.objects.filter(organization=self.org_a).count(), 2)
        self.assertEqual(
            AlarmEpisode.objects.get(cold_spot=self.spot_a1).type,
            AlarmEpisode.Type.TEMP_HIGH,
        )
        self.assertEqual(
            AlarmEpisode.objects.get(cold_spot=self.spot_a2).type,
            AlarmEpisode.Type.TEMP_LOW,
        )

    def test_tenant_isolation(self):
        process_observations(self.org_a, [
            self._obs(self.spot_a1, 12, 0),
            self._obs(self.spot_a1, 13, 10),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot_a1)
        with self.assertRaises(ValidationError):
            acknowledge_alarm(self.org_b, self.owner_b, ep)
        with self.assertRaises(ValidationError):
            record_alarm_reaction(self.org_b, self.owner_b, ep, 'Tuđa epizoda')
        with self.assertRaises(ValidationError):
            process_observations(self.org_a, [
                ObservationInput(
                    cold_spot=self.spot_b1,
                    value=Decimal('12'),
                    measured_at=self.t0,
                ),
            ])

    def test_permissions_acknowledge_and_reaction(self):
        process_observations(self.org_a, [
            self._obs(self.spot_a1, 12, 0),
            self._obs(self.spot_a1, 13, 10),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot_a1)
        acknowledge_alarm(self.org_a, self.staff_a, ep)
        ep.refresh_from_db()
        self.assertEqual(ep.acknowledged_by_id, self.staff_a.pk)
        self.assertIsNotNone(ep.acknowledged_at)

        acknowledge_alarm(self.org_a, self.admin, ep)
        ep.refresh_from_db()
        self.assertEqual(ep.acknowledged_by_id, self.staff_a.pk)

        orphan = User.objects.create_user(
            username='alarm-orphan',
            password='test-pass',
            role=User.Role.STAFF,
        )
        with self.assertRaises(PermissionDenied):
            acknowledge_alarm(self.org_a, orphan, ep)

    def test_repeated_acknowledge_keeps_original(self):
        process_observations(self.org_a, [
            self._obs(self.spot_a1, 12, 0),
            self._obs(self.spot_a1, 13, 10),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot_a1)
        first_time = self.t0 + timedelta(minutes=30)
        acknowledge_alarm(self.org_a, self.staff_a, ep, when=first_time)
        acknowledge_alarm(self.org_a, self.owner_a, ep, when=first_time + timedelta(hours=1))
        ep.refresh_from_db()
        self.assertEqual(ep.acknowledged_by_id, self.staff_a.pk)
        self.assertEqual(ep.acknowledged_at, first_time)

    def test_second_reaction_rejected(self):
        process_observations(self.org_a, [
            self._obs(self.spot_a1, 12, 0),
            self._obs(self.spot_a1, 13, 10),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot_a1)
        record_alarm_reaction(self.org_a, self.staff_a, ep, 'Proverio vratanca')
        with self.assertRaises(ValidationError):
            record_alarm_reaction(self.org_a, self.owner_a, ep, 'Pozvan servis')
        ep.refresh_from_db()
        self.assertEqual(ep.reaction_note, 'Proverio vratanca')
        self.assertEqual(ep.reacted_by_id, self.staff_a.pk)
        notes = list(
            AlarmEpisodeReaction.objects.filter(episode=ep).values_list('note', flat=True)
        )
        self.assertEqual(notes, ['Proverio vratanca'])

    def test_monitoring_disabled_creates_no_offline_alarms(self):
        self.assertFalse(self.spot_a1.monitoring_enabled)
        process_observations(self.org_a, [
            self._obs(self.spot_a1, 5, 0),
            self._obs(self.spot_a1, 5, 60),
        ])
        self.assertFalse(
            AlarmEpisode.objects.filter(type=AlarmEpisode.Type.OFFLINE).exists()
        )
        # Ručni open_alerts i dalje radi starom semantikom, bez offline IoT tipa
        alerts = open_alerts(self.org_a)
        self.assertFalse(any(a['title'].lower().find('offline') >= 0 for a in alerts))
        self.assertFalse(
            AlarmEpisode.objects.filter(type=AlarmEpisode.Type.SENSOR_FAULT).exists()
        )

    def test_parameter_field_ready_for_humidity_without_mixing(self):
        process_observations(self.org_a, [
            self._obs(self.spot_a1, 12, 0),
            self._obs(self.spot_a1, 13, 10),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot_a1)
        self.assertEqual(ep.parameter, MeasurementParameter.TEMPERATURE)
        # Vlažnost se ne meša: poseban parametar + tip (pripremljeno, nije auto-generisano)
        self.assertTrue(
            hasattr(AlarmEpisode.Type, 'HUMIDITY_HIGH')
            and hasattr(AlarmEpisode.Type, 'HUMIDITY_LOW')
        )
        self.assertIn(MeasurementParameter.HUMIDITY, MeasurementParameter.values)
