"""B4 audit: pouzdanost t1 — dokumentuje stvarno ponašanje i poznate rizike.

Testovi sa prefiksom `risk_` namerno padaju dok se poslovni jaz ne zatvori.
Ostali potvrđuju trenutno stabilno ponašanje bez izmene pravila.
"""

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase, override_settings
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
    find_obligation_evidence,
    temperature_duty_progress,
)
from ops.temperatures import seed_default_cold_spots, record_temperature
from organizations.models import Industry, Organization
from organizations.rooms import ensure_room

DAY1 = datetime(2026, 11, 18, 9, 0, tzinfo=BELGRADE)
DAY1_DUE = datetime(2026, 11, 18, 10, 0, tzinfo=BELGRADE)
DAY1_LATE = datetime(2026, 11, 18, 13, 30, tzinfo=BELGRADE)
DAY2 = datetime(2026, 11, 19, 9, 30, tzinfo=BELGRADE)
DAY3 = datetime(2026, 11, 20, 9, 30, tzinfo=BELGRADE)
DAY4 = datetime(2026, 11, 21, 9, 30, tzinfo=BELGRADE)


class TemperatureDutyB4Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        self.org = Organization.objects.create(
            name='B4 Audit Org',
            industry=self.industry,
            tasks_started_on=DAY1.date(),
        )
        self.staff = User.objects.create_user(
            username='b4-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=DAY1.date())
        with patch('django.utils.timezone.now', return_value=DAY1):
            seed_default_cold_spots(self.org)
        ensure_occurrences(self.org, today=DAY1.date())
        # ensure_cold_spots već može da sync-uje današnji snapshot — čist start po testu.
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        self.client.force_login(self.staff)

    def spots(self):
        return list(
            ColdSpot.objects.filter(organization=self.org, is_active=True)
            .order_by('sort_order', 'pk')
        )

    def occurrence(self, day=None):
        day = day or DAY1.date()
        return TaskOccurrence.objects.get(
            organization=self.org,
            organization_task__definition__code='t1',
            period_start=day,
        )

    def ensure_day(self, when):
        ensure_occurrences(self.org, today=when.date())
        return ensure_temperature_duty_obligations(
            self.org, when.date(), today=when.date(), now=when,
        )


class TemperatureDutySnapshotAuditTests(TemperatureDutyB4Base):
    def test_no_app_open_creates_missed_occurrence_without_obligations(self):
        """Bez učitavanja board-a danas: sutra MISSED t1 i 0 obligation redova za taj dan."""
        # Dan 1: niko ne poziva ensure_temperature_duty_obligations.
        self.assertEqual(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=DAY1.date(),
            ).count(),
            0,
        )
        # Dan 2: prvi request — scheduling zatvara/kreira MISSED.
        ensure_occurrences(self.org, today=DAY2.date())
        day1 = self.occurrence(DAY1.date())
        self.assertEqual(day1.status, TaskOccurrence.Status.MISSED)
        self.assertEqual(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=DAY1.date(),
            ).count(),
            0,
            'Istorijski snapshot se ne rekonstruiše iz današnje konfiguracije.',
        )
        # ensure za prošli dan ne sme da backfill-uje obaveze.
        ensure_temperature_duty_obligations(
            self.org, DAY1.date(), today=DAY2.date(), now=DAY2,
        )
        self.assertEqual(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=DAY1.date(),
            ).count(),
            0,
        )

    def test_deactivate_before_first_ensure_omits_spot_from_snapshot(self):
        spots = self.spots()
        spots[0].is_active = False
        spots[0].save(update_fields=['is_active'])
        rows = self.ensure_day(DAY1)
        ids = {row.cold_spot_id for row in rows}
        self.assertNotIn(spots[0].pk, ids)
        self.assertEqual(len(rows), 3)

    def test_config_change_before_first_board_load_freezes_only_active_at_ensure(self):
        spots = self.spots()
        spots[1].monitoring_enabled = True
        spots[1].save(update_fields=['monitoring_enabled'])
        ColdSpot.objects.filter(pk=spots[2].pk).update(is_active=False)
        rows = self.ensure_day(DAY1)
        by_spot = {row.cold_spot_id: row for row in rows}
        self.assertNotIn(spots[2].pk, by_spot)
        self.assertEqual(by_spot[spots[1].pk].evidence_mode, 'sensor')
        self.assertEqual(by_spot[spots[0].pk].evidence_mode, 'manual')


class TemperatureDutyEvidenceDurabilityAuditTests(TemperatureDutyB4Base):
    def test_evidence_is_locked_on_obligation_after_accept(self):
        spots = self.spots()
        self.ensure_day(DAY1)
        reading = record_temperature(self.org, self.staff, spots[0], '4.0', when=DAY1_LATE)
        obligation = TemperatureDutyObligation.objects.get(
            organization=self.org, work_date=DAY1.date(), cold_spot=spots[0],
        )
        field_names = {f.name for f in TemperatureDutyObligation._meta.get_fields()}
        self.assertIn('satisfied_reading', field_names)
        self.assertEqual(obligation.satisfied_reading_id, reading.pk)
        found = find_obligation_evidence(obligation, now=DAY1_LATE)
        self.assertEqual(found['reading'].pk, reading.pk)
        self.assertTrue(found.get('locked'))

    def test_first_valid_reading_is_locked_after_multiple_entries(self):
        spots = self.spots()
        self.ensure_day(DAY1)
        first = record_temperature(self.org, self.staff, spots[0], '3.0', when=DAY1_LATE)
        record_temperature(
            self.org, self.staff, spots[0], '5.0', when=DAY1_LATE + timedelta(minutes=10),
        )
        obligation = TemperatureDutyObligation.objects.get(
            cold_spot=spots[0], work_date=DAY1.date(),
        )
        found = find_obligation_evidence(
            obligation, now=DAY1_LATE + timedelta(minutes=10),
        )
        self.assertEqual(found['reading'].pk, first.pk)
        self.assertTrue(found.get('locked'))
        self.assertEqual(obligation.satisfied_reading_id, first.pk)

    def test_risk_historical_evidence_must_not_mutate_after_done(self):
        """B5/B8B: posle DONE, brisanje merenja je zaštićeno; snimak dokaza ostaje."""
        spots = self.spots()
        self.ensure_day(DAY1)
        for spot in spots:
            record_temperature(self.org, self.staff, spot, '4.0', when=DAY1_LATE)
        occurrence = self.occurrence()
        self.assertEqual(occurrence.status, TaskOccurrence.Status.DONE)
        with self.assertRaises(ValidationError):
            TemperatureReading.objects.filter(
                organization=self.org, work_date=DAY1.date(),
            ).delete()
        progress = temperature_duty_progress(
            self.org, DAY1.date(), now=DAY1_LATE, ensure=False, accept=False,
        )
        self.assertTrue(progress['complete'])
        self.assertTrue(all(item['evidence_locked'] for item in progress['items']))


class TemperatureDutySensorWindowAuditTests(TemperatureDutyB4Base):
    def _sensor_setup(self):
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        for spot in self.spots():
            spot.monitoring_enabled = True
            spot.save(update_fields=['monitoring_enabled'])
        self.ensure_day(DAY1)
        return self.spots()

    def test_sensor_boundaries_around_due_at(self):
        spots = self._sensor_setup()
        window_start = DAY1_DUE - TEMPERATURE_DUTY_SENSOR_EVIDENCE_WINDOW
        # B6.3: prozor traje do kraja dana; posle due_at je validno uz zakašnjenje.
        cases = [
            (window_start - timedelta(seconds=1), False, 'pre prozora'),
            (window_start, True, 'početak prozora'),
            (DAY1_DUE - timedelta(minutes=1), True, 'unutar'),
            (DAY1_DUE, True, 'tačno due_at'),
            (DAY1_DUE + timedelta(seconds=1), True, 'odmah posle'),
            (DAY1_DUE + timedelta(minutes=5), True, '10:05'),
        ]
        for event, expect_ok, label in cases:
            TaskOccurrence.objects.filter(
                organization=self.org,
                organization_task__definition__code='t1',
                period_start=DAY1.date(),
            ).update(
                status=TaskOccurrence.Status.OPEN,
                done_by=None,
                done_at=None,
                note='',
                result=None,
            )
            from django.db import models as dj_models
            dj_models.QuerySet.update(
                TemperatureDutyObligation.objects.filter(organization=self.org),
                satisfied_reading=None,
                evidence_kind='',
                accepted_at=None,
                evidence_measured_at=None,
                evidence_recorded_at=None,
                evidence_value_c=None,
                evidence_manual_context='',
                evidence_window_start=None,
                evidence_window_end=None,
                evidence_min_c=None,
                evidence_max_c=None,
                evidence_is_oor=None,
                evidence_is_late=None,
            )
            dj_models.QuerySet.delete(
                TemperatureReading.objects.filter(organization=self.org)
            )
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
            progress = temperature_duty_progress(
                self.org, DAY1.date(), now=max(event, DAY1_DUE), ensure=False,
            )
            self.assertEqual(
                progress['complete'],
                expect_ok,
                f'Sensor boundary failed: {label}',
            )

    def test_sensor_at_1005_closes_with_late_flag(self):
        """B6.3: rok 10:00, senzor 10:05 → DONE isti dan uz evidence_is_late."""
        spots = self._sensor_setup()
        late_sensor = DAY1_DUE + timedelta(minutes=5)
        for spot in spots:
            record_temperature(
                self.org, self.staff, spot, '4.0',
                when=late_sensor,
                source=TemperatureReading.Source.SENSOR,
                measured_at=late_sensor,
            )
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.DONE)
        self.assertTrue(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=DAY1.date(), evidence_is_late=True,
            ).exists()
        )

    def test_missing_measured_at_falls_back_to_recorded_at_in_window(self):
        spots = self._sensor_setup()
        event = DAY1_DUE - timedelta(minutes=10)
        for spot in spots:
            record_temperature(
                self.org, self.staff, spot, '4.0',
                when=event,
                source=TemperatureReading.Source.SENSOR,
                measured_at=None,
            )
        progress = temperature_duty_progress(
            self.org, DAY1.date(), now=DAY1_DUE, ensure=False,
        )
        self.assertTrue(progress['complete'])


class TemperatureDutyZeroSpotsAuditTests(TemperatureDutyB4Base):
    def test_zero_spots_never_done_same_day(self):
        ColdSpot.objects.filter(organization=self.org).update(is_active=False)
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        close_temperature_duty_if_complete(self.org, self.staff, DAY1_LATE, day=DAY1.date())
        progress = temperature_duty_progress(self.org, DAY1.date(), now=DAY1_LATE)
        self.assertEqual(progress['total'], 0)
        self.assertFalse(progress['complete'])
        day1 = self.occurrence(DAY1.date())
        self.assertEqual(day1.status, TaskOccurrence.Status.CANCELLED)
        self.assertEqual(day1.result, TaskOccurrence.Result.NOT_APPLICABLE)

    def test_risk_zero_configured_spots_must_not_become_missed(self):
        """B6.1: pouzdano utvrđeno 0 pozicija isti dan → N/A; sutra nije MISSED."""
        ColdSpot.objects.filter(organization=self.org).update(is_active=False)
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        # Isti dan: ensure pouzdano utvrđuje 0 pozicija (marker CANCELLED N/A).
        ensure_temperature_duty_obligations(
            self.org, DAY1.date(), today=DAY1.date(), now=DAY1_LATE,
        )
        day1 = self.occurrence(DAY1.date())
        self.assertEqual(day1.status, TaskOccurrence.Status.CANCELLED)
        self.assertEqual(day1.result, TaskOccurrence.Result.NOT_APPLICABLE)
        ensure_occurrences(self.org, today=DAY2.date())
        day1.refresh_from_db()
        self.assertNotEqual(
            day1.status,
            TaskOccurrence.Status.MISSED,
            'Bez konfigurisanih pozicija t1 ne sme da postane MISSED.',
        )
        self.assertEqual(day1.status, TaskOccurrence.Status.CANCELLED)


class TemperatureDutyMultiDayE2ETests(TemperatureDutyB4Base):
    def test_four_day_operational_story(self):
        spots = self.spots()
        # Dodaj 5. poziciju za Dan 1.
        room = ensure_room(self.org, 'Dodatna')
        fifth = ColdSpot.objects.create(
            organization=self.org,
            room=room,
            group_name=room.name,
            label='Peti',
            sort_order=50,
            is_active=True,
        )
        self.ensure_day(DAY1)
        spots = self.spots()
        self.assertEqual(len(spots), 5)

        # Dan 1: 3 manual + 1 sensor u prozoru + 1 backup (sensor režim) → DONE
        TemperatureDutyObligation.objects.filter(
            organization=self.org, cold_spot_id__in=[spots[3].pk, spots[4].pk],
        ).update(evidence_mode='sensor')
        for spot in spots[:3]:
            record_temperature(self.org, self.staff, spot, '4.0', when=DAY1_LATE)
        in_window = DAY1_DUE - timedelta(minutes=5)
        record_temperature(
            self.org, self.staff, spots[3], '3.5',
            when=in_window, source=TemperatureReading.Source.SENSOR, measured_at=in_window,
        )
        record_temperature(
            self.org, self.staff, spots[4], '4.0',
            when=DAY1_LATE, manual_context='sensor_outage',
        )
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.DONE)
        day1_done_at = self.occurrence().done_at

        # Dan 2: OOR + episode + all measured → DONE, episode stays open
        ensure_occurrences(self.org, today=DAY2.date())
        ensure_temperature_duty_obligations(
            self.org, DAY2.date(), today=DAY2.date(), now=DAY2,
        )
        episode = AlarmEpisode.objects.create(
            organization=self.org,
            cold_spot=spots[0],
            parameter='temperature',
            type=AlarmEpisode.Type.TEMP_HIGH,
            started_at=DAY2 - timedelta(hours=1),
            triggered_at=DAY2,
            snapshot_min_c=Decimal('2.0'),
            snapshot_max_c=Decimal('8.0'),
        )
        for spot in spots[1:]:
            record_temperature(self.org, self.staff, spot, '4.0', when=DAY2)
        record_temperature(self.org, self.staff, spots[0], '12.0', when=DAY2)
        day2_occ = self.occurrence(DAY2.date())
        day2_occ.refresh_from_db()
        self.assertEqual(day2_occ.status, TaskOccurrence.Status.DONE)
        episode.refresh_from_db()
        self.assertIsNone(episode.recovered_at)

        # Dan 3: incomplete → next day MISSED stays MISSED after late measure
        ensure_occurrences(self.org, today=DAY3.date())
        ensure_temperature_duty_obligations(
            self.org, DAY3.date(), today=DAY3.date(), now=DAY3,
        )
        record_temperature(self.org, self.staff, spots[0], '4.0', when=DAY3)
        day3_occ = self.occurrence(DAY3.date())
        self.assertEqual(day3_occ.status, TaskOccurrence.Status.OPEN)
        ensure_occurrences(self.org, today=DAY4.date())
        day3_occ.refresh_from_db()
        self.assertEqual(day3_occ.status, TaskOccurrence.Status.MISSED)
        for spot in spots:
            record_temperature(
                self.org, self.staff, spot, '4.0',
                when=DAY4 - timedelta(hours=12),
            )
        # readings on day3 work_date from when=... need work_date=DAY3
        # record with when on day3 evening after missed:
        evening = datetime(2026, 11, 20, 20, 0, tzinfo=BELGRADE)
        for spot in spots[1:]:
            record_temperature(self.org, self.staff, spot, '4.0', when=evening)
        close_temperature_duty_if_complete(
            self.org, self.staff, evening, day=DAY3.date(),
        )
        day3_occ.refresh_from_db()
        self.assertEqual(day3_occ.status, TaskOccurrence.Status.MISSED)

        # Dan 1 DONE ostaje stabilan
        day1_occ = self.occurrence(DAY1.date())
        day1_occ.refresh_from_db()
        self.assertEqual(day1_occ.status, TaskOccurrence.Status.DONE)
        self.assertEqual(day1_occ.done_at, day1_done_at)

        # Dan 4: nova pozicija + monitoring change + deactivation
        ensure_temperature_duty_obligations(
            self.org, DAY4.date(), today=DAY4.date(), now=DAY4,
        )
        new_spot = ColdSpot.objects.create(
            organization=self.org,
            room=room,
            group_name=room.name,
            label='Nova dan 4',
            sort_order=99,
            is_active=True,
            monitoring_enabled=True,
        )
        ensure_temperature_duty_obligations(
            self.org, DAY4.date(), today=DAY4.date(), now=DAY4,
        )
        new_obl = TemperatureDutyObligation.objects.get(
            organization=self.org, work_date=DAY4.date(), cold_spot=new_spot,
        )
        self.assertEqual(new_obl.evidence_mode, 'sensor')
        # monitoring toggle ne odmrzava postojeće
        old = TemperatureDutyObligation.objects.filter(
            organization=self.org, work_date=DAY4.date(),
        ).exclude(cold_spot=new_spot).first()
        frozen = old.evidence_mode
        old.cold_spot.monitoring_enabled = not old.cold_spot.monitoring_enabled
        old.cold_spot.save(update_fields=['monitoring_enabled'])
        ensure_temperature_duty_obligations(
            self.org, DAY4.date(), today=DAY4.date(), now=DAY4,
        )
        old.refresh_from_db()
        self.assertEqual(old.evidence_mode, frozen)
        # deaktivacija ne briše obavezu
        target = TemperatureDutyObligation.objects.filter(
            organization=self.org, work_date=DAY4.date(),
        ).exclude(cold_spot=new_spot).first()
        target.cold_spot.is_active = False
        target.cold_spot.save(update_fields=['is_active'])
        ensure_temperature_duty_obligations(
            self.org, DAY4.date(), today=DAY4.date(), now=DAY4,
        )
        self.assertTrue(
            TemperatureDutyObligation.objects.filter(pk=target.pk).exists(),
        )


class TemperatureDutyWipeAndUiAuditTests(TemperatureDutyB4Base):
    @override_settings(HASAP_ALLOW_DESTRUCTIVE_WIPE=True)
    def test_wipe_location_is_hard_delete_path_not_ops_flow(self):
        """Uspešan wipe samo na SQLite (namerni guard u clients._wipe_environment_ok)."""
        from django.db import connection

        from organizations.clients import _wipe_location_data

        if connection.vendor != 'sqlite':
            self.skipTest('Uspešan destructive wipe je SQLite-only development/test putanja')

        self.ensure_day(DAY1)
        record_temperature(self.org, self.staff, self.spots()[0], '4.0', when=DAY1_LATE)
        self.assertTrue(TemperatureDutyObligation.objects.filter(organization=self.org).exists())
        self.assertTrue(TemperatureReading.objects.filter(organization=self.org).exists())
        # Namenski test wipe — van redovnog UI; zahteva eksplicitni flag + SQLite.
        _wipe_location_data(self.org)
        self.assertFalse(TemperatureDutyObligation.objects.filter(organization=self.org).exists())
        self.assertFalse(TemperatureReading.objects.filter(organization=self.org).exists())
        self.assertFalse(TaskOccurrence.objects.filter(organization=self.org).exists())

    @override_settings(HASAP_ALLOW_DESTRUCTIVE_WIPE=True)
    def test_wipe_rejected_on_non_sqlite_even_with_flag(self):
        """PostgreSQL (i ostali non-SQLite) moraju odbiti wipe i sa flagom."""
        from django.db import connection

        from organizations.clients import _wipe_location_data

        if connection.vendor == 'sqlite':
            self.skipTest('Ovaj test proverava non-SQLite odbijanje wipe-a')

        self.ensure_day(DAY1)
        before_occ = TaskOccurrence.objects.filter(organization=self.org).count()
        with self.assertRaises(PermissionDenied):
            _wipe_location_data(self.org)
        self.assertEqual(
            TaskOccurrence.objects.filter(organization=self.org).count(),
            before_occ,
        )

    def test_ui_distinguishes_empty_vs_partial(self):
        ColdSpot.objects.filter(organization=self.org).update(is_active=False)
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        with patch('ops.task_board.timezone.now', return_value=DAY1_LATE):
            empty = self.client.get(reverse('tasks'))
        self.assertContains(empty, 'Nema konfigurisanih mernih pozicija')

        # Restore one spot for partial
        spot = ColdSpot.objects.filter(organization=self.org).first()
        spot.is_active = True
        spot.save(update_fields=['is_active'])
        ensure_temperature_duty_obligations(
            self.org, DAY1.date(), today=DAY1.date(), now=DAY1_LATE,
        )
        with patch('ops.task_board.timezone.now', return_value=DAY1_LATE):
            partial = self.client.get(reverse('tasks'))
        self.assertContains(partial, '0 od')
        self.assertContains(partial, 'pozicija izmereno')
