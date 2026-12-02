"""Etapa 3A: dry-run rekonstrukcija legacy OB-10 → AlarmEpisode."""

from datetime import datetime, timedelta
from decimal import Decimal
from io import StringIO
from zoneinfo import ZoneInfo

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from accounts.models import User
from ops.alarm_episodes import ObservationInput, process_observations
from ops.manual_episode_backfill import (
    BackfillConflictError,
    apply_manual_episode_backfill,
    plan_manual_episode_backfill,
    plan_organization_manual_episode_backfill,
)
from ops.models import (
    AlarmEpisode,
    AlarmEpisodeReaction,
    AlarmObservation,
    ColdSpot,
    MeasurementParameter,
    TemperatureReading,
)
from ops.temperatures import open_alerts, unified_alerts_board
from ops.scheduling import assign_organization_tasks, ensure_occurrences
from ops.temperatures import seed_default_cold_spots, record_temperature, update_cold_spot_config
from organizations.models import Industry, Organization, OrganizationSettings

BELGRADE = ZoneInfo('Europe/Belgrade')
NOW = datetime(2026, 11, 10, 10, 0, tzinfo=BELGRADE)


class ManualEpisodeBackfillPlanTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.get(code='kafic')
        cls.org = Organization.objects.create(
            name='Backfill Org',
            industry=industry,
            tasks_started_on=NOW.date(),
        )
        cls.other = Organization.objects.create(
            name='Backfill Other',
            industry=industry,
            tasks_started_on=NOW.date(),
        )
        OrganizationSettings.objects.create(
            organization=cls.org,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        OrganizationSettings.objects.create(
            organization=cls.other,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        cls.staff = User.objects.create_user(
            username='bf-staff',
            password='test-pass',
            organization=cls.org,
            role=User.Role.STAFF,
        )
        cls.owner = User.objects.create_user(
            username='bf-owner',
            password='test-pass',
            organization=cls.org,
            role=User.Role.OWNER,
        )
        cls.other_staff = User.objects.create_user(
            username='bf-other',
            password='test-pass',
            organization=cls.other,
            role=User.Role.STAFF,
        )
        seed_default_cold_spots(cls.org)
        seed_default_cold_spots(cls.other)
        assign_organization_tasks(cls.org, on_date=NOW.date())
        ensure_occurrences(cls.org, today=NOW.date())
        cls.spot_a, cls.spot_b = list(
            ColdSpot.objects.filter(organization=cls.org).order_by('sort_order', 'pk')[:2]
        )
        cls.other_spot = ColdSpot.objects.filter(organization=cls.other).first()

    def setUp(self):
        update_cold_spot_config(
            self.org, self.owner, self.spot_a,
            alarm_tolerance_minutes=10, recovery_good_readings=2,
        )
        update_cold_spot_config(
            self.org, self.owner, self.spot_b,
            alarm_tolerance_minutes=10, recovery_good_readings=2,
        )

    def _legacy(
        self,
        spot,
        value,
        when,
        *,
        within=None,
        corrective=None,
        corrective_by=None,
        corrective_at=None,
        measured_at=None,
        org=None,
        user=None,
    ):
        org = org or self.org
        user = user or self.staff
        value_c = Decimal(str(value))
        min_c = Decimal('2.0')
        max_c = Decimal('8.0')
        if within is None:
            within = min_c <= value_c <= max_c
        reading = TemperatureReading(
            organization=org,
            cold_spot=spot,
            work_date=when.date(),
            value_c=value_c,
            min_c=min_c,
            max_c=max_c,
            is_within_limits=within,
            source=TemperatureReading.Source.MANUAL,
            recorded_by=user,
            recorded_at=when,
            measured_at=measured_at,
        )
        if corrective:
            reading.corrective_action = corrective
            reading.corrective_by = corrective_by or user
            reading.corrective_at = corrective_at or when
        reading.save()
        return reading

    def test_ten_oor_plus_one_good(self):
        for i in range(10):
            self._legacy(self.spot_a, '9.0', NOW + timedelta(minutes=i))
        self._legacy(self.spot_a, '5.0', NOW + timedelta(minutes=10))
        report = plan_organization_manual_episode_backfill(self.org)
        self.assertEqual(report.planned_incidents, 1)
        self.assertEqual(report.planned_recovered, 1)
        self.assertEqual(report.planned_open, 0)
        incident = report.incidents[0]
        self.assertEqual(incident.violating_reading_count, 10)
        self.assertIsNotNone(incident.recovered_at)
        self.assertEqual(incident.status, 'planned')

    def test_multiple_cycles(self):
        self._legacy(self.spot_a, '9.0', NOW)
        self._legacy(self.spot_a, '5.0', NOW + timedelta(minutes=5))
        self._legacy(self.spot_a, '9.5', NOW + timedelta(minutes=10))
        self._legacy(self.spot_a, '4.0', NOW + timedelta(minutes=15))
        report = plan_organization_manual_episode_backfill(self.org)
        self.assertEqual(report.planned_incidents, 2)
        self.assertEqual(report.planned_recovered, 2)

    def test_cross_midnight_same_incident(self):
        evening = datetime(2026, 11, 10, 23, 30, tzinfo=BELGRADE)
        morning = datetime(2026, 11, 11, 0, 30, tzinfo=BELGRADE)
        self._legacy(self.spot_a, '9.0', evening)
        self._legacy(self.spot_a, '9.2', morning)
        self._legacy(self.spot_a, '5.0', morning + timedelta(hours=1))
        report = plan_organization_manual_episode_backfill(self.org)
        self.assertEqual(report.planned_incidents, 1)
        self.assertEqual(report.incidents[0].violating_reading_count, 2)

    def test_no_recovery_stays_open(self):
        self._legacy(self.spot_a, '9.0', NOW)
        self._legacy(self.spot_a, '9.5', NOW + timedelta(minutes=5))
        report = plan_organization_manual_episode_backfill(self.org)
        self.assertEqual(report.planned_open, 1)
        self.assertEqual(report.planned_recovered, 0)
        self.assertIsNone(report.incidents[0].recovered_at)

    def test_multiple_corrective_reactions(self):
        r1 = self._legacy(
            self.spot_a, '9.0', NOW,
            corrective='Prva', corrective_at=NOW + timedelta(minutes=1),
        )
        r2 = self._legacy(
            self.spot_a, '9.2', NOW + timedelta(minutes=5),
            corrective='Druga', corrective_by=self.owner,
            corrective_at=NOW + timedelta(minutes=6),
        )
        r3 = self._legacy(
            self.spot_a, '9.4', NOW + timedelta(minutes=10),
            corrective='Treća', corrective_at=NOW + timedelta(minutes=11),
        )
        self._legacy(self.spot_a, '5.0', NOW + timedelta(minutes=15))
        report = plan_organization_manual_episode_backfill(self.org)
        self.assertEqual(report.planned_incidents, 1)
        self.assertEqual(report.reactions_to_preserve, 3)
        notes = [r.note for r in report.incidents[0].reactions]
        self.assertEqual(notes, ['Prva', 'Druga', 'Treća'])
        self.assertEqual(report.incidents[0].reactions[1].reacted_by_id, self.owner.pk)
        self.assertEqual(report.incidents[0].reactions[0].reading_id, r1.pk)
        self.assertEqual(report.incidents[0].reactions[2].reading_id, r3.pk)
        self.assertEqual(r2.corrective_action, 'Druga')

    def test_same_timestamp_stable_order(self):
        a = self._legacy(self.spot_a, '9.0', NOW)
        b = self._legacy(self.spot_a, '9.5', NOW)
        self._legacy(self.spot_a, '5.0', NOW + timedelta(minutes=1))
        report = plan_organization_manual_episode_backfill(self.org)
        self.assertEqual(report.incidents[0].oor_reading_ids, [a.pk, b.pk])

    def test_legacy_before_new_episode_is_conflict(self):
        legacy = self._legacy(self.spot_a, '9.0', NOW)
        record_temperature(self.org, self.staff, self.spot_a, Decimal('9.5'), when=NOW + timedelta(hours=1))
        self.assertTrue(
            AlarmObservation.objects.filter(temperature_reading__isnull=False).exists()
        )
        report = plan_organization_manual_episode_backfill(self.org)
        self.assertEqual(report.planned_incidents, 0)
        self.assertEqual(len(report.conflicts), 1)
        self.assertEqual(report.conflicts[0].code, 'legacy_open_before_episode_backed')
        self.assertIn(legacy.pk, report.conflicts[0].reading_ids)
        # Nova epizoda ostaje netaknuta u planu
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.org, source=AlarmEpisode.Source.MANUAL,
            ).count(),
            1,
        )

    def test_open_conflict_with_existing_open_episode(self):
        record_temperature(self.org, self.staff, self.spot_a, Decimal('9.0'), when=NOW)
        # Noviji legacy OOR na istoj poziciji (nije prošao process) → open conflict.
        self._legacy(self.spot_a, '9.8', NOW + timedelta(hours=2))
        # Drugi spot bez postojeće epizode — planira se normalno.
        self._legacy(self.spot_b, '1.0', NOW)
        report = plan_organization_manual_episode_backfill(self.org)
        conflicts = [c for c in report.conflicts if c.code == 'open_conflict_existing_episode']
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0].cold_spot_id, self.spot_a.pk)
        planned_b = [
            i for i in report.incidents
            if i.cold_spot_id == self.spot_b.pk and i.status == 'planned'
        ]
        self.assertEqual(len(planned_b), 1)
        self.assertTrue(planned_b[0].is_open)

    def test_parallel_organizations_isolated(self):
        self._legacy(self.spot_a, '9.0', NOW)
        self._legacy(
            self.other_spot, '9.0', NOW,
            org=self.other, user=self.other_staff,
        )
        plan = plan_manual_episode_backfill()
        by_id = {o.organization_id: o for o in plan.organizations}
        self.assertEqual(by_id[self.org.pk].planned_incidents, 1)
        self.assertEqual(by_id[self.other.pk].planned_incidents, 1)
        own = plan_manual_episode_backfill(organization=self.org)
        self.assertEqual(len(own.organizations), 1)
        self.assertEqual(own.organizations[0].organization_id, self.org.pk)

    def test_already_migrated_skipped(self):
        record_temperature(self.org, self.staff, self.spot_a, Decimal('9.0'), when=NOW)
        record_temperature(self.org, self.staff, self.spot_a, Decimal('5.0'), when=NOW + timedelta(minutes=5))
        report = plan_organization_manual_episode_backfill(self.org)
        self.assertEqual(report.planned_incidents, 0)
        self.assertGreaterEqual(report.episode_backed_skipped, 1)
        self.assertEqual(report.conflicts, [])

    def test_apply_idempotent_on_test_db(self):
        for i in range(3):
            self._legacy(
                self.spot_a, '9.0', NOW + timedelta(minutes=i),
                corrective=f'Napomena {i}',
                corrective_at=NOW + timedelta(minutes=i, seconds=30),
            )
        self._legacy(self.spot_a, '5.0', NOW + timedelta(minutes=10))
        plan = plan_manual_episode_backfill(organization=self.org)
        self.assertEqual(plan.planned_incidents, 1)
        first = apply_manual_episode_backfill(plan, dry_run=False)
        self.assertEqual(first.created_episodes, 1)
        self.assertEqual(first.created_observations, 4)
        self.assertEqual(first.created_reactions, 3)
        ep_id = first.episode_ids[0]
        ep = AlarmEpisode.objects.get(pk=ep_id)
        self.assertEqual(ep.source, AlarmEpisode.Source.MANUAL)
        self.assertIsNotNone(ep.recovered_at)
        self.assertEqual(ep.violating_reading_count, 3)
        self.assertEqual(AlarmEpisodeReaction.objects.filter(episode=ep).count(), 3)

        plan2 = plan_manual_episode_backfill(organization=self.org)
        self.assertEqual(plan2.planned_incidents, 0)
        second = apply_manual_episode_backfill(plan2, dry_run=False)
        self.assertEqual(second.created_episodes, 0)
        self.assertEqual(AlarmEpisode.objects.filter(organization=self.org).count(), 1)
        self.assertEqual(AlarmEpisode.objects.get(pk=ep_id).pk, ep_id)

    def test_dry_run_apply_rolls_back(self):
        self._legacy(self.spot_a, '9.0', NOW)
        plan = plan_manual_episode_backfill(organization=self.org)
        before = AlarmEpisode.objects.count()
        result = apply_manual_episode_backfill(plan, dry_run=True)
        self.assertEqual(result.created_episodes, 1)
        self.assertEqual(AlarmEpisode.objects.count(), before)

    def test_command_dry_run_and_refuses_apply_without_confirm(self):
        self._legacy(self.spot_a, '9.0', NOW)
        before = (
            AlarmEpisode.objects.count(),
            AlarmObservation.objects.count(),
            AlarmEpisodeReaction.objects.count(),
        )
        out = StringIO()
        call_command('plan_manual_episode_backfill', stdout=out)
        self.assertIn('Procenjeni novi incidenti', out.getvalue())
        self.assertEqual(
            (
                AlarmEpisode.objects.count(),
                AlarmObservation.objects.count(),
                AlarmEpisodeReaction.objects.count(),
            ),
            before,
        )
        with self.assertRaises(CommandError):
            call_command('plan_manual_episode_backfill', apply=True)

    def test_does_not_invent_measured_at(self):
        reading = self._legacy(self.spot_a, '9.0', NOW)
        self.assertIsNone(reading.measured_at)
        report = plan_organization_manual_episode_backfill(self.org)
        self.assertEqual(report.incidents[0].started_at, reading.recorded_at)

    def test_apply_multi_org_and_preserves_reaction_meta(self):
        when = NOW + timedelta(minutes=1)
        self._legacy(
            self.spot_a, '9.0', NOW,
            corrective='Org A napomena',
            corrective_by=self.owner,
            corrective_at=when,
        )
        self._legacy(self.spot_a, '5.0', NOW + timedelta(minutes=5))
        self._legacy(
            self.other_spot, '9.0', NOW,
            org=self.other, user=self.other_staff,
            corrective='Org B napomena',
            corrective_at=when,
        )
        self._legacy(
            self.other_spot, '4.0', NOW + timedelta(minutes=5),
            org=self.other, user=self.other_staff,
        )
        plan = plan_manual_episode_backfill()
        result = apply_manual_episode_backfill(plan, dry_run=False)
        self.assertEqual(result.created_episodes, 2)
        self.assertEqual(result.created_reactions, 2)
        rx_a = AlarmEpisodeReaction.objects.get(
            episode__organization=self.org, note='Org A napomena',
        )
        self.assertEqual(rx_a.reacted_by_id, self.owner.pk)
        self.assertEqual(rx_a.reacted_at, when)
        rx_b = AlarmEpisodeReaction.objects.get(
            episode__organization=self.other, note='Org B napomena',
        )
        self.assertEqual(rx_b.reacted_by_id, self.other_staff.pk)
        self.assertEqual(
            AlarmEpisode.objects.filter(organization=self.org).count(), 1,
        )
        self.assertEqual(
            AlarmEpisode.objects.filter(organization=self.other).count(), 1,
        )

    def test_apply_refuses_conflicts(self):
        self._legacy(self.spot_a, '9.0', NOW)
        record_temperature(
            self.org, self.staff, self.spot_a, Decimal('9.5'),
            when=NOW + timedelta(hours=1),
        )
        plan = plan_manual_episode_backfill(organization=self.org)
        self.assertTrue(plan.conflicts)
        before = AlarmEpisode.objects.filter(source=AlarmEpisode.Source.MANUAL).count()
        with self.assertRaises(BackfillConflictError):
            apply_manual_episode_backfill(plan, dry_run=False)
        self.assertEqual(
            AlarmEpisode.objects.filter(source=AlarmEpisode.Source.MANUAL).count(),
            before,
        )

    def test_apply_preserves_sensor_episodes(self):
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot_a,
                value=Decimal('12.0'),
                measured_at=NOW - timedelta(minutes=30),
                parameter=MeasurementParameter.TEMPERATURE,
                source=AlarmEpisode.Source.SENSOR,
                external_measurement_id='bf-sensor-1',
                min_limit=Decimal('2.0'),
                max_limit=Decimal('8.0'),
            ),
        ])
        sensor_ids = list(
            AlarmEpisode.objects.filter(
                organization=self.org, source=AlarmEpisode.Source.SENSOR,
            ).values_list('pk', flat=True)
        )
        self.assertEqual(len(sensor_ids), 1)
        self._legacy(self.spot_b, '9.0', NOW, corrective='Ručno', corrective_at=NOW)
        self._legacy(self.spot_b, '5.0', NOW + timedelta(minutes=5))
        plan = plan_manual_episode_backfill(organization=self.org)
        apply_manual_episode_backfill(plan, dry_run=False)
        self.assertEqual(
            list(
                AlarmEpisode.objects.filter(
                    organization=self.org, source=AlarmEpisode.Source.SENSOR,
                ).values_list('pk', flat=True)
            ),
            sensor_ids,
        )
        manual = AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.MANUAL,
        )
        self.assertEqual(manual.cold_spot_id, self.spot_b.pk)
        self.assertEqual(manual.violating_reading_count, 1)
        self.assertEqual(manual.min_violation_c, Decimal('9.0'))
        self.assertEqual(manual.max_violation_c, Decimal('9.0'))

    def test_apply_atomic_rollback_on_error(self):
        self._legacy(self.spot_a, '9.0', NOW)
        plan = plan_manual_episode_backfill(organization=self.org)
        before_eps = AlarmEpisode.objects.count()
        before_obs = AlarmObservation.objects.count()

        def boom(*args, **kwargs):
            raise RuntimeError('simulated failure')

        from ops import manual_episode_backfill as mod
        original = mod._apply_one_incident
        mod._apply_one_incident = boom
        try:
            with self.assertRaises(RuntimeError):
                apply_manual_episode_backfill(plan, dry_run=False)
        finally:
            mod._apply_one_incident = original
        self.assertEqual(AlarmEpisode.objects.count(), before_eps)
        self.assertEqual(AlarmObservation.objects.count(), before_obs)

    def test_legacy_to_ui_no_double_count_after_apply(self):
        for i in range(3):
            self._legacy(
                self.spot_a, '9.0', NOW + timedelta(minutes=i),
                corrective=f'R{i}', corrective_at=NOW + timedelta(minutes=i),
            )
        self._legacy(self.spot_a, '5.0', NOW + timedelta(minutes=10))
        apply_manual_episode_backfill(
            plan_manual_episode_backfill(organization=self.org),
            dry_run=False,
        )
        board = unified_alerts_board(self.org)
        history = board['history']
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]['kind'], 'episode')
        self.assertEqual(history[0]['source'], AlarmEpisode.Source.MANUAL)
        legacy = [a for a in open_alerts(self.org, today=NOW.date()) if a.get('phase') != 'missing']
        self.assertEqual(legacy, [])
        self.assertEqual(board['counts']['history'], 1)

    def test_corrective_fields_untouched_after_apply(self):
        reading = self._legacy(
            self.spot_a, '9.0', NOW,
            corrective='Ostaje na reading-u',
            corrective_by=self.owner,
            corrective_at=NOW + timedelta(minutes=2),
        )
        self._legacy(self.spot_a, '5.0', NOW + timedelta(minutes=10))
        apply_manual_episode_backfill(
            plan_manual_episode_backfill(organization=self.org),
            dry_run=False,
        )
        reading.refresh_from_db()
        self.assertEqual(reading.corrective_action, 'Ostaje na reading-u')
        self.assertEqual(reading.corrective_by_id, self.owner.pk)
        self.assertEqual(reading.corrective_at, NOW + timedelta(minutes=2))
