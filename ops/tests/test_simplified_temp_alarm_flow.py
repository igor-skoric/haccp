"""Pojednostavljeni temperaturni alarm: matrica ručno + senzor.

Tok: van granica → alarm → jedna reakcija → Rešeno na oporavku.
Bez obavezne potvrde / OB-01. Senzor zadržava toleranciju i recovery_good_readings.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from ops.alarm_episodes import (
    ObservationInput,
    process_observations,
    record_alarm_reaction,
)
from ops.models import AlarmEpisode, AlarmEpisodeReaction, ColdSpot, TaskOccurrence, TemperatureReading
from ops.scheduling import assign_organization_tasks, ensure_occurrences
from ops.temperatures import record_temperature, seed_default_cold_spots, update_cold_spot_config
from organizations.models import Industry, Organization, OrganizationSettings

BELGRADE = ZoneInfo('Europe/Belgrade')
NOW = datetime(2026, 12, 11, 10, 0, tzinfo=BELGRADE)


class SimplifiedTempAlarmFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.get(code='kafic')
        cls.org = Organization.objects.create(
            name='Simple Alarm Org',
            industry=industry,
            tasks_started_on=NOW.date(),
        )
        OrganizationSettings.objects.create(
            organization=cls.org,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        cls.staff = User.objects.create_user(
            username='simple-alarm-staff',
            password='x',
            organization=cls.org,
            role=User.Role.STAFF,
        )
        cls.owner = User.objects.create_user(
            username='simple-alarm-owner',
            password='x',
            organization=cls.org,
            role=User.Role.OWNER,
        )
        assign_organization_tasks(cls.org, on_date=NOW.date())
        seed_default_cold_spots(cls.org)
        ensure_occurrences(cls.org, today=NOW.date())
        cls.spot = cls.org.cold_spots.order_by('sort_order', 'pk').first()
        cls.spot_b = cls.org.cold_spots.order_by('sort_order', 'pk')[1]

    def setUp(self):
        self.client.force_login(self.staff)

    def _sensor_cfg(self, *, tolerance=10, recovery=2):
        update_cold_spot_config(
            self.org, self.owner, self.spot,
            alarm_tolerance_minutes=tolerance,
            recovery_good_readings=recovery,
            reason='matrix',
        )

    def _assert_no_ack_ob01(self, response):
        self.assertNotContains(response, 'Potvrdi alarm')
        self.assertNotContains(response, 'Kreiraj korektivnu meru (OB-01)')
        self.assertFalse(response.context['can_create_corrective'])

    # —— Ručno ——

    def test_manual_within_limits_no_alarm(self):
        record_temperature(self.org, self.staff, self.spot, '5.0', when=NOW)
        self.assertFalse(
            AlarmEpisode.objects.filter(
                organization=self.org, source=AlarmEpisode.Source.MANUAL,
            ).exists()
        )
        page = self.client.get(reverse('alerts') + '?tab=active')
        self.assertEqual(page.context['episode_counts']['active'], 0)

    def test_manual_above_max_opens_alarm(self):
        record_temperature(self.org, self.staff, self.spot, '9.5', when=NOW)
        ep = AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.MANUAL,
        )
        self.assertEqual(ep.type, AlarmEpisode.Type.TEMP_HIGH)
        self.assertTrue(ep.is_active_alarm)
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertContains(detail, 'Aktivan alarm')
        self._assert_no_ack_ob01(detail)

    def test_manual_below_min_opens_alarm(self):
        record_temperature(self.org, self.staff, self.spot, '1.0', when=NOW)
        ep = AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.MANUAL,
        )
        self.assertEqual(ep.type, AlarmEpisode.Type.TEMP_LOW)
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertContains(detail, 'Aktivan alarm')
        self._assert_no_ack_ob01(detail)

    def test_manual_high_reaction_then_recovery_resolves(self):
        record_temperature(self.org, self.staff, self.spot, '9.5', when=NOW)
        ep = AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.MANUAL,
        )
        self.client.post(
            reverse('alarm_episode_react', args=[ep.pk]),
            {'note': 'Zatvorena vrata frižidera'},
        )
        ep.refresh_from_db()
        self.assertTrue(ep.has_reaction)
        self.assertIsNone(ep.recovered_at)
        self.assertEqual(
            self.client.get(reverse('alerts') + '?tab=active').context['episode_counts']['active'],
            1,
        )

        record_temperature(
            self.org, self.staff, self.spot, '5.0', when=NOW + timedelta(minutes=15),
        )
        ep.refresh_from_db()
        self.assertIsNotNone(ep.recovered_at)
        history = self.client.get(reverse('alerts') + '?tab=history')
        self.assertEqual(history.context['episode_counts']['history'], 1)
        self.assertContains(history, 'Rešeno')

        with self.assertRaises(ValidationError):
            record_alarm_reaction(self.org, self.owner, ep, 'Druga napomena')
        self.assertEqual(AlarmEpisodeReaction.objects.filter(episode=ep).count(), 1)

    def test_manual_low_reaction_then_recovery_resolves(self):
        record_temperature(self.org, self.staff, self.spot, '0.5', when=NOW)
        ep = AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.MANUAL,
        )
        self.assertEqual(ep.type, AlarmEpisode.Type.TEMP_LOW)
        record_alarm_reaction(self.org, self.staff, ep, 'Podešen termostat')
        record_temperature(
            self.org, self.staff, self.spot, '4.0', when=NOW + timedelta(minutes=10),
        )
        ep.refresh_from_db()
        self.assertIsNotNone(ep.recovered_at)
        self.assertTrue(ep.has_reaction)
        page = self.client.get(reverse('alerts') + '?tab=history')
        self.assertEqual(page.context['episode_counts']['history'], 1)
        self.assertContains(page, 'Rešeno')

    def test_manual_recovery_without_reaction_needs_handling(self):
        record_temperature(self.org, self.staff, self.spot, '9.0', when=NOW)
        record_temperature(
            self.org, self.staff, self.spot, '5.0', when=NOW + timedelta(minutes=5),
        )
        ep = AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.MANUAL,
        )
        self.assertIsNotNone(ep.recovered_at)
        self.assertFalse(ep.has_reaction)
        needs = self.client.get(reverse('alerts') + '?tab=needs')
        self.assertEqual(needs.context['episode_counts']['needs_handling'], 1)
        self.assertContains(needs, 'Potrebna reakcija')
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self._assert_no_ack_ob01(detail)
        self.assertContains(detail, 'Sačuvaj reakciju')

    # —— Senzor ——

    def test_sensor_within_limits_no_alarm(self):
        self._sensor_cfg()
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot, value=Decimal('5'), measured_at=NOW,
                external_measurement_id='mx-in-0',
            ),
            ObservationInput(
                cold_spot=self.spot, value=Decimal('6'),
                measured_at=NOW + timedelta(minutes=10),
                external_measurement_id='mx-in-10',
            ),
        ])
        self.assertFalse(
            AlarmEpisode.objects.filter(
                organization=self.org, source=AlarmEpisode.Source.SENSOR,
                triggered_at__isnull=False,
            ).exists()
        )

    def test_sensor_short_deviation_below_tolerance_is_candidate(self):
        self._sensor_cfg(tolerance=10)
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot, value=Decimal('12'), measured_at=NOW,
                external_measurement_id='mx-cand-0',
            ),
            ObservationInput(
                cold_spot=self.spot, value=Decimal('5'),
                measured_at=NOW + timedelta(minutes=3),
                external_measurement_id='mx-cand-3',
            ),
        ])
        ep = AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.SENSOR,
        )
        self.assertIsNone(ep.triggered_at)
        self.assertEqual(
            self.client.get(reverse('alarm_episode_detail', args=[ep.pk])).status_code,
            404,
        )

    def test_sensor_above_max_triggers_after_tolerance(self):
        self._sensor_cfg(tolerance=10)
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot, value=Decimal('12'), measured_at=NOW,
                external_measurement_id='mx-hi-0',
            ),
            ObservationInput(
                cold_spot=self.spot, value=Decimal('13'),
                measured_at=NOW + timedelta(minutes=10),
                external_measurement_id='mx-hi-10',
            ),
        ])
        ep = AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.SENSOR,
        )
        self.assertEqual(ep.type, AlarmEpisode.Type.TEMP_HIGH)
        self.assertTrue(ep.is_active_alarm)
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertContains(detail, 'Aktivan alarm')
        self._assert_no_ack_ob01(detail)

    def test_sensor_below_min_triggers_after_tolerance(self):
        self._sensor_cfg(tolerance=10)
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot, value=Decimal('0'), measured_at=NOW,
                external_measurement_id='mx-lo-0',
            ),
            ObservationInput(
                cold_spot=self.spot, value=Decimal('-1'),
                measured_at=NOW + timedelta(minutes=10),
                external_measurement_id='mx-lo-10',
            ),
        ])
        ep = AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.SENSOR,
        )
        self.assertEqual(ep.type, AlarmEpisode.Type.TEMP_LOW)
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self._assert_no_ack_ob01(detail)

    def test_sensor_one_good_reading_does_not_recover(self):
        self._sensor_cfg(tolerance=10, recovery=2)
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot, value=Decimal('12'), measured_at=NOW,
                external_measurement_id='mx-1g-0',
            ),
            ObservationInput(
                cold_spot=self.spot, value=Decimal('13'),
                measured_at=NOW + timedelta(minutes=10),
                external_measurement_id='mx-1g-10',
            ),
            ObservationInput(
                cold_spot=self.spot, value=Decimal('5'),
                measured_at=NOW + timedelta(minutes=11),
                external_measurement_id='mx-1g-11',
            ),
        ])
        ep = AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.SENSOR,
        )
        self.assertIsNone(ep.recovered_at)
        self.assertTrue(ep.is_active_alarm)

    def test_sensor_two_good_readings_recover_then_reaction_resolves(self):
        self._sensor_cfg(tolerance=10, recovery=2)
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot, value=Decimal('12'), measured_at=NOW,
                external_measurement_id='mx-rec-0',
            ),
            ObservationInput(
                cold_spot=self.spot, value=Decimal('13'),
                measured_at=NOW + timedelta(minutes=10),
                external_measurement_id='mx-rec-10',
            ),
            ObservationInput(
                cold_spot=self.spot, value=Decimal('6'),
                measured_at=NOW + timedelta(minutes=11),
                external_measurement_id='mx-rec-11',
            ),
            ObservationInput(
                cold_spot=self.spot, value=Decimal('5'),
                measured_at=NOW + timedelta(minutes=12),
                external_measurement_id='mx-rec-12',
            ),
        ])
        ep = AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.SENSOR,
        )
        self.assertIsNotNone(ep.recovered_at)
        needs = self.client.get(reverse('alerts') + '?tab=needs')
        self.assertEqual(needs.context['episode_counts']['needs_handling'], 1)

        record_alarm_reaction(self.org, self.staff, ep, 'Proverena brtva')
        history = self.client.get(reverse('alerts') + '?tab=history')
        self.assertEqual(history.context['episode_counts']['history'], 1)
        self.assertContains(history, 'Rešeno')
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self._assert_no_ack_ob01(detail)
        self.assertNotContains(detail, 'Sačuvaj reakciju')

    def test_sensor_same_simple_ui_and_close_rule(self):
        """Reaction first, then recovery — isti UI/close model kao ručni."""
        self._sensor_cfg()
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot, value=Decimal('12'), measured_at=NOW,
                external_measurement_id='simple-s0',
            ),
            ObservationInput(
                cold_spot=self.spot, value=Decimal('13'),
                measured_at=NOW + timedelta(minutes=10),
                external_measurement_id='simple-s10',
            ),
        ])
        ep = AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.SENSOR,
        )
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertContains(detail, 'Automatski senzor')
        self._assert_no_ack_ob01(detail)
        self.assertContains(detail, 'Jedina obavezna ljudska akcija')

        record_alarm_reaction(self.org, self.staff, ep, 'Proverena brtva')
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot, value=Decimal('6'),
                measured_at=NOW + timedelta(minutes=11),
                external_measurement_id='simple-s11',
            ),
            ObservationInput(
                cold_spot=self.spot, value=Decimal('5'),
                measured_at=NOW + timedelta(minutes=12),
                external_measurement_id='simple-s12',
            ),
        ])
        ep.refresh_from_db()
        self.assertIsNotNone(ep.recovered_at)
        board = self.client.get(reverse('alerts') + '?tab=history')
        self.assertEqual(board.context['episode_counts']['history'], 1)

    def test_owner_admin_close_buried_in_tech_details(self):
        record_temperature(self.org, self.staff, self.spot, '9.0', when=NOW)
        ep = AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.MANUAL,
        )
        self.client.force_login(self.owner)
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertContains(detail, 'Tehnički detalji')
        self.assertContains(detail, 'Administrativno zatvaranje (izuzetak)')
        html = detail.content.decode()
        self.assertGreater(html.find('Administrativno zatvori alarm'), html.find('Tehnički detalji'))

    # —— t1 + OOR ——

    def test_t1_duty_closes_on_oor_manual_but_alarm_stays(self):
        spots = list(
            ColdSpot.objects.filter(organization=self.org, is_active=True)
            .order_by('sort_order', 'pk')
        )
        self.assertGreaterEqual(len(spots), 2)
        for spot in spots[:-1]:
            record_temperature(self.org, self.staff, spot, '5.0', when=NOW)
        last = spots[-1]
        record_temperature(self.org, self.staff, last, '11.0', when=NOW)

        occ = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task__definition__code='t1',
            period_start=NOW.date(),
        )
        self.assertEqual(occ.status, TaskOccurrence.Status.DONE)

        ep = AlarmEpisode.objects.get(
            organization=self.org,
            cold_spot=last,
            source=AlarmEpisode.Source.MANUAL,
        )
        self.assertTrue(ep.is_active_alarm)
        reading = TemperatureReading.objects.get(cold_spot=last, work_date=NOW.date())
        self.assertFalse(reading.is_within_limits)
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self._assert_no_ack_ob01(detail)
