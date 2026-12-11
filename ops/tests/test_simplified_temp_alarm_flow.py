"""Pojednostavljeni temperaturni alarm: van granica → alarm → jedna reakcija → rešeno na oporavku."""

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
from ops.models import AlarmEpisode, AlarmEpisodeReaction
from ops.temperatures import record_temperature, seed_default_cold_spots, update_cold_spot_config
from organizations.models import Industry, Organization, OrganizationSettings

BELGRADE = ZoneInfo('Europe/Belgrade')
NOW = datetime(2026, 12, 11, 10, 0, tzinfo=BELGRADE)


class SimplifiedTempAlarmFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.get(code='kafic')
        cls.org = Organization.objects.create(name='Simple Alarm Org', industry=industry)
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
        seed_default_cold_spots(cls.org)
        cls.spot = cls.org.cold_spots.order_by('sort_order', 'pk').first()

    def setUp(self):
        self.client.force_login(self.staff)

    def test_manual_out_of_bounds_reaction_then_recovery_resolves(self):
        record_temperature(self.org, self.staff, self.spot, '9.5', when=NOW)
        ep = AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.MANUAL,
        )
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertContains(detail, 'Aktivan alarm')
        self.assertNotContains(detail, 'Potvrdi alarm')
        self.assertNotContains(detail, 'Kreiraj korektivnu meru (OB-01)')
        self.assertContains(detail, 'Sačuvaj reakciju')

        self.client.post(
            reverse('alarm_episode_react', args=[ep.pk]),
            {'note': 'Zatvorena vrata frižidera'},
        )
        ep.refresh_from_db()
        self.assertTrue(ep.has_reaction)
        self.assertIsNone(ep.recovered_at)
        active = self.client.get(reverse('alerts') + '?tab=active')
        self.assertEqual(active.context['episode_counts']['active'], 1)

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

    def test_sensor_same_simple_ui_and_close_rule(self):
        update_cold_spot_config(
            self.org, self.owner, self.spot,
            alarm_tolerance_minutes=10, recovery_good_readings=2,
            reason='simple-flow',
        )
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
        self.assertContains(detail, 'Aktivan alarm')
        self.assertContains(detail, 'Automatski senzor')
        self.assertNotContains(detail, 'Potvrdi alarm')
        self.assertNotContains(detail, 'Kreiraj korektivnu meru (OB-01)')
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
        self.assertEqual(ep.reacted_at is not None, True)
        board = self.client.get(reverse('alerts') + '?tab=history')
        self.assertEqual(board.context['episode_counts']['history'], 1)
        resolved = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertContains(resolved, 'Rešeno')
        self.assertNotContains(resolved, 'Sačuvaj reakciju')

    def test_owner_admin_close_buried_in_tech_details(self):
        record_temperature(self.org, self.staff, self.spot, '9.0', when=NOW)
        ep = AlarmEpisode.objects.get(
            organization=self.org, source=AlarmEpisode.Source.MANUAL,
        )
        self.client.force_login(self.owner)
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertContains(detail, 'Tehnički detalji')
        self.assertContains(detail, 'Administrativno zatvaranje (izuzetak)')
        self.assertContains(detail, 'Administrativno zatvori alarm')
        # Nije primarni CTA — forma je unutar tehničkog folda
        html = detail.content.decode()
        tech_idx = html.find('Tehnički detalji')
        admin_idx = html.find('Administrativno zatvori alarm')
        self.assertGreater(admin_idx, tech_idx)
