"""A2c: UI veza AlarmEpisode ↔ OB-01."""

from __future__ import annotations

import threading
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db import connection
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse

from accounts.models import User
from ops.alarm_episodes import ObservationInput, process_observations
from ops.corrective_actions import (
    create_draft_from_alarm_episode,
    create_draft_manual,
    execute_corrective_action,
    open_corrective_action,
    verify_corrective_action,
)
from ops.models import AlarmEpisode, CorrectiveAction, CorrectiveActionEvent
from ops.temperatures import seed_default_cold_spots, record_temperature, update_cold_spot_config
from organizations.models import Industry, Organization, OrganizationSettings

BELGRADE = ZoneInfo('Europe/Belgrade')
NOW = datetime(2026, 11, 21, 10, 0, tzinfo=BELGRADE)


def _is_postgres() -> bool:
    return connection.vendor == 'postgresql'


class A2cAlarmOb01LinkTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.get(code='kafic')
        cls.org = Organization.objects.create(name='A2c Link Org', industry=industry)
        cls.other = Organization.objects.create(name='A2c Other', industry=industry)
        for org in (cls.org, cls.other):
            OrganizationSettings.objects.create(
                organization=org,
                temp_min_c=Decimal('2.0'),
                temp_max_c=Decimal('8.0'),
            )
        cls.staff = User.objects.create_user(
            username='a2c-staff', password='x',
            organization=cls.org, role=User.Role.STAFF,
        )
        cls.owner = User.objects.create_user(
            username='a2c-owner', password='x',
            organization=cls.org, role=User.Role.OWNER,
        )
        cls.other_staff = User.objects.create_user(
            username='a2c-other', password='x',
            organization=cls.other, role=User.Role.STAFF,
        )
        cls.admin = User.objects.create_user(
            username='a2c-admin', password='x',
            organization=None, role=User.Role.PLATFORM_ADMIN,
        )
        seed_default_cold_spots(cls.org)
        seed_default_cold_spots(cls.other)
        cls.spot = cls.org.cold_spots.order_by('sort_order', 'pk').first()
        cls.other_spot = cls.other.cold_spots.order_by('pk').first()

    def setUp(self):
        self.client.force_login(self.staff)

    def _manual_episode(self):
        record_temperature(self.org, self.staff, self.spot, '9.0', when=NOW)
        return AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.MANUAL,
        )

    def _sensor_episode(self):
        update_cold_spot_config(
            self.org, self.owner, self.spot,
            alarm_tolerance_minutes=10, recovery_good_readings=2,
            reason='a2c',
        )
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot, value=Decimal('12'), measured_at=NOW,
                external_measurement_id='a2c-s0',
            ),
            ObservationInput(
                cold_spot=self.spot, value=Decimal('13'),
                measured_at=NOW + timedelta(minutes=10),
                external_measurement_id='a2c-s10',
            ),
        ])
        return AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.SENSOR,
        )

    def test_get_detail_hides_ob01_cta_for_operator(self):
        ep = self._manual_episode()
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertNotContains(detail, 'Kreiraj korektivnu meru (OB-01)')
        self.assertNotContains(detail, reverse('alarm_episode_create_corrective', args=[ep.pk]))
        self.assertFalse(detail.context['can_create_corrective'])
        self.assertIsNone(detail.context['active_corrective'])
        self.assertContains(detail, 'Jedina obavezna ljudska akcija')

    def test_get_create_url_does_not_create(self):
        ep = self._manual_episode()
        before = CorrectiveAction.objects.count()
        response = self.client.get(reverse('alarm_episode_create_corrective', args=[ep.pk]))
        self.assertEqual(response.status_code, 405)
        self.assertEqual(CorrectiveAction.objects.count(), before)

    def test_create_from_manual_alarm(self):
        ep = self._manual_episode()
        response = self.client.post(reverse('alarm_episode_create_corrective', args=[ep.pk]))
        self.assertEqual(response.status_code, 302)
        action = CorrectiveAction.objects.get(alarm_episode=ep)
        self.assertEqual(action.source_type, CorrectiveAction.SourceType.ALARM_EPISODE)
        self.assertEqual(action.status, CorrectiveAction.Status.DRAFT)
        self.assertEqual(action.created_by_id, self.staff.pk)
        self.assertIn(str(self.spot), action.nonconformity_description)
        self.assertIn('Ručno OB-10', action.nonconformity_description)
        self.assertIn('granice', action.nonconformity_description)
        self.assertEqual(action.planned_action, '')
        self.assertIsNone(action.responsible_user_id)
        self.assertEqual(response.url, reverse('corrective_detail', args=[action.pk]))
        ep.refresh_from_db()
        self.assertIsNone(ep.recovered_at)
        self.assertFalse(ep.has_reaction)

    def test_create_from_sensor_alarm(self):
        ep = self._sensor_episode()
        response = self.client.post(reverse('alarm_episode_create_corrective', args=[ep.pk]))
        self.assertEqual(response.status_code, 302)
        action = CorrectiveAction.objects.get(alarm_episode=ep)
        self.assertIn('Automatski senzor', action.nonconformity_description)
        self.assertEqual(action.alarm_episode_id, ep.pk)

    def test_duplicate_active_redirects_to_existing(self):
        ep = self._manual_episode()
        first = create_draft_from_alarm_episode(self.org, self.staff, ep)
        response = self.client.post(reverse('alarm_episode_create_corrective', args=[ep.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse('corrective_detail', args=[first.pk]))
        self.assertEqual(
            CorrectiveAction.objects.filter(alarm_episode=ep).count(),
            1,
        )

    def test_detail_hides_existing_active_measure(self):
        ep = self._manual_episode()
        action = create_draft_from_alarm_episode(self.org, self.staff, ep)
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertNotContains(detail, 'Otvori OB-01')
        self.assertNotContains(detail, reverse('corrective_detail', args=[action.pk]))
        self.assertNotContains(detail, 'Kreiraj korektivnu meru (OB-01)')
        self.assertFalse(detail.context['can_create_corrective'])
        # OB-01 i dalje postoji van alarmnog UI-ja
        self.assertEqual(
            self.client.get(reverse('corrective_detail', args=[action.pk])).status_code,
            200,
        )

    def test_corrective_detail_links_back_to_alarm(self):
        ep = self._manual_episode()
        action = create_draft_from_alarm_episode(self.org, self.staff, ep)
        page = self.client.get(reverse('corrective_detail', args=[action.pk]))
        self.assertContains(page, reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertContains(page, 'Izvorni alarm')

    def test_ob01_does_not_recover_or_react_alarm(self):
        ep = self._manual_episode()
        action = create_draft_from_alarm_episode(self.org, self.staff, ep)
        opened = open_corrective_action(
            self.org, self.staff, action,
            food_impact_assessment='Rizik',
            planned_action='Mere',
            responsible_user=self.staff,
            due_at=NOW + timedelta(days=1),
        )
        executed = execute_corrective_action(
            self.org, self.staff, opened, execution_note='Urađeno',
        )
        verify_corrective_action(
            self.org, self.owner, executed, passed=True, note='OK',
        )
        ep.refresh_from_db()
        self.assertIsNone(ep.recovered_at)
        self.assertFalse(ep.has_reaction)
        self.assertTrue(ep.is_active_alarm)

    def test_normalization_does_not_close_ob01(self):
        ep = self._manual_episode()
        action = create_draft_from_alarm_episode(self.org, self.staff, ep)
        record_temperature(
            self.org, self.staff, self.spot, '5.0', when=NOW + timedelta(minutes=20),
        )
        ep.refresh_from_db()
        action.refresh_from_db()
        self.assertIsNotNone(ep.recovered_at)
        self.assertEqual(action.status, CorrectiveAction.Status.DRAFT)

    def test_tenant_isolation(self):
        ep = self._manual_episode()
        self.client.force_login(self.other_staff)
        self.assertEqual(
            self.client.get(reverse('alarm_episode_detail', args=[ep.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                reverse('alarm_episode_create_corrective', args=[ep.pk]),
            ).status_code,
            404,
        )

    def test_csrf_required(self):
        ep = self._manual_episode()
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.staff)
        response = csrf.post(reverse('alarm_episode_create_corrective', args=[ep.pk]))
        self.assertEqual(response.status_code, 403)
        self.assertFalse(
            CorrectiveAction.objects.filter(alarm_episode=ep).exists()
        )

    def test_manual_create_workflow_preserved(self):
        response = self.client.get(reverse('corrective_create'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Ručni nacrt OB-01')
        posted = self.client.post(reverse('corrective_create'), {
            'nonconformity_description': 'Ručni problem',
        })
        self.assertEqual(posted.status_code, 302)
        action = CorrectiveAction.objects.get(source_type=CorrectiveAction.SourceType.MANUAL)
        self.assertIsNone(action.alarm_episode_id)

    def test_platform_admin_can_create_with_tenant(self):
        ep = self._manual_episode()
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse('alarm_episode_create_corrective', args=[ep.pk])
            + f'?objekat={self.org.pk}',
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            CorrectiveAction.objects.filter(
                organization=self.org, alarm_episode=ep,
            ).exists()
        )

    def test_closed_measure_listed_and_new_active_allowed(self):
        """Zatvorena mera ostaje u istoriji; nova aktivna nije u ovom testu (bez re-open policy)."""
        ep = self._manual_episode()
        draft = create_draft_from_alarm_episode(self.org, self.staff, ep)
        opened = open_corrective_action(
            self.org, self.staff, draft,
            food_impact_assessment='Rizik',
            planned_action='Mere',
            responsible_user=self.staff,
            due_at=NOW + timedelta(days=1),
        )
        executed = execute_corrective_action(
            self.org, self.staff, opened, execution_note='Urađeno',
        )
        closed = verify_corrective_action(
            self.org, self.owner, executed, passed=True, note='OK',
        )
        self.assertEqual(closed.status, CorrectiveAction.Status.CLOSED)
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertNotContains(detail, closed.number)
        self.assertNotContains(detail, 'Kreiraj korektivnu meru (OB-01)')
        self.assertFalse(detail.context['can_create_corrective'])


@unittest.skipUnless(_is_postgres(), 'A2c concurrency zahteva PostgreSQL')
class A2cAlarmOb01ConcurrencyTests(TransactionTestCase):
    def setUp(self):
        industry, _ = Industry.objects.get_or_create(
            code='a2c-conc', defaults={'name': 'A2C Conc'},
        )
        self.org = Organization.objects.create(name='A2c Conc Org', industry=industry)
        OrganizationSettings.objects.create(
            organization=self.org,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        self.staff = User.objects.create_user(
            username=f'a2c-c-staff-{self.org.pk}', password='x',
            organization=self.org, role=User.Role.STAFF,
        )
        self.owner = User.objects.create_user(
            username=f'a2c-c-owner-{self.org.pk}', password='x',
            organization=self.org, role=User.Role.OWNER,
        )
        seed_default_cold_spots(self.org)
        self.spot = self.org.cold_spots.order_by('pk').first()
        record_temperature(self.org, self.staff, self.spot, '9.0', when=NOW)
        self.ep = AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.MANUAL,
        )

    def test_parallel_create_from_same_alarm_single_active(self):
        errors = []
        barrier = threading.Barrier(2)
        results = []

        def worker(user):
            connection.close()
            try:
                barrier.wait(timeout=5)
                action = create_draft_from_alarm_episode(self.org, user, self.ep)
                results.append(action.pk)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                connection.close()

        t1 = threading.Thread(target=worker, args=(self.staff,))
        t2 = threading.Thread(target=worker, args=(self.owner,))
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)
        self.assertFalse(t1.is_alive() or t2.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(set(results)), 1)
        self.assertEqual(
            CorrectiveAction.objects.filter(
                alarm_episode=self.ep,
                status__in=CorrectiveAction.ACTIVE_STATUSES,
            ).count(),
            1,
        )
        self.assertEqual(
            CorrectiveActionEvent.objects.filter(
                corrective_action_id=results[0],
                event_type=CorrectiveActionEvent.EventType.CREATED,
            ).count(),
            1,
        )
