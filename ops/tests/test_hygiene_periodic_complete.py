from datetime import date, datetime, timedelta
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from ops.hygiene import seed_lines
from ops.hygiene_periodic import (
    MONTHLY_HYGIENE_CODE,
    T4_CODE,
    WEEKLY_HYGIENE_CODE,
    activate_periodic_hygiene_for_organization,
    complete_hygiene_periodic,
    ensure_periodic_hygiene_definitions,
    organization_task_covers_period,
)
from ops.models import HygieneCheck, HygieneLine, OrganizationTask, TaskOccurrence
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.task_board import _missed_occurrence_pks
from organizations.models import Industry, Organization

NOW = datetime(2026, 11, 16, 12, 0, tzinfo=BELGRADE)
CUTOVER = date(2026, 10, 23)


class HygienePeriodicCompleteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        ensure_periodic_hygiene_definitions()
        self.org = Organization.objects.create(
            name='NP Complete A',
            industry=self.industry,
            tasks_started_on=date(2026, 9, 1),
        )
        self.other = Organization.objects.create(
            name='NP Complete B',
            industry=self.industry,
            tasks_started_on=date(2026, 9, 1),
        )
        self.staff = User.objects.create_user(
            username='np-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        self.other_staff = User.objects.create_user(
            username='np-other',
            password='test-pass',
            organization=self.other,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=date(2026, 9, 1))
        assign_organization_tasks(self.other, on_date=date(2026, 9, 1))
        activate_periodic_hygiene_for_organization(self.org, on_date=CUTOVER)
        activate_periodic_hygiene_for_organization(self.other, on_date=CUTOVER)
        self.client.force_login(self.staff)

    def at_now(self):
        return patch('ops.task_board.timezone.now', return_value=NOW)

    def current(self, org, code):
        return TaskOccurrence.objects.get(
            organization=org,
            organization_task__definition__code=code,
            status=TaskOccurrence.Status.OPEN,
            period_start__lte=NOW.date(),
            period_end__gte=NOW.date(),
        )

    def test_complete_weekly_and_monthly(self):
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date(), lookback_days=40)
        weekly = self.current(self.org, WEEKLY_HYGIENE_CODE)
        monthly = self.current(self.org, MONTHLY_HYGIENE_CODE)
        with self.at_now():
            complete_hygiene_periodic(self.org, self.staff, weekly, when=NOW)
            complete_hygiene_periodic(self.org, self.staff, monthly, when=NOW)
        weekly.refresh_from_db()
        monthly.refresh_from_db()
        self.assertEqual(weekly.status, TaskOccurrence.Status.DONE)
        self.assertEqual(weekly.done_by_id, self.staff.pk)
        self.assertEqual(weekly.done_at, NOW)
        self.assertEqual(monthly.status, TaskOccurrence.Status.DONE)
        self.assertEqual(monthly.done_by_id, self.staff.pk)

    def test_idempotent_keeps_first_actor(self):
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date(), lookback_days=40)
        weekly = self.current(self.org, WEEKLY_HYGIENE_CODE)
        with self.at_now():
            complete_hygiene_periodic(self.org, self.staff, weekly, when=NOW)
        weekly.refresh_from_db()
        first_by = weekly.done_by_id
        first_at = weekly.done_at
        later = NOW + timedelta(hours=2)
        other = User.objects.create_user(
            username='np-owner',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
        )
        with self.at_now():
            again = complete_hygiene_periodic(self.org, other, weekly, when=later)
        self.assertEqual(again.done_by_id, first_by)
        self.assertEqual(again.done_at, first_at)

    def test_tenant_isolation(self):
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date(), lookback_days=40)
            ensure_occurrences(self.other, today=NOW.date(), lookback_days=40)
        foreign = self.current(self.other, WEEKLY_HYGIENE_CODE)
        with self.assertRaises(ValidationError):
            complete_hygiene_periodic(self.org, self.staff, foreign, when=NOW)
        with self.assertRaises(PermissionDenied):
            complete_hygiene_periodic(self.other, self.staff, foreign, when=NOW)
        foreign.refresh_from_db()
        self.assertEqual(foreign.status, TaskOccurrence.Status.OPEN)

    def test_rejects_past_period(self):
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date(), lookback_days=40)
        past = (
            TaskOccurrence.objects.filter(
                organization=self.org,
                organization_task__definition__code=WEEKLY_HYGIENE_CODE,
                period_end__lt=NOW.date(),
            )
            .order_by('-period_start')
            .first()
        )
        self.assertIsNotNone(past)
        TaskOccurrence.objects.filter(pk=past.pk).update(status=TaskOccurrence.Status.OPEN)
        past.refresh_from_db()
        with self.assertRaises(ValidationError):
            complete_hygiene_periodic(self.org, self.staff, past, when=NOW, today=NOW.date())
        past.refresh_from_db()
        self.assertEqual(past.status, TaskOccurrence.Status.OPEN)

    def test_rejects_disabled_task(self):
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date(), lookback_days=40)
        weekly = self.current(self.org, WEEKLY_HYGIENE_CODE)
        ot = weekly.organization_task
        ot.enabled = False
        ot.save()
        with self.assertRaises(ValidationError):
            complete_hygiene_periodic(self.org, self.staff, weekly, when=NOW)
        weekly.refresh_from_db()
        self.assertEqual(weekly.status, TaskOccurrence.Status.OPEN)

    def test_tasks_page_shows_current_periodic_not_stale_open(self):
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date(), lookback_days=40)
            weekly = self.current(self.org, WEEKLY_HYGIENE_CODE)
            stale = (
                TaskOccurrence.objects.filter(
                    organization=self.org,
                    organization_task__definition__code=WEEKLY_HYGIENE_CODE,
                    period_end__lt=NOW.date(),
                )
                .order_by('-period_start')
                .first()
            )
            self.assertIsNotNone(stale)
            TaskOccurrence.objects.filter(pk=stale.pk).update(status=TaskOccurrence.Status.OPEN)
            page = self.client.get(reverse('tasks') + '?tab=active')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Nedeljna higijena rashladnih')
        self.assertContains(page, 'Mesečna generalna higijena')
        self.assertContains(page, 'Označi urađeno')
        self.assertContains(page, reverse('hygiene_periodic_done', args=[weekly.pk]))
        self.assertGreaterEqual(page.context['task_counts']['active'], 2)
        ids = [row['id'] for row in page.context['task_rows']]
        self.assertNotIn(stale.pk, ids)
        self.assertIn(weekly.pk, ids)

    def test_post_csrf_and_get_forbidden(self):
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date(), lookback_days=40)
        weekly = self.current(self.org, WEEKLY_HYGIENE_CODE)
        url = reverse('hygiene_periodic_done', args=[weekly.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        csrf = self.client_class(enforce_csrf_checks=True)
        csrf.force_login(self.staff)
        self.assertEqual(csrf.post(url, {'next': 'tasks'}).status_code, 403)
        with self.at_now():
            ok = self.client.post(url, {'next': 'tasks'})
        self.assertEqual(ok.status_code, 302)
        self.assertIn('tab=active', ok.url)
        weekly.refresh_from_db()
        self.assertEqual(weekly.status, TaskOccurrence.Status.DONE)

    def test_preserves_t4_and_daily_ob11(self):
        t4 = OrganizationTask.objects.get(organization=self.org, definition__code=T4_CODE)
        t4_rows = list(
            TaskOccurrence.objects.filter(organization_task=t4).values_list(
                'pk', 'status', 'done_at', 'done_by_id', 'legacy_day_task_id',
            )
        )
        check = HygieneCheck.objects.create(
            organization=self.org,
            work_date=NOW.date(),
            created_by=self.staff,
        )
        seed_lines(check)
        line_snap = list(
            HygieneLine.objects.filter(record=check).order_by('pk').values_list(
                'pk', 'code', 'is_done', 'is_required',
            )
        )
        daily = TaskOccurrence.objects.filter(
            organization=self.org,
            organization_task__definition__code='t2',
            period_start=NOW.date(),
        ).first()
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date(), lookback_days=40)
            weekly = self.current(self.org, WEEKLY_HYGIENE_CODE)
            complete_hygiene_periodic(self.org, self.staff, weekly, when=NOW)
        self.assertEqual(
            list(
                TaskOccurrence.objects.filter(organization_task=t4).values_list(
                    'pk', 'status', 'done_at', 'done_by_id', 'legacy_day_task_id',
                )
            ),
            t4_rows,
        )
        check.refresh_from_db()
        self.assertEqual(check.status, HygieneCheck.Status.OPEN)
        self.assertEqual(
            list(
                HygieneLine.objects.filter(record=check).order_by('pk').values_list(
                    'pk', 'code', 'is_done', 'is_required',
                )
            ),
            line_snap,
        )
        if daily is not None:
            daily.refresh_from_db()
            self.assertNotEqual(daily.status, TaskOccurrence.Status.DONE)

    def test_missed_periodic_only_when_fully_covered(self):
        weekly_ot = OrganizationTask.objects.get(
            organization=self.org, definition__code=WEEKLY_HYGIENE_CODE,
        )
        weekly_ot.active_from = CUTOVER
        weekly_ot.save(update_fields=['active_from'])
        window = weekly_ot.activations.filter(ended_on__isnull=True).order_by('-started_on').first()
        self.assertIsNotNone(window)
        window.started_on = CUTOVER
        window.save(update_fields=['started_on'])
        # Period pre active_from — nije validan propust za tab
        suspect = TaskOccurrence.objects.create(
            organization=self.org,
            organization_task=weekly_ot,
            cadence='weekly',
            period_start=date(2026, 10, 19),
            period_end=date(2026, 10, 25),
            status=TaskOccurrence.Status.MISSED,
        )
        self.assertFalse(
            organization_task_covers_period(weekly_ot, suspect.period_start, suspect.period_end)
        )
        covered = TaskOccurrence.objects.create(
            organization=self.org,
            organization_task=weekly_ot,
            cadence='weekly',
            period_start=date(2026, 10, 26),
            period_end=date(2026, 11, 1),
            status=TaskOccurrence.Status.MISSED,
        )
        self.assertTrue(
            organization_task_covers_period(weekly_ot, covered.period_start, covered.period_end)
        )
        with self.at_now():
            # Tab je paginiran; izvor istine za filter je _missed_occurrence_pks.
            page = self.client.get(reverse('tasks') + '?tab=missed')
        self.assertEqual(page.status_code, 200)
        ids = _missed_occurrence_pks(self.org)
        self.assertNotIn(suspect.pk, ids)
        self.assertIn(covered.pk, ids)
        self.assertEqual(page.context['task_counts']['missed'], len(ids))

    def test_one_done_per_period(self):
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date(), lookback_days=40)
        weekly = self.current(self.org, WEEKLY_HYGIENE_CODE)
        with self.at_now():
            complete_hygiene_periodic(self.org, self.staff, weekly, when=NOW)
        self.assertEqual(
            TaskOccurrence.objects.filter(
                organization=self.org,
                organization_task=weekly.organization_task,
                period_start=weekly.period_start,
                status=TaskOccurrence.Status.DONE,
            ).count(),
            1,
        )
