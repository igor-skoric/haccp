"""A2b: UI terminologija — reakcija ≠ oporavak ≠ OB-01."""

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from ops.alarm_episodes import episode_card, record_alarm_reaction
from ops.models import AlarmEpisode
from ops.scheduling import BELGRADE
from ops.temperatures import seed_default_cold_spots, record_temperature
from organizations.models import Industry, Organization, OrganizationSettings

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=BELGRADE)


class A2bAlarmTerminologyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.get(code='kafic')
        cls.org = Organization.objects.create(name='A2b Term Org', industry=industry)
        OrganizationSettings.objects.create(
            organization=cls.org,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        cls.staff = User.objects.create_user(
            username='a2b-term-staff',
            password='test-pass',
            organization=cls.org,
            role=User.Role.STAFF,
        )
        seed_default_cold_spots(cls.org)
        cls.spot = cls.org.cold_spots.order_by('sort_order', 'pk').first()

    def setUp(self):
        self.client.force_login(self.staff)

    def freeze(self, moment=NOW):
        def _now():
            return moment

        def _localdate():
            return timezone.localtime(moment, BELGRADE).date()

        return patch.multiple(
            'django.utils.timezone',
            now=_now,
            localdate=_localdate,
        )

    def test_labels_active_with_reaction_still_active(self):
        with self.freeze():
            record_temperature(self.org, self.staff, self.spot, '9.0', when=NOW)
            ep = AlarmEpisode.objects.get(organization=self.org)
            record_alarm_reaction(self.org, self.staff, ep, 'Proizvodi premešteni')
            ep.refresh_from_db()
            card = episode_card(ep)
            self.assertEqual(card['tech_status'], 'Aktivan alarm')
            self.assertTrue(card['has_reaction'])

            page = self.client.get(reverse('alerts') + '?tab=active')
            self.assertContains(page, 'Aktivan alarm')
            self.assertContains(page, 'Reakcija evidentirana')
            self.assertEqual(
                {item['tech_status'] for item in page.context['alert_items']},
                {'Aktivan alarm'},
            )

            detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
            self.assertContains(detail, 'Aktivan alarm')
            self.assertContains(detail, 'Alarm se zatvara kad novo merenje potvrdi temperaturu u granicama')
            self.assertContains(detail, 'Jedina obavezna ljudska akcija')
            self.assertNotContains(detail, 'Kreiraj korektivnu meru (OB-01)')
            self.assertNotContains(detail, 'Reakcija / korektivna mera')
            self.assertEqual(detail.context['detail']['tech_status'], 'Aktivan alarm')

    def test_labels_normalized_without_reaction(self):
        with self.freeze():
            record_temperature(self.org, self.staff, self.spot, '9.0', when=NOW)
            record_temperature(
                self.org, self.staff, self.spot, '5.0', when=NOW + timedelta(minutes=10),
            )
            ep = AlarmEpisode.objects.get(organization=self.org)
            self.assertEqual(episode_card(ep)['tech_status'], 'Potrebna reakcija')

            page = self.client.get(reverse('alerts') + '?tab=needs')
            self.assertContains(page, 'Potrebna reakcija')
            self.assertNotContains(page, 'Oporavljeno — čeka obradu')

    def test_labels_resolved_requires_reaction_and_normalization(self):
        with self.freeze():
            record_temperature(self.org, self.staff, self.spot, '9.0', when=NOW)
            ep = AlarmEpisode.objects.get(organization=self.org)
            record_alarm_reaction(self.org, self.staff, ep, 'Vrata zatvorena')
            record_temperature(
                self.org, self.staff, self.spot, '5.0', when=NOW + timedelta(minutes=15),
            )
            ep.refresh_from_db()
            self.assertEqual(episode_card(ep)['tech_status'], 'Rešeno')

            page = self.client.get(reverse('alerts') + '?tab=history')
            self.assertContains(page, 'Rešeno')
            self.assertNotContains(page, 'Oporavljeno · obrađeno')

    def test_alerts_board_counters_use_new_terms(self):
        with self.freeze():
            page = self.client.get(reverse('alerts'))
            self.assertContains(page, 'Potrebna reakcija')
            self.assertContains(page, 'Rešeno')
            self.assertNotContains(page, 'Čeka obradu')
            self.assertNotContains(page, 'Obrađeno')

    def test_corrective_list_does_not_equate_ob01_with_reaction(self):
        page = self.client.get(reverse('corrective_list'))
        self.assertContains(page, 'OB-01 je formalni nalog')
        self.assertNotContains(page, 'kada treba dokumentovati reakciju')
