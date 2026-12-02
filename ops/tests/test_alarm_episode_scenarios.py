"""Izolovana matrica scenarija za postojeći AlarmEpisode servis.

Ne dira razvojne podatke. Ne menja poslovnu logiku — samo proverava ponašanje.
Vremenska osnova: measured_at (Europe/Belgrade); received_at je meta.
"""

from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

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
from ops.temperatures import seed_default_cold_spots, record_temperature, update_cold_spot_config
from organizations.models import Industry, Organization, OrganizationSettings

BELGRADE = ZoneInfo('Europe/Belgrade')


class AlarmEpisodeScenarioTests(TestCase):
    """Matrica: kratko/dugo odstupanje, oporavak, potvrda/reakcija, multi-spot, late, vlaga."""

    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.create(code='alarm-sc', name='Alarm Scenario')
        cls.org = Organization.objects.create(name='Scenario Org', industry=industry)
        cls.org_b = Organization.objects.create(name='Scenario Org B', industry=industry)
        for org in (cls.org, cls.org_b):
            OrganizationSettings.objects.create(
                organization=org,
                temp_min_c=Decimal('2.0'),
                temp_max_c=Decimal('8.0'),
            )
        cls.owner = User.objects.create_user(
            username='sc-owner', password='test-pass',
            organization=cls.org, role=User.Role.OWNER,
        )
        cls.staff = User.objects.create_user(
            username='sc-staff', password='test-pass',
            organization=cls.org, role=User.Role.STAFF,
        )
        cls.owner_b = User.objects.create_user(
            username='sc-owner-b', password='test-pass',
            organization=cls.org_b, role=User.Role.OWNER,
        )
        seed_default_cold_spots(cls.org)
        seed_default_cold_spots(cls.org_b)
        cls.spot1, cls.spot2, cls.spot3 = list(
            ColdSpot.objects.filter(organization=cls.org).order_by('sort_order', 'pk')[:3]
        )
        cls.spot_b = ColdSpot.objects.filter(organization=cls.org_b).order_by('pk').first()

    def setUp(self):
        for spot in (self.spot1, self.spot2, self.spot3):
            update_cold_spot_config(
                self.org,
                self.owner,
                spot,
                alarm_tolerance_minutes=10,
                recovery_good_readings=2,
                monitoring_enabled=False,
                reason='test',
            )
        self.t0 = datetime(2026, 11, 16, 10, 0, tzinfo=BELGRADE)

    def obs(
        self,
        spot,
        value,
        minutes=0,
        *,
        external_id='',
        received_delay_min=None,
        parameter=MeasurementParameter.TEMPERATURE,
        min_limit=None,
        max_limit=None,
    ):
        measured = self.t0 + timedelta(minutes=minutes)
        received = None
        if received_delay_min is not None:
            received = measured + timedelta(minutes=received_delay_min)
        return ObservationInput(
            cold_spot=spot,
            value=Decimal(str(value)),
            measured_at=measured,
            parameter=parameter,
            received_at=received,
            external_measurement_id=external_id,
            min_limit=Decimal(str(min_limit)) if min_limit is not None else None,
            max_limit=Decimal(str(max_limit)) if max_limit is not None else None,
        )

    # —— 1. Kratko odstupanje < tolerancije ——
    def test_01_short_deviation_below_tolerance(self):
        process_observations(self.org, [
            self.obs(self.spot1, 12, 0, external_id='sc-01a'),
            self.obs(self.spot1, 11, 5, external_id='sc-01b'),
            self.obs(self.spot1, 5, 6, external_id='sc-01c'),
        ])
        ep = AlarmEpisode.objects.get(organization=self.org, cold_spot=self.spot1)
        self.assertIsNone(ep.triggered_at)
        self.assertIsNotNone(ep.recovered_at)
        self.assertEqual(active_alarm_episodes(self.org).count(), 0)

    # —— 2. Odstupanje ≥ tolerancije ——
    def test_02_deviation_at_or_above_tolerance_triggers(self):
        process_observations(self.org, [
            self.obs(self.spot1, 12, 0, external_id='sc-02a'),
            self.obs(self.spot1, 13, 10, external_id='sc-02b'),
        ])
        ep = AlarmEpisode.objects.get(organization=self.org, cold_spot=self.spot1)
        self.assertEqual(ep.started_at, self.t0)
        self.assertEqual(ep.triggered_at, self.t0 + timedelta(minutes=10))
        self.assertIsNone(ep.recovered_at)
        self.assertTrue(ep.is_active_alarm)

    # —— 3. 30 loših → jedna epizoda ——
    def test_03_thirty_bad_readings_one_episode(self):
        rows = [
            self.obs(self.spot1, 12 + (i % 3), i, external_id=f'sc-03-{i}')
            for i in range(30)
        ]
        process_observations(self.org, rows)
        self.assertEqual(
            AlarmEpisode.objects.filter(organization=self.org, cold_spot=self.spot1).count(),
            1,
        )
        ep = AlarmEpisode.objects.get(cold_spot=self.spot1)
        self.assertEqual(ep.violating_reading_count, 30)
        self.assertIsNotNone(ep.triggered_at)
        self.assertEqual(active_alarm_episodes(self.org).count(), 1)

    # —— 4. Dva dobra zatvaraju ——
    def test_04_two_good_readings_close_episode(self):
        process_observations(self.org, [
            self.obs(self.spot1, 12, 0, external_id='sc-04a'),
            self.obs(self.spot1, 13, 10, external_id='sc-04b'),
            self.obs(self.spot1, 5, 11, external_id='sc-04c'),
            self.obs(self.spot1, 4, 12, external_id='sc-04d'),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot1)
        self.assertIsNotNone(ep.triggered_at)
        self.assertEqual(ep.recovered_at, self.t0 + timedelta(minutes=12))
        self.assertEqual(ep.consecutive_good_count, 2)
        self.assertEqual(ep.recovery_value_c, Decimal('4'))
        self.assertEqual(active_alarm_episodes(self.org).count(), 0)

    # —— 5. Jedno dobro pa loše ne zatvara ——
    def test_05_one_good_then_bad_does_not_close(self):
        process_observations(self.org, [
            self.obs(self.spot1, 12, 0, external_id='sc-05a'),
            self.obs(self.spot1, 13, 10, external_id='sc-05b'),
            self.obs(self.spot1, 5, 11, external_id='sc-05c'),
            self.obs(self.spot1, 14, 12, external_id='sc-05d'),
        ])
        self.assertEqual(AlarmEpisode.objects.filter(cold_spot=self.spot1).count(), 1)
        ep = AlarmEpisode.objects.get(cold_spot=self.spot1)
        self.assertIsNone(ep.recovered_at)
        self.assertEqual(ep.consecutive_good_count, 0)
        self.assertTrue(ep.is_active_alarm)

    # —— 6. Novo odstupanje posle oporavka → nova epizoda ——
    def test_06_new_deviation_after_recovery_new_episode(self):
        process_observations(self.org, [
            self.obs(self.spot1, 12, 0, external_id='sc-06a'),
            self.obs(self.spot1, 13, 10, external_id='sc-06b'),
            self.obs(self.spot1, 5, 11, external_id='sc-06c'),
            self.obs(self.spot1, 4, 12, external_id='sc-06d'),
            self.obs(self.spot1, 15, 20, external_id='sc-06e'),
            self.obs(self.spot1, 16, 30, external_id='sc-06f'),
        ])
        episodes = list(
            AlarmEpisode.objects.filter(cold_spot=self.spot1).order_by('started_at', 'pk')
        )
        self.assertEqual(len(episodes), 2)
        self.assertIsNotNone(episodes[0].recovered_at)
        self.assertTrue(episodes[1].is_active_alarm)
        self.assertEqual(episodes[1].started_at, self.t0 + timedelta(minutes=20))

    # —— 7. Potvrda bez reakcije ——
    def test_07_acknowledge_without_reaction(self):
        process_observations(self.org, [
            self.obs(self.spot1, 12, 0, external_id='sc-07a'),
            self.obs(self.spot1, 13, 10, external_id='sc-07b'),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot1)
        acknowledge_alarm(self.org, self.staff, ep, when=self.t0 + timedelta(minutes=15))
        ep.refresh_from_db()
        self.assertIsNotNone(ep.acknowledged_at)
        self.assertEqual(ep.acknowledged_by_id, self.staff.pk)
        self.assertIsNone(ep.reacted_at)
        self.assertEqual(ep.reaction_note, '')
        self.assertFalse(AlarmEpisodeReaction.objects.filter(episode=ep).exists())
        self.assertTrue(ep.is_active_alarm)

    # —— 8. Reakcija bez prethodne potvrde (dozvoljeno postojećim pravilima) ——
    def test_08_reaction_without_prior_acknowledge(self):
        process_observations(self.org, [
            self.obs(self.spot1, 12, 0, external_id='sc-08a'),
            self.obs(self.spot1, 13, 10, external_id='sc-08b'),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot1)
        self.assertIsNone(ep.acknowledged_at)
        reaction = record_alarm_reaction(
            self.org, self.staff, ep, 'Proizvodi prebačeni', when=self.t0 + timedelta(minutes=20),
        )
        ep.refresh_from_db()
        self.assertIsNone(ep.acknowledged_at)
        self.assertEqual(ep.reacted_by_id, self.staff.pk)
        self.assertEqual(ep.reaction_note, 'Proizvodi prebačeni')
        self.assertEqual(reaction.note, 'Proizvodi prebačeni')

    # —— 9. Više pozicija istovremeno ——
    def test_09_multiple_spots_concurrent_episodes(self):
        process_observations(self.org, [
            self.obs(self.spot1, 12, 0, external_id='sc-09a1'),
            self.obs(self.spot1, 13, 10, external_id='sc-09a2'),
            self.obs(self.spot2, 0, 0, external_id='sc-09b1'),
            self.obs(self.spot2, -1, 10, external_id='sc-09b2'),
            self.obs(self.spot3, 20, 0, external_id='sc-09c1'),
            self.obs(self.spot3, 21, 10, external_id='sc-09c2'),
        ])
        self.assertEqual(AlarmEpisode.objects.filter(organization=self.org).count(), 3)
        self.assertEqual(active_alarm_episodes(self.org).count(), 3)
        types = set(
            AlarmEpisode.objects.filter(organization=self.org).values_list('type', flat=True)
        )
        self.assertEqual(
            types,
            {AlarmEpisode.Type.TEMP_HIGH, AlarmEpisode.Type.TEMP_LOW},
        )

    # —— 10. Duplikati ——
    def test_10_duplicate_measurements_idempotent(self):
        dup = self.obs(self.spot1, 12, 0, external_id='sc-10-dup')
        process_observations(self.org, [
            dup,
            self.obs(self.spot1, 12, 0, external_id='sc-10-dup'),
            self.obs(self.spot1, 13, 10, external_id='sc-10-b'),
            self.obs(self.spot1, 13, 10, external_id='sc-10-b'),
        ])
        self.assertEqual(
            AlarmObservation.objects.filter(organization=self.org).count(),
            2,
        )
        ep = AlarmEpisode.objects.get(cold_spot=self.spot1)
        self.assertEqual(ep.violating_reading_count, 2)

    # —— 11. Zakašnjela / van redosleda ——
    def test_11_out_of_order_and_late_by_measured_at(self):
        # Prvo stignu kasnija merenja, zatim starije (measured_at).
        process_observations(self.org, [
            self.obs(self.spot1, 13, 20, external_id='sc-11-late', received_delay_min=0),
            self.obs(self.spot1, 14, 30, external_id='sc-11-later', received_delay_min=0),
        ])
        process_observations(self.org, [
            self.obs(self.spot1, 12, 0, external_id='sc-11-early', received_delay_min=90),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot1, recovered_at__isnull=True)
        self.assertEqual(ep.started_at, self.t0)
        self.assertEqual(ep.violating_reading_count, 3)
        # Posle rebuild-a: start t0, prvo merenje koje puni toleranciju je t0+20.
        self.assertEqual(ep.triggered_at, self.t0 + timedelta(minutes=20))
        self.assertTrue(ep.is_active_alarm)

    # —— 11b. received_at kašnjenje ne menja toleranciju ——
    def test_11b_received_at_delay_does_not_drive_tolerance(self):
        process_observations(self.org, [
            self.obs(self.spot1, 12, 0, external_id='sc-11b-a', received_delay_min=120),
            self.obs(self.spot1, 13, 10, external_id='sc-11b-b', received_delay_min=120),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot1)
        self.assertEqual(ep.started_at, self.t0)
        self.assertEqual(ep.triggered_at, self.t0 + timedelta(minutes=10))
        obs_a = AlarmObservation.objects.get(external_measurement_id='sc-11b-a')
        self.assertEqual(obs_a.measured_at, self.t0)
        self.assertEqual(obs_a.received_at, self.t0 + timedelta(minutes=120))

    # —— 12. Različite granice po poziciji ——
    def test_12_different_limits_per_spot(self):
        update_cold_spot_config(
            self.org, self.owner, self.spot1,
            temp_min_c=Decimal('-18.0'), temp_max_c=Decimal('-15.0'),
            alarm_tolerance_minutes=10, recovery_good_readings=2,
            reason='test',
        )
        update_cold_spot_config(
            self.org, self.owner, self.spot2,
            temp_min_c=Decimal('2.0'), temp_max_c=Decimal('8.0'),
            alarm_tolerance_minutes=10, recovery_good_readings=2,
            reason='test',
        )
        # -16 je u granicama zamrzivača; 12 je van za vitrinu
        process_observations(self.org, [
            self.obs(self.spot1, -16, 0, external_id='sc-12a1'),
            self.obs(self.spot1, -16, 10, external_id='sc-12a2'),
            self.obs(self.spot2, 12, 0, external_id='sc-12b1'),
            self.obs(self.spot2, 13, 10, external_id='sc-12b2'),
        ])
        self.assertFalse(
            AlarmEpisode.objects.filter(cold_spot=self.spot1).exists()
        )
        ep2 = AlarmEpisode.objects.get(cold_spot=self.spot2)
        self.assertTrue(ep2.is_active_alarm)
        self.assertEqual(ep2.snapshot_min_c, Decimal('2.0'))
        self.assertEqual(ep2.snapshot_max_c, Decimal('8.0'))

        # Van granica zamrzivača
        process_observations(self.org, [
            self.obs(self.spot1, -10, 20, external_id='sc-12a3'),
            self.obs(self.spot1, -9, 30, external_id='sc-12a4'),
        ])
        ep1 = AlarmEpisode.objects.get(cold_spot=self.spot1)
        self.assertEqual(ep1.type, AlarmEpisode.Type.TEMP_HIGH)
        self.assertEqual(ep1.snapshot_min_c, Decimal('-18.0'))
        self.assertEqual(ep1.snapshot_max_c, Decimal('-15.0'))

    # —— 13. Vlažnost sa eksplicitnim granicama ——
    def test_13_humidity_with_explicit_limits(self):
        process_observations(self.org, [
            self.obs(
                self.spot1, 80, 0, external_id='sc-13a',
                parameter=MeasurementParameter.HUMIDITY,
                min_limit=30, max_limit=60,
            ),
            self.obs(
                self.spot1, 82, 10, external_id='sc-13b',
                parameter=MeasurementParameter.HUMIDITY,
                min_limit=30, max_limit=60,
            ),
        ])
        ep = AlarmEpisode.objects.get(
            cold_spot=self.spot1, parameter=MeasurementParameter.HUMIDITY,
        )
        self.assertEqual(ep.type, AlarmEpisode.Type.HUMIDITY_HIGH)
        self.assertTrue(ep.is_active_alarm)
        self.assertEqual(ep.snapshot_min_c, Decimal('30'))
        self.assertEqual(ep.snapshot_max_c, Decimal('60'))
        # Temperaturna epizoda se ne meša
        self.assertFalse(
            AlarmEpisode.objects.filter(
                cold_spot=self.spot1, parameter=MeasurementParameter.TEMPERATURE,
            ).exists()
        )

    # —— 14. Izolacija objekata ——
    def test_14_tenant_isolation(self):
        process_observations(self.org, [
            self.obs(self.spot1, 12, 0, external_id='sc-14a'),
            self.obs(self.spot1, 13, 10, external_id='sc-14b'),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot1)
        from django.core.exceptions import ValidationError
        with self.assertRaises(ValidationError):
            acknowledge_alarm(self.org_b, self.owner_b, ep)
        with self.assertRaises(ValidationError):
            record_alarm_reaction(self.org_b, self.owner_b, ep, 'Tuđe')
        with self.assertRaises(ValidationError):
            process_observations(self.org, [
                self.obs(self.spot_b, 12, 0, external_id='sc-14-foreign'),
            ])
        self.assertFalse(
            AlarmEpisode.objects.filter(organization=self.org_b).exists()
        )

    # —— Vremenska logika: granice tačno na dozvoljenoj vrednosti ——
    def test_15_exact_limit_values_are_within(self):
        process_observations(self.org, [
            self.obs(self.spot1, 8.0, 0, external_id='sc-15a'),
            self.obs(self.spot1, 2.0, 10, external_id='sc-15b'),
            self.obs(self.spot1, 8.0, 20, external_id='sc-15c'),
        ])
        self.assertFalse(AlarmEpisode.objects.filter(cold_spot=self.spot1).exists())
        process_observations(self.org, [
            self.obs(self.spot1, 8.1, 30, external_id='sc-15d'),
            self.obs(self.spot1, 8.2, 40, external_id='sc-15e'),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot1)
        self.assertEqual(ep.type, AlarmEpisode.Type.TEMP_HIGH)
        self.assertTrue(ep.is_active_alarm)

    # —— Tehnički oporavak ≠ potvrda bezbednosti hrane ——
    def test_16_technical_recovery_is_not_acknowledge_or_food_safety(self):
        process_observations(self.org, [
            self.obs(self.spot1, 12, 0, external_id='sc-16a'),
            self.obs(self.spot1, 13, 10, external_id='sc-16b'),
            self.obs(self.spot1, 5, 11, external_id='sc-16c'),
            self.obs(self.spot1, 4, 12, external_id='sc-16d'),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot1)
        self.assertIsNotNone(ep.recovered_at)
        self.assertIsNone(ep.acknowledged_at)
        self.assertIsNone(ep.reacted_at)
        self.assertEqual(ep.reaction_note, '')
        self.assertFalse(ep.is_active_alarm)
        self.assertTrue(ep.is_recovered)

    # —— Ručni OB-10 ne zatvara automatsku epizodu ——
    def test_17_manual_ob10_does_not_close_automatic_episode(self):
        process_observations(self.org, [
            self.obs(self.spot1, 12, 0, external_id='sc-17a'),
            self.obs(self.spot1, 13, 10, external_id='sc-17b'),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot1)
        self.assertTrue(ep.is_active_alarm)
        reading = record_temperature(
            self.org, self.staff, self.spot1, Decimal('5.0'),
            when=self.t0 + timedelta(minutes=15),
        )
        self.assertTrue(reading.is_within_limits)
        ep.refresh_from_db()
        self.assertIsNone(ep.recovered_at)
        self.assertTrue(ep.is_active_alarm)
        self.assertEqual(ep.consecutive_good_count, 0)
        # Ručno merenje ide u odvojeni source=manual ledger — ne zatvara senzorsku epizodu
        obs = AlarmObservation.objects.get(temperature_reading=reading)
        self.assertEqual(obs.source, AlarmEpisode.Source.MANUAL)
        self.assertNotEqual(obs.episode_id, ep.pk)
        self.assertEqual(ep.source, AlarmEpisode.Source.SENSOR)

    # —— Potvrda ≠ reakcija ——
    def test_18_acknowledge_is_not_reaction(self):
        process_observations(self.org, [
            self.obs(self.spot1, 12, 0, external_id='sc-18a'),
            self.obs(self.spot1, 13, 10, external_id='sc-18b'),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot1)
        acknowledge_alarm(self.org, self.owner, ep, when=self.t0 + timedelta(minutes=11))
        ep.refresh_from_db()
        self.assertTrue(ep.is_acknowledged)
        self.assertFalse(ep.has_reaction)
        record_alarm_reaction(self.org, self.staff, ep, 'Pregledano')
        ep.refresh_from_db()
        self.assertTrue(ep.is_acknowledged)
        self.assertTrue(ep.has_reaction)
        self.assertEqual(ep.acknowledged_by_id, self.owner.pk)
        self.assertEqual(ep.reacted_by_id, self.staff.pk)

    # —— Lokalna TZ: Europe/Belgrade (novembar = UTC+1) ——
    def test_19_belgrade_timezone_on_episode_timestamps(self):
        from django.utils import timezone as dj_tz

        process_observations(self.org, [
            self.obs(self.spot1, 12, 0, external_id='sc-19a'),
            self.obs(self.spot1, 13, 10, external_id='sc-19b'),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot1)
        started_local = dj_tz.localtime(ep.started_at, BELGRADE)
        triggered_local = dj_tz.localtime(ep.triggered_at, BELGRADE)
        self.assertEqual(started_local, self.t0)
        self.assertEqual(triggered_local, self.t0 + timedelta(minutes=10))
        self.assertEqual(started_local.utcoffset(), timedelta(hours=1))
        self.assertTrue(dj_tz.is_aware(ep.started_at))
        self.assertTrue(dj_tz.is_aware(ep.triggered_at))
