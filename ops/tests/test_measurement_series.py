from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from ops.alarm_episodes import ObservationInput, process_observations
from ops.measurement_series import (
    chart_payload_for_spot,
    detect_gaps,
    load_measurement_series,
    resolve_period,
)
from ops.models import (
    AlarmEpisode,
    AlarmObservation,
    ColdSpot,
    MeasurementParameter,
    TemperatureReading,
)
from ops.temperatures import seed_default_cold_spots, record_temperature, update_cold_spot_config
from organizations.models import Industry, Organization, OrganizationSettings

BELGRADE = ZoneInfo('Europe/Belgrade')


class MeasurementSeriesAndExtremaTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.create(code='series-t', name='Series T')
        cls.org_a = Organization.objects.create(name='Series A', industry=industry)
        cls.org_b = Organization.objects.create(name='Series B', industry=industry)
        OrganizationSettings.objects.create(
            organization=cls.org_a,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        OrganizationSettings.objects.create(organization=cls.org_b)
        cls.owner = User.objects.create_user(
            username='series-owner',
            password='test-pass',
            organization=cls.org_a,
            role=User.Role.OWNER,
        )
        cls.staff = User.objects.create_user(
            username='series-staff',
            password='test-pass',
            organization=cls.org_a,
            role=User.Role.STAFF,
        )
        cls.owner_b = User.objects.create_user(
            username='series-owner-b',
            password='test-pass',
            organization=cls.org_b,
            role=User.Role.OWNER,
        )
        seed_default_cold_spots(cls.org_a)
        seed_default_cold_spots(cls.org_b)
        cls.spot = ColdSpot.objects.filter(organization=cls.org_a).order_by('pk').first()
        cls.spot_b = ColdSpot.objects.filter(organization=cls.org_b).order_by('pk').first()

    def setUp(self):
        update_cold_spot_config(
            self.org_a,
            self.owner,
            self.spot,
            alarm_tolerance_minutes=10,
            recovery_good_readings=2,
        )
        # Relativno na stvarno sada — unutar 24h prozora i oko ponoći (Europe/Belgrade).
        self.t0 = timezone.localtime(timezone.now(), BELGRADE).replace(
            microsecond=0,
        ) - timedelta(hours=2)

    @contextmanager
    def at_chart_now(self, moment=None):
        """Kontroliši period=24h u history view (resolve_period koristi timezone.now)."""
        when = moment if moment is not None else (self.t0 + timedelta(hours=1))
        with (
            patch('ops.measurement_series.timezone.now', return_value=when),
            patch('ops.views.timezone.now', return_value=when),
        ):
            yield when

    def _obs(self, value, minutes, *, external_id, parameter=MeasurementParameter.TEMPERATURE, **kwargs):
        return ObservationInput(
            cold_spot=self.spot,
            value=Decimal(str(value)),
            measured_at=self.t0 + timedelta(minutes=minutes),
            parameter=parameter,
            external_measurement_id=external_id,
            **kwargs,
        )

    def test_violation_extrema_separate_from_all_and_recovery(self):
        process_observations(self.org_a, [
            self._obs(12, 0, external_id='ex-0'),
            self._obs(14, 10, external_id='ex-10'),
            self._obs(7, 11, external_id='ex-11'),
            self._obs(5, 12, external_id='ex-12'),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot)
        self.assertIsNotNone(ep.recovered_at)
        self.assertEqual(ep.min_violation_c, Decimal('12'))
        self.assertEqual(ep.max_violation_c, Decimal('14'))
        self.assertEqual(ep.min_c_seen, Decimal('5'))
        self.assertEqual(ep.max_c_seen, Decimal('14'))
        self.assertEqual(ep.recovery_value_c, Decimal('5'))
        self.assertEqual(ep.last_value_c, Decimal('5'))
        self.assertEqual(ep.violating_reading_count, 2)

    def test_dry_run_leaves_no_persistent_rows(self):
        before_ep = AlarmEpisode.objects.count()
        before_obs = AlarmObservation.objects.count()
        process_observations(
            self.org_a,
            [
                self._obs(12, 0, external_id='dry-0'),
                self._obs(13, 10, external_id='dry-10'),
            ],
            dry_run=True,
        )
        self.assertEqual(AlarmEpisode.objects.count(), before_ep)
        self.assertEqual(AlarmObservation.objects.count(), before_obs)
        self.assertFalse(
            AlarmObservation.objects.filter(external_measurement_id='dry-0').exists()
        )

    def test_humidity_series_not_mixed_with_temperature(self):
        process_observations(self.org_a, [
            self._obs(12, 0, external_id='ht-0'),
            self._obs(13, 10, external_id='ht-10'),
            self._obs(
                80,
                0,
                external_id='hh-0',
                parameter=MeasurementParameter.HUMIDITY,
                min_limit=Decimal('40'),
                max_limit=Decimal('60'),
            ),
            self._obs(
                82,
                10,
                external_id='hh-10',
                parameter=MeasurementParameter.HUMIDITY,
                min_limit=Decimal('40'),
                max_limit=Decimal('60'),
            ),
        ])
        start, end = self.t0 - timedelta(minutes=1), self.t0 + timedelta(hours=1)
        temp_pts = load_measurement_series(
            self.org_a, self.spot, MeasurementParameter.TEMPERATURE,
            start=start, end=end, sources=('observation',),
        )
        hum_pts = load_measurement_series(
            self.org_a, self.spot, MeasurementParameter.HUMIDITY,
            start=start, end=end, sources=('observation',),
        )
        self.assertEqual(len(temp_pts), 2)
        self.assertEqual(len(hum_pts), 2)
        self.assertTrue(all(p.value < 50 for p in temp_pts))
        self.assertTrue(all(p.value >= 80 for p in hum_pts))

    def test_series_sorted_and_gaps_detected(self):
        process_observations(self.org_a, [
            self._obs(5, 0, external_id='gap-0'),
            self._obs(5, 60, external_id='gap-60'),
        ])
        start, end = self.t0 - timedelta(minutes=1), self.t0 + timedelta(hours=2)
        points = load_measurement_series(
            self.org_a, self.spot, MeasurementParameter.TEMPERATURE,
            start=start, end=end, sources=('observation',),
        )
        self.assertEqual(
            [p.measured_at for p in points],
            sorted(p.measured_at for p in points),
        )
        gaps = detect_gaps(points, timedelta(minutes=30))
        self.assertEqual(len(gaps), 1)
        self.assertGreaterEqual(gaps[0]['minutes'], 60)

    def test_manual_and_observation_sources_are_explicit(self):
        record_temperature(self.org_a, self.staff, self.spot, Decimal('4.0'), when=self.t0)
        process_observations(self.org_a, [
            self._obs(5, 5, external_id='sim-src-5'),
        ])
        start, end = self.t0 - timedelta(minutes=1), self.t0 + timedelta(hours=1)
        only_obs = load_measurement_series(
            self.org_a, self.spot, MeasurementParameter.TEMPERATURE,
            start=start, end=end, sources=('observation',),
        )
        only_manual = load_measurement_series(
            self.org_a, self.spot, MeasurementParameter.TEMPERATURE,
            start=start, end=end, sources=('manual',),
        )
        self.assertEqual(len(only_obs), 1)
        self.assertEqual(only_obs[0].source, 'simulation')
        self.assertEqual(len(only_manual), 1)
        self.assertEqual(only_manual[0].source, 'manual')
        with self.assertRaises(ValidationError):
            load_measurement_series(
                self.org_a, self.spot, MeasurementParameter.HUMIDITY,
                start=start, end=end, sources=('manual',),
            )

    def test_tenant_isolation_for_series_and_history_page(self):
        process_observations(self.org_a, [
            self._obs(12, 0, external_id='iso-0'),
            self._obs(13, 10, external_id='iso-10'),
        ])
        with self.assertRaises(ValidationError):
            load_measurement_series(
                self.org_b,
                self.spot,
                MeasurementParameter.TEMPERATURE,
                start=self.t0,
                end=self.t0 + timedelta(hours=1),
                sources=('observation',),
            )
        self.client.force_login(self.owner_b)
        self.assertEqual(
            self.client.get(reverse('temperature_spot_history', args=[self.spot.pk])).status_code,
            404,
        )

    def test_chart_periods_and_episode_detail_chart(self):
        process_observations(self.org_a, [
            self._obs(12, 0, external_id='sim-ch-0'),
            self._obs(13, 10, external_id='sim-ch-10'),
            self._obs(7, 11, external_id='sim-ch-11'),
            self._obs(5, 12, external_id='sim-ch-12'),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot)
        for period in ('24h', '7d', '30d'):
            start, end = resolve_period(period, now=self.t0 + timedelta(hours=1))
            payload = chart_payload_for_spot(
                self.org_a,
                self.spot,
                MeasurementParameter.TEMPERATURE,
                period=period,
                start=start,
                end=end,
                sources=('observation',),
                episode=ep,
            )
            self.assertEqual(payload['unit'], '°C')
            self.assertEqual(payload['parameter'], MeasurementParameter.TEMPERATURE)
            self.assertTrue(payload['values'])
            self.assertEqual(len(payload['labels']), len(payload['values']))
            self.assertEqual(payload['limit_min'], 2.0)
            self.assertEqual(payload['limit_max'], 8.0)
            self.assertEqual(payload['episodes'][0]['id'], ep.pk)
            self.assertEqual(payload['source_counts'].get('simulation'), 4)

        self.client.force_login(self.staff)
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, 'Ekstremi odstupanja')
        self.assertContains(detail, 'temp-history-chart')
        self.assertContains(detail, 'Simulacija')
        self.assertIn('simulirana', detail.content.decode().lower())
        self.assertEqual(detail.context.get('back_url'), reverse('alerts'))
        self.assertNotContains(detail, '← Alerti')
        with self.at_chart_now():
            hist = self.client.get(
                reverse('temperature_spot_history', args=[self.spot.pk]) + '?period=24h',
            )
        self.assertEqual(hist.status_code, 200)
        self.assertContains(hist, 'temp-history-chart')
        self.assertContains(hist, 'nije IoT')
        self.assertEqual(hist.context.get('back_url'), reverse('temperatures'))
        self.assertNotContains(hist, '← Temperature')

    def test_empty_history_period_message(self):
        self.client.force_login(self.staff)
        # Period bez tačaka: budući opseg nema merenja
        response = self.client.get(
            reverse('temperature_spot_history', args=[self.spot.pk]) + '?period=24h'
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['chart_json'], '')
        self.assertContains(response, 'Nema merenja u izabranom periodu')

    def test_history_preservation_on_extrema_fields(self):
        process_observations(self.org_a, [
            self._obs(12, 0, external_id='hist-0'),
            self._obs(13, 10, external_id='hist-10'),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot)
        from ops.alarm_episodes import acknowledge_alarm, record_alarm_reaction
        acknowledge_alarm(self.org_a, self.staff, ep)
        record_alarm_reaction(self.org_a, self.staff, ep, 'Provera')
        process_observations(self.org_a, [
            self._obs(6, 11, external_id='hist-11'),
            self._obs(5, 12, external_id='hist-12'),
        ])
        ep.refresh_from_db()
        self.assertIsNotNone(ep.recovered_at)
        self.assertEqual(ep.acknowledged_by_id, self.staff.pk)
        self.assertEqual(ep.reaction_note, 'Provera')
        self.assertEqual(ep.min_violation_c, Decimal('12'))
        self.assertEqual(ep.max_violation_c, Decimal('13'))
        self.assertEqual(ep.recovery_value_c, Decimal('5'))
