"""Snapshot checklist-a pri kreiranju TaskOccurrence (H5 ispravka)."""

from __future__ import annotations

import threading
from datetime import date, datetime, time, timedelta
from unittest.mock import patch

from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from accounts.models import User
from ops.custom_tasks import (
    complete_custom_confirm,
    create_custom_task,
    ensure_custom_checklist,
    snapshot_occurrence_checklist_at_create,
)
from ops.hygiene_periodic import (
    WEEKLY_HYGIENE_CODE,
    activate_periodic_hygiene_for_organization,
    ensure_periodic_hygiene_definitions,
    replace_org_periodic_checklist,
)
from ops.models import OrganizationTask, TaskDefinition, TaskOccurrence, TaskOccurrenceCheckItem
from ops.scheduling import BELGRADE, _save_new_occurrence, assign_organization_tasks, ensure_occurrences
from organizations.models import Industry, Organization

FRIDAY = date(2026, 11, 20)
WEEK_START = date(2026, 11, 16)
NOW = datetime(2026, 11, 20, 12, 0, tzinfo=BELGRADE)


class ChecklistSnapshotAtCreateTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        ensure_periodic_hygiene_definitions()
        self.org = Organization.objects.create(
            name='Snap Org A',
            industry=self.industry,
            tasks_started_on=date(2026, 11, 1),
        )
        self.other = Organization.objects.create(
            name='Snap Org B',
            industry=self.industry,
            tasks_started_on=date(2026, 11, 1),
        )
        self.owner = User.objects.create_user(
            username='snap-owner',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
        )
        self.staff = User.objects.create_user(
            username='snap-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=date(2026, 11, 1))
        assign_organization_tasks(self.other, on_date=date(2026, 11, 1))
        activate_periodic_hygiene_for_organization(self.org, on_date=date(2026, 11, 1))
        activate_periodic_hygiene_for_organization(self.other, on_date=date(2026, 11, 1))

    def _backdate(self, org_task, started=date(2026, 11, 1)):
        OrganizationTask.objects.filter(pk=org_task.pk).update(active_from=started)
        org_task.activations.filter(ended_on__isnull=True).update(started_on=started)
        org_task.refresh_from_db()
        return org_task

    def freeze(self, moment=NOW):
        day = moment.date()

        def _now():
            return moment

        def _localdate():
            return day

        return patch.multiple(
            'django.utils.timezone',
            now=_now,
            localdate=_localdate,
        )

    def test_custom_checklist_snapshotted_on_ensure(self):
        org_task = self._backdate(create_custom_task(
            self.org,
            self.owner,
            title='Sa listom',
            cadence=TaskDefinition.Cadence.DAILY,
            due_time=time(16, 0),
            appear_time=time(8, 0),
            checklist_lines=['A', 'B', 'C'],
        ))
        ensure_occurrences(self.org, today=FRIDAY, lookback_days=0)
        occ = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task=org_task,
            period_start=FRIDAY,
        )
        self.assertTrue(occ.checklist_snapshotted)
        self.assertEqual(
            list(occ.check_items.order_by('sort_order').values_list('label', flat=True)),
            ['A', 'B', 'C'],
        )

    def test_template_change_before_first_open_keeps_create_snapshot(self):
        org_task = self._backdate(create_custom_task(
            self.org,
            self.owner,
            title='Stabilan snapshot',
            cadence=TaskDefinition.Cadence.DAILY,
            due_time=time(16, 0),
            appear_time=time(10, 0),
            checklist_lines=['Stara 1', 'Stara 2'],
        ))
        ensure_occurrences(self.org, today=FRIDAY, lookback_days=0)
        occ = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task=org_task,
            period_start=FRIDAY,
        )
        self.assertTrue(occ.checklist_snapshotted)

        # Izmena šablona pre appear_at / prvog otvaranja.
        org_task.definition.checklist_items.all().delete()
        from ops.models import TaskDefinitionChecklistItem
        TaskDefinitionChecklistItem.objects.create(
            definition=org_task.definition,
            label='Nova jedina',
            sort_order=0,
        )
        before = datetime(2026, 11, 20, 9, 0, tzinfo=BELGRADE)
        with self.freeze(before):
            self.client.force_login(self.staff)
            # Pre appear — detail redirect; snapshot i dalje stari.
            response = self.client.get(reverse('task_detail', args=[occ.pk]))
            self.assertEqual(response.status_code, 302)
        occ.refresh_from_db()
        labels = list(occ.check_items.order_by('sort_order').values_list('label', flat=True))
        self.assertEqual(labels, ['Stara 1', 'Stara 2'])
        self.assertEqual(
            [i.label for i in ensure_custom_checklist(occ)],
            ['Stara 1', 'Stara 2'],
        )

    def test_intentional_empty_custom_stays_empty_after_template_add(self):
        org_task = self._backdate(create_custom_task(
            self.org,
            self.owner,
            title='Bez stavki',
            cadence=TaskDefinition.Cadence.DAILY,
            due_time=time(16, 0),
            checklist_lines=[],
        ))
        ensure_occurrences(self.org, today=FRIDAY, lookback_days=0)
        occ = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task=org_task,
            period_start=FRIDAY,
        )
        self.assertTrue(occ.checklist_snapshotted)
        self.assertEqual(occ.check_items.count(), 0)

        from ops.models import TaskDefinitionChecklistItem
        TaskDefinitionChecklistItem.objects.create(
            definition=org_task.definition,
            label='Kasnije dodata',
            sort_order=0,
        )
        self.assertEqual(ensure_custom_checklist(occ), [])
        self.assertEqual(occ.check_items.count(), 0)
        # One-click i dalje moguć.
        with self.freeze():
            from ops.task_board import complete_task
            self.assertTrue(complete_task(occ, self.staff, NOW))

    def test_empty_t2w_snapshotted_blocks_done(self):
        org_task = OrganizationTask.objects.get(
            organization=self.org,
            definition__code=WEEKLY_HYGIENE_CODE,
        )
        replace_org_periodic_checklist(
            self.org, self.owner, org_task, checklist_lines=[],
        )
        # Nova pojava kroz _save_new_occurrence.
        row, created = _save_new_occurrence(
            organization=self.org,
            organization_task=org_task,
            cadence=TaskDefinition.Cadence.WEEKLY,
            period_start=date(2026, 11, 23),
            period_end=date(2026, 11, 29),
            due_at=datetime(2026, 11, 27, 16, 0, tzinfo=BELGRADE),
            status=TaskOccurrence.Status.OPEN,
        )
        self.assertTrue(created)
        self.assertTrue(row.checklist_snapshotted)
        self.assertEqual(row.check_items.count(), 0)
        from django.core.exceptions import ValidationError
        with self.assertRaises(ValidationError):
            complete_custom_confirm(row, self.staff, NOW)

    def test_missed_catchup_does_not_build_checklist_from_template(self):
        org_task = self._backdate(create_custom_task(
            self.org,
            self.owner,
            title='Missed catchup',
            cadence=TaskDefinition.Cadence.DAILY,
            due_time=time(16, 0),
            checklist_lines=['Ne treba na MISSED'],
        ))
        row, created = _save_new_occurrence(
            organization=self.org,
            organization_task=org_task,
            cadence=TaskDefinition.Cadence.DAILY,
            period_start=FRIDAY - timedelta(days=3),
            period_end=FRIDAY - timedelta(days=3),
            due_at=datetime(2026, 11, 17, 16, 0, tzinfo=BELGRADE),
            status=TaskOccurrence.Status.MISSED,
        )
        self.assertTrue(created)
        self.assertFalse(row.checklist_snapshotted)
        self.assertEqual(row.check_items.count(), 0)

    def test_per_org_override_used_at_create(self):
        org_task = OrganizationTask.objects.get(
            organization=self.org,
            definition__code=WEEKLY_HYGIENE_CODE,
        )
        replace_org_periodic_checklist(
            self.org, self.owner, org_task, checklist_lines=['Org A1', 'Org A2'],
        )
        other_task = OrganizationTask.objects.get(
            organization=self.other,
            definition__code=WEEKLY_HYGIENE_CODE,
        )
        row_a, _ = _save_new_occurrence(
            organization=self.org,
            organization_task=org_task,
            cadence=TaskDefinition.Cadence.WEEKLY,
            period_start=date(2026, 11, 23),
            period_end=date(2026, 11, 29),
            due_at=datetime(2026, 11, 27, 16, 0, tzinfo=BELGRADE),
            status=TaskOccurrence.Status.OPEN,
        )
        row_b, _ = _save_new_occurrence(
            organization=self.other,
            organization_task=other_task,
            cadence=TaskDefinition.Cadence.WEEKLY,
            period_start=date(2026, 11, 23),
            period_end=date(2026, 11, 29),
            due_at=datetime(2026, 11, 27, 16, 0, tzinfo=BELGRADE),
            status=TaskOccurrence.Status.OPEN,
        )
        self.assertEqual(
            list(row_a.check_items.order_by('sort_order').values_list('label', flat=True)),
            ['Org A1', 'Org A2'],
        )
        # other bez override — platform default
        self.assertNotEqual(
            list(row_b.check_items.values_list('label', flat=True)),
            ['Org A1', 'Org A2'],
        )
        self.assertTrue(row_b.check_items.exists())

    def test_scheduler_rerun_idempotent(self):
        org_task = self._backdate(create_custom_task(
            self.org,
            self.owner,
            title='Idempotent',
            cadence=TaskDefinition.Cadence.DAILY,
            due_time=time(16, 0),
            checklist_lines=['Jedna'],
        ))
        ensure_occurrences(self.org, today=FRIDAY, lookback_days=0)
        occ = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task=org_task,
            period_start=FRIDAY,
        )
        pk = occ.pk
        item_pks = list(occ.check_items.values_list('pk', flat=True))
        ensure_occurrences(self.org, today=FRIDAY, lookback_days=0)
        occ.refresh_from_db()
        self.assertEqual(occ.pk, pk)
        self.assertEqual(list(occ.check_items.values_list('pk', flat=True)), item_pks)

    def test_legacy_open_without_flag_still_backfills(self):
        """Stari OPEN bez flaga: ensure jednom popuni iz trenutnog šablona (kompatibilnost)."""
        org_task = self._backdate(create_custom_task(
            self.org,
            self.owner,
            title='Legacy open',
            cadence=TaskDefinition.Cadence.DAILY,
            due_time=time(16, 0),
            checklist_lines=['L1'],
        ))
        # Ručni create bez snapshot putanje (kao pre ispravke).
        occ = TaskOccurrence.objects.create(
            organization=self.org,
            organization_task=org_task,
            cadence=TaskDefinition.Cadence.DAILY,
            period_start=FRIDAY + timedelta(days=1),
            period_end=FRIDAY + timedelta(days=1),
            due_at=datetime(2026, 11, 21, 16, 0, tzinfo=BELGRADE),
            status=TaskOccurrence.Status.OPEN,
            checklist_snapshotted=False,
        )
        self.assertEqual(occ.check_items.count(), 0)
        labels = [i.label for i in ensure_custom_checklist(occ)]
        self.assertEqual(labels, ['L1'])
        occ.refresh_from_db()
        self.assertTrue(occ.checklist_snapshotted)

    def test_done_history_not_invented(self):
        org_task = self._backdate(create_custom_task(
            self.org,
            self.owner,
            title='History',
            cadence=TaskDefinition.Cadence.DAILY,
            due_time=time(16, 0),
            checklist_lines=['H'],
        ))
        done = TaskOccurrence.objects.create(
            organization=self.org,
            organization_task=org_task,
            cadence=TaskDefinition.Cadence.DAILY,
            period_start=FRIDAY - timedelta(days=2),
            period_end=FRIDAY - timedelta(days=2),
            due_at=datetime(2026, 11, 18, 16, 0, tzinfo=BELGRADE),
            status=TaskOccurrence.Status.DONE,
            done_by=self.staff,
            done_at=NOW,
            checklist_snapshotted=False,
        )
        snapshot_occurrence_checklist_at_create(done)
        done.refresh_from_db()
        self.assertFalse(done.checklist_snapshotted)
        self.assertEqual(done.check_items.count(), 0)


class ChecklistSnapshotConcurrencyTests(TransactionTestCase):
    def setUp(self):
        if connection.vendor != 'postgresql':
            self.skipTest('Snapshot concurrency zahteva PostgreSQL')
        from django.apps import apps

        from ops.task_catalog import seed_task_catalog

        seed_task_catalog(apps)
        industry, _ = Industry.objects.get_or_create(
            code='kafic',
            defaults={'name': 'Kafić'},
        )
        self.org = Organization.objects.create(
            name='Snap Conc',
            industry=industry,
            tasks_started_on=date(2026, 11, 1),
        )
        self.owner = User.objects.create_user(
            username='snap-conc-owner',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
        )
        assign_organization_tasks(self.org, on_date=date(2026, 11, 1))
        org_task = create_custom_task(
            self.org,
            self.owner,
            title='Conc snap',
            cadence=TaskDefinition.Cadence.DAILY,
            due_time=time(16, 0),
            checklist_lines=['C1', 'C2'],
        )
        OrganizationTask.objects.filter(pk=org_task.pk).update(active_from=date(2026, 11, 1))
        org_task.activations.filter(ended_on__isnull=True).update(started_on=date(2026, 11, 1))
        self.org_task = OrganizationTask.objects.get(pk=org_task.pk)

    def test_parallel_ensure_single_occurrence_and_checklist(self):
        errors = []

        def run():
            connection.close()
            try:
                ensure_occurrences(self.org, today=FRIDAY, lookback_days=0)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                connection.close()

        threads = [threading.Thread(target=run) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        rows = list(
            TaskOccurrence.objects.filter(
                organization=self.org,
                organization_task=self.org_task,
                period_start=FRIDAY,
            )
        )
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0].checklist_snapshotted)
        self.assertEqual(rows[0].check_items.count(), 2)
        self.assertLessEqual(len(errors), 3)
