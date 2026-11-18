"""Obrada propuštenih zadataka + rezervni ručni unos OB-10."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from ops.alarm_episodes import ObservationInput, process_observations
from ops.missed_tasks import (
    count_missed_unexplained,
    explain_missed_task,
    review_missed_task,
)
from ops.models import (
    AlarmEpisode,
    MeasurementParameter,
    TaskDefinition,
    TaskMissedEvent,
    TaskMissedHandling,
    TaskOccurrence,
    TemperatureReading,
)
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.task_board import HISTORY_PAGE_SIZE, load_tasks_screen
from ops.temperatures import ensure_cold_spots, record_temperature, update_cold_spot_config
from organizations.models import Industry, Organization, OrganizationSettings

NOW = datetime(2026, 10, 16, 8, 0, tzinfo=BELGRADE)


class MissedTaskHandlingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')
        cls.other_industry = Industry.objects.get(code='proizvodnja')

    def setUp(self):
        self.org = Organization.objects.create(
            name='Missed Org',
            industry=self.industry,
            tasks_started_on=NOW.date() - timedelta(days=40),
        )
        self.other = Organization.objects.create(
            name='Missed Other',
            industry=self.other_industry,
            tasks_started_on=NOW.date() - timedelta(days=40),
        )
        OrganizationSettings.objects.create(
            organization=self.org,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        OrganizationSettings.objects.create(
            organization=self.other,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        self.owner = User.objects.create_user(
            username='missed-owner',
            password='test-pass',
            first_name='Owner',
            last_name='One',
            organization=self.org,
            role=User.Role.OWNER,
        )
        self.staff = User.objects.create_user(
            username='missed-staff',
            password='test-pass',
            first_name='Staff',
            last_name='Two',
            organization=self.org,
            role=User.Role.STAFF,
        )
        self.other_staff = User.objects.create_user(
            username='missed-other',
            password='test-pass',
            organization=self.other,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=NOW.date())
        assign_organization_tasks(self.other, on_date=NOW.date())
        ensure_cold_spots(self.org)
        self.spot = self.org.cold_spots.order_by('pk').first()
        self.occurrence = self._make_missed(self.org)
        self.other_occurrence = self._make_missed(self.other)

    def _make_missed(self, organization):
        org_task = organization.organization_tasks.filter(
            definition__code='t1',
        ).first()
        day = NOW.date() - timedelta(days=3)
        occurrence, _ = TaskOccurrence.objects.get_or_create(
            organization=organization,
            organization_task=org_task,
            period_start=day,
            defaults={
                'cadence': TaskDefinition.Cadence.DAILY,
                'period_end': day,
                'status': TaskOccurrence.Status.MISSED,
            },
        )
        if occurrence.status != TaskOccurrence.Status.MISSED:
            occurrence.status = TaskOccurrence.Status.MISSED
            occurrence.done_by = None
            occurrence.done_at = None
            occurrence.save(update_fields=['status', 'done_by', 'done_at'])
        return occurrence

    def at_now(self):
        return patch('ops.task_board.timezone.now', return_value=NOW)

    def test_explain_reason_keeps_missed_status(self):
        handling = explain_missed_task(
            self.org,
            self.staff,
            self.occurrence,
            reason='Zaboravljen kontrolni list',
            follow_up='Urađeno kasnije u smeni',
            when=NOW,
        )
        self.occurrence.refresh_from_db()
        self.assertEqual(self.occurrence.status, TaskOccurrence.Status.MISSED)
        self.assertEqual(handling.reason, 'Zaboravljen kontrolni list')
        self.assertEqual(handling.follow_up, 'Urađeno kasnije u smeni')
        self.assertEqual(handling.explained_by_id, self.staff.pk)
        self.assertEqual(handling.explained_at, NOW)
        self.assertEqual(handling.handling_status, 'explained')
        self.assertEqual(
            TaskMissedEvent.objects.filter(handling=handling).count(),
            1,
        )

    def test_multiple_audit_events_on_update_and_review(self):
        explain_missed_task(
            self.org, self.staff, self.occurrence,
            reason='Prvi razlog', when=NOW,
        )
        explain_missed_task(
            self.org, self.staff, self.occurrence,
            reason='Dopunjen razlog', follow_up='Provera urađena',
            when=NOW + timedelta(minutes=5),
        )
        review_missed_task(
            self.org, self.owner, self.occurrence,
            note='Pregledano, prihvatljivo',
            when=NOW + timedelta(minutes=10),
        )
        handling = TaskMissedHandling.objects.get(occurrence=self.occurrence)
        events = list(
            TaskMissedEvent.objects.filter(handling=handling).order_by('at', 'pk')
        )
        self.assertEqual(len(events), 3)
        self.assertEqual(events[0].event_type, TaskMissedEvent.EventType.EXPLAINED)
        self.assertEqual(events[1].event_type, TaskMissedEvent.EventType.UPDATED)
        self.assertEqual(events[2].event_type, TaskMissedEvent.EventType.REVIEWED)
        self.occurrence.refresh_from_db()
        self.assertEqual(self.occurrence.status, TaskOccurrence.Status.MISSED)
        self.assertEqual(handling.handling_status, 'reviewed')

    def test_self_verification_forbidden(self):
        explain_missed_task(
            self.org, self.owner, self.occurrence,
            reason='Owner je uneo razlog', when=NOW,
        )
        with self.assertRaises(ValidationError) as ctx:
            review_missed_task(
                self.org, self.owner, self.occurrence,
                note='Ne sme', when=NOW + timedelta(minutes=1),
            )
        self.assertIn('reviewed_by', ctx.exception.message_dict)
        self.occurrence.refresh_from_db()
        self.assertEqual(self.occurrence.status, TaskOccurrence.Status.MISSED)
        handling = TaskMissedHandling.objects.get(occurrence=self.occurrence)
        self.assertFalse(handling.is_reviewed)

    def test_staff_cannot_review(self):
        explain_missed_task(
            self.org, self.staff, self.occurrence,
            reason='Razlog', when=NOW,
        )
        with self.assertRaises(PermissionDenied):
            review_missed_task(
                self.org, self.staff, self.occurrence,
                note='Staff pregled', when=NOW + timedelta(minutes=1),
            )

    def test_audit_event_not_silently_deletable(self):
        handling = explain_missed_task(
            self.org, self.staff, self.occurrence,
            reason='Razlog', when=NOW,
        )
        event = handling.events.get()
        with self.assertRaises(ValidationError):
            event.delete()
        self.assertTrue(TaskMissedEvent.objects.filter(pk=event.pk).exists())

    def test_tenant_isolation_service_and_views(self):
        with self.assertRaises(TaskOccurrence.DoesNotExist):
            explain_missed_task(
                self.org, self.staff, self.other_occurrence,
                reason='Tuđi propust', when=NOW,
            )
        self.client.force_login(self.staff)
        detail = self.client.get(
            reverse('missed_task_detail', args=[self.other_occurrence.pk]),
        )
        self.assertEqual(detail.status_code, 404)
        post = self.client.post(
            reverse('missed_task_explain', args=[self.other_occurrence.pk]),
            {'reason': 'hack', 'follow_up': ''},
        )
        self.assertEqual(post.status_code, 404)
        self.assertFalse(
            TaskMissedHandling.objects.filter(
                occurrence=self.other_occurrence,
            ).exists(),
        )

    def test_permissions_and_csrf(self):
        self.client.force_login(self.staff)
        detail = self.client.get(
            reverse('missed_task_detail', args=[self.occurrence.pk]),
        )
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, 'csrfmiddlewaretoken')
        self.assertContains(detail, 'Evidentiraj razlog')
        self.assertNotContains(detail, 'Označi kao razmotreno')

        csrf_client = self.client_class(enforce_csrf_checks=True)
        csrf_client.force_login(self.staff)
        blocked = csrf_client.post(
            reverse('missed_task_explain', args=[self.occurrence.pk]),
            {'reason': 'Bez CSRF', 'follow_up': ''},
        )
        self.assertEqual(blocked.status_code, 403)

        ok = self.client.post(
            reverse('missed_task_explain', args=[self.occurrence.pk]),
            {'reason': 'Kasnio smenu', 'follow_up': 'Popunjeno sutra'},
        )
        self.assertEqual(ok.status_code, 302)
        self.occurrence.refresh_from_db()
        self.assertEqual(self.occurrence.status, TaskOccurrence.Status.MISSED)

        self.client.force_login(self.owner)
        review_page = self.client.get(
            reverse('missed_task_detail', args=[self.occurrence.pk]),
        )
        self.assertContains(review_page, 'Označi kao razmotreno')
        reviewed = self.client.post(
            reverse('missed_task_review', args=[self.occurrence.pk]),
            {'review_note': 'U redu, evidentirano'},
        )
        self.assertEqual(reviewed.status_code, 302)
        self.occurrence.refresh_from_db()
        self.assertEqual(self.occurrence.status, TaskOccurrence.Status.MISSED)

    def test_missed_tab_labels_pagination_and_unexplained_count(self):
        with self.at_now():
            screen = load_tasks_screen(self.org, tab='missed', page=1)
        self.assertGreaterEqual(screen['counts']['missed'], 1)
        self.assertEqual(
            screen['missed_unexplained'],
            count_missed_unexplained(self.org),
        )
        unexplained_before = screen['missed_unexplained']
        self.assertGreaterEqual(unexplained_before, 1)

        self.client.force_login(self.staff)
        with self.at_now():
            page = self.client.get(reverse('tasks') + '?tab=missed')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Bez objašnjenja')
        self.assertContains(page, 'Evidentiraj razlog')
        self.assertEqual(page.context['task_counts']['missed'], screen['counts']['missed'])
        self.assertEqual(page.context['missed_unexplained'], unexplained_before)

        explain_missed_task(
            self.org, self.staff, self.occurrence,
            reason='Objašnjeno', when=NOW,
        )
        with self.at_now():
            after = self.client.get(reverse('tasks') + '?tab=missed')
        self.assertEqual(
            after.context['task_counts']['missed'],
            page.context['task_counts']['missed'],
        )
        self.assertEqual(
            after.context['missed_unexplained'],
            unexplained_before - 1,
        )
        self.assertContains(after, 'Čeka pregled')

        review_missed_task(
            self.org, self.owner, self.occurrence,
            note='Razmotreno od ownera', when=NOW + timedelta(minutes=2),
        )
        with self.at_now():
            reviewed_page = self.client.get(reverse('tasks') + '?tab=missed')
        self.assertContains(reviewed_page, 'Razmotreno')
        self.assertNotContains(reviewed_page, 'Završeno')

        org_task = self.occurrence.organization_task
        for i in range(HISTORY_PAGE_SIZE + 2):
            day = NOW.date() - timedelta(days=10 + i)
            TaskOccurrence.objects.get_or_create(
                organization=self.org,
                organization_task=org_task,
                period_start=day,
                defaults={
                    'cadence': TaskDefinition.Cadence.DAILY,
                    'period_end': day,
                    'status': TaskOccurrence.Status.MISSED,
                },
            )
        with self.at_now():
            page1 = self.client.get(reverse('tasks') + '?tab=missed&page=1')
            page2 = self.client.get(reverse('tasks') + '?tab=missed&page=2')
        self.assertTrue(page1.context['page_obj'].has_next())
        self.assertContains(page1, 'tab=missed&page=2')
        self.assertEqual(page2.context['page_obj'].number, 2)

    def test_historical_missed_not_deleted_or_converted(self):
        pk = self.occurrence.pk
        explain_missed_task(
            self.org, self.staff, self.occurrence,
            reason='Istorijski propust', when=NOW,
        )
        self.assertTrue(TaskOccurrence.objects.filter(pk=pk).exists())
        self.occurrence.refresh_from_db()
        self.assertEqual(self.occurrence.status, TaskOccurrence.Status.MISSED)
        self.assertNotEqual(self.occurrence.status, TaskOccurrence.Status.DONE)

    def test_manual_reading_during_sensor_outage_keeps_alarm_open(self):
        update_cold_spot_config(
            self.org,
            self.owner,
            self.spot,
            alarm_tolerance_minutes=10,
            recovery_good_readings=2,
            monitoring_enabled=False,
        )
        t0 = NOW - timedelta(hours=2)
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot,
                value=Decimal('12.0'),
                measured_at=t0,
                parameter=MeasurementParameter.TEMPERATURE,
                external_measurement_id='missed-alarm-a',
            ),
            ObservationInput(
                cold_spot=self.spot,
                value=Decimal('13.0'),
                measured_at=t0 + timedelta(minutes=10),
                parameter=MeasurementParameter.TEMPERATURE,
                external_measurement_id='missed-alarm-b',
            ),
        ])
        episode = AlarmEpisode.objects.get(
            organization=self.org,
            cold_spot=self.spot,
            recovered_at__isnull=True,
        )
        self.assertIsNotNone(episode.triggered_at)
        recorded_at = NOW
        reading = record_temperature(
            self.org,
            self.staff,
            self.spot,
            Decimal('5.0'),
            when=recorded_at,
            manual_context=TemperatureReading.ManualContext.SENSOR_OUTAGE,
        )
        self.assertEqual(reading.source, TemperatureReading.Source.MANUAL)
        self.assertEqual(
            reading.manual_context,
            TemperatureReading.ManualContext.SENSOR_OUTAGE,
        )
        self.assertEqual(reading.recorded_at, recorded_at)
        self.assertEqual(
            reading.work_date,
            timezone.localtime(recorded_at).date(),
        )
        episode.refresh_from_db()
        self.assertIsNone(episode.recovered_at)
        self.assertTrue(
            AlarmEpisode.objects.filter(pk=episode.pk, recovered_at__isnull=True).exists(),
        )

    def test_manual_post_with_context_and_csrf(self):
        self.client.force_login(self.staff)
        page = self.client.get(reverse('temperatures'))
        self.assertContains(page, 'manual_context')
        self.assertContains(page, 'csrfmiddlewaretoken')

        csrf_client = self.client_class(enforce_csrf_checks=True)
        csrf_client.force_login(self.staff)
        blocked = csrf_client.post(reverse('temperatures'), {
            'cold_spot': self.spot.pk,
            'value_c': '4.5',
            'manual_context': TemperatureReading.ManualContext.POWER_OUTAGE,
            'corrective_action': '',
        })
        self.assertEqual(blocked.status_code, 403)

        ok = self.client.post(reverse('temperatures'), {
            'cold_spot': self.spot.pk,
            'value_c': '4.5',
            'manual_context': TemperatureReading.ManualContext.POWER_OUTAGE,
            'corrective_action': '',
        })
        self.assertEqual(ok.status_code, 302)
        reading = TemperatureReading.objects.get(organization=self.org)
        self.assertEqual(
            reading.manual_context,
            TemperatureReading.ManualContext.POWER_OUTAGE,
        )
        self.assertEqual(reading.source, TemperatureReading.Source.MANUAL)

    def test_regular_manual_without_context_still_works(self):
        reading = record_temperature(
            self.org, self.staff, self.spot, Decimal('3.5'), when=NOW,
        )
        self.assertEqual(reading.manual_context, '')
        self.assertEqual(reading.source, TemperatureReading.Source.MANUAL)
