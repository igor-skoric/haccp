from datetime import date, datetime, time
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from ops.custom_tasks import create_custom_task, deactivate_custom_task
from ops.models import OrganizationTask, TaskDefinition, TaskOccurrence
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from organizations.models import Industry, Organization


class CustomOrganizationTasksTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        self.org = Organization.objects.create(
            name='Custom zadaci',
            industry=self.industry,
            tasks_started_on=date(2026, 10, 1),
        )
        self.other = Organization.objects.create(
            name='Drugi objekat',
            industry=self.industry,
            tasks_started_on=date(2026, 10, 1),
        )
        self.owner = User.objects.create_user(
            username='custom-owner',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
        )
        self.staff = User.objects.create_user(
            username='custom-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=date(2026, 10, 1))
        self.client.force_login(self.owner)

    def at(self, day, hour=12):
        return patch(
            'ops.models.timezone.now',
            return_value=datetime(2026, 10, day, hour, 0, tzinfo=BELGRADE),
        )

    def test_owner_creates_custom_task_from_settings(self):
        response = self.client.post(reverse('task_settings'), {
            'action': 'add_custom',
            'custom-add-title': 'Provera ulaza',
            'custom-add-enabled': 'on',
            'custom-add-cadence': TaskDefinition.Cadence.DAILY,
            'custom-add-due_time': '09:30',
            'custom-add-note_policy': TaskDefinition.NotePolicy.OPTIONAL,
            'custom-add-checklist': 'Otključaj\nUključi svetlo',
        })
        self.assertEqual(response.status_code, 302)
        org_task = OrganizationTask.objects.get(
            organization=self.org,
            definition__title='Provera ulaza',
        )
        self.assertTrue(org_task.definition.is_custom)
        self.assertEqual(org_task.definition.organization_id, self.org.pk)
        self.assertEqual(org_task.definition.kind, TaskDefinition.Kind.CONFIRM)
        self.assertEqual(org_task.due_time, time(9, 30))
        self.assertEqual(org_task.definition.checklist_items.count(), 2)
        self.assertEqual(
            assign_organization_tasks(self.org, on_date=date(2026, 10, 2)),
            0,
        )

    def test_staff_cannot_create_custom_task(self):
        self.client.force_login(self.staff)
        response = self.client.post(reverse('task_settings'), {
            'action': 'add_custom',
            'custom-add-title': 'Nedozvoljeno',
            'custom-add-enabled': 'on',
            'custom-add-cadence': TaskDefinition.Cadence.DAILY,
            'custom-add-note_policy': TaskDefinition.NotePolicy.NONE,
        })
        self.assertEqual(response.status_code, 403)
        self.assertFalse(
            TaskDefinition.objects.filter(organization=self.org, title='Nedozvoljeno').exists()
        )

    def test_custom_task_appears_on_board_and_completes_with_checklist(self):
        today = timezone.localdate()
        org_task = create_custom_task(
            self.org,
            self.owner,
            title='Čišćenje bara',
            cadence=TaskDefinition.Cadence.DAILY,
            due_time=time(23, 0),
            note_policy=TaskDefinition.NotePolicy.REQUIRED,
            checklist_lines=['Obriši šank', 'Operi krpu'],
        )
        ensure_occurrences(self.org, today=today, lookback_days=0)
        occurrence = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task=org_task,
            period_start=today,
        )
        self.assertEqual(occurrence.status, TaskOccurrence.Status.OPEN)

        self.client.force_login(self.staff)
        page = self.client.get(reverse('tasks') + '?tab=active')
        self.assertContains(page, 'Čišćenje bara')
        self.assertContains(page, 'Otvori')
        detail_url = reverse('task_detail', args=[occurrence.pk])
        self.assertContains(page, detail_url)
        self.assertNotContains(page, f'complete-task-{occurrence.pk}')

        detail = self.client.get(detail_url)
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, 'Obriši šank')
        self.assertContains(detail, 'Checklista')
        self.assertContains(detail, '0/2')
        self.assertContains(detail, 'Sačuvaj')
        self.assertContains(detail, 'Završi proveru')
        self.assertContains(detail, 'Istorija')
        self.assertContains(detail, reverse('tasks') + '?tab=done')

        items = list(occurrence.check_items.order_by('sort_order'))
        self.assertEqual(len(items), 2)
        saved = self.client.post(detail_url, {
            'from': 'tasks',
            'action': 'save',
            'checklist_item': [items[0].pk],
            'note': 'napola',
        })
        self.assertEqual(saved.status_code, 302)
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.status, TaskOccurrence.Status.OPEN)
        self.assertEqual(occurrence.note, 'napola')
        self.assertEqual(occurrence.check_items.filter(is_done=True).count(), 1)

        draft = self.client.get(detail_url)
        self.assertContains(draft, '1/2')
        self.assertContains(draft, 'napola')

        denied = self.client.post(detail_url, {
            'from': 'tasks',
            'action': 'complete',
            'checklist_item': [items[0].pk],
            'note': '',
        })
        self.assertEqual(denied.status_code, 302)
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.status, TaskOccurrence.Status.OPEN)

        done = self.client.post(detail_url, {
            'from': 'tasks',
            'action': 'complete',
            'checklist_item': [items[0].pk, items[1].pk],
            'note': 'Urađeno pred smenu',
        })
        self.assertEqual(done.status_code, 302)
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.status, TaskOccurrence.Status.DONE)
        self.assertEqual(occurrence.note, 'Urađeno pred smenu')
        self.assertEqual(occurrence.check_items.filter(is_done=True).count(), 2)

        history = self.client.get(reverse('tasks') + '?tab=done')
        self.assertContains(history, 'Čišćenje bara')
        self.assertContains(history, 'Detalji')
        self.assertContains(history, detail_url)
        self.assertNotContains(history, f'task-detail-{occurrence.pk}')

        done_detail = self.client.get(detail_url)
        self.assertEqual(done_detail.status_code, 200)
        self.assertContains(done_detail, 'Gotovo')
        self.assertContains(done_detail, '2/2')
        self.assertContains(done_detail, 'Obriši šank')
        self.assertContains(done_detail, 'Urađeno pred smenu')
        self.assertContains(done_detail, 'Ponovo otvori')
        self.assertContains(done_detail, 'Istorija')
        self.assertNotContains(done_detail, 'Završi proveru')
        self.assertNotContains(done_detail, 'Sačuvaj')

        reopened = self.client.post(detail_url, {
            'from': 'tasks',
            'action': 'reopen',
        })
        self.assertEqual(reopened.status_code, 302)
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.status, TaskOccurrence.Status.OPEN)
        self.assertIsNone(occurrence.done_at)
        self.assertEqual(occurrence.note, 'Urađeno pred smenu')
        self.assertEqual(occurrence.check_items.filter(is_done=True).count(), 2)

    def test_simple_custom_confirm_stays_one_click(self):
        today = timezone.localdate()
        org_task = create_custom_task(
            self.org,
            self.owner,
            title='Brza potvrda',
            cadence=TaskDefinition.Cadence.DAILY,
            note_policy=TaskDefinition.NotePolicy.NONE,
        )
        ensure_occurrences(self.org, today=today, lookback_days=0)
        occurrence = TaskOccurrence.objects.get(organization_task=org_task, period_start=today)
        page = self.client.get(reverse('tasks') + '?tab=active')
        self.assertContains(page, 'Potvrdi izvršenje')
        response = self.client.post(reverse('task_done', args=[occurrence.pk]), {'next': 'tasks'})
        self.assertEqual(response.status_code, 302)
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.status, TaskOccurrence.Status.DONE)

    def test_deactivate_hides_from_settings_and_board(self):
        org_task = create_custom_task(
            self.org,
            self.owner,
            title='Privremeno',
            cadence=TaskDefinition.Cadence.DAILY,
        )
        deactivate_custom_task(self.org, self.owner, org_task)
        org_task.refresh_from_db()
        self.assertFalse(org_task.enabled)
        self.assertFalse(org_task.definition.is_active)
        page = self.client.get(reverse('task_settings'))
        self.assertNotContains(page, 'Privremeno')

    def test_custom_task_is_tenant_isolated(self):
        create_custom_task(
            self.org,
            self.owner,
            title='Samo moj',
            cadence=TaskDefinition.Cadence.WEEKLY,
            weekday=0,
        )
        other_owner = User.objects.create_user(
            username='other-custom-owner',
            password='test-pass',
            organization=self.other,
            role=User.Role.OWNER,
        )
        self.client.force_login(other_owner)
        page = self.client.get(reverse('task_settings'))
        self.assertNotContains(page, 'Samo moj')
        self.assertFalse(
            OrganizationTask.objects.filter(
                organization=self.other,
                definition__title='Samo moj',
            ).exists()
        )
