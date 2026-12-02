"""B7: sync_haccp_tasks — scheduler bez zavisnosti od UI."""

from datetime import datetime, timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from accounts.models import User
from ops.models import (
    ColdSpot,
    OrganizationTaskSyncState,
    TaskOccurrence,
    TaskSchedulerLock,
    TaskSchedulerRun,
    TemperatureDutyObligation,
)
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.task_scheduler import (
    sync_all_haccp_tasks,
    sync_organization_tasks,
    try_acquire_scheduler_lock,
)
from ops.temperatures import seed_default_cold_spots, record_temperature, set_cold_spot_active
from organizations.models import Industry, Organization
from organizations.rooms import ensure_room

MON = datetime(2026, 11, 16, 9, 0, tzinfo=BELGRADE)
TUE = datetime(2026, 11, 17, 9, 0, tzinfo=BELGRADE)
WED = datetime(2026, 11, 18, 9, 0, tzinfo=BELGRADE)
THU = datetime(2026, 11, 19, 9, 30, tzinfo=BELGRADE)


class TaskSchedulerB7Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        self.org = Organization.objects.create(
            name='B7 Scheduler Org',
            industry=self.industry,
            tasks_started_on=MON.date(),
        )
        self.other = Organization.objects.create(
            name='B7 Other Org',
            industry=self.industry,
            tasks_started_on=MON.date(),
        )
        self.owner = User.objects.create_user(
            username='b7-owner',
            password='x',
            organization=self.org,
            role=User.Role.OWNER,
        )
        assign_organization_tasks(self.org, on_date=MON.date())
        assign_organization_tasks(self.other, on_date=MON.date())
        with patch('django.utils.timezone.now', return_value=MON):
            seed_default_cold_spots(self.org)
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        TaskOccurrence.objects.filter(organization=self.org).delete()
        TaskOccurrence.objects.filter(organization=self.other).delete()

    def t1(self, day, org=None):
        org = org or self.org
        return TaskOccurrence.objects.get(
            organization=org,
            organization_task__definition__code='t1',
            period_start=day,
        )

    def spots(self):
        return list(
            ColdSpot.objects.filter(organization=self.org, is_active=True)
            .order_by('sort_order', 'pk')
        )


class SyncGeneratesWithoutUiTests(TaskSchedulerB7Base):
    def test_generates_today_occurrence_and_t1_snapshot_without_ui(self):
        run = sync_all_haccp_tasks(as_of=MON.date(), now=MON, organization_ids=[self.org.pk])
        self.assertEqual(run.status, TaskSchedulerRun.Status.OK)
        occ = self.t1(MON.date())
        self.assertEqual(occ.status, TaskOccurrence.Status.OPEN)
        self.assertGreater(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=MON.date(),
            ).count(),
            0,
        )

    def test_zero_spots_cancelled_na(self):
        ColdSpot.objects.filter(organization=self.org).update(is_active=False)
        sync_organization_tasks(self.org, as_of=MON.date(), now=MON)
        occ = self.t1(MON.date())
        self.assertEqual(occ.status, TaskOccurrence.Status.CANCELLED)
        self.assertEqual(occ.result, TaskOccurrence.Result.NOT_APPLICABLE)

    def test_add_first_spot_after_na_same_day(self):
        ColdSpot.objects.filter(organization=self.org).update(is_active=False)
        sync_organization_tasks(self.org, as_of=MON.date(), now=MON)
        self.assertEqual(self.t1(MON.date()).status, TaskOccurrence.Status.CANCELLED)
        room = ensure_room(self.org, 'Nova')
        spot = ColdSpot.objects.create(
            organization=self.org,
            room=room,
            group_name=room.name,
            label='Prva',
            sort_order=1,
            is_active=True,
        )
        from ops.temperature_duty import sync_temperature_duty_obligation_for_spot
        sync_temperature_duty_obligation_for_spot(self.org, spot, today=MON.date(), now=MON)
        self.t1(MON.date()).refresh_from_db()
        self.assertEqual(self.t1(MON.date()).status, TaskOccurrence.Status.OPEN)
        self.assertEqual(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=MON.date(),
            ).count(),
            1,
        )

    def test_deactivate_before_first_ensure_keeps_snapshot_via_helper(self):
        spot = self.spots()[0]
        # Još nema snapshot-a; deaktivacija preko helper-a prvo formira snimak.
        set_cold_spot_active(self.org, self.owner, spot, is_active=False, when=MON, reason='test')
        self.assertTrue(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=MON.date(), cold_spot=spot,
            ).exists()
        )

    def test_deactivate_after_snapshot_keeps_obligation(self):
        sync_organization_tasks(self.org, as_of=MON.date(), now=MON)
        spot = self.spots()[0]
        set_cold_spot_active(self.org, self.owner, spot, is_active=False, when=MON, reason='test')
        self.assertTrue(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=MON.date(), cold_spot=spot,
            ).exists()
        )

    def test_multi_org_and_disabled_task(self):
        t1_task = self.org.organization_tasks.get(definition__code='t1')
        t1_task.enabled = False
        t1_task.save()
        run = sync_all_haccp_tasks(
            as_of=MON.date(),
            now=MON,
            organization_ids=[self.org.pk, self.other.pk],
        )
        self.assertEqual(run.organizations_ok, 2)
        self.assertFalse(
            TaskOccurrence.objects.filter(
                organization=self.org,
                organization_task__definition__code='t1',
                period_start=MON.date(),
            ).exists()
        )
        self.assertTrue(
            TaskOccurrence.objects.filter(
                organization=self.other,
                organization_task__definition__code='t1',
                period_start=MON.date(),
            ).exists()
        )

    def test_org_without_tasks_started_skipped(self):
        bare = Organization.objects.create(
            name='B7 Bare',
            industry=self.industry,
            tasks_started_on=MON.date(),
        )
        # Bez assign — nema OrganizationTask; ensure ne pravi ništa štetno.
        result = sync_organization_tasks(bare, as_of=MON.date(), now=MON)
        self.assertTrue(result['ok'])


class MultiDayNoUiTests(TaskSchedulerB7Base):
    def test_mon_done_tue_wed_missed_with_snapshots_thu_open(self):
        # Ponedeljak: sync + merenja → DONE
        sync_organization_tasks(self.org, as_of=MON.date(), now=MON)
        for spot in self.spots():
            record_temperature(self.org, self.owner, spot, '4.0', when=MON)
        self.assertEqual(self.t1(MON.date()).status, TaskOccurrence.Status.DONE)
        mon_obl = TemperatureDutyObligation.objects.filter(
            organization=self.org, work_date=MON.date(),
        ).count()

        # Utorak / sreda: samo scheduler, bez UI
        sync_organization_tasks(self.org, as_of=TUE.date(), now=TUE)
        tue_obl = TemperatureDutyObligation.objects.filter(
            organization=self.org, work_date=TUE.date(),
        ).count()
        self.assertGreater(tue_obl, 0)

        sync_organization_tasks(self.org, as_of=WED.date(), now=WED)
        wed_obl = TemperatureDutyObligation.objects.filter(
            organization=self.org, work_date=WED.date(),
        ).count()
        self.assertGreater(wed_obl, 0)

        # Četvrtak: vlasnik „otvara“ — sync hvata MISSED za ute/sre
        sync_organization_tasks(self.org, as_of=THU.date(), now=THU)

        self.assertEqual(self.t1(MON.date()).status, TaskOccurrence.Status.DONE)
        self.assertEqual(self.t1(TUE.date()).status, TaskOccurrence.Status.MISSED)
        self.assertEqual(self.t1(WED.date()).status, TaskOccurrence.Status.MISSED)
        self.assertEqual(self.t1(THU.date()).status, TaskOccurrence.Status.OPEN)
        self.assertEqual(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=MON.date(),
            ).count(),
            mon_obl,
        )
        self.assertEqual(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=TUE.date(),
            ).count(),
            tue_obl,
        )
        self.assertEqual(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=WED.date(),
            ).count(),
            wed_obl,
        )
        self.assertGreater(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=THU.date(),
            ).count(),
            0,
        )

    def test_idempotent_repeat_same_day(self):
        sync_organization_tasks(self.org, as_of=MON.date(), now=MON)
        n1 = TemperatureDutyObligation.objects.filter(organization=self.org).count()
        o1 = TaskOccurrence.objects.filter(organization=self.org).count()
        sync_organization_tasks(self.org, as_of=MON.date(), now=MON + timedelta(hours=1))
        self.assertEqual(
            TemperatureDutyObligation.objects.filter(organization=self.org).count(),
            n1,
        )
        self.assertEqual(
            TaskOccurrence.objects.filter(organization=self.org).count(),
            o1,
        )

    def test_midnight_boundary(self):
        late = datetime(2026, 11, 16, 23, 50, tzinfo=BELGRADE)
        sync_organization_tasks(self.org, as_of=late.date(), now=late)
        early = datetime(2026, 11, 17, 0, 5, tzinfo=BELGRADE)
        sync_organization_tasks(self.org, as_of=early.date(), now=early)
        self.assertEqual(self.t1(MON.date()).status, TaskOccurrence.Status.MISSED)
        self.assertEqual(self.t1(TUE.date()).status, TaskOccurrence.Status.OPEN)
        self.assertTrue(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=TUE.date(),
            ).exists()
        )


class CatchupAndFailureTests(TaskSchedulerB7Base):
    def test_catchup_chunk_and_incomplete_without_fake_snapshot(self):
        # Bootstrap ponedeljak
        sync_organization_tasks(self.org, as_of=MON.date(), now=MON)
        # Simuliraj 3 dana bez rada: watermark ostaje MON, skok na THU
        state = OrganizationTaskSyncState.objects.get(organization=self.org)
        self.assertEqual(state.last_success_date, MON.date())

        result = sync_organization_tasks(
            self.org, as_of=THU.date(), now=THU, max_catchup_days=14,
        )
        self.assertTrue(result['ok'])
        self.assertEqual(self.t1(TUE.date()).status, TaskOccurrence.Status.MISSED)
        self.assertEqual(self.t1(WED.date()).status, TaskOccurrence.Status.MISSED)
        # Prošli dani u catch-up-u nisu imali isti-dan snapshot → incomplete
        state.refresh_from_db()
        self.assertIn(TUE.date().isoformat(), state.incomplete_snapshot_dates)
        self.assertIn(WED.date().isoformat(), state.incomplete_snapshot_dates)
        # Ne izmišljaj snapshot iz današnje konfiguracije
        self.assertEqual(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=TUE.date(),
            ).count(),
            0,
        )

    def test_failed_org_does_not_advance_watermark(self):
        sync_organization_tasks(self.org, as_of=MON.date(), now=MON)
        state = OrganizationTaskSyncState.objects.get(organization=self.org)
        self.assertEqual(state.last_success_date, MON.date())

        with patch(
            'ops.task_scheduler.ensure_occurrences',
            side_effect=RuntimeError('boom'),
        ):
            result = sync_organization_tasks(self.org, as_of=TUE.date(), now=TUE)
        self.assertFalse(result['ok'])
        state.refresh_from_db()
        self.assertEqual(state.last_success_date, MON.date())
        self.assertIn('boom', state.last_error)

        # Nastavak posle oporavka
        result = sync_organization_tasks(self.org, as_of=TUE.date(), now=TUE)
        self.assertTrue(result['ok'])
        state.refresh_from_db()
        self.assertEqual(state.last_success_date, TUE.date())

    def test_long_gap_chunked_catchup(self):
        sync_organization_tasks(self.org, as_of=MON.date(), now=MON)
        far = MON.date() + timedelta(days=40)
        # Prvi chunk: max 14 dana
        result = sync_organization_tasks(
            self.org,
            as_of=far,
            now=datetime(2026, 12, 26, 9, 0, tzinfo=BELGRADE),
            max_catchup_days=14,
        )
        self.assertTrue(result['ok'])
        state = OrganizationTaskSyncState.objects.get(organization=self.org)
        self.assertEqual(state.last_success_date, MON.date() + timedelta(days=14))
        # Drugi run nastavlja
        result = sync_organization_tasks(
            self.org,
            as_of=far,
            now=datetime(2026, 12, 26, 9, 5, tzinfo=BELGRADE),
            max_catchup_days=14,
        )
        self.assertTrue(result['ok'])
        state.refresh_from_db()
        self.assertGreater(state.last_success_date, MON.date() + timedelta(days=14))

    def test_one_org_failure_does_not_block_others(self):
        def boom_or_real(organization, **kwargs):
            if organization.pk == self.org.pk:
                raise RuntimeError('org1')
            return ensure_occurrences(organization, **kwargs)

        with patch('ops.task_scheduler.ensure_occurrences', side_effect=boom_or_real):
            run = sync_all_haccp_tasks(
                as_of=MON.date(),
                now=MON,
                organization_ids=[self.org.pk, self.other.pk],
            )
        self.assertEqual(run.status, TaskSchedulerRun.Status.PARTIAL)
        self.assertEqual(run.organizations_failed, 1)
        self.assertEqual(run.organizations_ok, 1)
        self.assertTrue(
            TaskOccurrence.objects.filter(
                organization=self.other,
                organization_task__definition__code='t1',
            ).exists()
        )


class ConcurrencyAndCommandTests(TaskSchedulerB7Base):
    def test_overlapping_run_skipped_locked(self):
        ok, holder = try_acquire_scheduler_lock(now=MON, ttl_minutes=30)
        self.assertTrue(ok)
        run = sync_all_haccp_tasks(as_of=MON.date(), now=MON, organization_ids=[self.org.pk])
        self.assertEqual(run.status, TaskSchedulerRun.Status.SKIPPED_LOCKED)
        from ops.task_scheduler import release_scheduler_lock
        release_scheduler_lock(holder)

    def test_management_command(self):
        out = StringIO()
        call_command(
            'sync_haccp_tasks',
            '--as-of', MON.date().isoformat(),
            '--org', str(self.org.pk),
            stdout=out,
        )
        self.assertIn('status=ok', out.getvalue())
        self.assertTrue(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=MON.date(),
            ).exists()
        )

    def test_command_skipped_locked_exits_error(self):
        ok, holder = try_acquire_scheduler_lock(now=MON, ttl_minutes=30)
        self.assertTrue(ok)
        try:
            with patch('django.utils.timezone.now', return_value=MON):
                with patch('ops.task_scheduler.timezone.now', return_value=MON):
                    with self.assertRaises(CommandError):
                        call_command(
                            'sync_haccp_tasks',
                            '--as-of', MON.date().isoformat(),
                            '--org', str(self.org.pk),
                        )
        finally:
            from ops.task_scheduler import release_scheduler_lock
            release_scheduler_lock(holder)

    def test_preserves_done_locked_evidence_and_exemption(self):
        sync_organization_tasks(self.org, as_of=MON.date(), now=MON)
        spots = self.spots()
        for spot in spots[:-1]:
            record_temperature(self.org, self.owner, spot, '4.0', when=MON)
        from ops.temperature_duty import exempt_obligation
        row = TemperatureDutyObligation.objects.get(
            organization=self.org, cold_spot=spots[-1], work_date=MON.date(),
        )
        exempt_obligation(row, self.owner, reason='removed', when=MON)
        occ = self.t1(MON.date())
        self.assertEqual(occ.status, TaskOccurrence.Status.DONE)
        locked = list(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=MON.date(),
            ).values_list('satisfied_reading_id', 'exempted_at', 'exemption_reason')
        )
        sync_organization_tasks(self.org, as_of=MON.date(), now=MON + timedelta(hours=2))
        occ.refresh_from_db()
        self.assertEqual(occ.status, TaskOccurrence.Status.DONE)
        self.assertEqual(
            list(
                TemperatureDutyObligation.objects.filter(
                    organization=self.org, work_date=MON.date(),
                ).values_list('satisfied_reading_id', 'exempted_at', 'exemption_reason')
            ),
            locked,
        )

    def test_tenant_isolation(self):
        sync_all_haccp_tasks(as_of=MON.date(), now=MON, organization_ids=[self.org.pk])
        self.assertTrue(
            TemperatureDutyObligation.objects.filter(organization=self.org).exists()
        )
        self.assertFalse(
            TemperatureDutyObligation.objects.filter(organization=self.other).exists()
        )
