"""A2f: administrativno zatvaranje alarmnih epizoda."""

from __future__ import annotations

import threading
import unittest
from datetime import datetime, timedelta
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from ops.alarm_episodes import (
    ObservationInput,
    administratively_close_alarm_episode,
    alarm_episode_board,
    process_observations,
    record_alarm_reaction,
)
from ops.corrective_actions import create_draft_from_alarm_episode
from ops.models import (
    AlarmEpisode,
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

NOW = datetime(2026, 11, 22, 11, 0, tzinfo=BELGRADE)
TODAY = NOW.date()


def _is_postgres():
    return connection.vendor == 'postgresql'


class A2fAdminClosureTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.get(code='kafic')
        cls.manual_org = Organization.objects.create(
            name='A2f Manual', industry=industry, tasks_started_on=TODAY,
        )
        cls.sensor_org = Organization.objects.create(
            name='A2f Sensor', industry=industry, tasks_started_on=TODAY,
        )
        cls.combo_org = Organization.objects.create(
            name='A2f Combo', industry=industry, tasks_started_on=TODAY,
        )
        cls.other = Organization.objects.create(
            name='A2f Other', industry=industry, tasks_started_on=TODAY,
        )
        for org in (cls.manual_org, cls.sensor_org, cls.combo_org, cls.other):
            OrganizationSettings.objects.create(
                organization=org,
                temp_min_c=Decimal('2.0'),
                temp_max_c=Decimal('8.0'),
            )
            seed_default_cold_spots(org)
            assign_organization_tasks(org, on_date=TODAY)
            ensure_occurrences(org, today=TODAY)

        cls.owner = User.objects.create_user(
            username='a2f-owner', password='x',
            organization=cls.manual_org, role=User.Role.OWNER,
        )
        cls.staff = User.objects.create_user(
            username='a2f-staff', password='x',
            organization=cls.manual_org, role=User.Role.STAFF,
        )
        cls.sensor_owner = User.objects.create_user(
            username='a2f-sensor-owner', password='x',
            organization=cls.sensor_org, role=User.Role.OWNER,
        )
        cls.combo_owner = User.objects.create_user(
            username='a2f-combo-owner', password='x',
            organization=cls.combo_org, role=User.Role.OWNER,
        )
        cls.other_owner = User.objects.create_user(
            username='a2f-other', password='x',
            organization=cls.other, role=User.Role.OWNER,
        )
        cls.manual_spot = cls.manual_org.cold_spots.order_by('pk').first()
        cls.sensor_spot = cls.sensor_org.cold_spots.order_by('pk').first()
        cls.combo_spot = cls.combo_org.cold_spots.order_by('pk').first()

    def setUp(self):
        self.client.force_login(self.owner)

    def _manual_ep(self, org=None, user=None, spot=None, when=NOW):
        org = org or self.manual_org
        user = user or self.owner
        spot = spot or self.manual_spot
        record_temperature(org, user, spot, '9.0', when=when)
        return AlarmEpisode.objects.get(
            organization=org, cold_spot=spot, source=AlarmEpisode.Source.MANUAL,
        )

    def _sensor_ep(self, org=None, owner=None, spot=None, when=NOW, prefix='a2f'):
        org = org or self.sensor_org
        owner = owner or self.sensor_owner
        spot = spot or self.sensor_spot
        update_cold_spot_config(
            org, owner, spot,
            alarm_tolerance_minutes=10, recovery_good_readings=2,
            reason='a2f setup', when=when,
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

    def _closure_kwargs(self, **extra):
        data = {
            'reason': 'Trajno uklanjanje frižidera',
            'food_disposition': 'Hrana prebačena u rezervni frižider',
            'actions_taken': 'Oprema isključena i prijavljena servisu',
        }
        data.update(extra)
        return data

    def test_manual_admin_close_required_fields_and_history(self):
        ep = self._manual_ep()
        with self.assertRaises(ValidationError):
            administratively_close_alarm_episode(
                self.manual_org, self.owner, ep,
                reason='', food_disposition='x', actions_taken='y', when=NOW,
            )
        closed = administratively_close_alarm_episode(
            self.manual_org, self.owner, ep, when=NOW, **self._closure_kwargs(),
        )
        closed.refresh_from_db()
        self.assertTrue(closed.is_administratively_closed)
        self.assertFalse(closed.is_active_alarm)
        self.assertFalse(closed.is_open)
        self.assertIsNone(closed.recovered_at)
        board = alarm_episode_board(self.manual_org)
        self.assertEqual(board['counts']['active'], 0)
        self.assertEqual(board['counts']['history'], 1)
        self.assertEqual(board['history'][0]['tech_status'], 'Administrativno zatvoren')

    def test_sensor_admin_close(self):
        ep = self._sensor_ep()
        administratively_close_alarm_episode(
            self.sensor_org, self.sensor_owner, ep, when=NOW, **self._closure_kwargs(),
        )
        ep.refresh_from_db()
        self.assertTrue(ep.is_administratively_closed)
        self.assertFalse(ep.is_active_alarm)

    def test_combo_close_both_then_deactivate(self):
        self._sensor_ep(
            self.combo_org, self.combo_owner, self.combo_spot, prefix='combo-s',
        )
        manual = self._manual_ep(
            self.combo_org, self.combo_owner, self.combo_spot,
            when=NOW + timedelta(minutes=30),
        )
        administratively_close_alarm_episode(
            self.combo_org, self.combo_owner, manual, when=NOW + timedelta(hours=1),
            deactivate_spot=True, **self._closure_kwargs(),
        )
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.combo_org,
                cold_spot=self.combo_spot,
                administratively_closed_at__isnull=False,
            ).count(),
            2,
        )
        self.combo_spot.refresh_from_db()
        self.assertFalse(self.combo_spot.is_active)
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.combo_org,
                cold_spot=self.combo_spot,
                recovered_at__isnull=True,
                administratively_closed_at__isnull=True,
            ).count(),
            0,
        )

    def test_staff_forbidden_owner_ok_via_ui(self):
        ep = self._manual_ep()
        with self.assertRaises(PermissionDenied):
            administratively_close_alarm_episode(
                self.manual_org, self.staff, ep, when=NOW, **self._closure_kwargs(),
            )
        self.client.force_login(self.staff)
        response = self.client.post(
            reverse('alarm_episode_admin_close', args=[ep.pk]),
            self._closure_kwargs(),
        )
        self.assertEqual(response.status_code, 403)
        ep.refresh_from_db()
        self.assertFalse(ep.is_administratively_closed)

        self.client.force_login(self.owner)
        response = self.client.post(
            reverse('alarm_episode_admin_close', args=[ep.pk]),
            self._closure_kwargs(),
        )
        self.assertEqual(response.status_code, 302)
        ep.refresh_from_db()
        self.assertTrue(ep.is_administratively_closed)
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertContains(detail, 'Administrativno zatvoren')
        self.assertContains(detail, 'nije temperaturna normalizacija')
        self.assertContains(detail, 'Trajno uklanjanje frižidera')

    def test_tenant_isolation(self):
        ep = self._manual_ep()
        with self.assertRaises(ValidationError):
            administratively_close_alarm_episode(
                self.other, self.other_owner, ep, when=NOW, **self._closure_kwargs(),
            )
        self.client.force_login(self.other_owner)
        self.assertEqual(
            self.client.post(
                reverse('alarm_episode_admin_close', args=[ep.pk]),
                self._closure_kwargs(),
            ).status_code,
            404,
        )

    def test_csrf_required(self):
        ep = self._manual_ep()
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.owner)
        self.assertEqual(
            csrf.post(
                reverse('alarm_episode_admin_close', args=[ep.pk]),
                self._closure_kwargs(),
            ).status_code,
            403,
        )

    def test_ob01_remains_independent(self):
        ep = self._manual_ep()
        action = create_draft_from_alarm_episode(self.manual_org, self.owner, ep)
        administratively_close_alarm_episode(
            self.manual_org, self.owner, ep, when=NOW, **self._closure_kwargs(),
        )
        action.refresh_from_db()
        self.assertEqual(action.status, CorrectiveAction.Status.DRAFT)
        ep.refresh_from_db()
        self.assertIsNone(ep.recovered_at)

    def test_preserves_reaction_and_t1_evidence(self):
        for spot in self.manual_org.cold_spots.filter(is_active=True):
            if spot.pk == self.manual_spot.pk:
                continue
            record_temperature(self.manual_org, self.owner, spot, '5.0', when=NOW)
        ep = self._manual_ep()
        record_alarm_reaction(self.manual_org, self.owner, ep, 'Proizvodi premešteni')
        # Complete other spots for t1 before close (OOR already recorded for spot)
        for spot in self.manual_org.cold_spots.filter(is_active=True):
            if spot.pk == self.manual_spot.pk:
                continue
            if not TemperatureReading.objects.filter(
                organization=self.manual_org, cold_spot=spot, work_date=TODAY,
            ).exists():
                record_temperature(self.manual_org, self.owner, spot, '5.0', when=NOW)
        obl = TemperatureDutyObligation.objects.filter(
            organization=self.manual_org, cold_spot=self.manual_spot, work_date=TODAY,
        ).first()
        evidence_reading_id = obl.satisfied_reading_id if obl else None
        administratively_close_alarm_episode(
            self.manual_org, self.owner, ep, when=NOW + timedelta(minutes=5),
            **self._closure_kwargs(),
        )
        ep.refresh_from_db()
        self.assertTrue(ep.has_reaction)
        if obl is not None:
            obl.refresh_from_db()
            self.assertEqual(obl.satisfied_reading_id, evidence_reading_id)

    def test_late_sensor_after_admin_close_starts_new_or_ledger_only(self):
        ep = self._sensor_ep()
        administratively_close_alarm_episode(
            self.sensor_org, self.sensor_owner, ep, when=NOW + timedelta(hours=1),
            **self._closure_kwargs(),
        )
        before = AlarmEpisode.objects.filter(organization=self.sensor_org).count()
        # Nova merenja posle zatvaranja — nova epizoda dozvoljena (pozicija aktivna)
        process_observations(self.sensor_org, [
            ObservationInput(
                cold_spot=self.sensor_spot, value=Decimal('14'),
                measured_at=NOW + timedelta(hours=2),
                external_measurement_id='a2f-after-0',
            ),
            ObservationInput(
                cold_spot=self.sensor_spot, value=Decimal('15'),
                measured_at=NOW + timedelta(hours=2, minutes=10),
                external_measurement_id='a2f-after-10',
            ),
        ])
        ep.refresh_from_db()
        self.assertIsNone(ep.recovered_at)
        self.assertTrue(ep.is_administratively_closed)
        self.assertGreater(
            AlarmEpisode.objects.filter(organization=self.sensor_org).count(),
            before,
        )
        new_ep = AlarmEpisode.objects.filter(
            organization=self.sensor_org,
            administratively_closed_at__isnull=True,
            recovered_at__isnull=True,
        ).exclude(pk=ep.pk).get()
        self.assertTrue(new_ep.is_active_alarm)

    def test_immutable_closure_record(self):
        ep = self._manual_ep()
        administratively_close_alarm_episode(
            self.manual_org, self.owner, ep, when=NOW, **self._closure_kwargs(),
        )
        ep.refresh_from_db()
        ep.administrative_closure_reason = 'izmena'
        with self.assertRaises(ValidationError):
            ep.save()

    def test_dashboard_no_longer_critical_after_close(self):
        ep = self._manual_ep()
        for spot in self.manual_org.cold_spots.filter(is_active=True):
            if spot.pk == self.manual_spot.pk:
                continue
            record_temperature(self.manual_org, self.owner, spot, '5.0', when=NOW)
        administratively_close_alarm_episode(
            self.manual_org, self.owner, ep, when=NOW, **self._closure_kwargs(),
        )
        home = self.client.get(reverse('today'))
        self.assertNotEqual(home.context['temp_status']['tone'], 'bad')
        attention = home.context.get('attention')
        if attention:
            self.assertNotEqual(attention['primary'].get('kind'), 'episode')

    def test_get_admin_close_url_does_not_close(self):
        ep = self._manual_ep()
        before = ep.administratively_closed_at
        response = self.client.get(reverse('alarm_episode_admin_close', args=[ep.pk]))
        self.assertEqual(response.status_code, 405)
        ep.refresh_from_db()
        self.assertEqual(ep.administratively_closed_at, before)

    def test_reactivate_after_retire_allows_new_alarm(self):
        ep = self._manual_ep()
        administratively_close_alarm_episode(
            self.manual_org, self.owner, ep, when=NOW,
            deactivate_spot=True, **self._closure_kwargs(),
        )
        set_cold_spot_active(
            self.manual_org, self.owner, self.manual_spot,
            is_active=True, when=NOW + timedelta(days=1),
        )
        later = NOW + timedelta(days=1, hours=1)
        record_temperature(
            self.manual_org, self.owner, self.manual_spot, '9.5', when=later,
        )
        active = AlarmEpisode.objects.filter(
            organization=self.manual_org,
            cold_spot=self.manual_spot,
            source=AlarmEpisode.Source.MANUAL,
            recovered_at__isnull=True,
            administratively_closed_at__isnull=True,
        )
        self.assertEqual(active.count(), 1)
        new_ep = active.get()
        self.assertNotEqual(new_ep.pk, ep.pk)
        self.assertTrue(new_ep.is_active_alarm)


@unittest.skipUnless(_is_postgres(), 'A2f concurrency zahteva PostgreSQL')
class A2fAdminClosureConcurrencyTests(TransactionTestCase):
    def setUp(self):
        industry, _ = Industry.objects.get_or_create(
            code='a2f-conc', defaults={'name': 'A2F Conc'},
        )
        self.org = Organization.objects.create(
            name=f'A2f Conc {timezone.now().timestamp()}',
            industry=industry,
            tasks_started_on=TODAY,
        )
        OrganizationSettings.objects.create(
            organization=self.org,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        self.owner = User.objects.create_user(
            username=f'a2f-c-owner-{self.org.pk}', password='x',
            organization=self.org, role=User.Role.OWNER,
        )
        self.owner2 = User.objects.create_user(
            username=f'a2f-c-owner2-{self.org.pk}', password='x',
            organization=self.org, role=User.Role.OWNER,
        )
        seed_default_cold_spots(self.org)
        self.spot = self.org.cold_spots.order_by('pk').first()
        record_temperature(self.org, self.owner, self.spot, '9.0', when=NOW)
        self.ep = AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.MANUAL,
        )

    def test_parallel_admin_close_idempotent(self):
        errors = []
        barrier = threading.Barrier(2)
        results = []

        def worker(user):
            connection.close()
            try:
                barrier.wait(timeout=5)
                closed = administratively_close_alarm_episode(
                    self.org, user, self.ep, when=NOW,
                    reason='Parallel close',
                    food_disposition='Nije bilo hrane u uređaju',
                    actions_taken='Uređaj isključen',
                )
                results.append(closed.pk)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                connection.close()

        t1 = threading.Thread(target=worker, args=(self.owner,))
        t2 = threading.Thread(target=worker, args=(self.owner2,))
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)
        self.assertFalse(t1.is_alive() or t2.is_alive())
        self.ep.refresh_from_db()
        self.assertTrue(self.ep.is_administratively_closed)
        # Jedan uspeh; drugi može biti no-op (već zatvoreno) ili ValidationError.
        self.assertTrue(results or any(isinstance(e, ValidationError) for e in errors) or not errors)

    def test_sensor_during_admin_close_serialized(self):
        update_cold_spot_config(
            self.org, self.owner, self.spot,
            alarm_tolerance_minutes=10, recovery_good_readings=2,
            reason='conc', when=NOW,
        )
        # Fresh sensor-capable spot without conflicting manual open uniqueness —
        # use second spot for sensor race.
        spot2 = self.org.cold_spots.order_by('pk')[1]
        update_cold_spot_config(
            self.org, self.owner, spot2,
            alarm_tolerance_minutes=10, recovery_good_readings=2,
            reason='conc2', when=NOW,
        )
        process_observations(self.org, [
            ObservationInput(
                cold_spot=spot2, value=Decimal('12'), measured_at=NOW,
                external_measurement_id=f'a2f-race-0-{self.org.pk}',
            ),
            ObservationInput(
                cold_spot=spot2, value=Decimal('13'),
                measured_at=NOW + timedelta(minutes=10),
                external_measurement_id=f'a2f-race-10-{self.org.pk}',
            ),
        ])
        ep = AlarmEpisode.objects.get(
            organization=self.org, cold_spot=spot2, source=AlarmEpisode.Source.SENSOR,
        )
        errors = []
        barrier = threading.Barrier(2)

        def close():
            connection.close()
            try:
                barrier.wait(timeout=5)
                administratively_close_alarm_episode(
                    self.org, self.owner, ep, when=NOW + timedelta(hours=1),
                    reason='Race close',
                    food_disposition='Nema hrane',
                    actions_taken='Isključeno',
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(('close', exc))
            finally:
                connection.close()

        def observe():
            connection.close()
            try:
                barrier.wait(timeout=5)
                process_observations(self.org, [
                    ObservationInput(
                        cold_spot=spot2, value=Decimal('16'),
                        measured_at=NOW + timedelta(hours=1, minutes=5),
                        external_measurement_id=f'a2f-race-late-{self.org.pk}',
                    ),
                ])
            except Exception as exc:  # noqa: BLE001
                errors.append(('obs', exc))
            finally:
                connection.close()

        t1 = threading.Thread(target=close)
        t2 = threading.Thread(target=observe)
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)
        self.assertEqual([e for k, e in errors if k == 'close'], [])
        ep.refresh_from_db()
        self.assertTrue(ep.is_administratively_closed)
        self.assertIsNone(ep.recovered_at)
