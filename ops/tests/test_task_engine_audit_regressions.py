"""Regresije iz audita task engine-a (novembar 2026).

Dnevni t2/OB-11 rizici (reopen/MISSED) zatvoreni u H2.
Periodični t2w/t2m evidence gate: H3 checklist (ne OB-11).
"""

from datetime import date, datetime, timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from ops.hygiene import seed_lines
from ops.models import ColdSpot, HygieneCheck, TaskOccurrence
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.task_board import load_task_board
from ops.temperatures import seed_default_cold_spots, record_temperature
from organizations.models import Industry, Organization

NOW = datetime(2026, 11, 18, 13, 30, tzinfo=BELGRADE)
PAST = date(2026, 11, 8)


class TemperatureDutyAuditRegressions(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        started = NOW.date()
        self.org = Organization.objects.create(
            name='Audit Toro',
            industry=self.industry,
            tasks_started_on=started,
        )
        self.staff = User.objects.create_user(
            username='audit-temp-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=started)
        seed_default_cold_spots(self.org)
        ensure_occurrences(self.org, today=started)
        self.client.force_login(self.staff)

    def spots(self):
        return list(
            ColdSpot.objects.filter(organization=self.org, is_active=True).order_by('sort_order', 'pk')
        )

    def occurrence(self):
        return TaskOccurrence.objects.get(
            organization=self.org,
            organization_task__definition__code='t1',
            period_start=NOW.date(),
        )

    def at_now(self):
        return patch('ops.task_board.timezone.now', return_value=NOW)

    def test_deactivating_unmeasured_spot_must_not_auto_close_t1(self):
        """Rizik: živa lista aktivnih pozicija — deaktivacija nedostajuće briše zahtev."""
        spots = self.spots()
        self.assertGreaterEqual(len(spots), 2)
        for spot in spots[:-1]:
            record_temperature(self.org, self.staff, spot, '4.0', when=NOW)
        missing = spots[-1]
        missing.is_active = False
        missing.save(update_fields=['is_active'])
        with self.at_now():
            load_task_board(self.org, today=NOW.date())
        self.occurrence().refresh_from_db()
        self.assertEqual(
            self.occurrence().status,
            TaskOccurrence.Status.OPEN,
            'Deaktivacija nemerene pozicije ne sme da zatvori dnevni t1.',
        )

    def test_mixed_fleet_must_not_allow_confirm_without_manual_spot_readings(self):
        """Rizik: jedna IoT pozicija prebacuje ceo objekat u confirm bez OB-10 pokrića."""
        spots = self.spots()
        monitored = spots[0]
        monitored.monitoring_enabled = True
        monitored.save(update_fields=['monitoring_enabled'])
        # Ručne pozicije bez merenja.
        response = self.client.post(reverse('task_done', args=[self.occurrence().pk]), {'next': 'today'})
        self.assertEqual(response.status_code, 302)
        self.occurrence().refresh_from_db()
        self.assertEqual(
            self.occurrence().status,
            TaskOccurrence.Status.OPEN,
            'Mešoviti režim ne sme da potvrdi t1 bez merenja ručnih pozicija.',
        )

    def test_zero_active_spots_must_not_leave_unfinishable_open_t1(self):
        """B6.1: 0 obaveza — CANCELLED N/A, nije actionable, jasna poruka."""
        from ops.models import TemperatureDutyObligation

        ColdSpot.objects.filter(organization=self.org).update(is_active=False)
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        with self.at_now():
            board = load_task_board(self.org, today=NOW.date())
        row = next(
            (item for item in board['for_today'] if item.get('code') == 't1'),
            None,
        )
        self.assertIsNotNone(row, 't1 N/A mora ostati vidljiv vlasniku.')
        self.assertFalse(row.get('can_confirm'))
        self.assertFalse(row.get('actionable'))
        meta = row.get('meta', '')
        duty = row.get('temperature_duty') or {}
        self.assertTrue(
            'Nema konfigurisanih mernih pozicija' in meta
            or 'Nema konfigurisanih mernih pozicija' in (duty.get('progress_label') or ''),
        )
        occ = self.occurrence()
        self.assertEqual(occ.status, TaskOccurrence.Status.CANCELLED)
        self.assertEqual(occ.result, TaskOccurrence.Result.NOT_APPLICABLE)


class HygieneAuditRegressions(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        started = PAST - timedelta(days=5)
        self.org = Organization.objects.create(
            name='Audit Higijena',
            industry=self.industry,
            tasks_started_on=started,
        )
        self.staff = User.objects.create_user(
            username='audit-hyg-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=started)
        ensure_occurrences(self.org, today=PAST)
        self.client.force_login(self.staff)

    def t2_occurrence(self, day):
        return TaskOccurrence.objects.get(
            organization=self.org,
            organization_task__definition__code='t2',
            period_start=day,
        )

    def test_historical_reopen_must_keep_check_and_occurrence_aligned(self):
        """Rizik: reopen starog OB-11 otvara check, a occurrence ostaje DONE."""
        past_at = datetime(2026, 11, 8, 20, 0, tzinfo=BELGRADE)
        check = HygieneCheck.objects.create(
            organization=self.org,
            work_date=PAST,
            status=HygieneCheck.Status.DONE,
            created_by=self.staff,
            completed_by=self.staff,
            completed_at=past_at,
        )
        seed_lines(check)
        for line in check.lines.filter(is_required=True):
            line.is_done = True
            line.done_by = self.staff
            line.done_at = past_at
            line.save(update_fields=['is_done', 'done_by', 'done_at'])
        occurrence = self.t2_occurrence(PAST)
        occurrence.status = TaskOccurrence.Status.DONE
        occurrence.done_by = self.staff
        occurrence.done_at = past_at
        occurrence.hygiene_check = check
        occurrence.save(update_fields=['status', 'done_by', 'done_at', 'hygiene_check'])

        frozen = datetime(2026, 11, 18, 12, 0, tzinfo=BELGRADE)
        with patch('django.utils.timezone.now', return_value=frozen):
            with patch('django.utils.timezone.localdate', return_value=frozen.date()):
                self.client.post(reverse('hygiene_detail', args=[check.pk]), {'action': 'reopen'})
        check.refresh_from_db()
        occurrence.refresh_from_db()
        self.assertEqual(check.status, HygieneCheck.Status.DONE)
        self.assertEqual(occurrence.status, TaskOccurrence.Status.DONE)

    def test_completing_past_open_check_must_not_convert_missed_occurrence_to_done(self):
        """Rizik: završetak starog OPEN OB-11 može MISSED→DONE van perioda."""
        ensure_occurrences(self.org, today=NOW.date())
        occurrence = self.t2_occurrence(PAST)
        if occurrence.status != TaskOccurrence.Status.MISSED:
            occurrence.status = TaskOccurrence.Status.MISSED
            occurrence.done_by = None
            occurrence.done_at = None
            occurrence.save(update_fields=['status', 'done_by', 'done_at'])

        check = HygieneCheck.objects.create(
            organization=self.org,
            work_date=PAST,
            status=HygieneCheck.Status.OPEN,
            created_by=self.staff,
        )
        seed_lines(check)
        payload = {'action': 'complete', 'note': 'naknadno'}
        for line in check.lines.filter(is_required=True):
            payload[f'line_{line.pk}'] = 'on'
        frozen = datetime(2026, 11, 18, 12, 0, tzinfo=BELGRADE)
        with patch('django.utils.timezone.now', return_value=frozen):
            with patch('django.utils.timezone.localdate', return_value=frozen.date()):
                self.client.post(reverse('hygiene_detail', args=[check.pk]), payload)
        occurrence.refresh_from_db()
        self.assertEqual(
            occurrence.status,
            TaskOccurrence.Status.MISSED,
            'Naknadni unos za prošli dan ne sme da briše MISSED klasifikaciju.',
        )


class PeriodicHygieneAuditRegressions(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        # Ponedeljak u okviru nedelje.
        started = date(2026, 11, 16)
        self.org = Organization.objects.create(
            name='Audit NP',
            industry=self.industry,
            tasks_started_on=started,
        )
        self.staff = User.objects.create_user(
            username='audit-np-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=started)
        ensure_occurrences(self.org, today=started)
        self.client.force_login(self.staff)

    def test_periodic_completion_should_require_linked_evidence(self):
        """H3: t2w/t2m DONE zabranjen bez kompletirane checkliste (ne OB-11)."""
        day = date(2026, 11, 18)  # sreda unutar nedelje 16–22.11.
        frozen = datetime(2026, 11, 18, 12, 0, tzinfo=BELGRADE)
        occurrence = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task__definition__code='t2w',
            period_start=date(2026, 11, 16),
        )
        self.assertEqual(occurrence.status, TaskOccurrence.Status.OPEN)
        with patch('django.utils.timezone.now', return_value=frozen):
            with patch('django.utils.timezone.localdate', return_value=day):
                response = self.client.post(
                    reverse('hygiene_periodic_done', args=[occurrence.pk]),
                    {'next': 'tasks'},
                )
        self.assertEqual(response.status_code, 302)
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.status, TaskOccurrence.Status.OPEN)
        self.assertFalse(occurrence.check_items.filter(is_done=True).exists())
