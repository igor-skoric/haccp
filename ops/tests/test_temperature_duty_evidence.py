"""B2: dokaz po TemperatureDutyObligation + auto DONE + bypass zabrana."""

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from ops.models import (
    AlarmEpisode,
    ColdSpot,
    TaskOccurrence,
    TemperatureDutyObligation,
    TemperatureReading,
)
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.task_board import load_task_board
from ops.temperature_duty import (
    TEMPERATURE_DUTY_SENSOR_EVIDENCE_WINDOW,
    close_temperature_duty_if_complete,
    ensure_temperature_duty_obligations,
    temperature_duty_progress,
)
from ops.temperatures import seed_default_cold_spots, record_temperature
from organizations.models import Industry, Organization
from organizations.rooms import ensure_room

NOW = datetime(2026, 11, 18, 13, 30, tzinfo=BELGRADE)
TODAY = NOW.date()
DUE = datetime(2026, 11, 18, 10, 0, tzinfo=BELGRADE)


class TemperatureDutyEvidenceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        self.org = Organization.objects.create(
            name='Evidence Org',
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.other = Organization.objects.create(
            name='Other Evidence',
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.staff = User.objects.create_user(
            username='ev-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        self.other_staff = User.objects.create_user(
            username='ev-other',
            password='test-pass',
            organization=self.other,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=TODAY)
        assign_organization_tasks(self.other, on_date=TODAY)
        with patch('django.utils.timezone.now', return_value=NOW):
            with patch('ops.temperature_duty.timezone.now', return_value=NOW):
                seed_default_cold_spots(self.org)
                seed_default_cold_spots(self.other)
        ensure_occurrences(self.org, today=TODAY)
        ensure_occurrences(self.other, today=TODAY)
        self.client.force_login(self.staff)

    def spots(self, org=None):
        return list(
            ColdSpot.objects.filter(organization=org or self.org, is_active=True)
            .order_by('sort_order', 'pk')
        )

    def occurrence(self, org=None):
        return TaskOccurrence.objects.get(
            organization=org or self.org,
            organization_task__definition__code='t1',
            period_start=TODAY,
        )

    def progress(self):
        with patch('ops.temperature_duty.timezone.now', return_value=NOW):
            return temperature_duty_progress(self.org, TODAY, now=NOW)

    def measure(self, spots, *, value='4.0', when=NOW, source=None, manual_context=''):
        for spot in spots:
            record_temperature(
                self.org,
                self.staff,
                spot,
                value,
                when=when,
                source=source,
                manual_context=manual_context,
            )

    def test_zero_obligations_never_complete(self):
        ColdSpot.objects.filter(organization=self.org).update(is_active=False)
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        progress = self.progress()
        self.assertEqual(progress['total'], 0)
        self.assertFalse(progress['complete'])
        close_temperature_duty_if_complete(self.org, self.staff, NOW, day=TODAY)
        occ = self.occurrence()
        # B6.1: pouzdano 0 pozicija → CANCELLED N/A, nikad lažni DONE.
        self.assertEqual(occ.status, TaskOccurrence.Status.CANCELLED)
        self.assertEqual(occ.result, TaskOccurrence.Result.NOT_APPLICABLE)

    def test_partial_and_full_coverage(self):
        spots = self.spots()
        self.measure(spots[:1])
        p = self.progress()
        self.assertEqual(p['measured'], 1)
        self.assertEqual(p['total'], 4)
        self.assertFalse(p['complete'])
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.OPEN)

        self.measure(spots[1:3])
        p = self.progress()
        self.assertEqual(p['measured'], 3)
        self.assertFalse(p['complete'])

        self.measure(spots[3:])
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.DONE)

    def test_oor_counts_and_keeps_alarm(self):
        spots = self.spots()
        episode = AlarmEpisode.objects.create(
            organization=self.org,
            cold_spot=spots[0],
            parameter='temperature',
            type=AlarmEpisode.Type.TEMP_HIGH,
            started_at=NOW - timedelta(hours=1),
            triggered_at=NOW - timedelta(minutes=30),
            snapshot_min_c=Decimal('2.0'),
            snapshot_max_c=Decimal('8.0'),
        )
        self.measure(spots[:3], value='4.0')
        self.measure([spots[3]], value='12.0')
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.DONE)
        episode.refresh_from_db()
        self.assertIsNone(episode.recovered_at)

    def test_deactivate_unmeasured_keeps_open(self):
        spots = self.spots()
        self.measure(spots[:-1])
        missing = spots[-1]
        missing.is_active = False
        missing.save(update_fields=['is_active'])
        with patch('ops.task_board.timezone.now', return_value=NOW):
            load_task_board(self.org, today=TODAY)
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.OPEN)
        p = self.progress()
        self.assertEqual(p['total'], 4)
        self.assertEqual(p['measured'], 3)

    def test_deactivate_measured_still_counts(self):
        spots = self.spots()
        self.measure(spots)
        spots[0].is_active = False
        spots[0].save(update_fields=['is_active'])
        p = self.progress()
        self.assertEqual(p['total'], 4)
        self.assertTrue(p['complete'])
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.DONE)

    def test_confirm_bypass_rejected(self):
        response = self.client.post(reverse('task_done', args=[self.occurrence().pk]), {'next': 'today'})
        self.assertEqual(response.status_code, 302)
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.OPEN)

    def test_sensor_without_telemetry_stays_open(self):
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        for spot in self.spots():
            spot.monitoring_enabled = True
            spot.save(update_fields=['monitoring_enabled'])
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        rows = TemperatureDutyObligation.objects.filter(organization=self.org, work_date=TODAY)
        self.assertTrue(all(r.evidence_mode == 'sensor' for r in rows))
        close_temperature_duty_if_complete(self.org, self.staff, NOW, day=TODAY)
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.OPEN)

    def test_sensor_fresh_in_window_closes(self):
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        spots = self.spots()
        for spot in spots:
            spot.monitoring_enabled = True
            spot.save(update_fields=['monitoring_enabled'])
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        # due_at = 10:00; prozor 09:30–10:00
        event = DUE - timedelta(minutes=10)
        self.assertGreaterEqual(event, DUE - TEMPERATURE_DUTY_SENSOR_EVIDENCE_WINDOW)
        for spot in spots:
            record_temperature(
                self.org,
                self.staff,
                spot,
                '4.0',
                when=event,
                source=TemperatureReading.Source.SENSOR,
                measured_at=event,
            )
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.DONE)

    def test_sensor_old_outside_window_does_not_count(self):
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        spots = self.spots()
        for spot in spots:
            spot.monitoring_enabled = True
            spot.save(update_fields=['monitoring_enabled'])
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        early = DUE - timedelta(hours=2)
        for spot in spots:
            record_temperature(
                self.org,
                self.staff,
                spot,
                '4.0',
                when=early,
                source=TemperatureReading.Source.SENSOR,
                measured_at=early,
            )
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.OPEN)

    def test_sensor_future_timestamp_rejected(self):
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        spots = self.spots()
        for spot in spots:
            spot.monitoring_enabled = True
            spot.save(update_fields=['monitoring_enabled'])
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        future = DUE + timedelta(minutes=5)
        for spot in spots:
            record_temperature(
                self.org,
                self.staff,
                spot,
                '4.0',
                when=DUE,
                source=TemperatureReading.Source.SENSOR,
                measured_at=future,
            )
        # Provera u trenutku DUE — future measured_at se odbija.
        progress = temperature_duty_progress(self.org, TODAY, now=DUE, ensure=False)
        self.assertFalse(progress['complete'])

    def test_backup_manual_requires_context(self):
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        spots = self.spots()
        for spot in spots:
            spot.monitoring_enabled = True
            spot.save(update_fields=['monitoring_enabled'])
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        self.measure(spots, manual_context='')
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.OPEN)

        self.measure(spots, value='5.0', manual_context='sensor_outage')
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.DONE)

    def test_backup_manual_does_not_recover_sensor_episode(self):
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        spots = self.spots()
        for spot in spots:
            spot.monitoring_enabled = True
            spot.save(update_fields=['monitoring_enabled'])
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        episode = AlarmEpisode.objects.create(
            organization=self.org,
            cold_spot=spots[0],
            parameter='temperature',
            type=AlarmEpisode.Type.SENSOR_FAULT,
            source=AlarmEpisode.Source.SENSOR,
            started_at=NOW - timedelta(hours=1),
            triggered_at=NOW - timedelta(minutes=30),
            snapshot_min_c=Decimal('2.0'),
            snapshot_max_c=Decimal('8.0'),
        )
        self.measure(spots, manual_context='communication')
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.DONE)
        episode.refresh_from_db()
        self.assertIsNone(episode.recovered_at)

    def test_mixed_manual_and_sensor_modes(self):
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        spots = self.spots()
        spots[0].monitoring_enabled = True
        spots[0].save(update_fields=['monitoring_enabled'])
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        modes = {
            row.cold_spot_id: row.evidence_mode
            for row in TemperatureDutyObligation.objects.filter(organization=self.org)
        }
        self.assertEqual(modes[spots[0].pk], 'sensor')
        self.assertEqual(modes[spots[1].pk], 'manual')

        # Sensor očitavanje u prozoru (09:55), zatim ručne — close se evaluira na NOW.
        in_window = DUE - timedelta(minutes=5)
        record_temperature(
            self.org,
            self.staff,
            spots[0],
            '4.0',
            when=in_window,
            source=TemperatureReading.Source.SENSOR,
            measured_at=in_window,
        )
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.OPEN)

        self.measure(spots[1:], when=NOW)
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.DONE)

    def test_sensor_late_ingest_same_day_accepted_with_late_flag(self):
        """B6.3: merenje pre roka, evidentiranje posle roka isti dan — prihvata se uz late."""
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        spots = self.spots()
        for spot in spots:
            spot.monitoring_enabled = True
            spot.save(update_fields=['monitoring_enabled'])
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        measured = DUE - timedelta(minutes=5)
        late = DUE + timedelta(hours=3)
        for spot in spots:
            record_temperature(
                self.org,
                self.staff,
                spot,
                '4.0',
                when=late,
                source=TemperatureReading.Source.SENSOR,
                measured_at=measured,
            )
        progress = temperature_duty_progress(self.org, TODAY, now=late, ensure=False)
        self.assertTrue(progress['complete'])
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.DONE)
        self.assertTrue(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=TODAY, evidence_is_late=True,
            ).exists()
        )

    def test_monitoring_change_does_not_unfreeze_mode(self):
        spots = self.spots()
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        row = TemperatureDutyObligation.objects.get(cold_spot=spots[0], work_date=TODAY)
        self.assertEqual(row.evidence_mode, 'manual')
        spots[0].monitoring_enabled = True
        spots[0].save(update_fields=['monitoring_enabled'])
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        row.refresh_from_db()
        self.assertEqual(row.evidence_mode, 'manual')

    def test_new_spot_before_done_increases_total(self):
        spots = self.spots()
        self.measure(spots)
        self.occurrence().refresh_from_db()
        # Već DONE — nova pozicija ne ulazi danas (B1). Test OPEN putanje:
        occurrence = self.occurrence()
        occurrence.status = TaskOccurrence.Status.OPEN
        occurrence.done_by = None
        occurrence.done_at = None
        occurrence.save(update_fields=['status', 'done_by', 'done_at'])
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        self.assertEqual(self.progress()['total'], 4)
        room = ensure_room(self.org, 'Extra')
        ColdSpot.objects.create(
            organization=self.org,
            room=room,
            group_name=room.name,
            label='Extra spot',
            sort_order=99,
            is_active=True,
        )
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        self.assertEqual(self.progress()['total'], 5)

    def test_missed_stays_missed(self):
        occurrence = self.occurrence()
        occurrence.status = TaskOccurrence.Status.MISSED
        occurrence.save(update_fields=['status'])
        self.measure(self.spots())
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.status, TaskOccurrence.Status.MISSED)

    def test_tenant_isolation(self):
        self.measure(self.spots())
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.DONE)
        other = self.occurrence(self.other)
        self.assertEqual(other.status, TaskOccurrence.Status.OPEN)

    def test_idempotent_close(self):
        self.measure(self.spots())
        first = self.occurrence()
        actor, moment = first.done_by, first.done_at
        close_temperature_duty_if_complete(self.org, self.staff, NOW + timedelta(minutes=5), day=TODAY)
        first.refresh_from_db()
        self.assertEqual(first.done_by, actor)
        self.assertEqual(first.done_at, moment)

    def test_yesterday_reading_does_not_close_today(self):
        spots = self.spots()
        yesterday = TODAY - timedelta(days=1)
        y_when = NOW - timedelta(days=1)
        for spot in spots:
            TemperatureReading.objects.create(
                organization=self.org,
                cold_spot=spot,
                work_date=yesterday,
                value_c=Decimal('4.0'),
                min_c=Decimal('2.0'),
                max_c=Decimal('8.0'),
                is_within_limits=True,
                source=TemperatureReading.Source.MANUAL,
                recorded_by=self.staff,
                recorded_at=y_when,
            )
        close_temperature_duty_if_complete(self.org, self.staff, NOW, day=TODAY)
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.OPEN)
