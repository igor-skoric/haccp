"""B6: nula pozicija, dokumentovano izuzeće, senzor sa zakašnjenjem."""

from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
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
from ops.temperature_duty import (
    T1_NOTE_ALL_EXEMPTED,
    T1_NOTE_NO_SPOTS,
    T1_NOTE_WITH_EXEMPTION,
    TEMPERATURE_DUTY_SENSOR_EVIDENCE_WINDOW,
    _period_end_at,
    accept_obligation_evidence,
    close_temperature_duty_if_complete,
    ensure_temperature_duty_obligations,
    exempt_obligation,
    temperature_duty_progress,
)
from ops.temperatures import seed_default_cold_spots, record_temperature
from organizations.models import Industry, Organization
from organizations.rooms import ensure_room

DAY = datetime(2026, 11, 18, 9, 0, tzinfo=BELGRADE)
TODAY = DAY.date()
DUE = datetime(2026, 11, 18, 10, 0, tzinfo=BELGRADE)
NOW = datetime(2026, 11, 18, 9, 30, tzinfo=BELGRADE)
NEXT = datetime(2026, 11, 19, 9, 30, tzinfo=BELGRADE)


class TemperatureDutyB6Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        self.org = Organization.objects.create(
            name='B6 Org',
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.other = Organization.objects.create(
            name='B6 Other',
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.owner = User.objects.create_user(
            username='b6-owner',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
        )
        self.staff = User.objects.create_user(
            username='b6-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=TODAY)
        assign_organization_tasks(self.other, on_date=TODAY)
        with patch('django.utils.timezone.now', return_value=DAY):
            seed_default_cold_spots(self.org)
        ensure_occurrences(self.org, today=TODAY)
        ensure_occurrences(self.other, today=TODAY)
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        self.client.force_login(self.owner)

    def spots(self):
        return list(
            ColdSpot.objects.filter(organization=self.org, is_active=True)
            .order_by('sort_order', 'pk')
        )

    def occurrence(self, day=TODAY):
        return TaskOccurrence.objects.get(
            organization=self.org,
            organization_task__definition__code='t1',
            period_start=day,
        )

    def ensure(self, when=NOW):
        ensure_occurrences(self.org, today=when.date())
        return ensure_temperature_duty_obligations(
            self.org, when.date(), today=when.date(), now=when,
        )


class ZeroSpotsB6Tests(TemperatureDutyB6Base):
    def test_object_without_spots_is_cancelled_na_not_done(self):
        ColdSpot.objects.filter(organization=self.org).update(is_active=False)
        rows = self.ensure()
        self.assertEqual(rows, [])
        progress = temperature_duty_progress(self.org, TODAY, now=NOW)
        self.assertEqual(progress['total'], 0)
        self.assertFalse(progress['complete'])
        occ = self.occurrence()
        self.assertEqual(occ.status, TaskOccurrence.Status.CANCELLED)
        self.assertEqual(occ.result, TaskOccurrence.Result.NOT_APPLICABLE)
        self.assertEqual(occ.note, T1_NOTE_NO_SPOTS)

    def test_adding_first_spot_reopens_same_day(self):
        ColdSpot.objects.filter(organization=self.org).update(is_active=False)
        self.ensure()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.CANCELLED)
        room = ensure_room(self.org, 'Nova')
        ColdSpot.objects.create(
            organization=self.org,
            room=room,
            group_name=room.name,
            label='Prva',
            sort_order=1,
            is_active=True,
        )
        rows = self.ensure(when=NOW + timedelta(hours=1))
        self.assertEqual(len(rows), 1)
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.OPEN)

    def test_all_spots_deactivated_same_as_zero(self):
        self.ensure()
        ColdSpot.objects.filter(organization=self.org).update(is_active=False)
        # Snapshot ostaje; deaktivacija sama ne briše obaveze ni ne pravi izuzeće.
        rows = ensure_temperature_duty_obligations(
            self.org, TODAY, today=TODAY, now=NOW,
        )
        self.assertGreater(len(rows), 0)
        self.assertFalse(any(r.is_exempted for r in rows))

    def test_previous_day_without_snapshot_stays_missed(self):
        # Aktivne pozicije + nema snapshot-a → MISSED (ne prikrivaj propust).
        ensure_occurrences(self.org, today=NEXT.date())
        day1 = self.occurrence(TODAY)
        self.assertEqual(day1.status, TaskOccurrence.Status.MISSED)
        self.assertEqual(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=TODAY,
            ).count(),
            0,
        )

    def test_zero_spots_not_fake_done_or_missed(self):
        ColdSpot.objects.filter(organization=self.org).update(is_active=False)
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        # Pouzdano utvrđivanje isti dan (ne rekonstrukcija sutra).
        ensure_temperature_duty_obligations(
            self.org, TODAY, today=TODAY, now=NOW,
        )
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.CANCELLED)
        ensure_occurrences(self.org, today=NEXT.date())
        day1 = self.occurrence(TODAY)
        self.assertEqual(day1.status, TaskOccurrence.Status.CANCELLED)
        self.assertNotEqual(day1.status, TaskOccurrence.Status.DONE)
        self.assertNotEqual(day1.status, TaskOccurrence.Status.MISSED)


class ExemptionB6Tests(TemperatureDutyB6Base):
    def test_owner_can_exempt(self):
        self.ensure()
        row = TemperatureDutyObligation.objects.filter(organization=self.org).first()
        exempt_obligation(
            row, self.owner, reason='temporarily_unused', detail='Servis', when=NOW,
        )
        row.refresh_from_db()
        self.assertTrue(row.is_exempted)
        self.assertEqual(row.exempted_by_id, self.owner.pk)

    def test_staff_cannot_exempt(self):
        self.ensure()
        row = TemperatureDutyObligation.objects.filter(organization=self.org).first()
        with self.assertRaises(PermissionDenied):
            exempt_obligation(row, self.staff, reason='removed', when=NOW)

    def test_reason_required(self):
        self.ensure()
        row = TemperatureDutyObligation.objects.filter(organization=self.org).first()
        with self.assertRaises(ValidationError):
            exempt_obligation(row, self.owner, reason='', when=NOW)
        with self.assertRaises(ValidationError):
            exempt_obligation(row, self.owner, reason='other', detail='', when=NOW)

    def test_tenant_isolation(self):
        self.ensure()
        row = TemperatureDutyObligation.objects.filter(organization=self.org).first()
        foreign = User.objects.create_user(
            username='b6-foreign',
            password='x',
            organization=self.other,
            role=User.Role.OWNER,
        )
        with self.assertRaises(PermissionDenied):
            exempt_obligation(row, foreign, reason='removed', when=NOW)

    def test_four_measured_one_exempted_done_with_note(self):
        rows = self.ensure()
        spots = self.spots()
        self.assertGreaterEqual(len(spots), 2)
        # Izmeri sve osim jedne, pa izuzmi preostalu.
        for spot in spots[:-1]:
            record_temperature(self.org, self.staff, spot, '4.0', when=NOW)
        uncovered = [
            r for r in TemperatureDutyObligation.objects.filter(organization=self.org)
            if r.satisfied_reading_id is None
        ]
        self.assertEqual(len(uncovered), 1)
        exempt_obligation(
            uncovered[0], self.owner, reason='broken_relocated', detail='Premesteno', when=NOW,
        )
        occ = self.occurrence()
        occ.refresh_from_db()
        self.assertEqual(occ.status, TaskOccurrence.Status.DONE)
        self.assertEqual(occ.note, T1_NOTE_WITH_EXEMPTION)
        progress = temperature_duty_progress(self.org, TODAY, now=NOW, ensure=False, accept=False)
        self.assertEqual(progress['measured'], progress['total'] - 1)
        self.assertEqual(progress['exempted'], 1)
        from ops.task_board import _temperature_duty_progress_label
        label = _temperature_duty_progress_label(progress, occurrence=occ)
        self.assertIn('izuzeće', label.lower())
        self.assertNotIn(f"{progress['total']} od {progress['total']} pozicija izmereno", label)

    def test_all_exempted_is_not_temperature_control_done(self):
        self.ensure()
        for row in TemperatureDutyObligation.objects.filter(organization=self.org):
            exempt_obligation(
                row, self.owner, reason='temporarily_unused', when=NOW + timedelta(seconds=1),
            )
        occ = self.occurrence()
        occ.refresh_from_db()
        self.assertEqual(occ.status, TaskOccurrence.Status.CANCELLED)
        self.assertEqual(occ.result, TaskOccurrence.Result.NOT_APPLICABLE)
        self.assertEqual(occ.note, T1_NOTE_ALL_EXEMPTED)
        progress = temperature_duty_progress(self.org, TODAY, now=NOW, ensure=False, accept=False)
        self.assertTrue(progress['all_exempted'])
        self.assertEqual(progress['measured'], 0)

    def test_cannot_exempt_already_measured(self):
        self.ensure()
        spot = self.spots()[0]
        record_temperature(self.org, self.staff, spot, '4.0', when=NOW)
        row = TemperatureDutyObligation.objects.get(cold_spot=spot, work_date=TODAY)
        with self.assertRaises(ValidationError):
            exempt_obligation(row, self.owner, reason='removed', when=NOW)

    def test_cannot_exempt_missed_retroactively(self):
        self.ensure()
        occ = self.occurrence()
        occ.status = TaskOccurrence.Status.MISSED
        occ.save(update_fields=['status'])
        row = TemperatureDutyObligation.objects.filter(organization=self.org).first()
        with self.assertRaises(ValidationError):
            exempt_obligation(row, self.owner, reason='removed', when=NOW)

    def test_repeated_post_idempotent(self):
        self.ensure()
        row = TemperatureDutyObligation.objects.filter(organization=self.org).first()
        first = exempt_obligation(row, self.owner, reason='removed', when=NOW)
        second = exempt_obligation(row, self.owner, reason='temporarily_unused', when=NOW)
        self.assertEqual(first.pk, second.pk)
        second.refresh_from_db()
        self.assertEqual(second.exemption_reason, 'removed')

    def test_concurrent_measure_wins_over_exemption(self):
        self.ensure()
        spot = self.spots()[0]
        record_temperature(self.org, self.staff, spot, '4.0', when=NOW)
        row = TemperatureDutyObligation.objects.get(cold_spot=spot, work_date=TODAY)
        with self.assertRaises(ValidationError):
            exempt_obligation(row, self.owner, reason='removed', when=NOW)
        row.refresh_from_db()
        self.assertIsNotNone(row.satisfied_reading_id)
        self.assertIsNone(row.exempted_at)

    def test_history_stable_after_exemption(self):
        self.ensure()
        row = TemperatureDutyObligation.objects.filter(organization=self.org).first()
        exempt_obligation(row, self.owner, reason='removed', detail='audit', when=NOW)
        row.refresh_from_db()
        stamped = row.exempted_at
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        row.refresh_from_db()
        self.assertEqual(row.exempted_at, stamped)
        self.assertEqual(row.exemption_reason, 'removed')

    def test_exemption_does_not_close_alarm_episode(self):
        self.ensure()
        spot = self.spots()[0]
        episode = AlarmEpisode.objects.create(
            organization=self.org,
            cold_spot=spot,
            parameter='temperature',
            type=AlarmEpisode.Type.TEMP_HIGH,
            started_at=NOW - timedelta(hours=1),
            triggered_at=NOW,
            snapshot_min_c=Decimal('2.0'),
            snapshot_max_c=Decimal('8.0'),
        )
        row = TemperatureDutyObligation.objects.get(cold_spot=spot, work_date=TODAY)
        exempt_obligation(row, self.owner, reason='broken_relocated', detail='x', when=NOW)
        episode.refresh_from_db()
        self.assertIsNone(episode.recovered_at)

    def test_post_exempt_endpoint_csrf_and_permissions(self):
        self.ensure()
        row = TemperatureDutyObligation.objects.filter(organization=self.org).first()
        url = reverse('temperature_duty_exempt', args=[row.pk])
        self.client.force_login(self.staff)
        resp = self.client.post(url, {'reason': 'removed'})
        self.assertEqual(resp.status_code, 403)
        row.refresh_from_db()
        self.assertIsNone(row.exempted_at)

        self.client.force_login(self.owner)
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 405)
        resp = self.client.post(url, {'reason': 'removed', 'detail': ''})
        self.assertIn(resp.status_code, {302, 200})
        row.refresh_from_db()
        self.assertTrue(row.is_exempted)


class LateSensorB6Tests(TemperatureDutyB6Base):
    def _sensor_rows(self):
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        for spot in self.spots():
            spot.monitoring_enabled = True
            spot.save(update_fields=['monitoring_enabled'])
        return self.ensure()

    def _record_all(self, event, *, now=None):
        now = now or event
        for spot in self.spots():
            record_temperature(
                self.org, self.staff, spot, '4.0',
                when=now,
                source=TemperatureReading.Source.SENSOR,
                measured_at=event,
            )

    def test_window_start_boundary(self):
        self._sensor_rows()
        start = DUE - TEMPERATURE_DUTY_SENSOR_EVIDENCE_WINDOW
        self._record_all(start)
        self.assertTrue(temperature_duty_progress(self.org, TODAY, now=DUE, ensure=False)['complete'])

    def test_exact_due_at(self):
        self._sensor_rows()
        self._record_all(DUE)
        progress = temperature_duty_progress(self.org, TODAY, now=DUE, ensure=False)
        self.assertTrue(progress['complete'])
        self.assertFalse(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, evidence_is_late=True,
            ).exists()
        )

    def test_1005_late(self):
        self._sensor_rows()
        event = DUE + timedelta(minutes=5)
        self._record_all(event)
        progress = temperature_duty_progress(self.org, TODAY, now=event, ensure=False)
        self.assertTrue(progress['complete'])
        self.assertTrue(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, evidence_is_late=True,
            ).exists()
        )

    def test_hours_after_due_same_day(self):
        self._sensor_rows()
        event = DUE + timedelta(hours=4)
        self._record_all(event)
        self.assertTrue(
            temperature_duty_progress(self.org, TODAY, now=event, ensure=False)['complete']
        )

    def test_end_of_day_accepted(self):
        self._sensor_rows()
        end = _period_end_at(TODAY)
        self._record_all(end)
        self.assertTrue(
            temperature_duty_progress(self.org, TODAY, now=end, ensure=False)['complete']
        )

    def test_next_day_does_not_close_previous(self):
        self._sensor_rows()
        ensure_occurrences(self.org, today=NEXT.date())
        day1 = self.occurrence(TODAY)
        self.assertEqual(day1.status, TaskOccurrence.Status.MISSED)
        event = NEXT
        for spot in self.spots():
            TemperatureReading.objects.create(
                organization=self.org,
                cold_spot=spot,
                work_date=TODAY,
                value_c=Decimal('4.0'),
                min_c=Decimal('2.0'),
                max_c=Decimal('8.0'),
                is_within_limits=True,
                source=TemperatureReading.Source.SENSOR,
                recorded_at=event,
                measured_at=DUE + timedelta(minutes=5),
                recorded_by=self.staff,
            )
        close_temperature_duty_if_complete(self.org, self.staff, event, day=TODAY)
        day1.refresh_from_db()
        self.assertEqual(day1.status, TaskOccurrence.Status.MISSED)

    def test_future_timestamp_rejected(self):
        self._sensor_rows()
        future = NOW + timedelta(hours=2)
        for spot in self.spots():
            record_temperature(
                self.org, self.staff, spot, '4.0',
                when=NOW,
                source=TemperatureReading.Source.SENSOR,
                measured_at=future,
            )
        self.assertFalse(
            temperature_duty_progress(self.org, TODAY, now=NOW, ensure=False)['complete']
        )

    def test_before_window_rejected(self):
        self._sensor_rows()
        early = DUE - TEMPERATURE_DUTY_SENSOR_EVIDENCE_WINDOW - timedelta(minutes=1)
        self._record_all(early, now=NOW)
        self.assertFalse(
            temperature_duty_progress(self.org, TODAY, now=NOW, ensure=False)['complete']
        )

    def test_missed_stays_missed_and_locked_evidence_unchanged(self):
        rows = self.ensure()
        spot = self.spots()[0]
        reading = record_temperature(self.org, self.staff, spot, '4.0', when=NOW)
        row = TemperatureDutyObligation.objects.get(cold_spot=spot, work_date=TODAY)
        self.assertEqual(row.satisfied_reading_id, reading.pk)
        occ = self.occurrence()
        occ.status = TaskOccurrence.Status.MISSED
        occ.save(update_fields=['status'])
        late = DUE + timedelta(hours=1)
        accept_obligation_evidence(row, now=late, when=late)
        row.refresh_from_db()
        self.assertEqual(row.satisfied_reading_id, reading.pk)
        # progress sa accept=True na MISSED ne sme da zaključa nove dokaze na drugim pozicijama
        before = {
            r.pk: r.satisfied_reading_id
            for r in TemperatureDutyObligation.objects.filter(organization=self.org)
        }
        temperature_duty_progress(self.org, TODAY, now=late, ensure=False, accept=True)
        after = {
            r.pk: r.satisfied_reading_id
            for r in TemperatureDutyObligation.objects.filter(organization=self.org)
        }
        self.assertEqual(before, after)


class B5BypassAuditB6Tests(TemperatureDutyB6Base):
    def test_queryset_update_blocked_for_locked_reading(self):
        """B8B: QuerySet.update više ne zaobilazi zaštitu zaključanog merenja."""
        self.ensure()
        spot = self.spots()[0]
        reading = record_temperature(self.org, self.staff, spot, '4.0', when=NOW)
        row = TemperatureDutyObligation.objects.get(cold_spot=spot, work_date=TODAY)
        self.assertEqual(row.satisfied_reading_id, reading.pk)
        with self.assertRaises(ValidationError):
            TemperatureReading.objects.filter(pk=reading.pk).update(value_c=Decimal('99.0'))
        reading.refresh_from_db()
        self.assertEqual(reading.value_c, Decimal('4.0'))
        self.assertEqual(row.evidence_value_c, Decimal('4.0'))

    def test_progress_view_does_not_lock_evidence_on_missed(self):
        self.ensure()
        occ = self.occurrence()
        occ.status = TaskOccurrence.Status.MISSED
        occ.save(update_fields=['status'])
        for spot in self.spots():
            record_temperature(self.org, self.staff, spot, '4.0', when=NOW)
        temperature_duty_progress(self.org, TODAY, now=NOW, ensure=False, accept=True)
        self.assertFalse(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, satisfied_reading__isnull=False,
            ).exists()
        )
