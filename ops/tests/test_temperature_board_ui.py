"""UI i semantika pregleda /temperature/."""

from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from ops.alarm_episodes import ObservationInput, process_observations
from ops.models import AlarmEpisode, AlarmObservation, ColdSpot, MeasurementParameter
from ops.temperature_board import temperature_board
from ops.temperatures import seed_default_cold_spots, record_temperature, update_cold_spot_config
from organizations.models import Industry, Organization, OrganizationSettings, Room

BELGRADE = ZoneInfo('Europe/Belgrade')


def _board_anchor_now() -> datetime:
    """Podne Europe/Belgrade na tekući lokalni dan — stabilno oko ponoći."""
    local = timezone.localtime(timezone.now(), BELGRADE)
    return local.replace(hour=12, minute=0, second=0, microsecond=0)


class TemperatureBoardUiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.create(code='temp-board', name='Temp Board')
        cls.org = Organization.objects.create(name='Board Org', industry=industry)
        cls.other = Organization.objects.create(name='Board Other', industry=industry)
        OrganizationSettings.objects.create(
            organization=cls.org, temp_min_c=Decimal('2.0'), temp_max_c=Decimal('8.0'),
        )
        OrganizationSettings.objects.create(
            organization=cls.other, temp_min_c=Decimal('2.0'), temp_max_c=Decimal('8.0'),
        )
        cls.staff = User.objects.create_user(
            username='board-staff', password='test-pass',
            organization=cls.org, role=User.Role.STAFF,
        )
        cls.owner = User.objects.create_user(
            username='board-owner', password='test-pass',
            organization=cls.org, role=User.Role.OWNER,
        )
        cls.other_staff = User.objects.create_user(
            username='board-other', password='test-pass',
            organization=cls.other, role=User.Role.STAFF,
        )
        seed_default_cold_spots(cls.org)
        seed_default_cold_spots(cls.other)
        cls.spots = list(ColdSpot.objects.filter(organization=cls.org).order_by('sort_order', 'pk'))
        cls.spot = cls.spots[0]

    def setUp(self):
        self.client.force_login(self.staff)
        self.now = _board_anchor_now()

    @contextmanager
    def at_now(self):
        """Kontroliši 'sada' u board / record / view / task_clock_date putanjama."""
        with (
            patch('ops.models.timezone.now', return_value=self.now),
            patch('ops.temperatures.timezone.now', return_value=self.now),
            patch('ops.temperature_board.timezone.now', return_value=self.now),
            patch('ops.views.timezone.now', return_value=self.now),
        ):
            yield

    def test_summary_cards_and_all_spots(self):
        with self.at_now():
            page = self.client.get(reverse('temperatures'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'temps-stats')
        self.assertContains(page, 'Normalno')
        self.assertContains(page, 'U alarmu')
        self.assertContains(page, 'Nema današnjeg merenja')
        self.assertEqual(page.context['temp_counts']['missing'], 4)
        self.assertEqual(page.context['temp_counts']['ok'], 0)
        self.assertEqual(page.context['temp_counts']['alarm'], 0)
        self.assertEqual(len(page.context['temp_cards']), 4)
        self.assertGreaterEqual(len(page.context['temp_groups']), 2)
        self.assertContains(page, 'Vitrina 1')
        self.assertTrue(page.context['show_room_filter'])
        self.assertContains(page, 'temps-room-filter')
        self.assertContains(page, 'id="temps-room-select"')
        self.assertContains(page, 'Brojači se odnose na ceo objekat')
        self.assertNotContains(page, 'temps-room-tabs')
        for spot in self.spots:
            self.assertContains(page, str(spot))
            self.assertContains(
                page,
                reverse('temperature_spot_history', args=[spot.pk]),
            )

    def test_room_filter_shows_only_selected_group(self):
        room = self.spot.room
        self.assertIsNotNone(room)
        with self.at_now():
            page = self.client.get(
                reverse('temperatures') + f'?prostorija={room.pk}',
            )
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context['active_group'], str(room.pk))
        self.assertEqual(page.context['filtered_spot_count'], 2)
        self.assertEqual(page.context['temp_counts']['total'], 4)
        self.assertContains(page, 'Poništi')
        sections = page.context['temp_sections']
        self.assertEqual(len(sections), 1)
        self.assertEqual(len(sections[0]['cards']), 2)
        labels = {card['label'] for card in sections[0]['cards']}
        self.assertEqual(labels, {'Gornja polica', 'Donja polica'})

    def test_room_filter_invalid_and_foreign_redirect_to_all(self):
        foreign_room = ColdSpot.objects.filter(organization=self.other).first().room
        self.assertIsNotNone(foreign_room)
        with self.at_now():
            invalid = self.client.get(reverse('temperatures') + '?prostorija=999999')
            foreign = self.client.get(
                reverse('temperatures') + f'?prostorija={foreign_room.pk}',
            )
        self.assertEqual(invalid.status_code, 302)
        self.assertIn('parameter=temperature', invalid.url)
        self.assertNotIn('prostorija=', invalid.url)
        self.assertEqual(foreign.status_code, 302)
        self.assertNotIn('prostorija=', foreign.url)

    def test_room_filter_empty_room_and_unassigned_spots(self):
        empty_room = Room.objects.create(
            organization=self.org,
            name='Magacin prazan',
            sort_order=90,
        )
        orphan = ColdSpot.objects.create(
            organization=self.org,
            label='Ručna polica',
            room=None,
            group_name='',
            sort_order=99,
            is_active=True,
        )
        with self.at_now():
            page = self.client.get(
                reverse('temperatures') + f'?prostorija={empty_room.pk}',
            )
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context['active_group'], str(empty_room.pk))
        self.assertEqual(page.context['filtered_spot_count'], 0)
        self.assertEqual(page.context['temp_sections'], [])
        self.assertContains(page, 'Nema mernih pozicija u ovoj prostoriji')
        self.assertEqual(page.context['temp_counts']['total'], 5)

        options = {opt['key']: opt for opt in page.context['room_filter_options']}
        self.assertIn(str(empty_room.pk), options)
        self.assertEqual(options[str(empty_room.pk)]['count'], 0)
        self.assertIn('_', options)
        self.assertGreaterEqual(options['_']['count'], 1)

        with self.at_now():
            unassigned = self.client.get(reverse('temperatures') + '?prostorija=_')
        self.assertEqual(unassigned.status_code, 200)
        self.assertEqual(unassigned.context['active_group'], '_')
        labels = {
            card['label']
            for section in unassigned.context['temp_sections']
            for card in section['cards']
        }
        self.assertIn(orphan.label, labels)

    def test_room_filter_many_rooms_enables_searchable_combobox(self):
        for index in range(10):
            Room.objects.create(
                organization=self.org,
                name=f'Extra soba {index}',
                sort_order=100 + index,
            )
        with self.at_now():
            page = self.client.get(reverse('temperatures'))
        self.assertGreaterEqual(len(page.context['room_filter_options']), 10)
        self.assertContains(page, 'data-searchable')
        self.assertContains(page, 'data-room-combo')

    def test_room_filter_hidden_when_only_one_specific_group(self):
        solo = Organization.objects.create(name='Jedna soba', industry=self.org.industry)
        OrganizationSettings.objects.create(
            organization=solo,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        room = Room.objects.create(organization=solo, name='Kuhinja', sort_order=1)
        spot = ColdSpot.objects.create(
            organization=solo,
            label='Frizider',
            room=room,
            group_name=room.name,
            is_active=True,
        )
        user = User.objects.create_user(
            username='solo-staff',
            password='test-pass',
            organization=solo,
            role=User.Role.STAFF,
        )
        self.client.force_login(user)
        with self.at_now(), patch(
            'ops.views.ensure_cold_spots',
            return_value=[spot],
        ), patch(
            'ops.temperature_board.ensure_cold_spots',
            return_value=[spot],
        ):
            page = self.client.get(reverse('temperatures'))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(
            [opt['key'] for opt in page.context['room_filter_options'] if opt['key']],
            [str(room.pk)],
        )
        self.assertFalse(page.context['show_room_filter'])
        self.assertNotContains(page, 'temps-room-filter')
        self.assertContains(page, 'Frizider')

    def test_summary_counts_after_manual_ok_and_missing(self):
        with self.at_now():
            record_temperature(self.org, self.staff, self.spot, Decimal('5.0'), when=self.now)
            board = temperature_board(self.org, today=self.now.date(), now=self.now)
        self.assertEqual(board['counts']['ok'], 1)
        self.assertEqual(board['counts']['missing'], 3)
        self.assertEqual(board['counts']['alarm'], 0)
        with self.at_now():
            page = self.client.get(reverse('temperatures'))
        self.assertContains(page, '5,0')
        self.assertContains(page, 'Normalno')

    def test_manual_out_of_range_becomes_active_manual_episode(self):
        """Etapa 2: novo ručno OOR otvara AlarmEpisode → status alarm na boardu."""
        with self.at_now():
            record_temperature(self.org, self.staff, self.spot, Decimal('11.0'), when=self.now)
            board = temperature_board(self.org, today=self.now.date(), now=self.now)
        card = next(c for c in board['cards'] if c['id'] == self.spot.pk)
        self.assertEqual(card['status'], 'alarm')
        self.assertEqual(card['status_label'], 'Aktivan alarm')
        self.assertEqual(board['counts']['alarm'], 1)
        self.assertTrue(card['episode_url'])
        with self.at_now():
            page = self.client.get(reverse('temperatures'))
        self.assertContains(page, 'Aktivan alarm')

    def test_active_alarm_episode_on_card(self):
        update_cold_spot_config(
            self.org, self.owner, self.spot,
            monitoring_enabled=True,
            alarm_tolerance_minutes=10,
            recovery_good_readings=2,
            reason='test',
        )
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot, value=Decimal('12'), measured_at=self.now,
                external_measurement_id='board-a0',
            ),
            ObservationInput(
                cold_spot=self.spot, value=Decimal('13'),
                measured_at=self.now + timedelta(minutes=10),
                external_measurement_id='board-a10',
            ),
        ])
        episode = AlarmEpisode.objects.get(
            organization=self.org, cold_spot=self.spot, recovered_at__isnull=True,
        )
        self.assertTrue(episode.is_active_alarm)
        with self.at_now():
            board = temperature_board(
                self.org, today=self.now.date(), now=self.now + timedelta(minutes=10),
            )
            page = self.client.get(reverse('temperatures'))
        card = next(c for c in board['cards'] if c['id'] == self.spot.pk)
        self.assertEqual(card['status'], 'alarm')
        self.assertEqual(card['status_label'], 'Aktivan alarm')
        self.assertEqual(board['counts']['alarm'], 1)
        self.assertContains(page, 'Aktivan alarm')
        self.assertContains(page, reverse('alarm_episode_detail', args=[episode.pk]))

    def test_recovered_episode_not_active(self):
        update_cold_spot_config(
            self.org, self.owner, self.spot,
            monitoring_enabled=True,
            alarm_tolerance_minutes=10,
            recovery_good_readings=2,
            reason='test',
        )
        t0 = self.now
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot, value=Decimal('12'), measured_at=t0,
                external_measurement_id='board-r0',
            ),
            ObservationInput(
                cold_spot=self.spot, value=Decimal('13'),
                measured_at=t0 + timedelta(minutes=10),
                external_measurement_id='board-r10',
            ),
            ObservationInput(
                cold_spot=self.spot, value=Decimal('6'),
                measured_at=t0 + timedelta(minutes=11),
                external_measurement_id='board-r11',
            ),
            ObservationInput(
                cold_spot=self.spot, value=Decimal('5'),
                measured_at=t0 + timedelta(minutes=12),
                external_measurement_id='board-r12',
            ),
        ])
        episode = AlarmEpisode.objects.filter(organization=self.org, cold_spot=self.spot).latest('pk')
        self.assertIsNotNone(episode.recovered_at)
        with self.at_now():
            board = temperature_board(
                self.org, today=self.now.date(), now=t0 + timedelta(minutes=12),
            )
        card = next(c for c in board['cards'] if c['id'] == self.spot.pk)
        self.assertNotEqual(card['status'], 'alarm')
        self.assertEqual(board['counts']['alarm'], 0)

    def test_simulated_reading_labeled(self):
        update_cold_spot_config(
            self.org, self.owner, self.spot,
            monitoring_enabled=True,
            missing_reading_threshold_minutes=60,
            reason='test',
        )
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot, value=Decimal('4.5'), measured_at=self.now,
                external_measurement_id='sim-board-1',
            ),
        ])
        with self.at_now():
            board = temperature_board(self.org, today=self.now.date(), now=self.now)
            page = self.client.get(reverse('temperatures'))
        card = next(c for c in board['cards'] if c['id'] == self.spot.pk)
        self.assertEqual(card['source'], 'simulation')
        self.assertEqual(card['source_label'], 'Simulacija')
        self.assertEqual(card['status'], 'ok')
        self.assertContains(page, 'Simulacija')

    def test_board_has_no_manual_entry_block(self):
        page = self.client.get(reverse('temperatures'))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'Ručna evidencija')
        self.assertNotContains(page, 'id="rucni-unos"')
        self.assertNotContains(page, '+ Unesi merenje')
        self.assertNotIn('manual_form_open', page.context)
        self.assertNotIn('form', page.context)

    def test_manual_entry_via_spot_history(self):
        history = reverse('temperature_spot_history', args=[self.spot.pk])
        with self.at_now():
            response = self.client.post(history + '?period=24h&parameter=temperature', {
                'value_c': '6.5',
                'corrective_action': '',
            })
            self.assertEqual(response.status_code, 302)
            page = self.client.get(reverse('temperatures'))
        self.assertContains(page, '6,5')
        other = self.spots[1]
        self.assertContains(page, reverse('temperature_spot_history', args=[other.pk]))
        self.assertNotContains(page, 'Ručna evidencija')

    def test_history_link_and_responsive_structure(self):
        page = self.client.get(reverse('temperatures'))
        self.assertContains(page, 'temps-page')
        self.assertContains(page, 'temps-stats')
        self.assertContains(page, 'temps-spot-list')
        self.assertNotContains(page, 'temps-manual-summary')
        self.assertNotContains(page, 'Istorija i grafikon')
        self.assertNotContains(page, 'Unesi ručno')
        self.assertContains(page, reverse('temperature_spot_history', args=[self.spot.pk]))
        history = reverse('temperature_spot_history', args=[self.spot.pk])
        self.assertContains(page, history)
        self.assertContains(page, 'period=24h')
        self.assertContains(page, 'parameter=temperature')
        # Tri summary kartice ostaju u jednom redu i na uskim ekranima.
        self.assertContains(page, 'temps-stats')
        self.assertEqual(len(page.context['temp_summary']), 3)

    def test_tenant_isolation(self):
        with self.at_now():
            record_temperature(self.org, self.staff, self.spot, Decimal('5.0'), when=self.now)
        other_spot = ColdSpot.objects.filter(organization=self.other).first()
        board = temperature_board(self.other, today=self.now.date(), now=self.now)
        self.assertTrue(all(c['id'] != self.spot.pk for c in board['cards']))
        self.client.force_login(self.other_staff)
        with self.at_now():
            page = self.client.get(reverse('temperatures'))
        self.assertNotContains(page, '5,0')
        self.assertContains(page, str(other_spot))

    def test_access_requires_login(self):
        self.client.logout()
        response = self.client.get(reverse('temperatures'))
        self.assertEqual(response.status_code, 302)
        self.assertIn('/nalog/prijava', response.url)

    def test_humidity_tab_only_with_real_data(self):
        page = self.client.get(reverse('temperatures'))
        self.assertFalse(page.context['show_humidity_tab'])
        self.assertNotContains(page, 'temps-tabs')
        AlarmObservation.objects.create(
            organization=self.org,
            cold_spot=self.spot,
            parameter=MeasurementParameter.HUMIDITY,
            value=Decimal('55.0'),
            measured_at=self.now,
            received_at=self.now,
            external_measurement_id='hum-1',
        )
        page = self.client.get(reverse('temperatures'))
        self.assertTrue(page.context['show_humidity_tab'])
        self.assertContains(page, 'Vlažnost')
        humid = self.client.get(reverse('temperatures') + '?parameter=humidity')
        self.assertEqual(humid.context['temp_parameter'], 'humidity')
        self.assertEqual(len(humid.context['temp_cards']), 1)
        self.assertContains(humid, self.spot.label)
        self.assertContains(
            humid,
            reverse('temperature_spot_history', args=[self.spot.pk]),
        )
