from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from ops.hygiene import seed_lines
from ops.models import AlarmEpisode, GoodsReceipt, HygieneCheck, TaskOccurrence, TemperatureReading
from ops.receiving import create_goods_receipt
from ops.scheduling import BELGRADE, assign_organization_tasks
from ops.task_board import load_task_board
from ops.temperatures import seed_default_cold_spots, record_temperature
from organizations.models import Industry, Organization

NOW = datetime(2026, 10, 23, 9, 0, tzinfo=BELGRADE)


class TodayUxTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        started = date(2026, 10, 1)
        self.org = Organization.objects.create(
            name='UX Danas A',
            industry=self.industry,
            tasks_started_on=started,
        )
        self.other = Organization.objects.create(
            name='UX Danas B',
            industry=self.industry,
            tasks_started_on=started,
        )
        self.staff = User.objects.create_user(
            username='ux-danas-radnik',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        self.other_staff = User.objects.create_user(
            username='ux-danas-drugi',
            password='test-pass',
            organization=self.other,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=started)
        assign_organization_tasks(self.other, on_date=started)
        self.client.force_login(self.staff)

    def at_now(self):
        return patch('ops.task_board.timezone.now', return_value=NOW)

    def test_home_one_receiving_card_with_dynamic_open_count(self):
        with self.at_now():
            r1 = create_goods_receipt(self.org, self.staff, received_on=NOW.date())
            r2 = create_goods_receipt(self.org, self.staff, received_on=NOW.date())
            r3 = create_goods_receipt(self.org, self.staff, received_on=date(2026, 10, 16))
            board = load_task_board(self.org, today=NOW.date(), from_key='today')

        self.assertEqual(board['counts']['open_receipts'], 3)
        self.assertEqual(len(board['open_receipts']), 3)
        self.assertFalse(any(row.get('receipt_pk') for row in board['in_progress']))
        self.assertFalse(any(row.get('record_key') == 'receiving' for row in board['for_today']))
        self.assertEqual(board['counts']['todo'], len(board['for_today']))
        self.assertEqual(board['counts']['in_progress'], len(board['in_progress']))
        self.assertNotIn(
            'Novi prijem',
            [row['title'] for row in board['for_today'] + board['in_progress']],
        )

        with self.at_now():
            home = self.client.get(reverse('today'))
        # Prijem nije na početnoj — ostaje na /zadaci/ i namenskim URL-ovima.
        self.assertNotContains(home, 'Prijem sirovina')
        self.assertNotContains(home, 'Novi prijem')
        self.assertNotContains(home, reverse('receiving_create'))
        self.assertNotContains(home, 'Otvoreni prijemi')
        self.assertNotContains(home, f'Prijem #{r1.pk}')
        self.assertNotContains(home, f'Prijem #{r2.pk}')
        self.assertNotContains(home, f'Prijem #{r3.pk}')
        self.assertEqual(home.context['open_receipts_count'], 3)
        self.assertContains(home, 'Sledeća obaveza')
        self.assertContains(home, 'Zadaci danas')
        self.assertContains(home, reverse('tasks'))

        open_page = self.client.get(f"{reverse('receiving_open')}?from=today", follow=True)
        self.assertEqual(open_page.status_code, 200)
        self.assertEqual(open_page.context['receiving_tab'], 'open')
        self.assertContains(open_page, f'receiving={r1.pk}')
        self.assertContains(open_page, f'receiving={r2.pk}')
        self.assertContains(open_page, f'receiving={r3.pk}')

    def test_hygiene_continue_action_without_duplication(self):
        check = HygieneCheck.objects.create(
            organization=self.org,
            work_date=NOW.date(),
            created_by=self.staff,
        )
        seed_lines(check)
        with self.at_now():
            board = load_task_board(self.org, today=NOW.date(), from_key='today')
            home = self.client.get(reverse('today'))
        hygiene_today = [
            row for row in board['for_today']
            if row.get('record_key') == 'hygiene' and not row.get('hygiene_line_code')
        ]
        self.assertEqual(hygiene_today, [])
        self.assertIsNotNone(board['hygiene_continue'])
        self.assertEqual(board['hygiene_continue']['action_label'], 'Nastavi kontrolu')
        self.assertIn(f'/higijena/{check.pk}/', board['hygiene_continue']['href'])
        self.assertContains(home, 'Nastavi kontrolu')
        self.assertEqual(board['counts']['in_progress'], 1)

    def test_back_navigation_hygiene(self):
        check = HygieneCheck.objects.create(
            organization=self.org,
            work_date=NOW.date(),
            created_by=self.staff,
        )
        seed_lines(check)
        detail = reverse('hygiene_detail', args=[check.pk])

        from_today = self.client.get(f'{detail}?from=today')
        self.assertEqual(from_today.status_code, 200)
        self.assertEqual(from_today.context['back_url'], reverse('today'))

        from_tasks = self.client.get(f'{detail}?from=tasks')
        self.assertEqual(from_tasks.context['back_url'], reverse('tasks') + '?tab=active')

        from_history = self.client.get(f'{detail}?from=hygiene_list')
        self.assertEqual(from_history.context['back_url'], reverse('hygiene_list'))
        self.assertEqual(from_history.context['history_url'], reverse('hygiene_list'))

        saved = self.client.post(f'{detail}?from=today', {
            'from': 'today',
            'action': 'save',
            'note': 'ok',
        })
        self.assertEqual(saved.status_code, 302)
        self.assertIn('from=today', saved.url)

    def test_back_navigation_receiving_and_open_list(self):
        with self.at_now():
            receipt = create_goods_receipt(self.org, self.staff, received_on=NOW.date())
        detail = reverse('receiving_detail', args=[receipt.pk])

        from_today = self.client.get(f'{detail}?from=today')
        self.assertEqual(from_today.context['back_url'], reverse('today'))
        from_tasks = self.client.get(f'{detail}?from=tasks')
        self.assertEqual(from_tasks.context['back_url'], reverse('tasks') + '?tab=active')
        from_history = self.client.get(f'{detail}?from=receiving_list')
        self.assertEqual(from_history.context['back_url'], reverse('receiving_list') + '?tab=history')
        from_open = self.client.get(f'{detail}?from=receiving_open')
        self.assertEqual(from_open.context['back_url'], reverse('receiving_list') + '?tab=open')

        response = self.client.post(reverse('receiving_create'), {
            'next': 'today',
            'from': 'today',
        })
        self.assertEqual(response.status_code, 302)
        self.assertIn('from=today', response.url)

        open_from_tasks = self.client.get(f"{reverse('receiving_open')}?from=tasks", follow=True)
        self.assertEqual(open_from_tasks.context['receiving_tab'], 'open')
        self.assertEqual(open_from_tasks.context['back_url'], reverse('tasks'))

    def test_org_isolation_on_board(self):
        with self.at_now():
            create_goods_receipt(self.org, self.staff, received_on=NOW.date())
            create_goods_receipt(self.other, self.other_staff, received_on=NOW.date())
            board = load_task_board(self.org, today=NOW.date())
        receipt_ids = {row['receipt_pk'] for row in board['open_receipts']}
        foreign = GoodsReceipt.objects.get(organization=self.other)
        self.assertNotIn(foreign.pk, receipt_ids)
        self.assertEqual(board['counts']['open_receipts'], 1)

        open_page = self.client.get(reverse('receiving_list') + '?tab=open')
        self.assertNotContains(open_page, reverse('receiving_detail', args=[foreign.pk]))

    def test_missed_preview_and_not_confirmable(self):
        with self.at_now():
            self.client.get(reverse('today'))
        yesterday = NOW.date() - timedelta(days=1)
        if self.org.tasks_started_on > yesterday:
            self.org.tasks_started_on = yesterday
            self.org.save(update_fields=['tasks_started_on'])
        from ops.models import OrganizationTask
        org_task = OrganizationTask.objects.get(organization=self.org, definition__code='t1')
        org_task.active_from = yesterday
        org_task.save(update_fields=['active_from'])
        window = org_task.activations.get(ended_on__isnull=True)
        if window.started_on > yesterday:
            window.started_on = yesterday
            window.save(update_fields=['started_on'])

        with self.at_now():
            home = self.client.get(reverse('today'))
            board = load_task_board(self.org, today=NOW.date())
        missed = [row for row in board['backlog'] if row.get('code') == 't1']
        self.assertTrue(missed)
        for row in missed:
            self.assertFalse(row['can_confirm'])
            self.assertFalse(row['href'])
        self.assertLessEqual(len(board['backlog_preview']), 3)
        self.assertEqual(board['backlog_more'], max(0, len(board['backlog']) - 3))
        self.assertGreater(home.context['missed_count'], 0)
        self.assertContains(home, 'Zaostale obaveze')
        self.assertContains(home, 'bez razloga')
        self.assertContains(home, reverse('tasks') + '?tab=missed')
        self.assertNotContains(home, 'Naknadni unos nije dostupan')
        self.assertNotContains(home, reverse('task_done', args=[missed[0]['id']]))

        from ops.missed_tasks import explain_missed_task
        for row in board['backlog']:
            explain_missed_task(
                self.org,
                self.staff,
                row['id'],
                reason='Test — propušteno zbog pauze.',
            )
        with self.at_now():
            cleared = self.client.get(reverse('today'))
        self.assertEqual(cleared.context['missed_count'], 0)
        self.assertNotContains(cleared, 'Zaostale obaveze')

    def test_tasks_page_sections_without_listing_each_open_receipt(self):
        with self.at_now():
            r1 = create_goods_receipt(self.org, self.staff, received_on=NOW.date())
            r2 = create_goods_receipt(self.org, self.staff, received_on=NOW.date())
            page = self.client.get(reverse('tasks'))
        self.assertEqual(page.context['tasks_tab'], 'active')
        self.assertContains(page, 'Aktivni')
        self.assertContains(page, 'Završeni')
        self.assertContains(page, 'Propušteni')
        self.assertContains(page, 'tasks-stats')
        self.assertContains(page, 'Prijem sirovina')
        self.assertContains(page, 'tasks-receiving-btn')
        self.assertContains(page, reverse('receiving_list'))
        self.assertNotContains(page, 'receiving-panel')
        self.assertNotContains(page, '2 otvorenih')
        self.assertNotContains(page, reverse('receiving_create'))
        self.assertNotContains(page, f'Prijem #{r1.pk}')
        self.assertNotContains(page, f'Prijem #{r2.pk}')
        self.assertNotContains(page, 'Brza akcija · Nije dostupno')
        done_tab = self.client.get(reverse('tasks') + '?tab=done')
        self.assertContains(done_tab, reverse('receiving_list'))
        self.assertNotContains(done_tab, reverse('receiving_create'))

    def test_temperature_duty_closes_via_ob10_not_bare_confirm(self):
        seed_default_cold_spots(self.org)
        with self.at_now():
            board = load_task_board(self.org, today=NOW.date())
        temperature = next(
            row for row in board['for_today']
            if row.get('code') == 't1'
        )
        self.assertFalse(temperature['can_confirm'])
        self.assertIn(temperature['action_label'], {'Započni merenje', 'Nastavi merenje'})
        blocked = self.client.post(
            reverse('task_done', args=[temperature['id']]),
            {'next': 'today'},
        )
        self.assertEqual(blocked.status_code, 302)
        occurrence = TaskOccurrence.objects.get(pk=temperature['id'])
        self.assertEqual(occurrence.status, TaskOccurrence.Status.OPEN)

        for spot in seed_default_cold_spots(self.org):
            record_temperature(self.org, self.staff, spot, '4.0', when=NOW)
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.status, TaskOccurrence.Status.DONE)
        self.assertEqual(occurrence.done_by, self.staff)

    def test_today_operational_overview_layout(self):
        seed_default_cold_spots(self.org)
        with self.at_now():
            home = self.client.get(reverse('today'))
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, 'today-hero')
        self.assertContains(home, 'Sledeća obaveza')
        self.assertContains(home, 'Temperature')
        self.assertContains(home, 'Sve pozicije')
        self.assertContains(home, reverse('temperatures'))
        self.assertContains(home, 'tabbar')
        self.assertNotContains(home, 'Svi alerti')
        self.assertNotContains(home, 'temp-grid')
        self.assertNotContains(home, 'today-panel-receiving')
        self.assertNotContains(home, 'Otvoreni alerti')
        self.assertNotContains(home, 'Merenja OK')
        self.assertNotContains(home, 'Novi prijem')
        self.assertIn('temp_status', home.context)
        self.assertIn('duties_count', home.context)
        self.assertEqual(
            home.context['duties_count'],
            home.context['todo_count'] + home.context['in_progress_count'],
        )
        # Bez svežih merenja status nije lažno „U redu“, niti hitan alarm.
        self.assertIsNone(home.context['attention'])
        self.assertEqual(home.context['temp_status']['tone'], 'warn')
        self.assertEqual(home.context['temp_status']['label'], 'Nije potvrđeno')
        self.assertContains(home, 'Status nije potvrđen')
        self.assertNotContains(home, 'Potrebna pažnja')
        self.assertContains(home, reverse('alerts'))
        self.assertContains(home, 'class="today-card today-temps"')

    def _spots(self):
        return list(seed_default_cold_spots(self.org))

    def _record(self, spot, value):
        record_temperature(self.org, self.staff, spot, value)

    def test_one_temperature_alarm_is_a_single_summary(self):
        spots = self._spots()
        self._record(spots[0], '12.0')
        for spot in spots[1:]:
            self._record(spot, '4.0')
        home = self.client.get(reverse('today'))
        self.assertEqual(home.context['attention']['primary']['kind'], 'episode')
        self.assertEqual(home.context['attention']['primary']['title'], 'Temperatura iznad granice')
        self.assertEqual(home.context['attention']['extra'], 0)
        self.assertEqual(home.context['temp_status']['tone'], 'bad')
        self.assertEqual(home.context['temp_status']['value'], '1')
        self.assertContains(home, 'Potrebna pažnja')
        self.assertContains(home, 'Svi alerti', count=1)
        self.assertContains(home, reverse('alerts'))
        self.assertContains(home, 'aktivan alarm')
        self.assertContains(home, 'today-attention today-attention-bad', count=1)
        self.assertNotContains(home, 'alert-card')
        self.assertNotContains(home, '+ još')
        self.assertNotContains(home, 'temp-grid')

    def test_several_alarms_stay_one_summary(self):
        spots = self._spots()
        self._record(spots[0], '12.0')
        self._record(spots[1], '13.0')
        for spot in spots[2:]:
            self._record(spot, '4.0')
        home = self.client.get(reverse('today'))
        self.assertGreaterEqual(home.context['attention']['extra'], 1)
        self.assertContains(home, '+ još')
        self.assertContains(home, 'today-attention today-attention-bad', count=1)
        self.assertContains(home, 'Svi alerti', count=1)
        self.assertNotContains(home, 'Donja polica')
        self.assertNotContains(home, 'alert-card')

    def test_confirmed_temperatures_are_ok_without_attention(self):
        for spot in self._spots():
            self._record(spot, '4.0')
        home = self.client.get(reverse('today'))
        self.assertIsNone(home.context['attention'])
        self.assertEqual(home.context['temp_status']['tone'], 'ok')
        self.assertEqual(home.context['temp_status']['label'], 'U redu')
        self.assertContains(home, 'Sve merne pozicije su danas u granicama')
        self.assertContains(home, 'Nema aktivnih alarma')
        self.assertContains(home, 'stat-ok')
        self.assertContains(home, 'is-ok')
        self.assertNotContains(home, 'Potrebna pažnja')
        self.assertNotContains(home, 'Van granice')

    def test_no_measurement_spots(self):
        for spot in self._spots():
            spot.is_active = False
            spot.save(update_fields=['is_active'])
        home = self.client.get(reverse('today'))
        self.assertEqual(home.context['spots_total'], 0)
        self.assertIsNone(home.context['attention'])
        self.assertEqual(home.context['temp_status']['label'], 'Nema pozicija')
        self.assertEqual(home.context['temp_status']['value'], '—')
        self.assertNotEqual(home.context['temp_status']['tone'], 'ok')
        self.assertContains(home, 'Nema mernih tačaka')
        self.assertNotContains(home, 'Potrebna pažnja')
        self.assertNotContains(home, 'U redu')

    def test_sensor_fault_is_distinct_from_missing_measurement(self):
        spot = self._spots()[0]
        AlarmEpisode.objects.create(
            organization=self.org,
            cold_spot=spot,
            parameter='temperature',
            type=AlarmEpisode.Type.SENSOR_FAULT,
            started_at=timezone.now(),
            triggered_at=timezone.now(),
            snapshot_min_c=Decimal('2.0'),
            snapshot_max_c=Decimal('8.0'),
        )
        home = self.client.get(reverse('today'))
        primary = home.context['attention']['primary']
        self.assertEqual(primary['title'], 'Kvar senzora')
        self.assertEqual(primary['episode_type'], AlarmEpisode.Type.SENSOR_FAULT)
        self.assertNotIn('°C', primary['detail'])
        self.assertEqual(home.context['temp_status']['tone'], 'bad')
        self.assertEqual(home.context['temp_status']['label'], 'Aktivan alarm')
        self.assertContains(home, 'Kvar senzora')
        self.assertContains(home, 'Svi alerti')
        self.assertContains(home, f'href="{reverse("alerts")}"')
        self.assertNotContains(home, '?tab=manual')
        self.assertNotContains(home, 'Temperatura iznad granice')
        self.assertNotContains(home, 'U redu')

    def test_no_tasks_today_is_an_empty_next_step(self):
        seed_default_cold_spots(self.org)
        self.client.get(reverse('today'))
        today = timezone.localdate()
        TaskOccurrence.objects.filter(
            organization=self.org,
            status=TaskOccurrence.Status.OPEN,
            period_start__lte=today,
            period_end__gte=today,
        ).update(status=TaskOccurrence.Status.DONE)
        home = self.client.get(reverse('today'))
        self.assertIsNone(home.context['next_task'])
        self.assertEqual(home.context['duties_count'], 0)
        self.assertContains(home, 'Zadaci danas')
        self.assertContains(home, 'Nema obaveza za danas')
        self.assertNotContains(home, 'today-next-list')

    def test_staff_home_does_not_copy_detail_pages(self):
        home = self.client.get(reverse('today'))
        self.assertEqual(self.staff.role, User.Role.STAFF)
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, 'Početna')
        self.assertContains(home, 'Zadaci')
        self.assertContains(home, 'Alerti')
        self.assertNotContains(home, 'Unesi temperaturu')
        self.assertNotContains(home, 'temp-grid')
        self.assertNotContains(home, reverse('receiving_create'))

    def test_open_receipt_data_unchanged_via_open_list(self):
        with self.at_now():
            receipt = create_goods_receipt(self.org, self.staff, received_on=NOW.date())
        detail = self.client.get(
            f"{reverse('receiving_detail', args=[receipt.pk])}?from=receiving_open"
        )
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.context['receipt'].pk, receipt.pk)
        self.assertEqual(detail.context['receipt'].status, GoodsReceipt.Status.OPEN)
        self.assertFalse(detail.context['readonly'])
        self.assertContains(detail, 'Dodaj sirovinu')
        self.assertContains(detail, 'Završi prijem')
        self.assertContains(detail, 'name="action" value="complete"')


LATE = datetime(2026, 11, 18, 13, 30, tzinfo=BELGRADE)


class TodayConfirmActionTests(TestCase):
    """Novi objekat bez senzora: t1 vodi na OB-10, GET ga ne završava."""

    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        started = LATE.date()
        self.org = Organization.objects.create(
            name='Novi objekat',
            industry=self.industry,
            tasks_started_on=started,
        )
        self.other = Organization.objects.create(
            name='Tuđi objekat',
            industry=self.industry,
            tasks_started_on=started,
        )
        self.staff = User.objects.create_user(
            username='novi-radnik',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        self.other_staff = User.objects.create_user(
            username='tudi-radnik',
            password='test-pass',
            organization=self.other,
            role=User.Role.STAFF,
        )
        self.orphan = User.objects.create_user(
            username='novi-bez-objekta',
            password='test-pass',
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=started)
        assign_organization_tasks(self.other, on_date=started)
        seed_default_cold_spots(self.org)
        self.client.force_login(self.staff)

    def at_late(self):
        return patch('ops.task_board.timezone.now', return_value=LATE)

    def _occurrence(self, code):
        return TaskOccurrence.objects.get(
            organization=self.org,
            organization_task__definition__code=code,
        )

    def test_confirm_click_is_explicit_and_get_does_not_finish(self):
        with self.at_late():
            home = self.client.get(reverse('today'))
            tasks = self.client.get(reverse('tasks'))
        self.assertEqual(home.status_code, 200)
        self.assertEqual(home.context['duties_count'], 2)
        self.assertEqual(home.context['more_duties'], 1)
        self.assertEqual(home.context['next_task']['title'], 'Dnevna kontrola temperatura')
        self.assertIn(
            home.context['next_task']['action_label'],
            {'Započni merenje', 'Nastavi merenje'},
        )
        self.assertIn('OB-10 · 0/4', home.context['next_task']['meta'])
        self.assertIn('Kasni', home.context['next_task']['meta'])
        self.assertContains(home, 'Nastavi')
        self.assertContains(home, 'Kasni')
        self.assertContains(home, 'Još 1 obaveza')
        temperature = self._occurrence('t1')
        hygiene = self._occurrence('t2')
        done_url = reverse('task_done', args=[temperature.pk])
        self.assertNotContains(home, f'method="post" action="{done_url}"')
        self.assertContains(tasks, 'Započni merenje')
        hygiene_row = next(
            row for row in home.context['for_today']
            if row['record_key'] == 'hygiene' and not row.get('hygiene_line_code')
        )
        self.assertFalse(hygiene_row['can_confirm'])
        self.assertIn(reverse('hygiene_today'), hygiene_row['href'])
        self.assertNotContains(home, reverse('task_done', args=[hygiene.pk]))
        self.assertEqual(temperature.status, TaskOccurrence.Status.OPEN)
        self.assertIsNone(temperature.done_by_id)
        self.assertFalse(TemperatureReading.objects.filter(organization=self.org).exists())
        self.assertFalse(HygieneCheck.objects.filter(organization=self.org).exists())

        with self.at_late():
            again = self.client.get(reverse('today'))
        self.assertEqual(again.context['duties_count'], 2)
        self.assertEqual(self.client.get(done_url).status_code, 405)
        temperature.refresh_from_db()
        self.assertEqual(temperature.status, TaskOccurrence.Status.OPEN)
        self.assertIsNone(temperature.done_at)

        csrf = self.client_class(enforce_csrf_checks=True)
        csrf.force_login(self.staff)
        self.assertEqual(csrf.post(done_url, {'next': 'today'}).status_code, 403)
        temperature.refresh_from_db()
        self.assertEqual(temperature.status, TaskOccurrence.Status.OPEN)

        self.client.force_login(self.orphan)
        self.assertEqual(self.client.post(done_url, {'next': 'today'}).status_code, 403)
        self.client.force_login(self.other_staff)
        self.assertEqual(self.client.post(done_url, {'next': 'today'}).status_code, 404)
        denied_record = self.client_class()
        denied_record.force_login(self.staff)
        self.assertEqual(
            denied_record.post(reverse('task_done', args=[hygiene.pk]), {'next': 'today'}).status_code,
            403,
        )
        temperature.refresh_from_db()
        hygiene.refresh_from_db()
        self.assertEqual(temperature.status, TaskOccurrence.Status.OPEN)
        self.assertEqual(hygiene.status, TaskOccurrence.Status.OPEN)

        self.client.force_login(self.staff)
        bare = self.client.post(done_url, {'next': 'today'})
        self.assertEqual(bare.status_code, 302)
        temperature.refresh_from_db()
        self.assertEqual(temperature.status, TaskOccurrence.Status.OPEN)

        for spot in seed_default_cold_spots(self.org):
            record_temperature(self.org, self.staff, spot, '4.0', when=LATE)
        temperature.refresh_from_db()
        self.assertEqual(temperature.status, TaskOccurrence.Status.DONE)
        self.assertEqual(temperature.done_by, self.staff)
        self.assertEqual(temperature.done_at, LATE)
        self.assertFalse(HygieneCheck.objects.filter(organization=self.org).exists())

        with self.at_late():
            after = self.client.get(reverse('today'))
        self.assertEqual(after.context['duties_count'], 1)
        self.assertEqual(after.context['more_duties'], 0)
        self.assertEqual(after.context['next_task']['title'], 'Higijena radnog prostora')
        self.assertIn(reverse('hygiene_today'), after.context['next_task']['href'])
        self.assertNotContains(after, done_url)
        self.assertEqual(after.context['next_task']['title'], 'Higijena radnog prostora')
        self.assertContains(after, 'Higijena radnog prostora')
        self.assertNotContains(after, 'data-duty-code="t1"')
