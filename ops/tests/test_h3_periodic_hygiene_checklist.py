"""H3: t2w/t2m CONFIRM + checklist evidence gate."""

from __future__ import annotations

import threading
from datetime import date, datetime
from unittest.mock import patch

from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from accounts.models import User
from ops.custom_tasks import (
    complete_custom_confirm,
    ensure_custom_checklist,
    reopen_custom_confirm,
)
from ops.hygiene_periodic import (
    WEEKLY_HYGIENE_CODE,
    activate_periodic_hygiene_for_organization,
    ensure_periodic_hygiene_definitions,
    replace_org_periodic_checklist,
)
from ops.models import TaskOccurrence, TaskOccurrenceCheckItem
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from organizations.models import Industry, Organization

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=BELGRADE)
TODAY = NOW.date()
WEEK_START = date(2026, 11, 16)


class H3PeriodicHygieneChecklistTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        ensure_periodic_hygiene_definitions()
        self.org = Organization.objects.create(
            name='H3 Hyg A',
            industry=self.industry,
            tasks_started_on=date(2026, 11, 1),
        )
        self.other = Organization.objects.create(
            name='H3 Hyg B',
            industry=self.industry,
            tasks_started_on=date(2026, 11, 1),
        )
        self.owner = User.objects.create_user(
            username='h3-owner',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
        )
        self.staff = User.objects.create_user(
            username='h3-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        self.other_staff = User.objects.create_user(
            username='h3-other',
            password='test-pass',
            organization=self.other,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=date(2026, 11, 1))
        assign_organization_tasks(self.other, on_date=date(2026, 11, 1))
        activate_periodic_hygiene_for_organization(self.org, on_date=date(2026, 11, 1))
        activate_periodic_hygiene_for_organization(self.other, on_date=date(2026, 11, 1))
        ensure_occurrences(self.org, today=TODAY, lookback_days=20)
        ensure_occurrences(self.other, today=TODAY, lookback_days=20)
        self.client.force_login(self.staff)

    def weekly(self, org=None):
        return TaskOccurrence.objects.get(
            organization=org or self.org,
            organization_task__definition__code=WEEKLY_HYGIENE_CODE,
            period_start=WEEK_START,
        )

    def freeze(self):
        return patch.multiple(
            'django.utils.timezone',
            now=lambda: NOW,
            localdate=lambda: TODAY,
        )

    def test_detail_snapshot_and_full_complete(self):
        weekly = self.weekly()
        with self.freeze():
            page = self.client.get(reverse('task_detail', args=[weekly.pk]))
        self.assertEqual(page.status_code, 200)
        items = list(weekly.check_items.all())
        self.assertGreaterEqual(len(items), 1)
        payload = {
            'action': 'complete',
            'checklist_item': [str(item.pk) for item in items],
        }
        with self.freeze():
            response = self.client.post(reverse('task_detail', args=[weekly.pk]), payload)
        self.assertEqual(response.status_code, 302)
        weekly.refresh_from_db()
        self.assertEqual(weekly.status, TaskOccurrence.Status.DONE)
        self.assertTrue(all(item.is_done for item in weekly.check_items.all()))

    def test_owner_can_edit_checklist_in_settings(self):
        self.client.force_login(self.owner)
        weekly = self.weekly()
        old_labels = [i.label for i in ensure_custom_checklist(weekly)]
        org_task = weekly.organization_task
        prefix = f't{org_task.pk}'
        response = self.client.post(reverse('task_settings'), {
            'task': str(org_task.pk),
            f'{prefix}-enabled': 'on',
            f'{prefix}-weekday': '4',
            f'{prefix}-due_time': '15:00',
            f'{prefix}-checklist': 'Očisti frižider\nOperi podove\nDezinfikuj opremu',
        })
        self.assertEqual(response.status_code, 302)
        # Postojeći snapshot ostaje; nova konfiguracija ne menja ga.
        again = [i.label for i in ensure_custom_checklist(weekly)]
        self.assertEqual(again, old_labels)
        self.assertNotEqual(
            again,
            ['Očisti frižider', 'Operi podove', 'Dezinfikuj opremu'],
        )
        # Druga org i dalje vidi platform default, ne naš override.
        other_week = self.weekly(self.other)
        other_labels = [i.label for i in ensure_custom_checklist(other_week)]
        self.assertEqual(other_labels, old_labels)

    def test_new_occurrence_uses_updated_config(self):
        weekly = self.weekly()
        replace_org_periodic_checklist(
            self.org,
            self.owner,
            weekly.organization_task,
            checklist_lines=['X', 'Y'],
        )
        # Simuliraj novi OPEN period bez postojećeg snapshot-a.
        future = TaskOccurrence.objects.create(
            organization=self.org,
            organization_task=weekly.organization_task,
            cadence='weekly',
            period_start=date(2026, 11, 23),
            period_end=date(2026, 11, 29),
            due_at=datetime(2026, 11, 27, 15, 0, tzinfo=BELGRADE),
            status=TaskOccurrence.Status.OPEN,
        )
        labels = [i.label for i in ensure_custom_checklist(future)]
        self.assertEqual(labels, ['X', 'Y'])

    def test_reopen_in_period(self):
        weekly = self.weekly()
        items = ensure_custom_checklist(weekly)
        complete_custom_confirm(
            weekly, self.staff, NOW, checked_item_ids=[i.pk for i in items],
        )
        weekly.refresh_from_db()
        self.assertEqual(weekly.status, TaskOccurrence.Status.DONE)
        self.assertTrue(reopen_custom_confirm(weekly, self.staff, today=TODAY))
        weekly.refresh_from_db()
        self.assertEqual(weekly.status, TaskOccurrence.Status.OPEN)
        self.assertTrue(weekly.check_items.exists())

    def test_staff_cannot_configure_checklist(self):
        weekly = self.weekly()
        with self.assertRaises(Exception):
            replace_org_periodic_checklist(
                self.org,
                self.staff,
                weekly.organization_task,
                checklist_lines=['Nedozvoljeno'],
            )

    def test_foreign_detail_404(self):
        foreign = self.weekly(self.other)
        self.assertEqual(
            self.client.get(reverse('task_detail', args=[foreign.pk])).status_code,
            404,
        )


class H3PeriodicHygieneConcurrencyTests(TransactionTestCase):
    def setUp(self):
        if connection.vendor != 'postgresql':
            self.skipTest('H3 concurrency zahteva PostgreSQL')
        from django.apps import apps

        from ops.task_catalog import seed_task_catalog

        seed_task_catalog(apps)
        ensure_periodic_hygiene_definitions()
        industry, _ = Industry.objects.get_or_create(
            code='kafic',
            defaults={'name': 'Kafić'},
        )
        started = WEEK_START  # puni nedeljni period (pon–ned)
        self.org = Organization.objects.create(
            name='H3 Conc',
            industry=industry,
            tasks_started_on=started,
        )
        self.staff = User.objects.create_user(
            username='h3-conc',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=started)
        activate_periodic_hygiene_for_organization(self.org, on_date=started)
        ensure_occurrences(self.org, today=TODAY, lookback_days=14)
        self.weekly = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task__definition__code=WEEKLY_HYGIENE_CODE,
            period_start=WEEK_START,
        )
        items = ensure_custom_checklist(self.weekly)
        for item in items:
            item.is_done = True
            item.save(update_fields=['is_done'])

    def test_parallel_complete_single_done(self):
        errors = []

        def run():
            connection.close()
            try:
                complete_custom_confirm(
                    self.weekly,
                    self.staff,
                    NOW,
                    checked_item_ids=list(
                        TaskOccurrenceCheckItem.objects.filter(
                            occurrence=self.weekly,
                        ).values_list('pk', flat=True)
                    ),
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                connection.close()

        threads = [threading.Thread(target=run) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.weekly.refresh_from_db()
        self.assertEqual(self.weekly.status, TaskOccurrence.Status.DONE)
        self.assertLessEqual(len(errors), 3)
