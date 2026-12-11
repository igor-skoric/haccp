from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from ops.alarm_episodes import ObservationInput, process_observations, record_alarm_reaction
from ops.models import AlarmEpisode, AlarmEpisodeReaction, ColdSpot, MeasurementParameter
from ops.temperatures import seed_default_cold_spots, open_alerts, record_temperature, update_cold_spot_config
from organizations.models import Industry, Organization, OrganizationSettings

BELGRADE = ZoneInfo('Europe/Belgrade')


class AlarmEpisodeUITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.create(code='alarm-ui', name='Alarm UI')
        cls.org_a = Organization.objects.create(name='UI Org A', industry=industry)
        cls.org_b = Organization.objects.create(name='UI Org B', industry=industry)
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
            username='ui-owner-a',
            password='test-pass',
            organization=cls.org_a,
            role=User.Role.OWNER,
        )
        cls.staff_a = User.objects.create_user(
            username='ui-staff-a',
            password='test-pass',
            organization=cls.org_a,
            role=User.Role.STAFF,
        )
        cls.owner_b = User.objects.create_user(
            username='ui-owner-b',
            password='test-pass',
            organization=cls.org_b,
            role=User.Role.OWNER,
        )
        seed_default_cold_spots(cls.org_a)
        seed_default_cold_spots(cls.org_b)
        cls.spot_a1, cls.spot_a2 = list(
            ColdSpot.objects.filter(organization=cls.org_a).order_by('sort_order', 'pk')[:2]
        )
        cls.spot_b1 = ColdSpot.objects.filter(organization=cls.org_b).first()

    def setUp(self):
        update_cold_spot_config(
            self.org_a,
            self.owner_a,
            self.spot_a1,
            alarm_tolerance_minutes=10,
            recovery_good_readings=2,
        )
        update_cold_spot_config(
            self.org_a,
            self.owner_a,
            self.spot_a2,
            alarm_tolerance_minutes=10,
            recovery_good_readings=2,
        )
        self.t0 = datetime(2026, 11, 16, 12, 0, tzinfo=BELGRADE)
        self.client.force_login(self.staff_a)

    def _obs(self, spot, value, minutes, *, parameter=MeasurementParameter.TEMPERATURE, **kwargs):
        return ObservationInput(
            cold_spot=spot,
            value=Decimal(str(value)),
            measured_at=self.t0 + timedelta(minutes=minutes),
            parameter=parameter,
            **kwargs,
        )

    def _active_episode(self, spot=None):
        spot = spot or self.spot_a1
        process_observations(self.org_a, [
            self._obs(spot, 12, 0, external_measurement_id=f'ui-a-{spot.pk}-0'),
            self._obs(spot, 13, 10, external_measurement_id=f'ui-a-{spot.pk}-10'),
        ])
        return AlarmEpisode.objects.get(cold_spot=spot, triggered_at__isnull=False)

    def test_empty_alerts_page(self):
        response = self.client.get(reverse('alerts'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['alerts_tab'], 'active')
        self.assertContains(response, 'Nema aktivnih alarma')
        self.assertContains(response, 'alerts-stats')
        self.assertContains(response, 'alerts-tabs')
        self.assertNotContains(response, 'Ručni OB-10')
        self.assertContains(response, '?tab=active')
        self.assertContains(response, '?tab=needs')
        self.assertContains(response, '?tab=history')
        self.assertNotContains(response, '?tab=manual')
        self.assertEqual(response.context['episode_counts']['active'], 0)
        needs = self.client.get(reverse('alerts') + '?tab=needs')
        self.assertContains(needs, 'Nema stavki sa potrebnom reakcijom')
        history = self.client.get(reverse('alerts') + '?tab=history')
        self.assertContains(history, 'Još nema rešenih alarma')
        # Stari link ?tab=manual → Aktivni
        manual = self.client.get(reverse('alerts') + '?tab=manual')
        self.assertEqual(manual.status_code, 302)
        self.assertIn('tab=active', manual.url)

    def test_active_episodes_listed(self):
        ep = self._active_episode()
        response = self.client.get(reverse('alerts'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['alerts_tab'], 'active')
        self.assertEqual(response.context['episode_counts']['active'], 1)
        self.assertContains(response, str(self.spot_a1))
        self.assertContains(response, reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertContains(response, 'Aktivan alarm')
        # Ostali tabovi ne prikazuju aktivnu karticu u sadržaju
        other = self.client.get(reverse('alerts') + '?tab=history')
        self.assertNotContains(other, reverse('alarm_episode_detail', args=[ep.pk]))

    def test_recovered_without_reaction_needs_handling(self):
        process_observations(self.org_a, [
            self._obs(self.spot_a1, 12, 0, external_measurement_id='need-0'),
            self._obs(self.spot_a1, 13, 10, external_measurement_id='need-10'),
            self._obs(self.spot_a1, 5, 11, external_measurement_id='need-11'),
            self._obs(self.spot_a1, 4, 12, external_measurement_id='need-12'),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot_a1)
        self.assertIsNotNone(ep.recovered_at)
        response = self.client.get(reverse('alerts') + '?tab=needs')
        self.assertEqual(response.context['alerts_tab'], 'needs')
        self.assertEqual(response.context['episode_counts']['active'], 0)
        self.assertEqual(response.context['episode_counts']['needs_handling'], 1)
        self.assertEqual(response.context['episode_counts']['history'], 0)
        self.assertContains(response, 'Potrebna reakcija')
        self.assertContains(response, reverse('alarm_episode_detail', args=[ep.pk]))
        active_tab = self.client.get(reverse('alerts') + '?tab=active')
        self.assertContains(active_tab, 'Nema aktivnih alarma')
        self.assertNotContains(active_tab, reverse('alarm_episode_detail', args=[ep.pk]))

    def test_short_candidate_not_shown_as_alarm(self):
        process_observations(self.org_a, [
            self._obs(self.spot_a1, 12, 0, external_measurement_id='cand-0'),
            self._obs(self.spot_a1, 5, 3, external_measurement_id='cand-3'),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot_a1)
        self.assertIsNone(ep.triggered_at)
        response = self.client.get(reverse('alerts'))
        self.assertEqual(response.context['episode_counts']['active'], 0)
        self.assertNotContains(response, reverse('alarm_episode_detail', args=[ep.pk]))
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertEqual(detail.status_code, 404)

    def test_different_parameters_on_same_spot(self):
        process_observations(self.org_a, [
            self._obs(self.spot_a1, 12, 0, external_measurement_id='p-t0'),
            self._obs(self.spot_a1, 13, 10, external_measurement_id='p-t10'),
            self._obs(
                self.spot_a1,
                80,
                0,
                parameter=MeasurementParameter.HUMIDITY,
                external_measurement_id='p-h0',
                min_limit=Decimal('40'),
                max_limit=Decimal('60'),
            ),
            self._obs(
                self.spot_a1,
                82,
                10,
                parameter=MeasurementParameter.HUMIDITY,
                external_measurement_id='p-h10',
                min_limit=Decimal('40'),
                max_limit=Decimal('60'),
            ),
        ])
        response = self.client.get(reverse('alerts'))
        self.assertEqual(response.context['episode_counts']['active'], 2)
        self.assertContains(response, 'Temperatura')
        self.assertContains(response, 'Relativna vlažnost')
        self.assertContains(response, '%RH')
        self.assertContains(response, '°C')

    def test_acknowledge_via_post(self):
        ep = self._active_episode()
        url = reverse('alarm_episode_acknowledge', args=[ep.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        response = self.client.post(url)
        self.assertEqual(response.status_code, 302)
        ep.refresh_from_db()
        self.assertEqual(ep.acknowledged_by_id, self.staff_a.pk)
        self.assertIsNotNone(ep.acknowledged_at)

    def test_repeated_acknowledge_keeps_original(self):
        ep = self._active_episode()
        url = reverse('alarm_episode_acknowledge', args=[ep.pk])
        self.client.post(url)
        ep.refresh_from_db()
        first_by = ep.acknowledged_by_id
        first_at = ep.acknowledged_at
        self.client.force_login(self.owner_a)
        self.client.post(url)
        ep.refresh_from_db()
        self.assertEqual(ep.acknowledged_by_id, first_by)
        self.assertEqual(ep.acknowledged_at, first_at)

    def test_single_reaction_on_detail_rejects_second(self):
        ep = self._active_episode()
        react_url = reverse('alarm_episode_react', args=[ep.pk])
        self.client.post(react_url, {'note': 'Proverio vrata'})
        self.client.force_login(self.owner_a)
        second = self.client.post(react_url, {'note': 'Pozvan serviser'}, follow=True)
        self.assertEqual(second.status_code, 200)
        self.assertContains(second, 'Proverio vrata')
        self.assertNotContains(second, 'Pozvan serviser')
        self.assertContains(second, 'Dozvoljena je samo jedna')
        self.assertEqual(AlarmEpisodeReaction.objects.filter(episode=ep).count(), 1)

    def test_history_after_reaction_on_recovered(self):
        process_observations(self.org_a, [
            self._obs(self.spot_a1, 12, 0, external_measurement_id='hist-0'),
            self._obs(self.spot_a1, 13, 10, external_measurement_id='hist-10'),
            self._obs(self.spot_a1, 5, 11, external_measurement_id='hist-11'),
            self._obs(self.spot_a1, 4, 12, external_measurement_id='hist-12'),
        ])
        ep = AlarmEpisode.objects.get(cold_spot=self.spot_a1)
        record_alarm_reaction(self.org_a, self.staff_a, ep, 'Sve u redu')
        response = self.client.get(reverse('alerts') + '?tab=history')
        self.assertEqual(response.context['alerts_tab'], 'history')
        self.assertEqual(response.context['episode_counts']['needs_handling'], 0)
        self.assertEqual(response.context['episode_counts']['history'], 1)
        self.assertContains(response, 'Istorija')
        self.assertContains(response, reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertContains(response, 'Rešeno')

    def test_tenant_isolation_404(self):
        ep = self._active_episode()
        self.client.force_login(self.owner_b)
        self.assertEqual(
            self.client.get(reverse('alarm_episode_detail', args=[ep.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(reverse('alarm_episode_acknowledge', args=[ep.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                reverse('alarm_episode_react', args=[ep.pk]),
                {'note': 'Tuđe'},
            ).status_code,
            404,
        )

    def test_staff_and_owner_can_open_alerts(self):
        self.assertEqual(self.client.get(reverse('alerts')).status_code, 200)
        self.client.force_login(self.owner_a)
        self.assertEqual(self.client.get(reverse('alerts')).status_code, 200)

    def test_csrf_required_for_mutations(self):
        ep = self._active_episode()
        csrf_client = self.client_class(enforce_csrf_checks=True)
        csrf_client.force_login(self.staff_a)
        ack = csrf_client.post(reverse('alarm_episode_acknowledge', args=[ep.pk]))
        self.assertEqual(ack.status_code, 403)
        react = csrf_client.post(
            reverse('alarm_episode_react', args=[ep.pk]),
            {'note': 'Bez CSRF'},
        )
        self.assertEqual(react.status_code, 403)

    def test_manual_alerts_preserved(self):
        reading = record_temperature(self.org_a, self.staff_a, self.spot_a1, Decimal('11.0'))
        self.assertEqual(len([a for a in open_alerts(self.org_a) if a.get('reading_id') == reading.pk]), 0)
        ep = AlarmEpisode.objects.get(organization=self.org_a, source=AlarmEpisode.Source.MANUAL)
        response = self.client.get(reverse('alerts') + '?tab=active')
        self.assertEqual(response.context['alerts_tab'], 'active')
        self.assertContains(response, 'Ručno OB-10')
        self.assertContains(response, 'Aktivan alarm')
        self.assertContains(response, reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertContains(response, '11')
        self.assertEqual(response.context['episode_counts']['active'], 1)

    def test_alerts_tab_query_fallback(self):
        response = self.client.get(reverse('alerts') + '?tab=unknown')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['alerts_tab'], 'active')
        self.assertContains(response, 'Nema aktivnih alarma')
        self.assertEqual(response.context['episode_counts']['active'], 0)
