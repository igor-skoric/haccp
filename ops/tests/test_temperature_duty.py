"""t1 u ručnom režimu zavisi od OB-10 merenja, bez promene istorijskog kind=confirm."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from ops.models import AlarmEpisode, ColdSpot, TaskOccurrence, TemperatureReading
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.task_board import load_task_board
from ops.temperatures import seed_default_cold_spots, record_temperature
from organizations.models import Industry, Organization

NOW = datetime(2026, 11, 18, 13, 30, tzinfo=BELGRADE)


class TemperatureDutyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        started = NOW.date()
        self.org = Organization.objects.create(
            name='Ručni Toro',
            industry=self.industry,
            tasks_started_on=started,
        )
        self.other = Organization.objects.create(
            name='Tuđi Toro',
            industry=self.industry,
            tasks_started_on=started,
        )
        self.staff = User.objects.create_user(
            username='rucni-radnik',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        self.other_staff = User.objects.create_user(
            username='tudi-rucni',
            password='test-pass',
            organization=self.other,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=started)
        assign_organization_tasks(self.other, on_date=started)
        seed_default_cold_spots(self.org)
        seed_default_cold_spots(self.other)
        ensure_occurrences(self.org, today=started)
        ensure_occurrences(self.other, today=started)
        self.client.force_login(self.staff)

    def at_now(self):
        return patch('ops.task_board.timezone.now', return_value=NOW)

    def spots(self):
        return list(
            ColdSpot.objects.filter(organization=self.org, is_active=True).order_by('sort_order', 'pk')
        )

    def occurrence(self, org=None):
        return TaskOccurrence.objects.get(
            organization=org or self.org,
            organization_task__definition__code='t1',
            period_start=NOW.date(),
        )

    def measure(self, spots, *, value='4.0', when=NOW):
        for spot in spots:
            record_temperature(self.org, self.staff, spot, value, when=when)

    def test_new_client_without_sensors_links_to_ob10(self):
        with self.at_now():
            home = self.client.get(reverse('today'))
            board = load_task_board(self.org, today=NOW.date(), from_key='today')
        row = next(item for item in board['for_today'] if item.get('code') == 't1')
        self.assertFalse(row['can_confirm'])
        self.assertEqual(row['title'], 'Dnevna kontrola temperatura')
        self.assertIn(row['action_label'], {'Započni merenje', 'Nastavi merenje'})
        self.assertTrue(row['href'])
        self.assertIn('OB-10 · 0/4', row['meta'])
        self.assertEqual(home.context['duties_count'], 2)
        self.assertContains(home, 'Dnevna kontrola temperatura')
        self.assertNotContains(home, reverse('task_done', args=[self.occurrence().pk]))
        denied = self.client.post(reverse('task_done', args=[self.occurrence().pk]), {'next': 'today'})
        self.assertEqual(denied.status_code, 302)
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.OPEN)

    def test_partial_and_full_coverage(self):
        spots = self.spots()
        self.measure(spots[:2])
        with self.at_now():
            board = load_task_board(self.org, today=NOW.date())
        row = next(item for item in board['for_today'] if item.get('code') == 't1')
        self.assertIn('OB-10 · 2/4', row['meta'])
        self.assertFalse(row['can_confirm'])
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.OPEN)

        self.measure(spots[2:])
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.DONE)
        self.assertEqual(self.occurrence().done_by, self.staff)
        self.assertEqual(self.occurrence().done_at, NOW)
        with self.at_now():
            after = self.client.get(reverse('today'))
        self.assertEqual(after.context['duties_count'], 1)
        self.assertEqual(after.context['next_task']['title'], 'Higijena radnog prostora')
        self.assertNotContains(after, 'Dnevna kontrola temperatura')

    def test_out_of_range_still_counts_and_keeps_alarm_episode(self):
        spots = self.spots()
        episode = AlarmEpisode.objects.create(
            organization=self.org,
            cold_spot=spots[0],
            parameter='temperature',
            type=AlarmEpisode.Type.TEMP_HIGH,
            started_at=NOW - timedelta(hours=1),
            triggered_at=NOW - timedelta(minutes=30),
            snapshot_min_c=Decimal('2.0'),
            snapshot_max_c=Decimal('8.0'),
        )
        self.measure(spots[:3], value='4.0')
        record_temperature(self.org, self.staff, spots[3], '12.0', when=NOW)
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.DONE)
        episode.refresh_from_db()
        self.assertIsNone(episode.recovered_at)
        self.assertIsNone(episode.acknowledged_at)
        reading = TemperatureReading.objects.get(cold_spot=spots[3], work_date=NOW.date())
        self.assertFalse(reading.is_within_limits)

    def test_sensor_source_does_not_close_duty(self):
        spots = self.spots()
        for spot in spots:
            record_temperature(
                self.org,
                self.staff,
                spot,
                '4.0',
                when=NOW,
                source=TemperatureReading.Source.SENSOR,
            )
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.OPEN)
        with self.at_now():
            board = load_task_board(self.org, today=NOW.date())
        row = next(item for item in board['for_today'] if item.get('code') == 't1')
        self.assertIn('OB-10 · 0/4', row['meta'])
        self.assertFalse(row['can_confirm'])
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.OPEN)

    def test_idempotent_close_and_tenant_isolation(self):
        spots = self.spots()
        self.measure(spots)
        first = self.occurrence()
        first.refresh_from_db()
        actor = first.done_by
        moment = first.done_at
        self.measure([spots[0]], value='5.0', when=NOW + timedelta(minutes=5))
        first.refresh_from_db()
        self.assertEqual(first.done_by, actor)
        self.assertEqual(first.done_at, moment)

        other = self.occurrence(self.other)
        self.assertEqual(other.status, TaskOccurrence.Status.OPEN)
        self.client.force_login(self.other_staff)
        blocked = self.client.post(reverse('task_done', args=[first.pk]), {'next': 'today'})
        self.assertEqual(blocked.status_code, 404)
        first.refresh_from_db()
        self.assertEqual(first.done_by, actor)

    def test_historical_done_untouched_when_aligning(self):
        past = NOW.date() - timedelta(days=1)
        self.org.tasks_started_on = past
        self.org.save(update_fields=['tasks_started_on'])
        org_task = self.occurrence().organization_task
        org_task.active_from = past
        org_task.save(update_fields=['active_from'])
        window = org_task.activations.get(ended_on__isnull=True)
        window.started_on = past
        window.save(update_fields=['started_on'])
        past_done_at = datetime(2026, 11, 17, 9, 0, tzinfo=BELGRADE)
        past_row = TaskOccurrence.objects.create(
            organization=self.org,
            organization_task=org_task,
            cadence=org_task.definition.cadence,
            period_start=past,
            period_end=past,
            due_at=datetime(2026, 11, 17, 10, 0, tzinfo=BELGRADE),
            status=TaskOccurrence.Status.DONE,
            done_by=self.staff,
            done_at=past_done_at,
        )
        self.measure(self.spots())
        with self.at_now():
            load_task_board(self.org, today=NOW.date())
        past_row.refresh_from_db()
        self.assertEqual(past_row.status, TaskOccurrence.Status.DONE)
        self.assertEqual(past_row.done_at, past_done_at)
        self.assertEqual(past_row.done_by, self.staff)
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.DONE)

    def test_monitoring_toggle_does_not_allow_confirm_bypass(self):
        """B2: nema org-wide IoT Potvrdi — t1 ostaje OPEN bez dokaza."""
        spot = self.spots()[0]
        spot.monitoring_enabled = True
        spot.save(update_fields=['monitoring_enabled'])
        with self.at_now():
            board = load_task_board(self.org, today=NOW.date())
        row = next(item for item in board['for_today'] if item.get('code') == 't1')
        self.assertFalse(row['can_confirm'])
        self.assertIn(row['action_label'], {'Započni merenje', 'Nastavi merenje', 'Status očitavanja'})
        response = self.client.post(reverse('task_done', args=[self.occurrence().pk]), {'next': 'today'})
        self.assertEqual(response.status_code, 302)
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.OPEN)
        self.assertFalse(TemperatureReading.objects.filter(organization=self.org).exists())
