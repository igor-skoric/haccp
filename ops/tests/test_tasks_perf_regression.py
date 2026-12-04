"""PERF-1: regressioni testovi broja SQL upita na /zadaci/ (tab-scoped + batch ensure)."""

from datetime import datetime, timedelta
from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import User
from ops.models import OrganizationTask, TaskDefinition, TaskOccurrence
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.temperatures import seed_default_cold_spots
from organizations.models import Industry, Organization

NOW = datetime(2026, 10, 16, 10, 0, tzinfo=BELGRADE)

# Budžeti posle PERF-1 (SQLite/PG client.get uključuje middleware/CP).
# Baseline pre PERF-1: ~660–966 SQL po tabu (vidi docs/task-performance-audit.md).
# Mereno lokalno posle PERF-1 (seed ~40 istorijskih + middleware):
# active≈188–200, done≈168–236, missed≈134–202 (zavisno od ensure/align puta).
MAX_QUERIES_ACTIVE = 240
MAX_QUERIES_DONE = 260
MAX_QUERIES_MISSED = 220


class TasksPerfRegressionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        self.org = Organization.objects.create(
            name='Perf Regress Org',
            industry=self.industry,
            tasks_started_on=NOW.date() - timedelta(days=40),
        )
        self.user = User.objects.create_user(
            username='perf-regress',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
        )
        assign_organization_tasks(self.org, on_date=self.org.tasks_started_on)
        seed_default_cold_spots(self.org)
        ensure_occurrences(self.org, today=NOW.date())
        org_task = OrganizationTask.objects.get(
            organization=self.org, definition__code='t1',
        )
        # Istorija da bi done/missed tabovi imali šta da paginiraju.
        rows = []
        for i in range(40):
            day = NOW.date() - timedelta(days=40 + i)
            status = (
                TaskOccurrence.Status.DONE if i % 2 == 0 else TaskOccurrence.Status.MISSED
            )
            rows.append(TaskOccurrence(
                organization=self.org,
                organization_task=org_task,
                cadence=TaskDefinition.Cadence.DAILY,
                period_start=day,
                period_end=day,
                status=status,
                done_by=self.user if status == TaskOccurrence.Status.DONE else None,
                done_at=NOW - timedelta(days=40 + i) if status == TaskOccurrence.Status.DONE else None,
                checklist_snapshotted=True,
            ))
        TaskOccurrence.objects.bulk_create(rows, ignore_conflicts=True)
        self.client.force_login(self.user)

    def at_now(self):
        return patch('ops.task_board.timezone.now', return_value=NOW)

    def _count_queries(self, path):
        with self.at_now(), CaptureQueriesContext(connection) as ctx:
            response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return len(ctx), response

    def test_active_tab_query_budget(self):
        n, response = self._count_queries(reverse('tasks'))
        self.assertEqual(response.context['tasks_tab'], 'active')
        self.assertLessEqual(n, MAX_QUERIES_ACTIVE, f'active SQL={n}')

    def test_done_tab_query_budget(self):
        n, response = self._count_queries(reverse('tasks') + '?tab=done')
        self.assertEqual(response.context['tasks_tab'], 'done')
        self.assertLessEqual(n, MAX_QUERIES_DONE, f'done SQL={n}')
        self.assertLessEqual(len(response.context['task_rows']), 20)

    def test_missed_tab_query_budget(self):
        n, response = self._count_queries(reverse('tasks') + '?tab=missed')
        self.assertEqual(response.context['tasks_tab'], 'missed')
        self.assertLessEqual(n, MAX_QUERIES_MISSED, f'missed SQL={n}')
        self.assertLessEqual(len(response.context['task_rows']), 20)

    def test_counts_match_semantics_across_tabs(self):
        with self.at_now():
            active = self.client.get(reverse('tasks'))
            done = self.client.get(reverse('tasks') + '?tab=done')
            missed = self.client.get(reverse('tasks') + '?tab=missed')
        for page in (active, done, missed):
            self.assertEqual(
                page.context['task_counts']['active'],
                active.context['task_counts']['active'],
            )
            self.assertEqual(
                page.context['task_counts']['done'],
                done.context['task_counts']['done'],
            )
            self.assertEqual(
                page.context['task_counts']['missed'],
                missed.context['task_counts']['missed'],
            )
        self.assertGreater(done.context['task_counts']['done'], 0)
        self.assertGreater(missed.context['task_counts']['missed'], 0)

    def test_ensure_occurrences_batches_lookups(self):
        """Batch mapa: ensure posle prvog prolaza ne sme da ispaljuje stotine SELECT-ova."""
        ensure_occurrences(self.org, today=NOW.date())
        with CaptureQueriesContext(connection) as ctx:
            ensure_occurrences(self.org, today=NOW.date())
        # Idempotentan drugi prolaz: daleko ispod starog O(tasks×lookback) N+1.
        self.assertLessEqual(len(ctx), 40, f'idempotent ensure SQL={len(ctx)}')

    def test_display_ensure_skips_when_watermark_covers_today(self):
        from ops.models import OrganizationTaskSyncState
        from ops.scheduling import ensure_occurrences_for_display

        OrganizationTaskSyncState.objects.update_or_create(
            organization=self.org,
            defaults={'last_success_date': NOW.date()},
        )
        with patch('ops.scheduling.ensure_occurrences') as mocked:
            created = ensure_occurrences_for_display(self.org, today=NOW.date())
        self.assertEqual(created, 0)
        mocked.assert_not_called()

    def test_display_ensure_runs_when_watermark_stale(self):
        from ops.models import OrganizationTaskSyncState
        from ops.scheduling import ensure_occurrences_for_display

        OrganizationTaskSyncState.objects.update_or_create(
            organization=self.org,
            defaults={'last_success_date': NOW.date() - timedelta(days=2)},
        )
        with patch(
            'ops.scheduling.ensure_occurrences', return_value=0,
        ) as mocked:
            ensure_occurrences_for_display(self.org, today=NOW.date())
        mocked.assert_called_once()

    def test_enable_task_after_watermark_invalidates_and_creates(self):
        """Cron watermark ne sme da sakrije isti-dan uključenu obavezu."""
        from ops.models import OrganizationTaskSyncState
        from ops.scheduling import ensure_occurrences_for_display
        from ops.task_board import load_tasks_screen

        # Koristi dnevni t2 (ne t1) da disable/enable ne dira temperaturni snimak.
        org_task = OrganizationTask.objects.get(
            organization=self.org, definition__code='t2',
        )
        org_task.enabled = False
        org_task.save(update_fields=['enabled'])
        TaskOccurrence.objects.filter(
            organization=self.org, organization_task=org_task,
        ).delete()
        OrganizationTaskSyncState.objects.update_or_create(
            organization=self.org,
            defaults={'last_success_date': NOW.date()},
        )
        # Bez invalidacije watermark bi skip-ovao ensure.
        with self.at_now():
            ensure_occurrences_for_display(self.org, today=NOW.date())
        self.assertFalse(
            TaskOccurrence.objects.filter(
                organization=self.org,
                organization_task=org_task,
                period_start=NOW.date(),
            ).exists()
        )
        org_task.enabled = True
        org_task.save(update_fields=['enabled'])
        state = OrganizationTaskSyncState.objects.get(organization=self.org)
        self.assertLess(state.last_success_date, NOW.date())
        with self.at_now():
            load_tasks_screen(self.org, tab='active', today=NOW.date())
        self.assertTrue(
            TaskOccurrence.objects.filter(
                organization=self.org,
                organization_task=org_task,
                period_start=NOW.date(),
                period_end=NOW.date(),
            ).exists()
        )

    def test_history_done_tab_does_not_call_duty_ensure(self):
        """Istorijski DONE redovi: ensure=False (samo OPEN tekući sme ensure)."""
        from ops.task_board import load_tasks_screen
        from ops.temperature_duty import temperature_duty_progress as real_progress

        done_qs = TaskOccurrence.objects.filter(
            organization=self.org,
            status=TaskOccurrence.Status.DONE,
        )
        self.assertTrue(done_qs.exists())
        before = list(done_qs.values_list('pk', 'status', 'done_at', 'done_by_id'))
        with (
            self.at_now(),
            patch(
                'ops.temperature_duty.temperature_duty_progress',
                wraps=real_progress,
            ) as progress,
        ):
            screen = load_tasks_screen(self.org, tab='done', today=NOW.date())
        self.assertGreaterEqual(len(screen['task_rows']), 1)
        after = list(
            TaskOccurrence.objects.filter(
                organization=self.org,
                status=TaskOccurrence.Status.DONE,
            ).values_list('pk', 'status', 'done_at', 'done_by_id')
        )
        self.assertEqual(before, after)
        for call in progress.call_args_list:
            day = call.args[1] if len(call.args) > 1 else call.kwargs.get('day')
            ensure = call.kwargs.get('ensure', True)
            if day is not None and day < NOW.date():
                self.assertFalse(ensure, f'history ensure=True for {day}')
