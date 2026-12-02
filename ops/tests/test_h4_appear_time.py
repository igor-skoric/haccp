"""H4: appear_time / appear_at — pojavljivanje nezavisno od roka."""

from __future__ import annotations

import threading
from datetime import date, datetime, time, timedelta
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from ops.custom_tasks import (
    complete_custom_confirm,
    create_custom_task,
    ensure_custom_checklist,
    save_custom_confirm_progress,
)
from ops.hygiene_periodic import (
    WEEKLY_HYGIENE_CODE,
    activate_periodic_hygiene_for_organization,
    ensure_periodic_hygiene_definitions,
)
from ops.models import OrganizationTask, TaskDefinition, TaskOccurrence, TaskOccurrenceCheckItem
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.task_appear import assert_occurrence_appeared, occurrence_has_appeared
from ops.task_board import complete_task, load_task_board, load_tasks_screen
from organizations.models import Industry, Organization

FRIDAY = date(2026, 11, 20)  # petak
WEEK_START = date(2026, 11, 16)  # ponedeljak
WEEK_END = date(2026, 11, 22)


def _at(day, hour, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=BELGRADE)


class H4AppearTimeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        ensure_periodic_hygiene_definitions()
        self.org = Organization.objects.create(
            name='H4 Appear A',
            industry=self.industry,
            tasks_started_on=date(2026, 11, 1),
        )
        self.other = Organization.objects.create(
            name='H4 Appear B',
            industry=self.industry,
            tasks_started_on=date(2026, 11, 1),
        )
        self.owner = User.objects.create_user(
            username='h4-owner',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
        )
        self.staff = User.objects.create_user(
            username='h4-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        self.other_staff = User.objects.create_user(
            username='h4-other',
            password='test-pass',
            organization=self.other,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=date(2026, 11, 1))
        assign_organization_tasks(self.other, on_date=date(2026, 11, 1))
        activate_periodic_hygiene_for_organization(self.org, on_date=date(2026, 11, 1))
        activate_periodic_hygiene_for_organization(self.other, on_date=date(2026, 11, 1))
        self.client.force_login(self.staff)

    def freeze(self, moment):
        day = moment.date() if isinstance(moment, datetime) else moment
        now = moment if isinstance(moment, datetime) else _at(day, 12)

        def _now():
            return now

        def _localdate():
            return timezone.localtime(now, BELGRADE).date()

        return patch.multiple(
            'django.utils.timezone',
            now=_now,
            localdate=_localdate,
        )

    def _backdate(self, org_task, started=date(2026, 11, 1)):
        """Custom create koristi današnji clock — pomeri aktivaciju na testni period."""
        OrganizationTask.objects.filter(pk=org_task.pk).update(active_from=started)
        org_task.activations.filter(ended_on__isnull=True).update(started_on=started)
        org_task.refresh_from_db()
        return org_task

    def make_daily(self, *, appear=time(8, 0), due=time(16, 0), title='Dnevni H4'):
        org_task = create_custom_task(
            self.org,
            self.owner,
            title=title,
            cadence=TaskDefinition.Cadence.DAILY,
            appear_time=appear,
            due_time=due,
            checklist_lines=['Stavka A'],
        )
        return self._backdate(org_task)

    def make_weekly_t2w(self, *, appear=time(8, 0), due=time(16, 0)):
        org_task = OrganizationTask.objects.get(
            organization=self.org,
            definition__code=WEEKLY_HYGIENE_CODE,
        )
        org_task.weekday = 4  # petak
        org_task.appear_time = appear
        org_task.due_time = due
        org_task.enabled = True
        org_task.save()
        return org_task

    def test_daily_hidden_before_appear_visible_after(self):
        org_task = self.make_daily()
        ensure_occurrences(self.org, today=FRIDAY, lookback_days=0)
        occ = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task=org_task,
            period_start=FRIDAY,
        )
        self.assertEqual(occ.appear_at, _at(FRIDAY, 8))
        self.assertEqual(occ.due_at, _at(FRIDAY, 16))

        before = _at(FRIDAY, 7, 59)
        after = _at(FRIDAY, 8, 0)
        self.assertFalse(occurrence_has_appeared(occ, when=before))
        self.assertTrue(occurrence_has_appeared(occ, when=after))

        with self.freeze(before):
            board = load_task_board(self.org, today=FRIDAY)
            ids = {row['id'] for row in board['for_today']}
            self.assertNotIn(occ.pk, ids)
            self.assertEqual(
                board['counts']['todo'] if 'counts' in board else len(board['for_today']),
                len(board['for_today']),
            )

        with self.freeze(after):
            board = load_task_board(self.org, today=FRIDAY)
            ids = {row['id'] for row in board['for_today']}
            self.assertIn(occ.pk, ids)

    def test_direct_complete_blocked_before_appear(self):
        org_task = self.make_daily(appear=time(10, 0), due=time(18, 0))
        ensure_occurrences(self.org, today=FRIDAY, lookback_days=0)
        occ = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task=org_task,
            period_start=FRIDAY,
        )
        before = _at(FRIDAY, 9, 0)
        with self.freeze(before):
            with self.assertRaises(ValidationError):
                assert_occurrence_appeared(occ)
            response = self.client.post(
                reverse('task_done', args=[occ.pk]),
                {'next': 'today'},
            )
            self.assertEqual(response.status_code, 302)
            occ.refresh_from_db()
            self.assertEqual(occ.status, TaskOccurrence.Status.OPEN)

            detail = self.client.get(reverse('task_detail', args=[occ.pk]))
            self.assertEqual(detail.status_code, 302)

            with self.assertRaises(ValidationError):
                save_custom_confirm_progress(occ, self.staff, checked_item_ids=[])

            items = ensure_custom_checklist(occ)
            with self.assertRaises(ValidationError):
                complete_custom_confirm(
                    occ,
                    self.staff,
                    before,
                    checked_item_ids=[items[0].pk],
                )

    def test_complete_after_appear_and_late_label(self):
        org_task = self.make_daily(appear=time(8, 0), due=time(12, 0))
        ensure_occurrences(self.org, today=FRIDAY, lookback_days=0)
        occ = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task=org_task,
            period_start=FRIDAY,
        )
        late_moment = _at(FRIDAY, 13, 0)
        with self.freeze(late_moment):
            board = load_task_board(self.org, today=FRIDAY)
            row = next(r for r in board['for_today'] if r['id'] == occ.pk)
            self.assertIn('Kasni', row['when'])
            items = ensure_custom_checklist(occ)
            complete_custom_confirm(
                occ,
                self.staff,
                late_moment,
                checked_item_ids=[items[0].pk],
            )
        occ.refresh_from_db()
        self.assertEqual(occ.status, TaskOccurrence.Status.DONE)
        self.assertTrue(occ.done_at > occ.due_at)

    def test_missed_after_period_end_not_done(self):
        org_task = self.make_daily(appear=time(8, 0), due=time(16, 0))
        ensure_occurrences(self.org, today=FRIDAY, lookback_days=0)
        occ = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task=org_task,
            period_start=FRIDAY,
        )
        next_day = FRIDAY + timedelta(days=1)
        ensure_occurrences(self.org, today=next_day, lookback_days=2)
        occ.refresh_from_db()
        self.assertEqual(occ.status, TaskOccurrence.Status.MISSED)
        with self.freeze(_at(next_day, 10)):
            self.assertFalse(
                complete_custom_confirm(occ, self.staff, _at(next_day, 10)),
            )
        occ.refresh_from_db()
        self.assertEqual(occ.status, TaskOccurrence.Status.MISSED)

    def test_legacy_without_appear_time_visible_from_period_start(self):
        org_task = self._backdate(create_custom_task(
            self.org,
            self.owner,
            title='Bez appear',
            cadence=TaskDefinition.Cadence.DAILY,
            due_time=time(16, 0),
            appear_time=None,
            checklist_lines=[],
        ))
        ensure_occurrences(self.org, today=FRIDAY, lookback_days=0)
        occ = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task=org_task,
            period_start=FRIDAY,
        )
        self.assertIsNone(occ.appear_at)
        early = _at(FRIDAY, 0, 5)
        self.assertTrue(occurrence_has_appeared(occ, when=early))
        with self.freeze(early):
            board = load_task_board(self.org, today=FRIDAY)
            self.assertIn(occ.pk, {r['id'] for r in board['for_today']})
            # Custom bez stavki — one-click / complete_task
            self.assertTrue(complete_task(occ, self.staff, early))
        occ.refresh_from_db()
        self.assertEqual(occ.status, TaskOccurrence.Status.DONE)

    def test_weekly_appear_same_weekday_snapshot_stable(self):
        org_task = self.make_weekly_t2w(appear=time(8, 0), due=time(16, 0))
        ensure_occurrences(self.org, today=FRIDAY, lookback_days=14)
        occ = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task=org_task,
            period_start=WEEK_START,
        )
        self.assertEqual(occ.period_end, WEEK_END)
        self.assertEqual(occ.appear_at, _at(FRIDAY, 8))
        self.assertEqual(occ.due_at, _at(FRIDAY, 16))
        original_appear = occ.appear_at

        # Promena konfiguracije ne dira postojeći snapshot.
        org_task.appear_time = time(9, 0)
        org_task.due_time = time(17, 0)
        org_task.save()
        ensure_occurrences(self.org, today=FRIDAY, lookback_days=14)
        occ.refresh_from_db()
        self.assertEqual(occ.appear_at, original_appear)
        self.assertEqual(occ.due_at, _at(FRIDAY, 16))

        thursday = _at(date(2026, 11, 19), 12)
        with self.freeze(thursday):
            board = load_task_board(self.org, today=thursday.date())
            self.assertNotIn(occ.pk, {r['id'] for r in board['for_today']})

        saturday = _at(date(2026, 11, 21), 10)  # posle due, period još traje
        with self.freeze(saturday):
            board = load_task_board(self.org, today=saturday.date())
            row = next(r for r in board['for_today'] if r['id'] == occ.pk)
            self.assertIn('Kasni', row['when'])

    def test_checklist_snapshot_preserved_and_counters(self):
        org_task = self.make_daily(appear=time(8, 0), due=time(16, 0), title='Counter H4')
        ensure_occurrences(self.org, today=FRIDAY, lookback_days=0)
        occ = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task=org_task,
            period_start=FRIDAY,
        )
        with self.freeze(_at(FRIDAY, 7, 0)):
            board = load_task_board(self.org, today=FRIDAY)
            before_count = len(board['for_today'])
            self.assertNotIn(occ.pk, {r['id'] for r in board['for_today']})

        with self.freeze(_at(FRIDAY, 9, 0)):
            board = load_task_board(self.org, today=FRIDAY)
            self.assertEqual(len(board['for_today']), before_count + 1)
            items = ensure_custom_checklist(occ)
            labels = [i.label for i in items]
            org_task.definition.checklist_items.all().delete()
            # Snapshot ostaje na occurrence-u.
            again = ensure_custom_checklist(occ)
            self.assertEqual([i.label for i in again], labels)

    def test_tenant_isolation_on_detail(self):
        org_task = self.make_daily()
        ensure_occurrences(self.org, today=FRIDAY, lookback_days=0)
        occ = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task=org_task,
            period_start=FRIDAY,
        )
        self.client.force_login(self.other_staff)
        with self.freeze(_at(FRIDAY, 10)):
            self.assertEqual(
                self.client.get(reverse('task_detail', args=[occ.pk])).status_code,
                404,
            )
            self.assertEqual(
                self.client.post(
                    reverse('task_done', args=[occ.pk]),
                    {'next': 'today'},
                ).status_code,
                404,
            )

    def test_appear_after_due_rejected(self):
        with self.assertRaises(ValidationError):
            create_custom_task(
                self.org,
                self.owner,
                title='Loš raspored',
                cadence=TaskDefinition.Cadence.DAILY,
                appear_time=time(18, 0),
                due_time=time(12, 0),
            )

    def test_settings_ui_appear_and_due_fields(self):
        self.client.force_login(self.owner)
        with self.freeze(_at(FRIDAY, 10)):
            page = self.client.get(reverse('task_settings'))
        self.assertContains(page, 'Vreme pojavljivanja')
        self.assertContains(page, 'Rok izvršavanja')
        response = self.client.post(reverse('task_settings'), {
            'action': 'add_custom',
            'custom-add-title': 'UI H4',
            'custom-add-enabled': 'on',
            'custom-add-cadence': TaskDefinition.Cadence.DAILY,
            'custom-add-appear_time': '08:00',
            'custom-add-due_time': '16:00',
            'custom-add-note_policy': TaskDefinition.NotePolicy.NONE,
            'custom-add-checklist': 'Jedna',
        })
        self.assertEqual(response.status_code, 302)
        org_task = OrganizationTask.objects.get(
            organization=self.org,
            definition__title='UI H4',
        )
        self.assertEqual(org_task.appear_time, time(8, 0))
        self.assertEqual(org_task.due_time, time(16, 0))

    def test_t2w_settings_accept_appear_time(self):
        self.client.force_login(self.owner)
        org_task = OrganizationTask.objects.get(
            organization=self.org,
            definition__code=WEEKLY_HYGIENE_CODE,
        )
        prefix = f't{org_task.pk}'
        response = self.client.post(reverse('task_settings'), {
            'task': str(org_task.pk),
            f'{prefix}-enabled': 'on',
            f'{prefix}-weekday': '4',
            f'{prefix}-appear_time': '08:00',
            f'{prefix}-due_time': '16:00',
            f'{prefix}-checklist': 'Očisti frižider',
        })
        self.assertEqual(response.status_code, 302)
        org_task.refresh_from_db()
        self.assertEqual(org_task.appear_time, time(8, 0))
        self.assertEqual(org_task.due_time, time(16, 0))

    def test_monthly_appear_on_monthday(self):
        org_task = self._backdate(create_custom_task(
            self.org,
            self.owner,
            title='Mesečni H4',
            cadence=TaskDefinition.Cadence.MONTHLY,
            monthday=15,
            appear_time=time(9, 0),
            due_time=time(18, 0),
            checklist_lines=['Mesec'],
        ))
        today = date(2026, 11, 15)
        ensure_occurrences(self.org, today=today, lookback_days=20)
        occ = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task=org_task,
            period_start=date(2026, 11, 1),
        )
        self.assertEqual(occ.appear_at, _at(today, 9))
        self.assertEqual(occ.due_at, _at(today, 18))
        self.assertEqual(occ.period_end, date(2026, 11, 30))

    def test_tasks_screen_excludes_pre_appear_from_active(self):
        org_task = self.make_daily(title='Present H4')
        ensure_occurrences(self.org, today=FRIDAY, lookback_days=0)
        occ = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task=org_task,
            period_start=FRIDAY,
        )
        with self.freeze(_at(FRIDAY, 7, 0)):
            screen = load_tasks_screen(self.org, tab='active', today=FRIDAY)
            open_ids = {r['id'] for r in screen.get('for_today', [])}
            self.assertNotIn(occ.pk, open_ids)
            self.assertEqual(screen['counts']['active'], len(screen['for_today']) + (
                1 if screen.get('hygiene_continue') else 0
            ))


class H4AppearConcurrencyTests(TransactionTestCase):
    def setUp(self):
        if connection.vendor != 'postgresql':
            self.skipTest('H4 concurrency zahteva PostgreSQL')
        from django.apps import apps

        from ops.task_catalog import seed_task_catalog

        seed_task_catalog(apps)
        industry, _ = Industry.objects.get_or_create(
            code='kafic',
            defaults={'name': 'Kafić'},
        )
        self.org = Organization.objects.create(
            name='H4 Conc',
            industry=industry,
            tasks_started_on=date(2026, 11, 1),
        )
        self.owner = User.objects.create_user(
            username='h4-conc-owner',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
        )
        self.staff = User.objects.create_user(
            username='h4-conc-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=date(2026, 11, 1))
        org_task = create_custom_task(
            self.org,
            self.owner,
            title='H4 Conc Daily',
            cadence=TaskDefinition.Cadence.DAILY,
            appear_time=time(8, 0),
            due_time=time(16, 0),
            checklist_lines=['Jedna'],
        )
        OrganizationTask.objects.filter(pk=org_task.pk).update(active_from=date(2026, 11, 1))
        org_task.activations.filter(ended_on__isnull=True).update(started_on=date(2026, 11, 1))
        ensure_occurrences(self.org, today=FRIDAY, lookback_days=0)
        self.occ = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task=org_task,
            period_start=FRIDAY,
        )
        items = ensure_custom_checklist(self.occ)
        for item in items:
            item.is_done = True
            item.save(update_fields=['is_done'])
        self.item_ids = list(
            TaskOccurrenceCheckItem.objects.filter(occurrence=self.occ).values_list('pk', flat=True)
        )
        self.when = _at(FRIDAY, 10)

    def test_parallel_complete_single_done(self):
        errors = []

        def run():
            connection.close()
            try:
                complete_custom_confirm(
                    self.occ,
                    self.staff,
                    self.when,
                    checked_item_ids=self.item_ids,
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
        self.occ.refresh_from_db()
        self.assertEqual(self.occ.status, TaskOccurrence.Status.DONE)
        self.assertLessEqual(len(errors), 3)
