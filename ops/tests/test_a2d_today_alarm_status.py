"""A2d: aktivni alarmi na /danas/ nezavisno od datuma i reakcije."""

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from ops.alarm_episodes import ObservationInput, process_observations, record_alarm_reaction
from ops.corrective_actions import (
    create_draft_from_alarm_episode,
    execute_corrective_action,
    open_corrective_action,
    verify_corrective_action,
)
from ops.models import AlarmEpisode, TaskOccurrence
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.temperatures import seed_default_cold_spots, record_temperature, update_cold_spot_config
from organizations.models import Industry, Organization, OrganizationSettings

DAY1 = datetime(2026, 11, 18, 10, 0, tzinfo=BELGRADE)
DAY2 = datetime(2026, 11, 19, 10, 0, tzinfo=BELGRADE)
DAY3 = datetime(2026, 11, 20, 10, 0, tzinfo=BELGRADE)


class A2dTodayAlarmStatusTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.get(code='kafic')
        cls.org = Organization.objects.create(
            name='A2d Today Org',
            industry=industry,
            tasks_started_on=DAY1.date(),
        )
        cls.other = Organization.objects.create(
            name='A2d Other Org',
            industry=industry,
            tasks_started_on=DAY1.date(),
        )
        for org in (cls.org, cls.other):
            OrganizationSettings.objects.create(
                organization=org,
                temp_min_c=Decimal('2.0'),
                temp_max_c=Decimal('8.0'),
            )
        cls.staff = User.objects.create_user(
            username='a2d-staff', password='x',
            organization=cls.org, role=User.Role.STAFF,
        )
        cls.owner = User.objects.create_user(
            username='a2d-owner', password='x',
            organization=cls.org, role=User.Role.OWNER,
        )
        cls.other_staff = User.objects.create_user(
            username='a2d-other', password='x',
            organization=cls.other, role=User.Role.STAFF,
        )
        seed_default_cold_spots(cls.org)
        seed_default_cold_spots(cls.other)
        assign_organization_tasks(cls.org, on_date=DAY1.date())
        ensure_occurrences(cls.org, today=DAY1.date())
        cls.spots = list(
            cls.org.cold_spots.filter(is_active=True).order_by('sort_order', 'pk')
        )
        cls.spot = cls.spots[0]
        cls.spot_b = cls.spots[1]

    def setUp(self):
        self.client.force_login(self.staff)

    def freeze(self, moment):
        def _now():
            return moment

        def _localdate():
            return timezone.localtime(moment, BELGRADE).date()

        return patch.multiple(
            'django.utils.timezone',
            now=_now,
            localdate=_localdate,
        )

    def _home(self, moment=DAY1):
        with self.freeze(moment):
            return self.client.get(reverse('today'))

    def _oor(self, spot, when, value='9.0'):
        return record_temperature(self.org, self.staff, spot, value, when=when)

    def _ok(self, spot, when, value='5.0'):
        return record_temperature(self.org, self.staff, spot, value, when=when)

    def test_active_alarm_started_today(self):
        self._oor(self.spot, DAY1)
        home = self._home(DAY1)
        self.assertEqual(home.context['attention']['primary']['kind'], 'episode')
        self.assertEqual(home.context['temp_status']['tone'], 'bad')
        self.assertEqual(home.context['temp_status']['label'], 'Aktivan alarm')
        self.assertEqual(home.context['temp_status']['episode_count'], 1)
        self.assertEqual(home.context['temp_status']['spot_count'], 1)
        self.assertContains(home, 'Potrebna pažnja')

    def test_active_alarm_started_yesterday(self):
        self._oor(self.spot, DAY1)
        # Dan 2: ostale pozicije izmerene u granicama — alarm i dalje kritičan.
        for spot in self.spots[1:]:
            self._ok(spot, DAY2)
        home = self._home(DAY2)
        self.assertEqual(home.context['attention']['primary']['kind'], 'episode')
        self.assertEqual(home.context['temp_status']['tone'], 'bad')
        self.assertEqual(home.context['temp_status']['label'], 'Aktivan alarm')
        self.assertNotEqual(home.context['temp_status']['tone'], 'ok')
        self.assertIn('poslednje', home.context['attention']['primary']['detail'])

    def test_active_alarm_spans_multiple_days(self):
        self._oor(self.spot, DAY1)
        self._oor(self.spot, DAY1 + timedelta(hours=6), value='10.0')
        self._oor(self.spot, DAY2, value='11.0')
        home = self._home(DAY3)
        ep = AlarmEpisode.objects.get(organization=self.org, recovered_at__isnull=True)
        self.assertEqual(ep.violating_reading_count, 3)
        self.assertEqual(home.context['temp_status']['tone'], 'bad')
        self.assertEqual(home.context['temp_status']['episode_count'], 1)

    def test_reaction_without_remeasurement_stays_critical(self):
        self._oor(self.spot, DAY1)
        ep = AlarmEpisode.objects.get(organization=self.org)
        record_alarm_reaction(self.org, self.staff, ep, 'Proizvodi premešteni')
        home = self._home(DAY2)
        self.assertEqual(home.context['temp_status']['tone'], 'bad')
        self.assertIn('reakcija evidentirana', home.context['attention']['primary']['title'])
        ep.refresh_from_db()
        self.assertTrue(ep.is_active_alarm)

    def test_completed_t1_with_active_alarm_stays_critical(self):
        self._oor(self.spot, DAY1)
        for spot in self.spots[1:]:
            self._ok(spot, DAY1)
        occ = TaskOccurrence.objects.get(
            organization=self.org,
            organization_task__definition__code='t1',
            period_start=DAY1.date(),
        )
        self.assertEqual(occ.status, TaskOccurrence.Status.DONE)
        home = self._home(DAY1)
        self.assertEqual(home.context['temp_status']['tone'], 'bad')
        self.assertEqual(home.context['attention']['primary']['kind'], 'episode')

    def test_closed_ob01_with_active_alarm_stays_critical(self):
        self._oor(self.spot, DAY1)
        ep = AlarmEpisode.objects.get(organization=self.org)
        draft = create_draft_from_alarm_episode(self.org, self.staff, ep)
        opened = open_corrective_action(
            self.org, self.staff, draft,
            food_impact_assessment='Rizik',
            planned_action='Mere',
            responsible_user=self.staff,
            due_at=DAY1 + timedelta(days=1),
        )
        executed = execute_corrective_action(
            self.org, self.staff, opened, execution_note='Urađeno',
        )
        verify_corrective_action(
            self.org, self.owner, executed, passed=True, note='OK',
        )
        home = self._home(DAY2)
        self.assertEqual(home.context['temp_status']['tone'], 'bad')
        ep.refresh_from_db()
        self.assertTrue(ep.is_active_alarm)

    def test_normalized_without_reaction_is_warning(self):
        self._oor(self.spot, DAY1)
        self._ok(self.spot, DAY1 + timedelta(minutes=30))
        home = self._home(DAY1)
        # Reakcija ide u pažnju / alerti — kartica Temperature ne ponavlja alert.
        self.assertEqual(home.context['attention']['primary']['kind'], 'needs')
        self.assertEqual(home.context['attention']['primary']['title'], 'Potrebna reakcija')
        self.assertContains(home, 'Potrebna pažnja')
        self.assertContains(home, 'Svi alerti')
        self.assertNotEqual(home.context['temp_status']['label'], 'Potrebna reakcija')
        self.assertNotIn('normalizovan', home.context['temp_status']['summary'])
        self.assertContains(home, 'class="today-card today-temps"')
        self.assertContains(home, reverse('temperatures'))

    def test_normalized_with_reaction_is_history_ok_if_day_complete(self):
        self._oor(self.spot, DAY1)
        ep = AlarmEpisode.objects.get(organization=self.org)
        record_alarm_reaction(self.org, self.staff, ep, 'Vrata zatvorena')
        self._ok(self.spot, DAY1 + timedelta(minutes=20))
        for spot in self.spots[1:]:
            self._ok(spot, DAY1)
        home = self._home(DAY1)
        self.assertIsNone(home.context['attention'])
        self.assertEqual(home.context['temp_status']['tone'], 'ok')

    def test_missing_daily_measurement_without_alarm(self):
        home = self._home(DAY1)
        self.assertIsNone(home.context['attention'])
        self.assertEqual(home.context['temp_status']['tone'], 'warn')
        self.assertEqual(home.context['temp_status']['label'], 'Nije potvrđeno')

    def test_active_alarm_outranks_missing_and_needs(self):
        self._oor(self.spot, DAY1)
        # Druga epizoda oporavljena bez reakcije
        self._oor(self.spot_b, DAY1, value='1.0')
        self._ok(self.spot_b, DAY1 + timedelta(minutes=15))
        home = self._home(DAY2)
        self.assertEqual(home.context['attention']['primary']['kind'], 'episode')
        self.assertEqual(home.context['attention']['primary']['tone'], 'bad')
        self.assertEqual(home.context['temp_status']['tone'], 'bad')
        kinds = {i['kind'] for i in home.context['attention']['items']}
        self.assertIn('needs', kinds)

    def test_manual_and_sensor_episodes_count_spots_once(self):
        update_cold_spot_config(
            self.org, self.owner, self.spot,
            alarm_tolerance_minutes=10, recovery_good_readings=2, reason='a2d',
        )
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot, value=Decimal('12'), measured_at=DAY1,
                external_measurement_id='a2d-s0',
            ),
            ObservationInput(
                cold_spot=self.spot, value=Decimal('13'),
                measured_at=DAY1 + timedelta(minutes=10),
                external_measurement_id='a2d-s10',
            ),
        ])
        self._oor(self.spot, DAY1 + timedelta(minutes=20), value='9.5')
        home = self._home(DAY1)
        self.assertEqual(home.context['temp_status']['episode_count'], 2)
        self.assertEqual(home.context['temp_status']['spot_count'], 1)
        self.assertEqual(home.context['temp_status']['value'], '1')
        self.assertIn('aktiv', home.context['temp_status']['summary'].lower())

    def test_no_double_count_legacy_when_episode_exists(self):
        self._oor(self.spot, DAY1)
        home = self._home(DAY1)
        kinds = [i['kind'] for i in home.context['attention']['items']]
        self.assertEqual(kinds.count('episode'), 1)
        self.assertNotIn('reading', kinds)
        self.assertNotIn('sensor', kinds)

    def test_tenant_isolation(self):
        self._oor(self.spot, DAY1)
        self.client.force_login(self.other_staff)
        home = self._home(DAY1)
        self.assertIsNone(home.context['attention'])
        self.assertNotEqual(home.context['temp_status']['tone'], 'bad')
        self.assertEqual(home.context['temp_status']['episode_count'], 0)

    def test_archived_org_still_surfaces_active_alarm(self):
        self._oor(self.spot, DAY1)
        # Arhiviranje sa aktivnim alarmom je blokirano preflight-om; simuliraj
        # arhiviran objekat direktno — dashboard ne sme da sakrije kritičan status.
        self.org.archived_at = DAY1
        self.org.archived_by = self.owner
        self.org.archive_reason = 'A2d test arhiva'
        self.org.save(update_fields=['archived_at', 'archived_by', 'archive_reason'])
        home = self._home(DAY1)
        self.assertEqual(home.status_code, 200)
        self.assertEqual(home.context['temp_status']['tone'], 'bad')
        self.assertEqual(home.context['attention']['primary']['kind'], 'episode')

    def test_midnight_does_not_clear_active_alarm(self):
        self._oor(self.spot, DAY1.replace(hour=23, minute=30))
        just_after = DAY2.replace(hour=0, minute=5)
        home = self._home(just_after)
        self.assertEqual(home.context['temp_status']['tone'], 'bad')
        self.assertEqual(home.context['attention']['primary']['kind'], 'episode')
