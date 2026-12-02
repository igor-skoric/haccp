"""H2: zaštita integriteta dnevnog t2 / OB-11."""

from __future__ import annotations

import threading
from datetime import date, datetime
from unittest.mock import patch

from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from ops.hygiene import seed_lines
from ops.hygiene_daily import hygiene_detail_flags
from ops.models import HygieneCheck, TaskOccurrence
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.task_board import (
    align_completed_hygiene,
    complete_daily_hygiene,
    complete_task,
)
from organizations.models import Industry, Organization

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=BELGRADE)
TODAY = NOW.date()
PAST = date(2026, 11, 8)


class H2HygieneIntegrityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        started = date(2026, 11, 1)
        self.org = Organization.objects.create(
            name='H2 Hyg Org',
            industry=self.industry,
            tasks_started_on=started,
        )
        self.other = Organization.objects.create(
            name='H2 Hyg Other',
            industry=self.industry,
            tasks_started_on=started,
        )
        self.staff = User.objects.create_user(
            username='h2-hyg-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
            first_name='Ana',
            last_name='Hig',
        )
        self.other_staff = User.objects.create_user(
            username='h2-hyg-other',
            password='test-pass',
            organization=self.other,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=started)
        assign_organization_tasks(self.other, on_date=started)
        ensure_occurrences(self.org, today=TODAY)
        ensure_occurrences(self.org, today=PAST)
        self.client.force_login(self.staff)

    def t2(self, day):
        return TaskOccurrence.objects.get(
            organization=self.org,
            organization_task__definition__code='t2',
            period_start=day,
        )

    def make_check(self, day, *, status=HygieneCheck.Status.OPEN, complete=False):
        check = HygieneCheck.objects.create(
            organization=self.org,
            work_date=day,
            status=status,
            created_by=self.staff,
        )
        seed_lines(check)
        if complete:
            when = datetime(day.year, day.month, day.day, 18, 0, tzinfo=BELGRADE)
            for line in check.lines.filter(is_required=True):
                line.is_done = True
                line.done_by = self.staff
                line.done_at = when
                line.save(update_fields=['is_done', 'done_by', 'done_at'])
            check.status = HygieneCheck.Status.DONE
            check.completed_by = self.staff
            check.completed_at = when
            check.save()
        return check

    def complete_payload(self, check, *, action='complete', note='ok'):
        payload = {'action': action, 'note': note}
        for line in check.lines.filter(is_required=True):
            payload[f'line_{line.pk}'] = 'on'
        return payload

    def freeze(self, when=NOW):
        return patch.multiple(
            timezone,
            now=lambda: when,
            localdate=lambda: when.date(),
        )

    def test_complete_on_time(self):
        check = self.make_check(TODAY)
        with self.freeze():
            response = self.client.post(
                reverse('hygiene_detail', args=[check.pk]),
                self.complete_payload(check),
            )
        self.assertEqual(response.status_code, 302)
        check.refresh_from_db()
        occ = self.t2(TODAY)
        self.assertEqual(check.status, HygieneCheck.Status.DONE)
        self.assertEqual(occ.status, TaskOccurrence.Status.DONE)
        self.assertEqual(occ.hygiene_check_id, check.pk)

    def test_complete_late_within_period(self):
        """due_at nije granica — isti dan posle due i dalje OK."""
        check = self.make_check(TODAY)
        late = datetime(2026, 11, 18, 23, 30, tzinfo=BELGRADE)
        with self.freeze(late):
            response = self.client.post(
                reverse('hygiene_detail', args=[check.pk]),
                self.complete_payload(check),
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.t2(TODAY).status, TaskOccurrence.Status.DONE)

    def test_complete_after_period_end_forbidden(self):
        check = self.make_check(PAST)
        with self.freeze():
            response = self.client.post(
                reverse('hygiene_detail', args=[check.pk]),
                self.complete_payload(check),
            )
        self.assertEqual(response.status_code, 302)
        check.refresh_from_db()
        self.assertEqual(check.status, HygieneCheck.Status.OPEN)
        self.assertEqual(self.t2(PAST).status, TaskOccurrence.Status.MISSED)

    def test_missed_stays_missed_on_complete_and_align(self):
        occ = self.t2(PAST)
        self.assertEqual(occ.status, TaskOccurrence.Status.MISSED)
        check = self.make_check(PAST)
        with self.freeze():
            self.client.post(
                reverse('hygiene_detail', args=[check.pk]),
                self.complete_payload(check),
            )
        occ.refresh_from_db()
        self.assertEqual(occ.status, TaskOccurrence.Status.MISSED)

        # Ručno DONE check ne sme align-ovati MISSED.
        when = datetime(2026, 11, 8, 20, 0, tzinfo=BELGRADE)
        for line in check.lines.filter(is_required=True):
            line.is_done = True
            line.done_by = self.staff
            line.done_at = when
            line.save(update_fields=['is_done', 'done_by', 'done_at'])
        check.status = HygieneCheck.Status.DONE
        check.completed_by = self.staff
        check.completed_at = when
        check.save()
        align_completed_hygiene(self.org, today=TODAY)
        occ.refresh_from_db()
        self.assertEqual(occ.status, TaskOccurrence.Status.MISSED)

    def test_historical_reopen_forbidden(self):
        check = self.make_check(PAST, complete=True)
        occ = self.t2(PAST)
        occ.status = TaskOccurrence.Status.DONE
        occ.done_by = self.staff
        occ.done_at = check.completed_at
        occ.hygiene_check = check
        occ.save()
        with self.freeze():
            self.client.post(
                reverse('hygiene_detail', args=[check.pk]),
                {'action': 'reopen'},
            )
        check.refresh_from_db()
        occ.refresh_from_db()
        self.assertEqual(check.status, HygieneCheck.Status.DONE)
        self.assertEqual(occ.status, TaskOccurrence.Status.DONE)

    def test_reopen_current_period_keeps_alignment_and_prior_stamp(self):
        check = self.make_check(TODAY)
        with self.freeze():
            self.client.post(
                reverse('hygiene_detail', args=[check.pk]),
                self.complete_payload(check),
            )
        check.refresh_from_db()
        first_by = check.completed_by_id
        first_at = check.completed_at
        line_states = list(
            check.lines.order_by('pk').values_list('pk', 'is_done', 'done_by_id')
        )
        with self.freeze():
            self.client.post(
                reverse('hygiene_detail', args=[check.pk]),
                {'action': 'reopen'},
            )
        check.refresh_from_db()
        occ = self.t2(TODAY)
        self.assertEqual(check.status, HygieneCheck.Status.OPEN)
        self.assertEqual(occ.status, TaskOccurrence.Status.OPEN)
        self.assertEqual(check.completed_by_id, first_by)
        self.assertEqual(check.completed_at, first_at)
        self.assertEqual(
            list(check.lines.order_by('pk').values_list('pk', 'is_done', 'done_by_id')),
            line_states,
        )

    def test_direct_post_on_historical_does_not_change_lines(self):
        check = self.make_check(PAST)
        line = check.lines.filter(is_required=True).first()
        before = (line.is_done, line.done_by_id, check.note)
        with self.freeze():
            self.client.post(
                reverse('hygiene_detail', args=[check.pk]),
                {
                    'action': 'save',
                    'note': 'upad',
                    f'line_{line.pk}': 'on',
                },
            )
        line.refresh_from_db()
        check.refresh_from_db()
        self.assertEqual((line.is_done, line.done_by_id, check.note), before)

    def test_generic_complete_task_bypass_rejected(self):
        occ = self.t2(TODAY)
        self.assertEqual(occ.status, TaskOccurrence.Status.OPEN)
        ok = complete_task(occ, self.staff, NOW)
        self.assertFalse(ok)
        occ.refresh_from_db()
        self.assertEqual(occ.status, TaskOccurrence.Status.OPEN)

    def test_ui_hides_actions_for_historical_and_shows_missed(self):
        missed_check = self.make_check(PAST)
        with self.freeze():
            page = self.client.get(reverse('hygiene_detail', args=[missed_check.pk]))
        self.assertContains(page, 'Propušteno')
        self.assertNotContains(page, 'Završi proveru')
        self.assertNotContains(page, 'Ponovo otvori')
        self.assertNotContains(page, 'Sačuvaj')

        when = datetime(2026, 11, 8, 18, 0, tzinfo=BELGRADE)
        for line in missed_check.lines.filter(is_required=True):
            line.is_done = True
            line.done_by = self.staff
            line.done_at = when
            line.save(update_fields=['is_done', 'done_by', 'done_at'])
        missed_check.status = HygieneCheck.Status.DONE
        missed_check.completed_by = self.staff
        missed_check.completed_at = when
        missed_check.save()
        with self.freeze():
            page = self.client.get(reverse('hygiene_detail', args=[missed_check.pk]))
        self.assertNotContains(page, 'Ponovo otvori')
        self.assertNotContains(page, 'Završi proveru')

    def test_tenant_isolation(self):
        foreign = HygieneCheck.objects.create(
            organization=self.other,
            work_date=TODAY,
            created_by=self.other_staff,
        )
        seed_lines(foreign)
        detail = reverse('hygiene_detail', args=[foreign.pk])
        self.assertEqual(self.client.get(detail).status_code, 404)
        self.assertEqual(
            self.client.post(detail, self.complete_payload(foreign)).status_code,
            404,
        )

    def test_archived_org_blocks_operate_paths(self):
        check = self.make_check(TODAY)
        self.org.archived_at = NOW
        self.org.archived_by = self.staff
        self.org.archive_reason = 'H2 test'
        self.org.save(update_fields=['archived_at', 'archived_by', 'archive_reason'])
        with self.freeze():
            response = self.client.post(
                reverse('hygiene_detail', args=[check.pk]),
                self.complete_payload(check),
            )
        self.assertEqual(response.status_code, 302)
        check.refresh_from_db()
        self.assertEqual(check.status, HygieneCheck.Status.OPEN)
        self.assertEqual(self.t2(TODAY).status, TaskOccurrence.Status.OPEN)

    def test_idempotent_repeat_complete(self):
        check = self.make_check(TODAY)
        with self.freeze():
            self.client.post(
                reverse('hygiene_detail', args=[check.pk]),
                self.complete_payload(check),
            )
            first_at = HygieneCheck.objects.get(pk=check.pk).completed_at
            self.client.post(
                reverse('hygiene_detail', args=[check.pk]),
                self.complete_payload(check),
            )
        check.refresh_from_db()
        self.assertEqual(check.status, HygieneCheck.Status.DONE)
        self.assertEqual(check.completed_at, first_at)
        self.assertEqual(self.t2(TODAY).status, TaskOccurrence.Status.DONE)

    def test_flags_helper(self):
        check = self.make_check(TODAY)
        flags = hygiene_detail_flags(check, today=TODAY)
        self.assertTrue(flags['period_active'])
        self.assertTrue(flags['can_complete'])
        past = self.make_check(PAST)
        flags_past = hygiene_detail_flags(past, today=TODAY)
        self.assertFalse(flags_past['period_active'])
        self.assertFalse(flags_past['can_complete'])
        self.assertTrue(flags_past['is_missed'])


class H2HygieneConcurrencyTests(TransactionTestCase):
    def setUp(self):
        if connection.vendor != 'postgresql':
            self.skipTest('H2 concurrency zahteva PostgreSQL')
        from django.apps import apps

        from ops.task_catalog import seed_task_catalog

        seed_task_catalog(apps)
        industry, _ = Industry.objects.get_or_create(
            code='kafic',
            defaults={'name': 'Kafić'},
        )
        self.org = Organization.objects.create(
            name='H2 Conc Hyg',
            industry=industry,
            tasks_started_on=TODAY,
        )
        self.staff = User.objects.create_user(
            username='h2-conc-hyg',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=TODAY)
        ensure_occurrences(self.org, today=TODAY)
        self.check = HygieneCheck.objects.create(
            organization=self.org,
            work_date=TODAY,
            created_by=self.staff,
        )
        seed_lines(self.check)
        for line in self.check.lines.filter(is_required=True):
            line.is_done = True
            line.done_by = self.staff
            line.done_at = NOW
            line.save(update_fields=['is_done', 'done_by', 'done_at'])

    def test_parallel_complete_single_done(self):
        errors = []

        def run():
            connection.close()
            try:
                complete_daily_hygiene(self.check, self.staff, NOW, today=TODAY)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                connection.close()

        threads = [threading.Thread(target=run) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.check.refresh_from_db()
        self.assertEqual(self.check.status, HygieneCheck.Status.DONE)
        occ = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task__definition__code='t2',
            period_start=TODAY,
        )
        self.assertEqual(occ.status, TaskOccurrence.Status.DONE)
        self.assertLessEqual(len(errors), 3)

    def test_parallel_complete_and_reopen_consistent(self):
        complete_daily_hygiene(self.check, self.staff, NOW, today=TODAY)
        barrier = threading.Barrier(2)
        outcomes = []

        def reopen():
            connection.close()
            try:
                barrier.wait(timeout=10)
                from ops.task_board import reopen_daily_hygiene
                reopen_daily_hygiene(self.check, today=TODAY)
                outcomes.append('reopen')
            except Exception as exc:  # noqa: BLE001
                outcomes.append(f'reopen-err:{exc}')
            finally:
                connection.close()

        def complete_again():
            connection.close()
            try:
                barrier.wait(timeout=10)
                # Označi SP ponovo ako reopen pobedi.
                check = HygieneCheck.objects.get(pk=self.check.pk)
                for line in check.lines.filter(is_required=True):
                    if not line.is_done:
                        line.is_done = True
                        line.done_by = self.staff
                        line.done_at = NOW
                        line.save(update_fields=['is_done', 'done_by', 'done_at'])
                complete_daily_hygiene(check, self.staff, NOW, today=TODAY)
                outcomes.append('complete')
            except Exception as exc:  # noqa: BLE001
                outcomes.append(f'complete-err:{exc}')
            finally:
                connection.close()

        threads = [
            threading.Thread(target=reopen),
            threading.Thread(target=complete_again),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        self.check.refresh_from_db()
        occ = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task__definition__code='t2',
            period_start=TODAY,
        )
        if self.check.status == HygieneCheck.Status.DONE:
            self.assertEqual(occ.status, TaskOccurrence.Status.DONE)
        else:
            self.assertEqual(self.check.status, HygieneCheck.Status.OPEN)
            self.assertEqual(occ.status, TaskOccurrence.Status.OPEN)
