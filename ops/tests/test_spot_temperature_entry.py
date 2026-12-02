"""Ručni OB-10 unos na detalju merne pozicije."""

from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.urls import reverse
from accounts.models import User
from ops.models import ColdSpot, TaskOccurrence, TemperatureReading
from ops.scheduling import assign_organization_tasks, ensure_occurrences
from ops.temperatures import seed_default_cold_spots
from organizations.models import Industry, Organization, OrganizationSettings

BELGRADE = ZoneInfo('Europe/Belgrade')
NOW = datetime(2026, 11, 18, 15, 0, tzinfo=BELGRADE)


class SpotTemperatureEntryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.get(code='kafic')
        cls.org = Organization.objects.create(
            name='Spot Unos',
            industry=industry,
            tasks_started_on=NOW.date(),
        )
        cls.other = Organization.objects.create(
            name='Tuđi Spot',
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
            username='spot-radnik',
            password='test-pass',
            organization=cls.org,
            role=User.Role.STAFF,
        )
        cls.other_staff = User.objects.create_user(
            username='spot-tudi',
            password='test-pass',
            organization=cls.other,
            role=User.Role.STAFF,
        )
        cls.orphan = User.objects.create_user(
            username='spot-orphan',
            password='test-pass',
            role=User.Role.STAFF,
        )
        seed_default_cold_spots(cls.org)
        seed_default_cold_spots(cls.other)
        assign_organization_tasks(cls.org, on_date=NOW.date())
        ensure_occurrences(cls.org, today=NOW.date())
        cls.spot = ColdSpot.objects.filter(organization=cls.org).order_by('sort_order', 'pk').first()
        cls.other_spot = ColdSpot.objects.filter(organization=cls.other).order_by('pk').first()
        cls.spots = list(
            ColdSpot.objects.filter(organization=cls.org, is_active=True).order_by('sort_order', 'pk')
        )

    def setUp(self):
        self.client.force_login(self.staff)

    def detail_url(self, spot=None, **query):
        spot = spot or self.spot
        url = reverse('temperature_spot_history', args=[spot.pk])
        params = {'period': '24h', 'parameter': 'temperature', **query}
        q = '&'.join(f'{key}={value}' for key, value in params.items())
        return f'{url}?{q}'

    @contextmanager
    def at_now(self):
        with (
            patch('ops.temperatures.timezone.now', return_value=NOW),
            patch('ops.temperature_board.timezone.now', return_value=NOW),
            patch('ops.measurement_series.timezone.now', return_value=NOW),
        ):
            yield

    def test_list_links_to_detail(self):
        page = self.client.get(reverse('temperatures'))
        history = reverse('temperature_spot_history', args=[self.spot.pk])
        self.assertContains(page, history)
        self.assertContains(page, f'class="temps-spot temp-')
        self.assertNotContains(page, 'Detalji i istorija')
        self.assertNotContains(page, 'id="rucni-unos"')
        self.assertNotContains(page, 'Ručna evidencija')

    def test_open_detail_and_add_without_dropdown(self):
        page = self.client.get(self.detail_url())
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, str(self.spot))
        self.assertContains(page, 'Unesi merenje')
        self.assertContains(page, 'id="novo-merenje"')
        self.assertContains(page, 'spot-entry-modal')
        self.assertContains(page, 'spot-status-card')
        self.assertContains(page, 'spot-detail-icon')
        self.assertContains(page, 'Istorija merenja')
        self.assertContains(page, 'spot-history-icon')
        self.assertContains(page, 'Novo merenje')
        self.assertNotContains(page, 'Ručni unos')
        self.assertNotContains(page, 'name="cold_spot"')
        self.assertContains(page, 'name="value_c"')
        self.assertContains(page, 'name="manual_context"')
        self.assertEqual(page.context['back_url'], reverse('temperatures'))
        self.assertTrue(page.context['can_add_reading'])
        self.assertFalse(page.context['manual_form_open'])
        self.assertNotContains(page, 'data-open>', html=False)
        self.assertNotContains(page, 'data-open ', html=False)

        with self.at_now():
            saved = self.client.post(self.detail_url(), {
                'value_c': '5.0',
                'manual_context': '',
                'corrective_action': '',
            })
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(saved.url, self.detail_url())
        reading = TemperatureReading.objects.get(organization=self.org, cold_spot=self.spot)
        self.assertEqual(reading.value_c, Decimal('5.0'))
        self.assertEqual(reading.cold_spot_id, self.spot.pk)

        with self.at_now():
            after = self.client.get(self.detail_url())
        self.assertContains(after, '5,0')
        self.assertContains(after, 'U granicama')
        self.assertContains(after, 'period=24h')
        self.assertContains(after, 'period=7d')
        self.assertContains(after, 'period=30d')

    def test_wrong_and_foreign_spot(self):
        self.assertEqual(self.client.get(reverse('temperature_spot_history', args=[999999])).status_code, 404)
        self.assertEqual(self.client.get(self.detail_url(self.other_spot)).status_code, 404)
        self.assertEqual(
            self.client.post(self.detail_url(self.other_spot), {'value_c': '4.0'}).status_code,
            404,
        )

    def test_permissions_csrf_and_get_readonly(self):
        before = TemperatureReading.objects.count()
        self.assertEqual(self.client.get(self.detail_url()).status_code, 200)
        self.assertEqual(TemperatureReading.objects.count(), before)

        csrf = self.client_class(enforce_csrf_checks=True)
        csrf.force_login(self.staff)
        self.assertEqual(csrf.post(self.detail_url(), {'value_c': '4.0'}).status_code, 403)

        self.client.force_login(self.orphan)
        self.assertEqual(self.client.get(self.detail_url()).status_code, 403)
        self.assertEqual(self.client.post(self.detail_url(), {'value_c': '4.0'}).status_code, 403)

        self.spot.is_active = False
        self.spot.save(update_fields=['is_active'])
        self.client.force_login(self.staff)
        page = self.client.get(self.detail_url())
        self.assertEqual(page.status_code, 200)
        self.assertFalse(page.context['can_add_reading'])
        self.assertEqual(self.client.post(self.detail_url(), {'value_c': '4.0'}).status_code, 403)

    def test_validation_keeps_form_open(self):
        response = self.client.post(self.detail_url(), {
            'value_c': '',
            'manual_context': '',
            'corrective_action': '',
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['manual_form_open'])
        self.assertContains(response, 'id="novo-merenje"')
        self.assertContains(response, 'data-open')
        self.assertContains(response, 'spot-entry-modal')
        self.assertFalse(TemperatureReading.objects.filter(organization=self.org).exists())

    def test_out_of_range_and_t1_completion(self):
        occurrence = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task__definition__code='t1',
            period_start=NOW.date(),
        )
        self.assertEqual(occurrence.status, TaskOccurrence.Status.OPEN)

        with self.at_now():
            first = self.client.post(self.detail_url(self.spots[0]), {
                'value_c': '9.0',
                'manual_context': '',
                'corrective_action': '',
            })
        self.assertEqual(first.status_code, 302)
        reading = TemperatureReading.objects.get(cold_spot=self.spots[0])
        self.assertFalse(reading.is_within_limits)
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.status, TaskOccurrence.Status.OPEN)

        with self.at_now():
            for spot in self.spots[1:]:
                self.client.post(self.detail_url(spot), {
                    'value_c': '4.0',
                    'manual_context': '',
                    'corrective_action': '',
                })
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.status, TaskOccurrence.Status.DONE)
        done_at = occurrence.done_at

        with self.at_now():
            again = self.client.post(self.detail_url(self.spots[0]), {
                'value_c': '5.0',
                'manual_context': '',
                'corrective_action': '',
            })
        self.assertEqual(again.status_code, 302)
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.status, TaskOccurrence.Status.DONE)
        self.assertEqual(occurrence.done_at, done_at)
        self.assertEqual(
            TemperatureReading.objects.filter(organization=self.org, cold_spot=self.spots[0]).count(),
            2,
        )

    def test_chart_and_history_preserved(self):
        with self.at_now():
            self.client.post(self.detail_url(), {
                'value_c': '4.5',
                'manual_context': '',
                'corrective_action': '',
            })
        page = self.client.get(self.detail_url(period='24h'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, '24h')
        self.assertContains(page, '7 dana')
        self.assertContains(page, '30 dana')
        self.assertTrue(bool(page.context['chart_json']) or page.context['chart_empty'])
        if page.context['chart_json']:
            self.assertContains(page, 'id="temp-history-chart"')
            self.assertContains(page, 'id="temp-history-data"')
