"""Granice aktivacije za nedeljne/mesečne periode: delimični periodi se preskaču."""

from datetime import date, datetime
from unittest.mock import patch

from django.test import TestCase

from accounts.models import User
from ops.hygiene_periodic import (
    MONTHLY_HYGIENE_CODE,
    T4_CODE,
    WEEKLY_HYGIENE_CODE,
    activate_periodic_hygiene_for_organization,
    ensure_periodic_hygiene_definitions,
)
from ops.models import HygieneCheck, OrganizationTask, TaskOccurrence
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from organizations.models import Industry, Organization


class PeriodicActivationBoundaryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        ensure_periodic_hygiene_definitions()
        self.org = Organization.objects.create(
            name='Granica A',
            industry=self.industry,
            tasks_started_on=date(2026, 9, 1),
        )
        self.other = Organization.objects.create(
            name='Granica B',
            industry=self.industry,
            tasks_started_on=date(2026, 9, 1),
        )
        self.staff = User.objects.create_user(
            username='granica-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=date(2026, 9, 1))
        assign_organization_tasks(self.other, on_date=date(2026, 9, 1))

    def weekly(self, org=None):
        return OrganizationTask.objects.get(
            organization=org or self.org,
            definition__code=WEEKLY_HYGIENE_CODE,
        )

    def monthly(self, org=None):
        return OrganizationTask.objects.get(
            organization=org or self.org,
            definition__code=MONTHLY_HYGIENE_CODE,
        )

    def test_mid_week_activation_skips_partial_week(self):
        # Četvrtak 23.10. — nedelja 19–25.10. je delimična.
        activate_periodic_hygiene_for_organization(self.org, on_date=date(2026, 10, 23))
        ensure_occurrences(self.org, today=date(2026, 10, 23), lookback_days=40)
        self.assertFalse(
            TaskOccurrence.objects.filter(
                organization_task=self.weekly(),
                period_start=date(2026, 10, 19),
            ).exists()
        )
        ensure_occurrences(self.org, today=date(2026, 10, 26), lookback_days=40)
        week = TaskOccurrence.objects.get(organization_task=self.weekly())
        self.assertEqual(week.period_start, date(2026, 10, 26))
        self.assertEqual(week.period_end, date(2026, 11, 1))
        self.assertEqual(week.status, TaskOccurrence.Status.OPEN)
        self.assertFalse(
            TaskOccurrence.objects.filter(
                organization_task=self.weekly(),
                status=TaskOccurrence.Status.MISSED,
            ).exists()
        )

    def test_mid_month_activation_skips_partial_month(self):
        activate_periodic_hygiene_for_organization(self.org, on_date=date(2026, 10, 23))
        ensure_occurrences(self.org, today=date(2026, 10, 23), lookback_days=40)
        self.assertFalse(
            TaskOccurrence.objects.filter(
                organization_task=self.monthly(),
                period_start=date(2026, 10, 1),
            ).exists()
        )
        ensure_occurrences(self.org, today=date(2026, 11, 1), lookback_days=40)
        month = TaskOccurrence.objects.get(organization_task=self.monthly())
        self.assertEqual(month.period_start, date(2026, 11, 1))
        self.assertEqual(month.status, TaskOccurrence.Status.OPEN)
        self.assertFalse(
            TaskOccurrence.objects.filter(
                organization_task=self.monthly(),
                status=TaskOccurrence.Status.MISSED,
            ).exists()
        )

    def test_activation_exactly_on_period_start(self):
        monday = date(2026, 10, 26)
        activate_periodic_hygiene_for_organization(self.org, on_date=monday)
        ensure_occurrences(self.org, today=monday, lookback_days=0)
        week = TaskOccurrence.objects.get(organization_task=self.weekly())
        self.assertEqual(week.period_start, monday)
        self.assertEqual(week.status, TaskOccurrence.Status.OPEN)

        first = date(2026, 11, 1)
        org_m = Organization.objects.create(
            name='Granica Mesec',
            industry=self.industry,
            tasks_started_on=date(2026, 9, 1),
        )
        assign_organization_tasks(org_m, on_date=date(2026, 9, 1))
        activate_periodic_hygiene_for_organization(org_m, on_date=first)
        ensure_occurrences(org_m, today=first, lookback_days=0)
        month = TaskOccurrence.objects.get(
            organization_task=self.monthly(org_m),
            period_start=first,
        )
        self.assertEqual(month.status, TaskOccurrence.Status.OPEN)
        # Nedelja 26.10–1.11 počinje pre 1.11 — preskočena.
        self.assertFalse(
            TaskOccurrence.objects.filter(
                organization_task=self.weekly(org_m),
                period_start=date(2026, 10, 26),
            ).exists()
        )

    def test_disable_and_reenable_skips_gap_no_false_missed(self):
        activate_periodic_hygiene_for_organization(self.org, on_date=date(2026, 10, 26))
        weekly = self.weekly()
        ensure_occurrences(self.org, today=date(2026, 10, 26), lookback_days=0)
        first = TaskOccurrence.objects.get(organization_task=weekly, period_start=date(2026, 10, 26))
        self.assertEqual(first.status, TaskOccurrence.Status.OPEN)

        weekly.enabled = False
        with patch('ops.models.timezone.now', return_value=datetime(2026, 10, 28, 12, 0, tzinfo=BELGRADE)):
            weekly.save()

        # Dok je isključen — nema novih pojava.
        ensure_occurrences(self.org, today=date(2026, 11, 2), lookback_days=40)
        self.assertFalse(
            TaskOccurrence.objects.filter(
                organization_task=weekly,
                period_start=date(2026, 11, 2),
            ).exists()
        )

        weekly.enabled = True
        with patch('ops.models.timezone.now', return_value=datetime(2026, 11, 4, 12, 0, tzinfo=BELGRADE)):
            weekly.save()
        # Usred nedelje 2–8.11. — ta nedelja nije puna od reaktivacije.
        ensure_occurrences(self.org, today=date(2026, 11, 4), lookback_days=40)
        self.assertFalse(
            TaskOccurrence.objects.filter(
                organization_task=weekly,
                period_start=date(2026, 11, 2),
            ).exists()
        )
        self.assertFalse(
            TaskOccurrence.objects.filter(
                organization_task=weekly,
                status=TaskOccurrence.Status.MISSED,
                period_start=date(2026, 11, 2),
            ).exists()
        )

        # Sledeći puni period od ponedeljka 9.11.
        ensure_occurrences(self.org, today=date(2026, 11, 9), lookback_days=40)
        nxt = TaskOccurrence.objects.get(organization_task=weekly, period_start=date(2026, 11, 9))
        self.assertEqual(nxt.status, TaskOccurrence.Status.OPEN)

    def test_no_duplicate_for_same_calendar_period(self):
        activate_periodic_hygiene_for_organization(self.org, on_date=date(2026, 10, 26))
        ensure_occurrences(self.org, today=date(2026, 11, 2), lookback_days=40)
        ensure_occurrences(self.org, today=date(2026, 11, 2), lookback_days=40)
        weekly_starts = list(
            TaskOccurrence.objects.filter(organization_task=self.weekly())
            .values_list('period_start', flat=True)
        )
        monthly_starts = list(
            TaskOccurrence.objects.filter(organization_task=self.monthly())
            .values_list('period_start', flat=True)
        )
        self.assertEqual(len(weekly_starts), len(set(weekly_starts)))
        self.assertEqual(len(monthly_starts), len(set(monthly_starts)))
        self.assertEqual(monthly_starts.count(date(2026, 11, 1)), 1)
        self.assertEqual(weekly_starts.count(date(2026, 11, 2)), 1)

    def test_no_false_missed_for_partial_after_period_ends(self):
        activate_periodic_hygiene_for_organization(self.org, on_date=date(2026, 10, 23))
        # Posle kraja delimične nedelje i meseca — i dalje bez MISSED za njih.
        ensure_occurrences(self.org, today=date(2026, 11, 2), lookback_days=40)
        self.assertFalse(
            TaskOccurrence.objects.filter(
                organization_task=self.weekly(),
                period_start=date(2026, 10, 19),
            ).exists()
        )
        self.assertFalse(
            TaskOccurrence.objects.filter(
                organization_task=self.monthly(),
                period_start=date(2026, 10, 1),
            ).exists()
        )
        # Pun period koji jeste prošao (26.10–1.11) sme biti MISSED.
        past_full = TaskOccurrence.objects.get(
            organization_task=self.weekly(),
            period_start=date(2026, 10, 26),
        )
        self.assertEqual(past_full.status, TaskOccurrence.Status.MISSED)

    def test_complete_first_full_period(self):
        from ops.custom_tasks import complete_custom_confirm, ensure_custom_checklist

        activate_periodic_hygiene_for_organization(self.org, on_date=date(2026, 10, 26))
        when = datetime(2026, 10, 27, 12, 0, tzinfo=BELGRADE)
        ensure_occurrences(self.org, today=when.date(), lookback_days=0)
        week = TaskOccurrence.objects.get(
            organization_task=self.weekly(),
            period_start=date(2026, 10, 26),
        )
        items = ensure_custom_checklist(week)
        complete_custom_confirm(
            week, self.staff, when, checked_item_ids=[item.pk for item in items],
        )
        week.refresh_from_db()
        self.assertEqual(week.status, TaskOccurrence.Status.DONE)
        self.assertEqual(week.done_by_id, self.staff.pk)

    def test_preserves_historical_done_missed_and_legacy_rows(self):
        activate_periodic_hygiene_for_organization(self.org, on_date=date(2026, 10, 26))
        weekly = self.weekly()
        t4 = OrganizationTask.objects.get(organization=self.org, definition__code=T4_CODE)
        done_at = datetime(2026, 10, 20, 9, 0, tzinfo=BELGRADE)
        historical_done = TaskOccurrence.objects.create(
            organization=self.org,
            organization_task=weekly,
            cadence='weekly',
            period_start=date(2026, 10, 12),
            period_end=date(2026, 10, 18),
            status=TaskOccurrence.Status.DONE,
            done_by=self.staff,
            done_at=done_at,
        )
        historical_missed = TaskOccurrence.objects.create(
            organization=self.org,
            organization_task=weekly,
            cadence='weekly',
            period_start=date(2026, 10, 5),
            period_end=date(2026, 10, 11),
            status=TaskOccurrence.Status.MISSED,
        )
        # Simulacija starih #124/#125 — delimični OPEN pre aktivacije.
        stale_open = TaskOccurrence.objects.create(
            organization=self.org,
            organization_task=weekly,
            cadence='weekly',
            period_start=date(2026, 10, 19),
            period_end=date(2026, 10, 25),
            status=TaskOccurrence.Status.OPEN,
        )
        t4_rows = list(
            TaskOccurrence.objects.filter(organization_task=t4).values_list(
                'pk', 'status', 'period_start', 'period_end', 'done_at', 'done_by_id',
            )
        )
        check = HygieneCheck.objects.create(
            organization=self.org,
            work_date=date(2026, 10, 16),
            created_by=self.staff,
            status=HygieneCheck.Status.OPEN,
        )

        ensure_occurrences(self.org, today=date(2026, 11, 2), lookback_days=40)

        historical_done.refresh_from_db()
        historical_missed.refresh_from_db()
        stale_open.refresh_from_db()
        check.refresh_from_db()
        self.assertEqual(historical_done.status, TaskOccurrence.Status.DONE)
        self.assertEqual(historical_done.done_at, done_at)
        self.assertEqual(historical_missed.status, TaskOccurrence.Status.MISSED)
        self.assertEqual(stale_open.status, TaskOccurrence.Status.OPEN)
        self.assertEqual(check.status, HygieneCheck.Status.OPEN)
        self.assertEqual(
            list(
                TaskOccurrence.objects.filter(organization_task=t4).values_list(
                    'pk', 'status', 'period_start', 'period_end', 'done_at', 'done_by_id',
                )
            ),
            t4_rows,
        )

    def test_org_isolation(self):
        activate_periodic_hygiene_for_organization(self.org, on_date=date(2026, 10, 26))
        activate_periodic_hygiene_for_organization(self.other, on_date=date(2026, 10, 26))
        ensure_occurrences(self.org, today=date(2026, 11, 2), lookback_days=40)
        ensure_occurrences(self.other, today=date(2026, 11, 2), lookback_days=40)
        ours = set(
            TaskOccurrence.objects.filter(
                organization=self.org,
                organization_task__definition__code=WEEKLY_HYGIENE_CODE,
            ).values_list('pk', flat=True)
        )
        theirs = set(
            TaskOccurrence.objects.filter(
                organization=self.other,
                organization_task__definition__code=WEEKLY_HYGIENE_CODE,
            ).values_list('pk', flat=True)
        )
        self.assertTrue(ours)
        self.assertTrue(theirs)
        self.assertFalse(ours & theirs)
