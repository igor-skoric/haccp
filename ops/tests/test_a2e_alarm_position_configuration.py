"""A2e: integritet alarma pri promeni granica i deaktivaciji merne pozicije."""

from __future__ import annotations

import threading
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from accounts.models import User
from ops.alarm_episodes import ObservationInput, process_observations, record_alarm_reaction
from ops.corrective_actions import create_draft_from_alarm_episode
from ops.models import (
    AlarmEpisode,
    AlarmObservation,
    ColdSpotConfigurationEvent,
    CorrectiveAction,
    TemperatureDutyObligation,
    TemperatureReading,
)
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.temperatures import (
    seed_default_cold_spots,
    record_temperature,
    set_cold_spot_active,
    update_cold_spot_config,
)
from organizations.models import Industry, Organization, OrganizationSettings

NOW = datetime(2026, 11, 21, 12, 0, tzinfo=BELGRADE)
TODAY = NOW.date()


def _is_postgres():
    return connection.vendor == 'postgresql'


class A2eAlarmPositionConfigTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.get(code='kafic')
        cls.org = Organization.objects.create(
            name='A2e Manual Org',
            industry=industry,
            tasks_started_on=TODAY,
        )
        cls.sensor_org = Organization.objects.create(
            name='A2e Sensor Org',
            industry=industry,
            tasks_started_on=TODAY,
        )
        cls.combo_org = Organization.objects.create(
            name='A2e Combo Org',
            industry=industry,
            tasks_started_on=TODAY,
        )
        cls.other = Organization.objects.create(
            name='A2e Other Org',
            industry=industry,
            tasks_started_on=TODAY,
        )
        for org in (cls.org, cls.sensor_org, cls.combo_org, cls.other):
            OrganizationSettings.objects.create(
                organization=org,
                temp_min_c=Decimal('2.0'),
                temp_max_c=Decimal('8.0'),
            )
            seed_default_cold_spots(org)
            assign_organization_tasks(org, on_date=TODAY)
            ensure_occurrences(org, today=TODAY)

        cls.owner = User.objects.create_user(
            username='a2e-owner', password='x',
            organization=cls.org, role=User.Role.OWNER,
        )
        cls.staff = User.objects.create_user(
            username='a2e-staff', password='x',
            organization=cls.org, role=User.Role.STAFF,
        )
        cls.sensor_owner = User.objects.create_user(
            username='a2e-sensor-owner', password='x',
            organization=cls.sensor_org, role=User.Role.OWNER,
        )
        cls.combo_owner = User.objects.create_user(
            username='a2e-combo-owner', password='x',
            organization=cls.combo_org, role=User.Role.OWNER,
        )
        cls.other_owner = User.objects.create_user(
            username='a2e-other-owner', password='x',
            organization=cls.other, role=User.Role.OWNER,
        )
        cls.spot = cls.org.cold_spots.order_by('sort_order', 'pk').first()
        cls.sensor_spot = cls.sensor_org.cold_spots.order_by('pk').first()
        cls.combo_spot = cls.combo_org.cold_spots.order_by('pk').first()
        cls.other_spot = cls.other.cold_spots.order_by('pk').first()

    def _manual_oor(self, org, user, spot, when=NOW, value='9.0'):
        return record_temperature(org, user, spot, value, when=when)

    def _sensor_oor(self, org, owner, spot, when=NOW, prefix='a2e'):
        update_cold_spot_config(
            org, owner, spot,
            alarm_tolerance_minutes=10, recovery_good_readings=2,
            reason='a2e sensor setup', when=when,
        )
        process_observations(org, [
            ObservationInput(
                cold_spot=spot, value=Decimal('12'), measured_at=when,
                external_measurement_id=f'{prefix}-0',
            ),
            ObservationInput(
                cold_spot=spot, value=Decimal('13'),
                measured_at=when + timedelta(minutes=10),
                external_measurement_id=f'{prefix}-10',
            ),
        ])
        return AlarmEpisode.objects.get(
            organization=org, cold_spot=spot, source=AlarmEpisode.Source.SENSOR,
        )

    def test_manual_only_limit_change_without_alarm(self):
        update_cold_spot_config(
            self.org, self.owner, self.spot,
            temp_min_c=Decimal('1.0'), temp_max_c=Decimal('7.0'),
            reason='bez alarma', when=NOW,
        )
        self.spot.refresh_from_db()
        self.assertEqual(self.spot.temp_min_c, Decimal('1.0'))
        self.assertEqual(self.spot.temp_max_c, Decimal('7.0'))
        reading = self._manual_oor(self.org, self.owner, self.spot, value='5.0')
        self.assertTrue(reading.is_within_limits)
        self.assertEqual(reading.min_c, Decimal('1.0'))
        self.assertEqual(reading.max_c, Decimal('7.0'))

    def test_manual_only_limit_change_blocked_with_alarm(self):
        self._manual_oor(self.org, self.owner, self.spot)
        ep = AlarmEpisode.objects.get(organization=self.org, cold_spot=self.spot)
        old_min, old_max = self.spot.temp_min_c, self.spot.temp_max_c
        with self.assertRaises(ValidationError) as ctx:
            update_cold_spot_config(
                self.org, self.owner, self.spot,
                temp_min_c=Decimal('0.0'), temp_max_c=Decimal('4.0'),
                reason='tokom alarma', when=NOW,
            )
        self.assertIn('otvorena alarmna epizoda', str(ctx.exception))
        self.spot.refresh_from_db()
        self.assertEqual(self.spot.temp_min_c, old_min)
        self.assertEqual(self.spot.temp_max_c, old_max)
        ep.refresh_from_db()
        self.assertIsNone(ep.recovered_at)
        self.assertTrue(ep.is_active_alarm)

    def test_sensor_only_limit_and_deactivate_blocked(self):
        ep = self._sensor_oor(self.sensor_org, self.sensor_owner, self.sensor_spot)
        with self.assertRaises(ValidationError):
            update_cold_spot_config(
                self.sensor_org, self.sensor_owner, self.sensor_spot,
                temp_min_c=Decimal('0.0'), temp_max_c=Decimal('5.0'),
                reason='sensor alarm', when=NOW,
            )
        with self.assertRaises(ValidationError) as ctx:
            set_cold_spot_active(
                self.sensor_org, self.sensor_owner, self.sensor_spot,
                is_active=False, reason='uklonjen', when=NOW,
            )
        self.assertIn('Deaktivacija', str(ctx.exception))
        ep.refresh_from_db()
        self.assertTrue(ep.is_active_alarm)
        self.sensor_spot.refresh_from_db()
        self.assertTrue(self.sensor_spot.is_active)

    def test_combo_manual_and_sensor_same_spot_blocks(self):
        self._sensor_oor(
            self.combo_org, self.combo_owner, self.combo_spot, prefix='combo-s',
        )
        self._manual_oor(self.combo_org, self.combo_owner, self.combo_spot, value='9.5')
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.combo_org, cold_spot=self.combo_spot,
                recovered_at__isnull=True,
            ).count(),
            2,
        )
        with self.assertRaises(ValidationError):
            update_cold_spot_config(
                self.combo_org, self.combo_owner, self.combo_spot,
                temp_min_c=Decimal('0.0'), temp_max_c=Decimal('5.0'),
                reason='combo', when=NOW,
            )
        with self.assertRaises(ValidationError):
            set_cold_spot_active(
                self.combo_org, self.combo_owner, self.combo_spot,
                is_active=False, reason='combo off', when=NOW,
            )

    def test_deactivate_without_alarm_ok_preserves_history(self):
        reading = self._manual_oor(self.org, self.owner, self.spot)
        ep = AlarmEpisode.objects.get(organization=self.org, cold_spot=self.spot)
        record_alarm_reaction(self.org, self.owner, ep, 'Premešteno')
        record_temperature(
            self.org, self.owner, self.spot, '5.0',
            when=NOW + timedelta(minutes=20),
        )
        ep.refresh_from_db()
        self.assertIsNotNone(ep.recovered_at)
        reading_id, ep_id = reading.pk, ep.pk
        set_cold_spot_active(
            self.org, self.owner, self.spot,
            is_active=False, reason='Zamenjen uređaj', when=NOW + timedelta(hours=1),
        )
        self.assertTrue(TemperatureReading.objects.filter(pk=reading_id).exists())
        self.assertTrue(AlarmEpisode.objects.filter(pk=ep_id).exists())
        ep.refresh_from_db()
        self.assertTrue(ep.has_reaction)
        self.assertIsNotNone(ep.recovered_at)

    def test_deactivate_with_alarm_does_not_close_ob01_or_episode(self):
        self._manual_oor(self.org, self.owner, self.spot)
        ep = AlarmEpisode.objects.get(organization=self.org)
        action = create_draft_from_alarm_episode(self.org, self.owner, ep)
        with self.assertRaises(ValidationError):
            set_cold_spot_active(
                self.org, self.owner, self.spot,
                is_active=False, reason='pokušaj', when=NOW,
            )
        ep.refresh_from_db()
        action.refresh_from_db()
        self.assertIsNone(ep.recovered_at)
        self.assertEqual(action.status, CorrectiveAction.Status.DRAFT)
        self.assertTrue(self.spot.is_active)

    def test_label_change_allowed_while_alarm_open(self):
        self._manual_oor(self.org, self.owner, self.spot)
        update_cold_spot_config(
            self.org, self.owner, self.spot,
            label='Preimenovana A2e', when=NOW,
        )
        self.spot.refresh_from_db()
        self.assertEqual(self.spot.label, 'Preimenovana A2e')

    def test_t1_evidence_snapshot_preserved_on_limit_change(self):
        for spot in self.org.cold_spots.filter(is_active=True):
            record_temperature(self.org, self.owner, spot, '5.0', when=NOW)
        obl = TemperatureDutyObligation.objects.get(
            organization=self.org, work_date=TODAY, cold_spot=self.spot,
        )
        frozen_min, frozen_max = obl.evidence_min_c, obl.evidence_max_c
        reading = obl.satisfied_reading
        update_cold_spot_config(
            self.org, self.owner, self.spot,
            temp_min_c=Decimal('0.0'), temp_max_c=Decimal('4.0'),
            reason='posle t1', when=NOW + timedelta(minutes=5),
        )
        obl.refresh_from_db()
        reading.refresh_from_db()
        self.assertEqual(obl.evidence_min_c, frozen_min)
        self.assertEqual(obl.evidence_max_c, frozen_max)
        self.assertEqual(reading.min_c, frozen_min)
        self.assertEqual(reading.max_c, frozen_max)

    def test_inactive_sensor_observations_ledger_only(self):
        set_cold_spot_active(
            self.sensor_org, self.sensor_owner, self.sensor_spot,
            is_active=False, reason='privremeno', when=NOW,
        )
        before_eps = AlarmEpisode.objects.filter(organization=self.sensor_org).count()
        process_observations(self.sensor_org, [
            ObservationInput(
                cold_spot=self.sensor_spot, value=Decimal('15'),
                measured_at=NOW + timedelta(minutes=1),
                external_measurement_id='a2e-inactive-1',
            ),
            ObservationInput(
                cold_spot=self.sensor_spot, value=Decimal('16'),
                measured_at=NOW + timedelta(minutes=15),
                external_measurement_id='a2e-inactive-2',
            ),
        ])
        self.assertEqual(
            AlarmEpisode.objects.filter(organization=self.sensor_org).count(),
            before_eps,
        )
        obs = AlarmObservation.objects.filter(
            organization=self.sensor_org,
            external_measurement_id='a2e-inactive-1',
        ).get()
        self.assertFalse(obs.applied)
        self.assertIsNone(obs.episode_id)

    def test_late_sensor_after_deactivate_no_new_episode(self):
        set_cold_spot_active(
            self.sensor_org, self.sensor_owner, self.sensor_spot,
            is_active=False, reason='ugašen', when=NOW,
        )
        late = NOW - timedelta(hours=2)
        process_observations(self.sensor_org, [
            ObservationInput(
                cold_spot=self.sensor_spot, value=Decimal('14'),
                measured_at=late,
                external_measurement_id='a2e-late-off',
            ),
        ])
        self.assertFalse(
            AlarmEpisode.objects.filter(
                organization=self.sensor_org, cold_spot=self.sensor_spot,
            ).exists()
        )
        self.assertTrue(
            AlarmObservation.objects.filter(
                external_measurement_id='a2e-late-off',
            ).exists()
        )

    def test_duplicate_sensor_id_on_inactive_idempotent(self):
        set_cold_spot_active(
            self.sensor_org, self.sensor_owner, self.sensor_spot,
            is_active=False, reason='off', when=NOW,
        )
        payload = [
            ObservationInput(
                cold_spot=self.sensor_spot, value=Decimal('11'),
                measured_at=NOW, external_measurement_id='a2e-dup-off',
            ),
        ]
        process_observations(self.sensor_org, payload)
        process_observations(self.sensor_org, payload)
        self.assertEqual(
            AlarmObservation.objects.filter(
                external_measurement_id='a2e-dup-off',
            ).count(),
            1,
        )

    def test_reactivate_allows_new_operational_alarm(self):
        set_cold_spot_active(
            self.sensor_org, self.sensor_owner, self.sensor_spot,
            is_active=False, reason='off', when=NOW,
        )
        set_cold_spot_active(
            self.sensor_org, self.sensor_owner, self.sensor_spot,
            is_active=True, when=NOW + timedelta(minutes=1),
        )
        ep = self._sensor_oor(
            self.sensor_org, self.sensor_owner, self.sensor_spot,
            when=NOW + timedelta(minutes=5), prefix='a2e-re',
        )
        self.assertTrue(ep.is_active_alarm)

    def test_manual_record_still_rejects_inactive(self):
        set_cold_spot_active(
            self.org, self.owner, self.spot,
            is_active=False, reason='off', when=NOW,
        )
        with self.assertRaises(ValidationError):
            record_temperature(self.org, self.owner, self.spot, '9.0', when=NOW)

    def test_staff_cannot_configure(self):
        with self.assertRaises(PermissionDenied):
            update_cold_spot_config(
                self.org, self.staff, self.spot,
                temp_min_c=Decimal('1.0'), temp_max_c=Decimal('7.0'),
                reason='staff', when=NOW,
            )
        with self.assertRaises(PermissionDenied):
            set_cold_spot_active(
                self.org, self.staff, self.spot,
                is_active=False, reason='staff', when=NOW,
            )

    def test_tenant_isolation(self):
        with self.assertRaises(ValidationError):
            update_cold_spot_config(
                self.other, self.other_owner, self.spot,
                temp_min_c=Decimal('1.0'), temp_max_c=Decimal('7.0'),
                reason='tuđe', when=NOW,
            )
        with self.assertRaises(ValidationError):
            set_cold_spot_active(
                self.other, self.other_owner, self.spot,
                is_active=False, reason='tuđe', when=NOW,
            )

    def test_historical_episode_unchanged_after_limit_change(self):
        self._manual_oor(self.org, self.owner, self.spot)
        ep = AlarmEpisode.objects.get(organization=self.org)
        snap_min, snap_max = ep.snapshot_min_c, ep.snapshot_max_c
        record_alarm_reaction(self.org, self.owner, ep, 'OK')
        record_temperature(
            self.org, self.owner, self.spot, '5.0',
            when=NOW + timedelta(minutes=15),
        )
        ep.refresh_from_db()
        update_cold_spot_config(
            self.org, self.owner, self.spot,
            temp_min_c=Decimal('0.0'), temp_max_c=Decimal('3.0'),
            reason='posle istorije', when=NOW + timedelta(hours=1),
        )
        ep.refresh_from_db()
        self.assertEqual(ep.snapshot_min_c, snap_min)
        self.assertEqual(ep.snapshot_max_c, snap_max)
        self.assertIsNotNone(ep.recovered_at)

    def test_config_event_still_recorded_on_allowed_deactivate(self):
        set_cold_spot_active(
            self.org, self.owner, self.spot,
            is_active=False, reason='Sezona', when=NOW,
        )
        ev = ColdSpotConfigurationEvent.objects.filter(
            cold_spot=self.spot,
            event_type=ColdSpotConfigurationEvent.EventType.DEACTIVATED,
        ).latest('pk')
        self.assertEqual(ev.reason, 'Sezona')
        self.assertEqual(ev.actor_id, self.owner.pk)


@unittest.skipUnless(_is_postgres(), 'A2e concurrency zahteva PostgreSQL')
class A2eAlarmConfigConcurrencyTests(TransactionTestCase):
    def setUp(self):
        industry, _ = Industry.objects.get_or_create(
            code='a2e-conc', defaults={'name': 'A2E Conc'},
        )
        self.org = Organization.objects.create(
            name=f'A2e Conc {timezone.now().timestamp()}',
            industry=industry,
            tasks_started_on=TODAY,
        )
        OrganizationSettings.objects.create(
            organization=self.org,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        self.owner = User.objects.create_user(
            username=f'a2e-c-owner-{self.org.pk}', password='x',
            organization=self.org, role=User.Role.OWNER,
        )
        seed_default_cold_spots(self.org)
        self.spot = self.org.cold_spots.order_by('pk').first()
        update_cold_spot_config(
            self.org, self.owner, self.spot,
            alarm_tolerance_minutes=10, recovery_good_readings=2,
            reason='conc setup', when=NOW,
        )

    def test_alarm_vs_deactivate_serialized(self):
        """Jedan ishod: ili alarm nastane pa deaktivacija padne, ili deaktivacija
        prođe pa observation ostane ledger-only — bez poluotvorenog stanja."""
        errors = []
        barrier = threading.Barrier(2)

        def make_alarm():
            connection.close()
            try:
                barrier.wait(timeout=5)
                process_observations(self.org, [
                    ObservationInput(
                        cold_spot=self.spot, value=Decimal('12'),
                        measured_at=NOW,
                        external_measurement_id=f'a2e-conc-a-{self.org.pk}',
                    ),
                    ObservationInput(
                        cold_spot=self.spot, value=Decimal('13'),
                        measured_at=NOW + timedelta(minutes=10),
                        external_measurement_id=f'a2e-conc-b-{self.org.pk}',
                    ),
                ])
            except Exception as exc:  # noqa: BLE001
                errors.append(('alarm', exc))
            finally:
                connection.close()

        def deactivate():
            connection.close()
            try:
                barrier.wait(timeout=5)
                set_cold_spot_active(
                    self.org, self.owner, self.spot,
                    is_active=False, reason='race', when=NOW,
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(('deact', exc))
            finally:
                connection.close()

        t1 = threading.Thread(target=make_alarm)
        t2 = threading.Thread(target=deactivate)
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)
        self.assertFalse(t1.is_alive() or t2.is_alive())

        self.spot.refresh_from_db()
        open_eps = AlarmEpisode.objects.filter(
            organization=self.org, cold_spot=self.spot, recovered_at__isnull=True,
        )
        if self.spot.is_active:
            # Deaktivacija odbijena zbog alarma (ili alarm posle neuspelih race-a).
            deact_errors = [e for kind, e in errors if kind == 'deact']
            self.assertTrue(deact_errors or open_eps.exists())
            if deact_errors:
                self.assertTrue(any(isinstance(e, ValidationError) for e in deact_errors))
        else:
            # Deaktivacija uspela — nema novih operativnih otvorenih alarma.
            self.assertFalse(open_eps.filter(triggered_at__isnull=False).exists())

    def test_alarm_vs_limit_change_serialized(self):
        errors = []
        barrier = threading.Barrier(2)
        original_max = self.spot.temp_max_c

        def make_alarm():
            connection.close()
            try:
                barrier.wait(timeout=5)
                process_observations(self.org, [
                    ObservationInput(
                        cold_spot=self.spot, value=Decimal('12'),
                        measured_at=NOW + timedelta(minutes=20),
                        external_measurement_id=f'a2e-lim-a-{self.org.pk}',
                    ),
                    ObservationInput(
                        cold_spot=self.spot, value=Decimal('13'),
                        measured_at=NOW + timedelta(minutes=30),
                        external_measurement_id=f'a2e-lim-b-{self.org.pk}',
                    ),
                ])
            except Exception as exc:  # noqa: BLE001
                errors.append(('alarm', exc))
            finally:
                connection.close()

        def change_limits():
            connection.close()
            try:
                barrier.wait(timeout=5)
                update_cold_spot_config(
                    self.org, self.owner, self.spot,
                    temp_min_c=Decimal('0.0'), temp_max_c=Decimal('4.0'),
                    reason='race limits', when=NOW,
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(('limits', exc))
            finally:
                connection.close()

        t1 = threading.Thread(target=make_alarm)
        t2 = threading.Thread(target=change_limits)
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)
        self.assertFalse(t1.is_alive() or t2.is_alive())
        self.spot.refresh_from_db()
        open_eps = AlarmEpisode.objects.filter(
            organization=self.org, cold_spot=self.spot, recovered_at__isnull=True,
            triggered_at__isnull=False,
        ).exists()
        if open_eps:
            # Granice ne smeju biti promenjene dok je alarm otvoren.
            limit_errors = [e for kind, e in errors if kind == 'limits']
            if limit_errors:
                self.assertTrue(any(isinstance(e, ValidationError) for e in limit_errors))
                self.assertEqual(self.spot.temp_max_c, original_max)
        # Inače: granice promenjene pre alarma — alarm koristi nove granice; OK.

    def test_parallel_manual_and_sensor_streams(self):
        errors = []
        barrier = threading.Barrier(2)

        def manual():
            connection.close()
            try:
                barrier.wait(timeout=5)
                record_temperature(
                    self.org, self.owner, self.spot, '9.0',
                    when=NOW + timedelta(hours=1),
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                connection.close()

        def sensor():
            connection.close()
            try:
                barrier.wait(timeout=5)
                process_observations(self.org, [
                    ObservationInput(
                        cold_spot=self.spot, value=Decimal('12'),
                        measured_at=NOW + timedelta(hours=1),
                        external_measurement_id=f'a2e-par-s0-{self.org.pk}',
                    ),
                    ObservationInput(
                        cold_spot=self.spot, value=Decimal('13'),
                        measured_at=NOW + timedelta(hours=1, minutes=10),
                        external_measurement_id=f'a2e-par-s10-{self.org.pk}',
                    ),
                ])
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                connection.close()

        t1 = threading.Thread(target=manual)
        t2 = threading.Thread(target=sensor)
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)
        self.assertEqual(errors, [])
        sources = set(
            AlarmEpisode.objects.filter(
                organization=self.org, cold_spot=self.spot, recovered_at__isnull=True,
            ).values_list('source', flat=True)
        )
        self.assertEqual(
            sources,
            {AlarmEpisode.Source.MANUAL, AlarmEpisode.Source.SENSOR},
        )
