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
from ops.temperatures import ensure_cold_spots, record_temperature, update_cold_spot_config
from organizations.models import Industry, Organization, OrganizationSettings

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
        ensure_cold_spots(cls.org)
        ensure_cold_spots(cls.other)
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
        for spot in self.spots:
            self.assertContains(page, str(spot))
            self.assertContains(
                page,
                reverse('temperature_spot_history', args=[spot.pk]),
            )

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
        self.assertContains(page, 'Alarmni incident')

    def test_active_alarm_episode_on_card(self):
        update_cold_spot_config(
            self.org, self.owner, self.spot,
            monitoring_enabled=True,
            alarm_tolerance_minutes=10,
            recovery_good_readings=2,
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
        self.assertContains(page, 'Alarmni incident')

    def test_recovered_episode_not_active(self):
        update_cold_spot_config(
            self.org, self.owner, self.spot,
            monitoring_enabled=True,
            alarm_tolerance_minutes=10,
            recovery_good_readings=2,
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

    def test_manual_form_closed_by_default(self):
        page = self.client.get(reverse('temperatures'))
        self.assertFalse(page.context['manual_form_open'])
        self.assertContains(page, 'Ručna evidencija')
        self.assertContains(page, '+ Unesi merenje')
        self.assertContains(page, 'Danas popunjeno')
        self.assertNotContains(page, '<details class="temps-manual" id="rucni-unos" open')

    def test_manual_form_opens_for_spot_and_validation_error(self):
        opened = self.client.get(reverse('temperatures') + f'?spot={self.spot.pk}')
        self.assertTrue(opened.context['manual_form_open'])
        self.assertContains(opened, '<details class="temps-manual" id="rucni-unos" open')
        self.assertEqual(
            opened.context['form']['cold_spot'].value(),
            self.spot.pk,
        )
        self.assertContains(
            opened,
            f'<option value="{self.spot.pk}" selected',
            html=False,
        )

        invalid = self.client.post(reverse('temperatures'), {
            'cold_spot': '',
            'value_c': '',
            'corrective_action': '',
        })
        self.assertEqual(invalid.status_code, 200)
        self.assertTrue(invalid.context['manual_form_open'])
        self.assertTrue(invalid.context['form'].errors)
        self.assertContains(invalid, '<details class="temps-manual" id="rucni-unos" open')

    def test_manual_entry_still_works(self):
        with self.at_now():
            response = self.client.post(reverse('temperatures'), {
                'cold_spot': self.spot.pk,
                'value_c': '6.5',
                'corrective_action': '',
            })
            self.assertEqual(response.status_code, 302)
            page = self.client.get(reverse('temperatures'))
        self.assertFalse(page.context['manual_form_open'])
        self.assertContains(page, 'Ručna evidencija')
        self.assertContains(page, '6,5')
        self.assertContains(page, 'id="rucni-unos"')
        other = self.spots[1]
        self.assertContains(page, reverse('temperature_spot_history', args=[other.pk]))
        self.assertNotContains(page, 'Unesi ručno')

    def test_history_link_and_responsive_structure(self):
        page = self.client.get(reverse('temperatures'))
        self.assertContains(page, 'temps-page')
        self.assertContains(page, 'temps-stats')
        self.assertContains(page, 'temps-spot-list')
        self.assertContains(page, 'temps-manual-summary')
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
        self.assertContains(humid, str(self.spot))
