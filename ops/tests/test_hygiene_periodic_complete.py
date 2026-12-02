"""H3: t2w/t2m checklist complete — bez one-click bypass."""

from datetime import date, datetime, timedelta
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from ops.custom_tasks import complete_custom_confirm, ensure_custom_checklist
from ops.hygiene import seed_lines
from ops.hygiene_periodic import (
    MONTHLY_HYGIENE_CODE,
    T4_CODE,
    WEEKLY_HYGIENE_CODE,
    activate_periodic_hygiene_for_organization,
    complete_hygiene_periodic,
    ensure_periodic_hygiene_definitions,
    organization_task_covers_period,
    replace_org_periodic_checklist,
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
        self.owner = User.objects.create_user(
            username='np-owner',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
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

    def finish(self, occurrence, user=None):
        user = user or self.staff
        items = ensure_custom_checklist(occurrence)
        return complete_custom_confirm(
            occurrence,
            user,
            NOW,
            checked_item_ids=[item.pk for item in items],
        )

    def test_complete_weekly_and_monthly_via_checklist(self):
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date(), lookback_days=40)
        weekly = self.current(self.org, WEEKLY_HYGIENE_CODE)
        monthly = self.current(self.org, MONTHLY_HYGIENE_CODE)
        with self.at_now():
            self.assertTrue(self.finish(weekly))
            self.assertTrue(self.finish(monthly))
        weekly.refresh_from_db()
        monthly.refresh_from_db()
        self.assertEqual(weekly.status, TaskOccurrence.Status.DONE)
        self.assertEqual(weekly.done_by_id, self.staff.pk)
        self.assertTrue(weekly.check_items.filter(is_done=True).exists())
        self.assertEqual(monthly.status, TaskOccurrence.Status.DONE)

    def test_one_click_endpoint_rejected(self):
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date(), lookback_days=40)
        weekly = self.current(self.org, WEEKLY_HYGIENE_CODE)
        with self.assertRaises(ValidationError):
            complete_hygiene_periodic(self.org, self.staff, weekly, when=NOW)
        weekly.refresh_from_db()
        self.assertEqual(weekly.status, TaskOccurrence.Status.OPEN)

    def test_empty_checklist_cannot_complete(self):
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date(), lookback_days=40)
        weekly = self.current(self.org, WEEKLY_HYGIENE_CODE)
        replace_org_periodic_checklist(
            self.org, self.owner, weekly.organization_task, checklist_lines=[],
        )
        # Simuliraj OPEN snimljen sa praznom listom (šablon posle create ne dira snapshot).
        weekly.check_items.all().delete()
        TaskOccurrence.objects.filter(pk=weekly.pk).update(checklist_snapshotted=True)
        weekly.refresh_from_db()
        with self.assertRaises(ValidationError) as ctx:
            complete_custom_confirm(weekly, self.staff, NOW, checked_item_ids=[])
        self.assertIn('nije konfigurisana', str(ctx.exception).lower())
        weekly.refresh_from_db()
        self.assertEqual(weekly.status, TaskOccurrence.Status.OPEN)

    def test_partial_checklist_rejected(self):
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date(), lookback_days=40)
        weekly = self.current(self.org, WEEKLY_HYGIENE_CODE)
        replace_org_periodic_checklist(
            self.org,
            self.owner,
            weekly.organization_task,
            checklist_lines=['A', 'B', 'C'],
        )
        # Nova konfiguracija važi za novi snapshot — ovde forsiramo resnapshot za test.
        weekly.check_items.all().delete()
        TaskOccurrence.objects.filter(pk=weekly.pk).update(checklist_snapshotted=False)
        weekly.refresh_from_db()
        items = ensure_custom_checklist(weekly)
        self.assertEqual(len(items), 3)
        with self.assertRaises(ValidationError):
            complete_custom_confirm(
                weekly, self.staff, NOW, checked_item_ids=[items[0].pk],
            )
        weekly.refresh_from_db()
        self.assertEqual(weekly.status, TaskOccurrence.Status.OPEN)

    def test_tenant_isolation(self):
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date(), lookback_days=40)
            ensure_occurrences(self.other, today=NOW.date(), lookback_days=40)
        foreign = self.current(self.other, WEEKLY_HYGIENE_CODE)
        with self.assertRaises(PermissionDenied):
            complete_custom_confirm(foreign, self.staff, NOW)
        foreign.refresh_from_db()
        self.assertEqual(foreign.status, TaskOccurrence.Status.OPEN)

    def test_rejects_past_period_reopen_complete_path(self):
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
        # Detail reopen/complete je period-gated; one-click i dalje odbijen.
        with self.assertRaises(ValidationError):
            complete_hygiene_periodic(self.org, self.staff, past, when=NOW, today=NOW.date())

    def test_tasks_page_links_to_detail_not_one_click(self):
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date(), lookback_days=40)
            weekly = self.current(self.org, WEEKLY_HYGIENE_CODE)
            page = self.client.get(reverse('tasks') + '?tab=active')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Nedeljna higijena rashladnih')
        self.assertNotContains(page, 'Označi urađeno')
        self.assertContains(page, reverse('task_detail', args=[weekly.pk]))

    def test_post_one_click_keeps_open_and_redirects_detail(self):
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date(), lookback_days=40)
        weekly = self.current(self.org, WEEKLY_HYGIENE_CODE)
        url = reverse('hygiene_periodic_done', args=[weekly.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        with self.at_now():
            response = self.client.post(url, {'next': 'tasks'})
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('task_detail', args=[weekly.pk]), response.url)
        weekly.refresh_from_db()
        self.assertEqual(weekly.status, TaskOccurrence.Status.OPEN)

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
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date(), lookback_days=40)
            weekly = self.current(self.org, WEEKLY_HYGIENE_CODE)
            self.finish(weekly)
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
            page = self.client.get(reverse('tasks') + '?tab=missed')
        self.assertEqual(page.status_code, 200)
        ids = _missed_occurrence_pks(self.org)
        self.assertNotIn(suspect.pk, ids)
        self.assertIn(covered.pk, ids)

    def test_config_change_does_not_alter_existing_snapshot(self):
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date(), lookback_days=40)
        weekly = self.current(self.org, WEEKLY_HYGIENE_CODE)
        labels_before = [i.label for i in ensure_custom_checklist(weekly)]
        replace_org_periodic_checklist(
            self.org,
            self.owner,
            weekly.organization_task,
            checklist_lines=['Nova stavka A', 'Nova stavka B'],
        )
        again = ensure_custom_checklist(weekly)
        self.assertEqual([i.label for i in again], labels_before)

    def test_legacy_done_without_checklist_preserved(self):
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date(), lookback_days=40)
        weekly = self.current(self.org, WEEKLY_HYGIENE_CODE)
        # Istorijski DONE pre checklist engine-a: bez stavki, bez snimanja unazad.
        weekly.check_items.all().delete()
        weekly.status = TaskOccurrence.Status.DONE
        weekly.done_by = self.staff
        weekly.done_at = NOW
        weekly.checklist_snapshotted = False
        weekly.save(update_fields=['status', 'done_by', 'done_at', 'checklist_snapshotted'])
        self.assertFalse(weekly.check_items.exists())
        weekly.refresh_from_db()
        self.assertEqual(weekly.status, TaskOccurrence.Status.DONE)
        self.assertEqual(weekly.check_items.count(), 0)
