from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from ops.alarm_episodes import (
    ObservationInput,
    acknowledge_alarm,
    process_observations,
    record_alarm_reaction,
)
from ops.models import AlarmEpisode, ColdSpot, MeasurementParameter
from ops.temperatures import seed_default_cold_spots, update_cold_spot_config
from organizations.models import Industry, Organization, OrganizationSettings

BELGRADE = ZoneInfo('Europe/Belgrade')


class TempAlertsUxTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.create(code='ux-temp', name='UX Temp')
        cls.org = Organization.objects.create(name='UX Org', industry=industry)
        OrganizationSettings.objects.create(
            organization=cls.org,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        cls.staff = User.objects.create_user(
            username='ux-staff',
            password='test-pass',
            organization=cls.org,
            role=User.Role.STAFF,
        )
        cls.owner = User.objects.create_user(
            username='ux-owner',
            password='test-pass',
            organization=cls.org,
            role=User.Role.OWNER,
        )
        seed_default_cold_spots(cls.org)
        cls.spot = ColdSpot.objects.filter(organization=cls.org).order_by('pk').first()

    def setUp(self):
        update_cold_spot_config(
            self.org,
            self.owner,
            self.spot,
            alarm_tolerance_minutes=10,
            recovery_good_readings=2,
        )
        self.t0 = datetime(2026, 11, 16, 9, 0, tzinfo=BELGRADE)
        self.client.force_login(self.staff)

    def test_temperatures_show_manual_source_and_history_link(self):
        page = self.client.get(reverse('temperatures'))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'Ručna evidencija')
        self.assertNotContains(page, '+ Unesi merenje')
        self.assertContains(page, 'Nema današnjeg merenja')
        self.assertContains(page, reverse('temperature_spot_history', args=[self.spot.pk]))
        self.assertNotContains(page, 'Istorija i grafikon')
        self.assertNotContains(page, 'Unesi ručno')
        self.assertNotContains(page, 'online')

    def test_humidity_unit_on_history_page(self):
        page = self.client.get(
            reverse('temperature_spot_history', args=[self.spot.pk])
            + f'?period=24h&parameter={MeasurementParameter.HUMIDITY}'
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, '%RH')
        self.assertNotContains(page, '°C')

    def test_active_and_recovered_cards_differ(self):
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot,
                value=Decimal('12'),
                measured_at=self.t0,
                external_measurement_id='ux-a0',
            ),
            ObservationInput(
                cold_spot=self.spot,
                value=Decimal('13'),
                measured_at=self.t0 + timedelta(minutes=10),
                external_measurement_id='ux-a10',
            ),
        ])
        active = self.client.get(reverse('alerts'))
        self.assertContains(active, 'Aktivan alarm')
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot,
                value=Decimal('6'),
                measured_at=self.t0 + timedelta(minutes=11),
                external_measurement_id='ux-a11',
            ),
            ObservationInput(
                cold_spot=self.spot,
                value=Decimal('5'),
                measured_at=self.t0 + timedelta(minutes=12),
                external_measurement_id='ux-a12',
            ),
        ])
        page = self.client.get(reverse('alerts') + '?tab=needs')
        self.assertContains(page, 'Potrebna reakcija')
        self.assertEqual(page.context['episode_counts']['active'], 0)
        self.assertEqual(page.context['alerts_tab'], 'needs')
        # Jedna epizoda — ne duplirana u više sekcija
        total_cards = (
            len(page.context['episode_active'])
            + len(page.context['episode_needs_handling'])
            + len(page.context['episode_history'])
        )
        self.assertEqual(total_cards, 1)

    def test_detail_simple_reaction_flow_and_single_back(self):
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot,
                value=Decimal('12'),
                measured_at=self.t0,
                external_measurement_id='ux-d0',
            ),
            ObservationInput(
                cold_spot=self.spot,
                value=Decimal('13'),
                measured_at=self.t0 + timedelta(minutes=10),
                external_measurement_id='ux-d10',
            ),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot)
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertNotContains(detail, 'Potvrdi alarm')
        self.assertNotContains(detail, 'Kreiraj korektivnu meru (OB-01)')
        self.assertContains(detail, 'Reakcija')
        self.assertContains(detail, 'Jedina obavezna ljudska akcija')
        self.assertContains(detail, 'Aktivan alarm')
        self.assertContains(detail, 'Bez reakcije')
        self.assertContains(detail, 'Poslednje očitavanje u epizodi')
        self.assertContains(detail, 'Tehnički detalji')
        self.assertContains(detail, 'Pregled događaja')
        self.assertNotContains(detail, 'episode-status-card')
        self.assertNotContains(detail, 'Oporavljeno · obrađeno')
        self.assertEqual(detail.context['detail']['tech_status'], 'Aktivan alarm')
        self.assertNotContains(detail, 'Verifikovano')
        self.assertEqual(detail.context['back_url'], reverse('alerts'))
        # Jedan mehanizam nazad: header back_url, bez inline ← linka
        self.assertNotContains(detail, '← Alerti')
        self.assertNotContains(detail, 'Nazad na alarme')
        self.assertContains(detail, 'back-btn')

    def test_detail_recovered_ack_reaction_and_chart_markers(self):
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot,
                value=Decimal('12'),
                measured_at=self.t0,
                external_measurement_id='sim-ux-r0',
            ),
            ObservationInput(
                cold_spot=self.spot,
                value=Decimal('13'),
                measured_at=self.t0 + timedelta(minutes=10),
                external_measurement_id='sim-ux-r10',
            ),
            ObservationInput(
                cold_spot=self.spot,
                value=Decimal('6'),
                measured_at=self.t0 + timedelta(minutes=11),
                external_measurement_id='sim-ux-r11',
            ),
            ObservationInput(
                cold_spot=self.spot,
                value=Decimal('5'),
                measured_at=self.t0 + timedelta(minutes=12),
                external_measurement_id='sim-ux-r12',
            ),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot)
        self.assertIsNotNone(ep.recovered_at)
        acknowledge_alarm(self.org, self.staff, ep)
        record_alarm_reaction(self.org, self.staff, ep, 'Proverena vrata vitrine')

        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertEqual(detail.status_code, 200)
        html = detail.content.decode()
        self.assertIn('Rešeno', html)
        self.assertNotIn('Potvrdi alarm', html)
        self.assertNotIn('Kreiraj korektivnu meru (OB-01)', html)
        self.assertIn('Reakcija evidentirana', html)
        self.assertIn('Proverena vrata vitrine', html)
        self.assertIn('Poslednje očitavanje u epizodi', html)
        self.assertIn('Početak', html)
        self.assertIn('Aktivacija', html)
        self.assertIn('temp-history-chart', html)
        self.assertIn('chart-mark-start', html)
        self.assertIn('chart-mark-trigger', html)
        self.assertIn('chart-mark-recover', html)
        self.assertIn('Simulacija', html)
        self.assertIn('simulirana', html.lower())
        self.assertNotIn('episode-status-card', html)
        self.assertIn('"triggered_at"', detail.context['chart_json'])
        self.assertIn('"started_at"', detail.context['chart_json'])
        self.assertIn('"recovered_at"', detail.context['chart_json'])
        self.assertIn('"unit": "\\u00b0C"', detail.context['chart_json'])
        self.assertNotIn('Oporavljeno · obrađeno', html)
        # Lokalno vreme (Belgrade) u kompaktnom pregledu
        self.assertContains(
            detail,
            ep.started_at.astimezone(BELGRADE).strftime('%d.%m. %H:%M'),
        )

    def test_detail_humidity_unit_and_empty_chart_copy(self):
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot,
                value=Decimal('90'),
                measured_at=self.t0,
                parameter=MeasurementParameter.HUMIDITY,
                external_measurement_id='ux-h0',
                min_limit=Decimal('40'),
                max_limit=Decimal('60'),
            ),
            ObservationInput(
                cold_spot=self.spot,
                value=Decimal('91'),
                measured_at=self.t0 + timedelta(minutes=10),
                parameter=MeasurementParameter.HUMIDITY,
                external_measurement_id='ux-h10',
                min_limit=Decimal('40'),
                max_limit=Decimal('60'),
            ),
        ])
        ep = AlarmEpisode.objects.filter(
            cold_spot=self.spot,
            parameter=MeasurementParameter.HUMIDITY,
        ).get()
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, '%RH')
        self.assertContains(detail, 'Aktivan alarm')
        self.assertContains(detail, 'Bez reakcije')
        self.assertNotContains(detail, 'Potvrdi alarm')
        self.assertIn('"unit": "%RH"', detail.context['chart_json'])
        self.assertNotIn('°C', detail.context['chart_json'])
        self.assertNotIn('\\u00b0C', detail.context['chart_json'])

    def test_chart_periods_have_matching_window(self):
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot,
                value=Decimal('5'),
                measured_at=self.t0,
                external_measurement_id='ux-p0',
            ),
        ])
        for period, hours in (('24h', 24), ('7d', 24 * 7), ('30d', 24 * 30)):
            page = self.client.get(
                reverse('temperature_spot_history', args=[self.spot.pk]) + f'?period={period}'
            )
            self.assertEqual(page.status_code, 200)
            self.assertEqual(page.context['period'], period)
            if page.context['chart_json']:
                self.assertIn(f'"period": "{period}"', page.context['chart_json'])
                self.assertIn('"unit":', page.context['chart_json'])
            else:
                self.assertContains(page, 'Nema merenja u izabranom periodu')
                self.assertContains(page, 'empty-state')
