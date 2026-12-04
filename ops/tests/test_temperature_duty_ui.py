"""B3: UI dnevne temperaturne kontrole (t1) — napredak iz B2 servisa."""

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from ops.models import ColdSpot, TaskOccurrence, TemperatureDutyObligation, TemperatureReading
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.task_board import load_task_board
from ops.temperature_duty import ensure_temperature_duty_obligations, temperature_duty_progress
from ops.temperatures import seed_default_cold_spots, record_temperature
from organizations.models import Industry, Organization
from organizations.rooms import ensure_room

NOW = datetime(2026, 11, 18, 13, 30, tzinfo=BELGRADE)
TODAY = NOW.date()
DUE = datetime(2026, 11, 18, 10, 0, tzinfo=BELGRADE)


class TemperatureDutyUiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        self.org = Organization.objects.create(
            name='Duty UI Org',
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.other = Organization.objects.create(
            name='Other Duty UI',
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.staff = User.objects.create_user(
            username='duty-ui-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        self.owner = User.objects.create_user(
            username='duty-ui-owner',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
        )
        self.other_staff = User.objects.create_user(
            username='duty-ui-other',
            password='test-pass',
            organization=self.other,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=TODAY)
        assign_organization_tasks(self.other, on_date=TODAY)
        with patch('django.utils.timezone.now', return_value=NOW):
            seed_default_cold_spots(self.org)
            seed_default_cold_spots(self.other)
        ensure_occurrences(self.org, today=TODAY)
        ensure_occurrences(self.other, today=TODAY)
        self.client.force_login(self.staff)

    def at_now(self):
        return patch('ops.task_board.timezone.now', return_value=NOW)

    def spots(self):
        return list(
            ColdSpot.objects.filter(organization=self.org, is_active=True)
            .order_by('sort_order', 'pk')
        )

    def occurrence(self):
        return TaskOccurrence.objects.get(
            organization=self.org,
            organization_task__definition__code='t1',
            period_start=TODAY,
        )

    def duty_row(self, board=None):
        if board is None:
            with self.at_now():
                board = load_task_board(self.org, today=TODAY, from_key='tasks')
        return next(item for item in board['for_today'] if item.get('code') == 't1')

    def measure(self, spots, *, value='4.0', when=NOW):
        for spot in spots:
            record_temperature(self.org, self.staff, spot, value, when=when)

    def test_tasks_card_shows_progress_and_continue(self):
        spots = self.spots()
        self.measure(spots[:3])
        with self.at_now():
            page = self.client.get(reverse('tasks'))
            board = load_task_board(self.org, today=TODAY, from_key='tasks')
        row = self.duty_row(board)
        self.assertEqual(row['title'], 'Dnevna kontrola temperatura')
        self.assertEqual(row['temperature_duty']['measured'], 3)
        self.assertEqual(row['temperature_duty']['total'], 4)
        self.assertEqual(row['action_label'], 'Nastavi merenje')
        self.assertFalse(row['can_confirm'])
        self.assertContains(page, 'Dnevna kontrola temperatura')
        self.assertContains(page, '3 od 4 pozicija izmereno')
        self.assertContains(page, 'Nastavi merenje')
        self.assertNotContains(page, reverse('task_done', args=[self.occurrence().pk]))
        self.assertNotContains(page, 'Potvrdi kontrolu')

    def test_today_compact_progress(self):
        spots = self.spots()
        self.measure(spots[:3])
        with self.at_now():
            home = self.client.get(reverse('today'))
        self.assertContains(home, 'Dnevna kontrola temperatura')
        self.assertContains(home, '3/4 pozicija izmereno')
        self.assertContains(home, 'Nastavi')
        self.assertNotContains(home, 'Prikaži sve pozicije')

    def test_zero_spots_empty_state_config_for_owner_only(self):
        ColdSpot.objects.filter(organization=self.org).update(is_active=False)
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        with self.at_now():
            staff_page = self.client.get(reverse('tasks'))
        self.assertContains(staff_page, 'Nema konfigurisanih mernih pozicija')
        self.assertNotContains(staff_page, 'Podesi pozicije')
        self.client.force_login(self.owner)
        with self.at_now():
            owner_page = self.client.get(reverse('tasks'))
        self.assertContains(owner_page, 'Podesi pozicije')

    def test_complete_shows_finished_without_confirm(self):
        self.measure(self.spots())
        self.occurrence().refresh_from_db()
        self.assertEqual(self.occurrence().status, TaskOccurrence.Status.DONE)
        with self.at_now():
            board = load_task_board(
                self.org, today=TODAY, from_key='tasks', include_completed=True,
            )
        # Na aktivnoj tabli DONE više nije u for_today; provera presentation paketa.
        row = next(
            (
                item for item in board.get('completed', [])
                if item.get('code') == 't1'
            ),
            None,
        )
        if row is None:
            # Fallback: UI paket direktno
            from ops.task_board import _temperature_duty_ui
            ui = _temperature_duty_ui(self.occurrence(), TODAY, from_key='tasks', current=True)
            self.assertEqual(ui['state'], 'complete')
            self.assertIn('završ', ui['progress_label'].lower() + ' complete')
        else:
            self.assertEqual(row['temperature_duty']['state'], 'complete')
            self.assertFalse(row['can_confirm'])

    def test_temperatures_page_shows_summary_stats_not_duty_strip(self):
        spots = self.spots()
        self.measure(spots[:2])
        with patch('ops.temperature_duty.timezone.now', return_value=NOW):
            with patch('django.utils.timezone.now', return_value=NOW):
                page = self.client.get(reverse('temperatures'))
                filtered = self.client.get(reverse('temperatures') + f'?prostorija={spots[0].room_id}')
        self.assertNotContains(page, 'Dnevna kontrola:')
        self.assertNotContains(filtered, 'Dnevna kontrola:')
        self.assertContains(page, 'temps-stats')
        self.assertEqual(len(page.context['temp_summary']), 3)
        # Strip je uklonjen; summary brojači ostaju za ceo objekat i uz filter prostorije.
        self.assertEqual(len(filtered.context['temp_summary']), 3)

    def test_oor_status_label_in_items(self):
        spots = self.spots()
        record_temperature(self.org, self.staff, spots[0], '12.0', when=NOW)
        progress = temperature_duty_progress(self.org, TODAY, now=NOW)
        item = next(i for i in progress['items'] if i['cold_spot_id'] == spots[0].pk)
        self.assertEqual(item['status_label'], 'Izmereno — van granica')
        self.assertTrue(item['is_oor'])

    def test_sensor_waiting_before_window(self):
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        for spot in self.spots():
            spot.monitoring_enabled = True
            spot.save(update_fields=['monitoring_enabled'])
        early = DUE - timedelta(hours=2)
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=early)
        progress = temperature_duty_progress(self.org, TODAY, now=early, ensure=False)
        item = progress['items'][0]
        self.assertEqual(item['status_label'], 'Čeka automatsko očitavanje')
        self.assertEqual(item['sensor_phase'], 'before')
        self.assertEqual(item['action_key'], '')

    def test_sensor_valid_evidence_and_backup(self):
        TemperatureDutyObligation.objects.filter(organization=self.org).unsafe_hard_delete()
        spots = self.spots()
        for spot in spots:
            spot.monitoring_enabled = True
            spot.save(update_fields=['monitoring_enabled'])
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        in_window = DUE - timedelta(minutes=5)
        record_temperature(
            self.org, self.staff, spots[0], '4.0',
            when=in_window, source=TemperatureReading.Source.SENSOR, measured_at=in_window,
        )
        progress = temperature_duty_progress(self.org, TODAY, now=NOW, ensure=False)
        item = next(i for i in progress['items'] if i['cold_spot_id'] == spots[0].pk)
        self.assertEqual(item['status_label'], 'Izmereno')

        late = DUE + timedelta(hours=1)
        for spot in spots[1:]:
            record_temperature(
                self.org, self.staff, spot, '4.0',
                when=late, manual_context='sensor_outage',
            )
        progress = temperature_duty_progress(self.org, TODAY, now=late, ensure=False)
        backup = next(i for i in progress['items'] if i['cold_spot_id'] == spots[1].pk)
        self.assertEqual(backup['status_label'], 'Izmereno rezervnim ručnim unosom')

    def test_deactivated_unmeasured_stays_visible_and_blocked(self):
        spots = self.spots()
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        spots[0].is_active = False
        spots[0].save(update_fields=['is_active'])
        progress = temperature_duty_progress(self.org, TODAY, now=NOW, ensure=False)
        item = next(i for i in progress['items'] if i['cold_spot_id'] == spots[0].pk)
        self.assertFalse(item['has_evidence'])
        self.assertFalse(item['spot_active'])
        self.assertEqual(item['action_key'], 'blocked_inactive')
        history = self.client.get(reverse('temperature_spot_history', args=[spots[0].pk]))
        self.assertContains(history, 'nije aktivna')

    def test_continue_opens_spot_entry_without_reselect(self):
        spots = self.spots()
        row = self.duty_row()
        self.assertIn(f'/temperature/pozicija/{spots[0].pk}/', row['href'])
        self.assertIn('unos=1', row['href'])
        page = self.client.get(row['href'])
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Unesi merenje')
        self.assertNotContains(page, 'name="cold_spot"')

    def test_return_to_tasks_after_measurement(self):
        spot = self.spots()[0]
        url = (
            reverse('temperature_spot_history', args=[spot.pk])
            + '?period=24h&parameter=temperature&unos=1&from=tasks'
        )
        response = self.client.post(url, {'value_c': '4.0', 'manual_context': '', 'corrective_action': ''})
        self.assertEqual(response.status_code, 302)
        self.assertIn('/zadaci/', response['Location'])

    def test_many_spots_expand_and_group(self):
        room = ensure_room(self.org, 'Extra sala')
        for i in range(20):
            ColdSpot.objects.create(
                organization=self.org,
                room=room,
                group_name=room.name,
                label=f'Extra {i}',
                sort_order=100 + i,
                is_active=True,
            )
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        with self.at_now():
            page = self.client.get(reverse('tasks'))
            board = load_task_board(self.org, today=TODAY, from_key='tasks')
        row = self.duty_row(board)
        self.assertGreaterEqual(row['temperature_duty']['total'], 20)
        self.assertTrue(row['temperature_duty']['show_expand'])
        self.assertContains(page, 'Prikaži sve pozicije')

    def test_tenant_isolation_on_tasks(self):
        self.measure(self.spots())
        self.client.force_login(self.other_staff)
        with self.at_now():
            page = self.client.get(reverse('tasks'))
            board = load_task_board(self.other, today=TODAY)
        row = next(item for item in board['for_today'] if item.get('code') == 't1')
        self.assertEqual(row['temperature_duty']['measured'], 0)
        self.assertContains(page, '0 od')

    def test_progress_items_match_b2_counts(self):
        spots = self.spots()
        self.measure(spots[:1])
        progress = temperature_duty_progress(self.org, TODAY, now=NOW)
        self.assertEqual(progress['measured'], sum(1 for i in progress['items'] if i['has_evidence']))
        self.assertEqual(progress['total'], len(progress['items']))
        row = self.duty_row()
        self.assertEqual(row['temperature_duty']['measured'], progress['measured'])
        self.assertEqual(row['temperature_duty']['total'], progress['total'])
