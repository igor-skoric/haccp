"""Ručni OB-10 faze: nova merenja → AlarmEpisode; reakcija ≠ temperaturni oporavak."""

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from ops.alarm_episodes import record_alarm_reaction
from ops.models import AlarmEpisode, TemperatureReading
from ops.scheduling import BELGRADE
from ops.temperatures import seed_default_cold_spots, open_alerts, record_temperature
from organizations.models import Industry, Organization, OrganizationSettings

NOW = datetime(2026, 11, 18, 14, 0, tzinfo=BELGRADE)


class ManualAlertPhaseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.get(code='kafic')
        cls.org = Organization.objects.create(name='Faze Org', industry=industry)
        cls.other = Organization.objects.create(name='Tuđe Faze', industry=industry)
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
            username='faze-radnik',
            password='test-pass',
            organization=cls.org,
            role=User.Role.STAFF,
        )
        cls.other_staff = User.objects.create_user(
            username='faze-tudi',
            password='test-pass',
            organization=cls.other,
            role=User.Role.STAFF,
        )
        seed_default_cold_spots(cls.org)
        seed_default_cold_spots(cls.other)
        cls.spot = cls.org.cold_spots.order_by('sort_order', 'pk').first()
        cls.spot_b = cls.org.cold_spots.order_by('sort_order', 'pk')[1]

    def setUp(self):
        self.client.force_login(self.staff)

    def freeze(self, moment=NOW):
        """Uskladi timezone.now / localdate / task_clock_date sa fiksnim NOW."""

        def _now():
            return moment

        def _localdate():
            return timezone.localtime(moment, BELGRADE).date()

        return patch.multiple(
            'django.utils.timezone',
            now=_now,
            localdate=_localdate,
        )

    def test_nine_degrees_without_reaction(self):
        reading = record_temperature(self.org, self.staff, self.spot, '9.0', when=NOW)
        ep = AlarmEpisode.objects.get(organization=self.org, source=AlarmEpisode.Source.MANUAL)
        self.assertTrue(ep.is_active_alarm)
        self.assertFalse(ep.has_reaction)
        self.assertTrue(reading.alert_open)
        self.assertEqual(
            [a for a in open_alerts(self.org, today=NOW.date()) if a.get('phase') != 'missing'],
            [],
        )

        page = self.client.get(reverse('alerts') + '?tab=active')
        self.assertContains(page, 'Aktivan alarm')
        self.assertContains(page, 'Ručno OB-10')
        self.assertContains(page, reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertNotContains(page, 'Zatvoren')

        home = self.client.get(reverse('today'))
        self.assertEqual(home.context['attention']['primary']['kind'], 'episode')
        self.assertEqual(home.context['attention']['primary']['title'], 'Temperatura iznad granice')

    def test_reaction_without_remeasurement(self):
        with self.freeze():
            reading = record_temperature(self.org, self.staff, self.spot, '9.0', when=NOW)
            ep = AlarmEpisode.objects.get(organization=self.org, source=AlarmEpisode.Source.MANUAL)
            response = self.client.post(reverse('alarm_episode_react', args=[ep.pk]), {
                'note': 'Proizvodi premešteni',
            })
            self.assertEqual(response.status_code, 302)
            ep.refresh_from_db()
            self.assertTrue(ep.has_reaction)
            self.assertIsNone(ep.recovered_at)
            self.assertTrue(ep.is_active_alarm)
            reading.refresh_from_db()
            self.assertEqual(reading.value_c, Decimal('9.0'))

            page = self.client.get(reverse('alerts') + '?tab=active')
            self.assertContains(page, 'Aktivan alarm')
            self.assertContains(page, 'Reakcija evidentirana')
            detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
            self.assertContains(detail, 'Proizvodi premešteni')
            self.assertContains(
                detail,
                'Alarm se zatvara kad novo merenje potvrdi temperaturu u granicama',
            )

            home = self.client.get(reverse('today'))
            self.assertEqual(home.context['attention']['primary']['kind'], 'episode')
            self.assertEqual(home.context['temp_status']['tone'], 'bad')

    def test_reaction_then_within_limits(self):
        first = record_temperature(self.org, self.staff, self.spot, '9.0', when=NOW)
        ep = AlarmEpisode.objects.get(organization=self.org, source=AlarmEpisode.Source.MANUAL)
        self.client.post(reverse('alarm_episode_react', args=[ep.pk]), {
            'note': 'Vrata zatvorena',
        })
        second = record_temperature(
            self.org, self.staff, self.spot, '5.0', when=NOW + timedelta(minutes=20),
        )
        self.assertNotEqual(first.pk, second.pk)
        ep.refresh_from_db()
        self.assertIsNotNone(ep.recovered_at)
        self.assertTrue(ep.has_reaction)

        page = self.client.get(reverse('alerts') + '?tab=history')
        self.assertContains(page, 'Rešeno')
        home = self.client.get(reverse('today'))
        self.assertNotEqual(
            home.context['attention'] and home.context['attention']['primary']['kind'],
            'reading',
        )

    def test_reaction_then_still_out_of_range(self):
        first = record_temperature(self.org, self.staff, self.spot, '9.0', when=NOW)
        ep = AlarmEpisode.objects.get(organization=self.org, source=AlarmEpisode.Source.MANUAL)
        self.client.post(reverse('alarm_episode_react', args=[ep.pk]), {
            'note': 'Provera uređaja',
        })
        second = record_temperature(
            self.org, self.staff, self.spot, '10.0', when=NOW + timedelta(minutes=15),
        )
        ep.refresh_from_db()
        self.assertIsNone(ep.recovered_at)
        self.assertEqual(ep.violating_reading_count, 2)
        self.assertEqual(TemperatureReading.objects.filter(organization=self.org).count(), 2)
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.org, source=AlarmEpisode.Source.MANUAL,
            ).count(),
            1,
        )
        self.assertNotEqual(first.pk, second.pk)

    def test_multiple_deviations_same_day(self):
        record_temperature(self.org, self.staff, self.spot, '9.0', when=NOW)
        record_temperature(
            self.org, self.staff, self.spot_b, '1.0', when=NOW + timedelta(minutes=1),
        )
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.org, source=AlarmEpisode.Source.MANUAL,
            ).count(),
            2,
        )
        page = self.client.get(reverse('alerts') + '?tab=active')
        self.assertEqual(page.context['episode_counts']['active'], 2)

    def test_preserves_original_and_tenant_isolation(self):
        reading = record_temperature(self.org, self.staff, self.spot, '9.0', when=NOW)
        ep = AlarmEpisode.objects.get(organization=self.org, source=AlarmEpisode.Source.MANUAL)
        record_alarm_reaction(self.org, self.staff, ep, 'Lokalna reakcija')
        reading.refresh_from_db()
        ep.refresh_from_db()
        original_at = reading.recorded_at
        ep_note = ep.reaction_note
        self.assertEqual(ep_note, 'Lokalna reakcija')

        foreign = record_temperature(
            self.other, self.other_staff, self.other.cold_spots.first(), '9.5', when=NOW,
        )
        self.client.force_login(self.other_staff)
        denied = self.client.post(reverse('alarm_episode_react', args=[ep.pk]), {
            'note': 'Tuđa izmena',
        })
        self.assertEqual(denied.status_code, 404)
        reading.refresh_from_db()
        ep.refresh_from_db()
        self.assertEqual(ep.reaction_note, ep_note)
        self.assertEqual(reading.recorded_at, original_at)
        self.assertEqual(reading.value_c, Decimal('9.0'))

        self.assertEqual(
            AlarmEpisode.objects.filter(organization=self.org).count(),
            1,
        )
        self.assertEqual(
            AlarmEpisode.objects.filter(organization=self.other).count(),
            1,
        )
        self.assertNotEqual(
            AlarmEpisode.objects.get(organization=self.other).pk,
            ep.pk,
        )
        self.assertEqual(foreign.organization_id, self.other.pk)
