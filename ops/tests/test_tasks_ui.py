from datetime import datetime, timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from ops.models import OrganizationTask, TaskDefinition, TaskOccurrence
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.task_board import HISTORY_PAGE_SIZE, count_done_occurrences, load_tasks_screen
from organizations.models import Industry, Organization

NOW = datetime(2026, 10, 16, 8, 0, tzinfo=BELGRADE)


class TasksUiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')
        cls.other_industry = Industry.objects.get(code='proizvodnja')

    def setUp(self):
        self.org = Organization.objects.create(
            name='Zadaci UI',
            industry=self.industry,
            tasks_started_on=NOW.date() - timedelta(days=40),
        )
        self.other = Organization.objects.create(
            name='Drugi Zadaci',
            industry=self.other_industry,
            tasks_started_on=NOW.date(),
        )
        self.staff = User.objects.create_user(
            username='zadaci-ui',
            password='test-pass',
            first_name='Ana',
            last_name='Radnik',
            organization=self.org,
            role=User.Role.STAFF,
        )
        self.other_staff = User.objects.create_user(
            username='zadaci-drugi',
            password='test-pass',
            organization=self.other,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=NOW.date())
        assign_organization_tasks(self.other, on_date=NOW.date())
        self.client.force_login(self.staff)

    def at_now(self):
        return patch('ops.task_board.timezone.now', return_value=NOW)

    def test_default_tab_and_summary_cards(self):
        with self.at_now():
            page = self.client.get(reverse('tasks'))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context['tasks_tab'], 'active')
        self.assertContains(page, 'tasks-stats')
        self.assertContains(page, '?tab=active')
        self.assertContains(page, '?tab=done')
        self.assertContains(page, '?tab=missed')
        self.assertIn('active', page.context['task_counts'])
        self.assertIn('done', page.context['task_counts'])
        self.assertIn('missed', page.context['task_counts'])
        self.assertNotIn('Novi prijem', [r.get('title') for r in page.context['task_rows']])
        # Novi prijem nije u brojaču aktivnih
        self.assertEqual(
            page.context['task_counts']['active'],
            len(page.context['for_today']) + (1 if page.context['hygiene_continue'] else 0),
        )

    def test_tabs_empty_and_content(self):
        with self.at_now():
            active = self.client.get(reverse('tasks') + '?tab=active')
            done = self.client.get(reverse('tasks') + '?tab=done')
            missed = self.client.get(reverse('tasks') + '?tab=missed')
        self.assertEqual(active.context['tasks_tab'], 'active')
        self.assertEqual(done.context['tasks_tab'], 'done')
        self.assertEqual(missed.context['tasks_tab'], 'missed')
        self.assertContains(active, 'tasks-receiving-btn')
        self.assertContains(active, reverse('receiving_list'))
        invalid = self.client.get(reverse('tasks') + '?tab=unknown')
        self.assertEqual(invalid.context['tasks_tab'], 'active')

    def test_done_tab_shows_actor_and_legacy(self):
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date())
        occurrence = TaskOccurrence.objects.filter(
            organization=self.org,
            organization_task__definition__code='t1',
            status=TaskOccurrence.Status.OPEN,
            period_start__lte=NOW.date(),
            period_end__gte=NOW.date(),
        ).get()
        TaskOccurrence.objects.filter(pk=occurrence.pk).update(
            status=TaskOccurrence.Status.DONE,
            done_by=self.staff,
            done_at=NOW,
        )
        legacy_def = TaskDefinition.objects.create(
            code='legacy-ui',
            title='Stari zadatak',
            kind=TaskDefinition.Kind.CONFIRM,
            cadence=TaskDefinition.Cadence.DAILY,
        )
        org_task = OrganizationTask.objects.create(
            organization=self.org,
            definition=legacy_def,
            active_from=NOW.date() - timedelta(days=2),
        )
        TaskOccurrence.objects.create(
            organization=self.org,
            organization_task=org_task,
            cadence=TaskDefinition.Cadence.DAILY,
            period_start=NOW.date() - timedelta(days=2),
            period_end=NOW.date() - timedelta(days=2),
            status=TaskOccurrence.Status.DONE,
            done_by=self.staff,
            done_at=NOW - timedelta(days=2),
            legacy_day_task_id=9001,
        )
        with self.at_now():
            page = self.client.get(reverse('tasks') + '?tab=done')
        self.assertContains(page, 'Ana Radnik')
        self.assertContains(page, 'Završeno')
        self.assertContains(page, 'Nasleđeni zapis')
        self.assertContains(page, 'Stari zadatak')
        self.assertGreaterEqual(page.context['task_counts']['done'], 2)

    def test_missed_tab_no_complete_action(self):
        past = NOW.date() - timedelta(days=1)
        org_task = OrganizationTask.objects.get(organization=self.org, definition__code='t1')
        org_task.active_from = past
        org_task.save(update_fields=['active_from'])
        window = org_task.activations.get(ended_on__isnull=True)
        if window.started_on > past:
            window.started_on = past
            window.save(update_fields=['started_on'])
        with self.at_now():
            self.client.get(reverse('today'))
            page = self.client.get(reverse('tasks') + '?tab=missed')
        missed = TaskOccurrence.objects.filter(
            organization=self.org,
            status=TaskOccurrence.Status.MISSED,
        )
        self.assertTrue(missed.exists())
        self.assertContains(page, 'Propušteno')
        self.assertContains(page, 'Naknadno izvršenje nije dostupno')
        for row in missed:
            self.assertNotContains(page, reverse('task_done', args=[row.pk]))

    def test_pagination_keeps_tab(self):
        org_task = OrganizationTask.objects.get(organization=self.org, definition__code='t1')
        for i in range(HISTORY_PAGE_SIZE + 3):
            day = NOW.date() - timedelta(days=i + 2)
            TaskOccurrence.objects.get_or_create(
                organization=self.org,
                organization_task=org_task,
                period_start=day,
                defaults={
                    'cadence': TaskDefinition.Cadence.DAILY,
                    'period_end': day,
                    'status': TaskOccurrence.Status.DONE,
                    'done_by': self.staff,
                    'done_at': NOW - timedelta(days=i + 2),
                },
            )
        with self.at_now():
            page1 = self.client.get(reverse('tasks') + '?tab=done&page=1')
            page2 = self.client.get(reverse('tasks') + '?tab=done&page=2')
        self.assertEqual(page1.context['tasks_tab'], 'done')
        self.assertTrue(page1.context['page_obj'].has_next())
        self.assertContains(page1, 'tab=done&page=2')
        self.assertEqual(page2.context['page_obj'].number, 2)
        self.assertEqual(
            page1.context['task_counts']['done'],
            count_done_occurrences(self.org),
        )

    def test_tenant_isolation_and_get_is_safe(self):
        with self.at_now():
            ensure_occurrences(self.org, today=NOW.date())
            ensure_occurrences(self.other, today=NOW.date())
        other_open = TaskOccurrence.objects.filter(
            organization=self.other,
            status=TaskOccurrence.Status.OPEN,
        ).first()
        with self.at_now():
            page = self.client.get(reverse('tasks') + '?tab=active')
        if other_open is not None:
            self.assertNotContains(page, reverse('task_done', args=[other_open.pk]))
        before = list(
            TaskOccurrence.objects.filter(organization=self.org).values_list('status', 'done_at')
        )
        with self.at_now():
            self.client.get(reverse('tasks') + '?tab=done')
            self.client.get(reverse('tasks') + '?tab=missed')
        after = list(
            TaskOccurrence.objects.filter(organization=self.org).values_list('status', 'done_at')
        )
        self.assertEqual(before, after)
        self.client.force_login(self.other_staff)
        with self.at_now():
            other_page = self.client.get(reverse('tasks'))
        self.assertEqual(other_page.status_code, 200)
        self.assertEqual(other_page.context['task_counts']['done'], count_done_occurrences(self.other))

    def test_load_tasks_screen_counts_exclude_receiving_action(self):
        with self.at_now():
            screen = load_tasks_screen(self.org, tab='active')
        self.assertNotIn('Novi prijem', [r.get('title') for r in screen['task_rows']])
        self.assertEqual(screen['counts']['active'], len(screen['task_rows']))
