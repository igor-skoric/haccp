"""Etapa 2: /alerti/ prikazuje manual AlarmEpisode; legacy samo bez epizode."""

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from ops.alarm_episodes import (
    ObservationInput,
    process_observations,
    record_alarm_reaction,
)
from ops.models import (
    AlarmEpisode,
    AlarmEpisodeReaction,
    AlarmObservation,
    ColdSpot,
    MeasurementParameter,
    TemperatureReading,
)
from ops.scheduling import assign_organization_tasks, ensure_occurrences
from ops.temperatures import seed_default_cold_spots, open_alerts, record_temperature, update_cold_spot_config
from organizations.models import Industry, Organization, OrganizationSettings

BELGRADE = ZoneInfo('Europe/Belgrade')
NOW = datetime(2026, 11, 18, 15, 0, tzinfo=BELGRADE)


class ManualEpisodeUiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.get(code='kafic')
        cls.org = Organization.objects.create(
            name='Manual UI Org',
            industry=industry,
            tasks_started_on=NOW.date(),
        )
        cls.other = Organization.objects.create(
            name='Manual UI Other',
            industry=industry,
            tasks_started_on=NOW.date(),
        )
        OrganizationSettings.objects.create(
            organization=cls.org,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        OrganizationSettings.objects.create(
            organization=cls.other,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        cls.staff = User.objects.create_user(
            username='man-ui-staff',
            password='test-pass',
            organization=cls.org,
            role=User.Role.STAFF,
        )
        cls.owner = User.objects.create_user(
            username='man-ui-owner',
            password='test-pass',
            organization=cls.org,
            role=User.Role.OWNER,
        )
        cls.other_staff = User.objects.create_user(
            username='man-ui-other',
            password='test-pass',
            organization=cls.other,
            role=User.Role.STAFF,
        )
        seed_default_cold_spots(cls.org)
        seed_default_cold_spots(cls.other)
        assign_organization_tasks(cls.org, on_date=NOW.date())
        ensure_occurrences(cls.org, today=NOW.date())
        cls.spot_a, cls.spot_b = list(
            ColdSpot.objects.filter(organization=cls.org).order_by('sort_order', 'pk')[:2]
        )
        cls.other_spot = ColdSpot.objects.filter(organization=cls.other).first()

    def setUp(self):
        update_cold_spot_config(
            self.org, self.owner, self.spot_a,
            alarm_tolerance_minutes=10, recovery_good_readings=2,
        )
        self.client.force_login(self.staff)

    def freeze(self, moment=NOW):
        """Uskladi timezone.now / localdate / task_clock_date sa fiksnim NOW."""

        def _now():
            return moment

        def _localdate():
            return timezone.localtime(moment, BELGRADE).date()

        return patch.multiple(
            'django.utils.timezone',
            now=_now,
            localdate=_localdate,
        )

    def _manual(self, spot, value, when):
        return record_temperature(self.org, self.staff, spot, value, when=when)

    def _legacy_oor(self, spot, value, when):
        """Stari OB-10 zapis bez AlarmEpisode (nije prošao process_temperature_reading)."""
        reading = TemperatureReading(
            organization=self.org,
            cold_spot=spot,
            work_date=when.date(),
            value_c=Decimal(str(value)),
            min_c=Decimal('2.0'),
            max_c=Decimal('8.0'),
            is_within_limits=False,
            source=TemperatureReading.Source.MANUAL,
            recorded_by=self.staff,
            recorded_at=when,
        )
        reading.save()
        return reading

    def test_ten_oor_one_card_and_counter(self):
        for i in range(10):
            self._manual(self.spot_a, '9.0', NOW + timedelta(minutes=i))
        page = self.client.get(reverse('alerts') + '?tab=active')
        self.assertEqual(page.context['episode_counts']['active'], 1)
        items = page.context['alert_items']
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['kind'], 'episode')
        self.assertEqual(items[0]['source'], AlarmEpisode.Source.MANUAL)
        self.assertEqual(items[0]['violating_reading_count'], 10)
        self.assertContains(page, 'Ručno OB-10')
        self.assertContains(page, reverse('alarm_episode_detail', args=[items[0]['id']]))
        legacy = [
            a for a in open_alerts(self.org, today=NOW.date())
            if a.get('phase') != 'missing'
        ]
        self.assertEqual(legacy, [])

    def test_single_reaction_on_manual_episode(self):
        self._manual(self.spot_a, '9.0', NOW)
        ep = AlarmEpisode.objects.get(source=AlarmEpisode.Source.MANUAL, organization=self.org)
        url = reverse('alarm_episode_react', args=[ep.pk])
        self.client.post(url, {'note': 'Prva reakcija'})
        self.client.force_login(self.owner)
        second = self.client.post(url, {'note': 'Druga reakcija'}, follow=True)
        self.assertEqual(second.status_code, 200)
        self.assertContains(second, 'Prva reakcija')
        self.assertNotContains(second, 'Druga reakcija')
        self.assertContains(second, 'Dozvoljena je samo jedna')
        self.assertEqual(AlarmEpisodeReaction.objects.filter(episode=ep).count(), 1)
        ep.refresh_from_db()
        self.assertEqual(ep.reaction_note, 'Prva reakcija')

    def test_recovered_without_and_with_reaction(self):
        self._manual(self.spot_a, '9.0', NOW)
        self._manual(self.spot_a, '5.0', NOW + timedelta(minutes=10))
        ep = AlarmEpisode.objects.get(organization=self.org, source=AlarmEpisode.Source.MANUAL)
        needs = self.client.get(reverse('alerts') + '?tab=needs')
        self.assertEqual(needs.context['episode_counts']['needs_handling'], 1)
        self.assertContains(needs, 'Potrebna reakcija')
        self.assertEqual(
            {item['tech_status'] for item in needs.context['alert_items']},
            {'Potrebna reakcija'},
        )

        record_alarm_reaction(self.org, self.staff, ep, 'Sve uređeno')
        history = self.client.get(reverse('alerts') + '?tab=history')
        self.assertEqual(history.context['episode_counts']['needs_handling'], 0)
        self.assertEqual(history.context['episode_counts']['history'], 1)
        self.assertEqual(
            {item['tech_status'] for item in history.context['alert_items']},
            {'Rešeno'},
        )

    def test_new_deviation_after_recovery(self):
        self._manual(self.spot_a, '9.0', NOW)
        self._manual(self.spot_a, '5.0', NOW + timedelta(minutes=10))
        self._manual(self.spot_a, '10.0', NOW + timedelta(minutes=30))
        active = self.client.get(reverse('alerts') + '?tab=active')
        self.assertEqual(active.context['episode_counts']['active'], 1)
        self.assertEqual(
            AlarmEpisode.objects.filter(
                organization=self.org, source=AlarmEpisode.Source.MANUAL,
            ).count(),
            2,
        )

    def test_manual_and_sensor_together_no_double_count(self):
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot_a,
                value=Decimal('12'),
                measured_at=NOW,
                external_measurement_id='ui2-0',
            ),
            ObservationInput(
                cold_spot=self.spot_a,
                value=Decimal('13'),
                measured_at=NOW + timedelta(minutes=10),
                external_measurement_id='ui2-10',
            ),
        ])
        self._manual(self.spot_b, '9.0', NOW + timedelta(minutes=15))
        page = self.client.get(reverse('alerts') + '?tab=active')
        self.assertEqual(page.context['episode_counts']['active'], 2)
        self.assertContains(page, 'Automatski senzor')
        self.assertContains(page, 'Ručno OB-10')
        kinds = {item['source'] for item in page.context['alert_items']}
        self.assertEqual(kinds, {AlarmEpisode.Source.SENSOR, AlarmEpisode.Source.MANUAL})

    def test_legacy_toro_without_episode(self):
        with self.freeze():
            legacy = self._legacy_oor(self.spot_a, '9.0', NOW)
            self.assertFalse(
                AlarmObservation.objects.filter(temperature_reading=legacy).exists()
            )
            page = self.client.get(reverse('alerts') + '?tab=active')
            self.assertEqual(page.context['episode_counts']['active'], 1)
            item = page.context['alert_items'][0]
            self.assertEqual(item['kind'], 'legacy')
            self.assertEqual(item['reading_id'], legacy.pk)
            self.assertContains(page, 'Legacy')
            self.assertContains(page, 'Sačuvaj reakciju')

    def test_no_double_count_new_and_legacy(self):
        with self.freeze():
            self._manual(self.spot_a, '9.0', NOW)
            self._legacy_oor(self.spot_b, '1.0', NOW)
            page = self.client.get(reverse('alerts') + '?tab=active')
            self.assertEqual(page.context['episode_counts']['active'], 2)
            kinds = {item['kind'] for item in page.context['alert_items']}
            self.assertEqual(kinds, {'episode', 'legacy'})

    def test_episode_detail_and_chart_for_manual(self):
        self._manual(self.spot_a, '9.0', NOW)
        self._manual(self.spot_a, '9.5', NOW + timedelta(minutes=5))
        ep = AlarmEpisode.objects.get(source=AlarmEpisode.Source.MANUAL, organization=self.org)
        detail = self.client.get(reverse('alarm_episode_detail', args=[ep.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, 'Ručno OB-10')
        self.assertContains(detail, 'isti model za ručni i senzorski unos')
        self.assertTrue(detail.context['is_manual_episode'])
        self.assertContains(detail, 'Odstupanja')
        self.assertContains(detail, '2')
        self.assertTrue(detail.context['chart_json'] or detail.context['chart_empty'])

    def test_tenant_isolation_and_permissions(self):
        self._manual(self.spot_a, '9.0', NOW)
        ep = AlarmEpisode.objects.get(organization=self.org, source=AlarmEpisode.Source.MANUAL)
        self.client.force_login(self.other_staff)
        self.assertEqual(
            self.client.get(reverse('alarm_episode_detail', args=[ep.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                reverse('alarm_episode_react', args=[ep.pk]),
                {'note': 'Tuđe'},
            ).status_code,
            404,
        )

    def test_csrf_and_get_readonly(self):
        self._manual(self.spot_a, '9.0', NOW)
        ep = AlarmEpisode.objects.get(organization=self.org, source=AlarmEpisode.Source.MANUAL)
        before = AlarmEpisodeReaction.objects.count()
        self.assertEqual(self.client.get(reverse('alarm_episode_detail', args=[ep.pk])).status_code, 200)
        self.assertEqual(AlarmEpisodeReaction.objects.count(), before)
        csrf = self.client_class(enforce_csrf_checks=True)
        csrf.force_login(self.staff)
        self.assertEqual(
            csrf.post(reverse('alarm_episode_react', args=[ep.pk]), {'note': 'x'}).status_code,
            403,
        )

    def test_temperature_board_shows_active_manual_episode(self):
        self._manual(self.spot_a, '11.0', NOW)
        page = self.client.get(reverse('temperatures'))
        self.assertContains(page, 'Aktivan alarm')
        self.assertContains(page, reverse(
            'alarm_episode_detail',
            args=[AlarmEpisode.objects.get(organization=self.org).pk],
        ))

    def test_t1_still_completes(self):
        from ops.models import TaskOccurrence

        spots = list(
            ColdSpot.objects.filter(organization=self.org, is_active=True).order_by(
                'sort_order', 'pk',
            )
        )
        occurrence = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task__definition__code='t1',
            period_start=NOW.date(),
        )
        for spot in spots:
            self._manual(spot, '4.0', NOW)
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.status, TaskOccurrence.Status.DONE)
