"""Objedinjeni /alerti/: manual + sensor AlarmEpisode; legacy bez epizode."""

from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from ops.alarm_episodes import ObservationInput, process_observations, record_alarm_reaction
from ops.models import AlarmEpisode, ColdSpot, MeasurementParameter, TemperatureReading
from ops.temperatures import (
    ensure_cold_spots,
    open_alerts,
    record_temperature,
    unified_alerts_board,
    update_cold_spot_config,
)
from organizations.models import Industry, Organization, OrganizationSettings

BELGRADE = ZoneInfo('Europe/Belgrade')
NOW = datetime(2026, 11, 18, 15, 0, tzinfo=BELGRADE)


class UnifiedAlertsBoardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.get(code='kafic')
        cls.org = Organization.objects.create(
            name='Unified Alerts',
            industry=industry,
            tasks_started_on=NOW.date(),
        )
        cls.other = Organization.objects.create(
            name='Tuđi Unified',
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
            username='unified-staff',
            password='test-pass',
            organization=cls.org,
            role=User.Role.STAFF,
        )
        cls.owner = User.objects.create_user(
            username='unified-owner',
            password='test-pass',
            organization=cls.org,
            role=User.Role.OWNER,
        )
        cls.other_staff = User.objects.create_user(
            username='unified-other',
            password='test-pass',
            organization=cls.other,
            role=User.Role.STAFF,
        )
        ensure_cold_spots(cls.org)
        ensure_cold_spots(cls.other)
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
        self.client.force_login(self.staff)

    def _obs(self, spot, value, minutes, **kwargs):
        return ObservationInput(
            cold_spot=spot,
            value=Decimal(str(value)),
            measured_at=NOW + timedelta(minutes=minutes),
            parameter=MeasurementParameter.TEMPERATURE,
            **kwargs,
        )

    def test_manual_without_reaction_is_active(self):
        record_temperature(self.org, self.staff, self.spot_a, '9.0', when=NOW)
        self.assertEqual(
            [a for a in open_alerts(self.org, today=NOW.date()) if a.get('phase') != 'missing'],
            [],
        )
        page = self.client.get(reverse('alerts') + '?tab=active')
        self.assertEqual(page.context['episode_counts']['active'], 1)
        self.assertContains(page, 'Aktivan alarm')
        self.assertContains(page, 'Ručno OB-10')
        self.assertEqual(page.context['alert_items'][0]['kind'], 'episode')

    def test_manual_with_reaction_without_recovery_stays_active(self):
        record_temperature(self.org, self.staff, self.spot_a, '9.0', when=NOW)
        ep = AlarmEpisode.objects.get(organization=self.org, source=AlarmEpisode.Source.MANUAL)
        self.client.post(reverse('alarm_episode_react', args=[ep.pk]), {
            'note': 'Proizvodi premešteni',
        })
        board = unified_alerts_board(self.org)
        self.assertEqual(board['counts']['active'], 1)
        self.assertEqual(board['counts']['needs_handling'], 0)
        self.assertEqual(board['counts']['history'], 0)
        page = self.client.get(reverse('alerts') + '?tab=active')
        self.assertContains(page, 'Aktivan alarm')
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertContains(detail, 'Proizvodi premešteni')

    def test_recovered_manual_with_reaction_is_history(self):
        record_temperature(self.org, self.staff, self.spot_a, '9.0', when=NOW)
        ep = AlarmEpisode.objects.get(organization=self.org, source=AlarmEpisode.Source.MANUAL)
        record_alarm_reaction(self.org, self.staff, ep, 'Vrata zatvorena')
        record_temperature(
            self.org, self.staff, self.spot_a, '5.0', when=NOW + timedelta(minutes=20),
        )
        page = self.client.get(reverse('alerts') + '?tab=history')
        self.assertEqual(page.context['episode_counts']['history'], 1)
        self.assertContains(page, 'Oporavljeno · obrađeno')
        self.assertContains(page, 'Ručno OB-10')
        active = self.client.get(reverse('alerts') + '?tab=active')
        self.assertEqual(active.context['episode_counts']['active'], 0)

    def test_recovered_manual_without_reaction_needs_handling(self):
        record_temperature(self.org, self.staff, self.spot_a, '9.0', when=NOW)
        record_temperature(
            self.org, self.staff, self.spot_a, '4.0', when=NOW + timedelta(minutes=15),
        )
        ep = AlarmEpisode.objects.get(organization=self.org, source=AlarmEpisode.Source.MANUAL)
        page = self.client.get(reverse('alerts') + '?tab=needs')
        self.assertEqual(page.context['episode_counts']['needs_handling'], 1)
        self.assertContains(page, 'Oporavljeno — čeka obradu')

        self.client.post(reverse('alarm_episode_react', args=[ep.pk]), {
            'note': 'Naknadna beleška',
        })
        history = self.client.get(reverse('alerts') + '?tab=history')
        self.assertEqual(history.context['episode_counts']['history'], 1)
        self.assertEqual(history.context['episode_counts']['needs_handling'], 0)

    def test_multiple_deviations_same_spot(self):
        record_temperature(self.org, self.staff, self.spot_a, '9.0', when=NOW)
        record_temperature(
            self.org, self.staff, self.spot_a, '10.0', when=NOW + timedelta(minutes=10),
        )
        board = unified_alerts_board(self.org)
        self.assertEqual(board['counts']['active'], 1)
        self.assertEqual(board['active'][0]['violating_reading_count'], 2)

    def test_automatic_episode_and_manual_together(self):
        process_observations(self.org, [
            self._obs(self.spot_a, 12, 0, external_measurement_id='uni-a0'),
            self._obs(self.spot_a, 13, 10, external_measurement_id='uni-a10'),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot_a, source=AlarmEpisode.Source.SENSOR)
        record_temperature(self.org, self.staff, self.spot_b, '9.5', when=NOW)

        board = unified_alerts_board(self.org)
        self.assertEqual(board['counts']['active'], 2)
        kinds = {item['kind'] for item in board['active']}
        self.assertEqual(kinds, {'episode'})
        sources = {item['source'] for item in board['active']}
        self.assertEqual(sources, {AlarmEpisode.Source.SENSOR, AlarmEpisode.Source.MANUAL})

        page = self.client.get(reverse('alerts') + '?tab=active')
        self.assertContains(page, 'Automatski senzor')
        self.assertContains(page, 'Ručno OB-10')
        self.assertContains(page, reverse('alarm_episode_detail', args=[ep.pk]))

    def test_counters_no_duplicate_and_tenant_isolation(self):
        record_temperature(self.org, self.staff, self.spot_a, '9.0', when=NOW)
        record_temperature(self.other, self.other_staff, self.other_spot, '11.0', when=NOW)
        own = unified_alerts_board(self.org)
        foreign = unified_alerts_board(self.other)
        self.assertEqual(own['counts']['active'], 1)
        self.assertEqual(foreign['counts']['active'], 1)
        self.assertNotEqual(own['active'][0]['id'], foreign['active'][0]['id'])

        self.client.force_login(self.other_staff)
        page = self.client.get(reverse('alerts') + '?tab=active')
        self.assertEqual(page.context['episode_counts']['active'], 1)
        foreign_ep = AlarmEpisode.objects.get(organization=self.other)
        self.assertEqual(page.context['alert_items'][0]['id'], foreign_ep.pk)
        self.assertContains(page, '11')
        self.assertNotContains(page, reverse(
            'alarm_episode_detail',
            args=[AlarmEpisode.objects.get(organization=self.org).pk],
        ))

    def test_legacy_manual_tab_redirects(self):
        response = self.client.get(reverse('alerts') + '?tab=manual')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse('alerts') + '?tab=active')

    def test_get_does_not_mutate_and_csrf_on_reaction(self):
        record_temperature(self.org, self.staff, self.spot_a, '9.0', when=NOW)
        ep = AlarmEpisode.objects.get(organization=self.org, source=AlarmEpisode.Source.MANUAL)
        before = ep.reacted_at
        self.assertEqual(self.client.get(reverse('alerts')).status_code, 200)
        ep.refresh_from_db()
        self.assertEqual(ep.reacted_at, before)

        csrf = self.client_class(enforce_csrf_checks=True)
        csrf.force_login(self.staff)
        denied = csrf.post(reverse('alarm_episode_react', args=[ep.pk]), {
            'note': 'Bez CSRF',
        })
        self.assertEqual(denied.status_code, 403)

    def test_episode_recovery_without_reaction_still_needs(self):
        process_observations(self.org, [
            self._obs(self.spot_a, 12, 0, external_measurement_id='need-u0'),
            self._obs(self.spot_a, 13, 10, external_measurement_id='need-u10'),
            self._obs(self.spot_a, 5, 11, external_measurement_id='need-u11'),
            self._obs(self.spot_a, 4, 12, external_measurement_id='need-u12'),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot_a)
        self.assertIsNotNone(ep.recovered_at)
        page = self.client.get(reverse('alerts') + '?tab=needs')
        self.assertEqual(page.context['episode_counts']['needs_handling'], 1)
        record_alarm_reaction(self.org, self.staff, ep, 'Sve uređeno')
        history = self.client.get(reverse('alerts') + '?tab=history')
        self.assertEqual(history.context['episode_counts']['needs_handling'], 0)
        self.assertEqual(history.context['episode_counts']['history'], 1)
