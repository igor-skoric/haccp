"""B9: deterministički 7-dnevni t1 lifecycle (SQLite-safe, bez IoT)."""

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from ops.models import (
    AlarmEpisode,
    AlarmEpisodeReaction,
    ColdSpot,
    ColdSpotConfigurationEvent,
    TaskOccurrence,
    TemperatureDutyObligation,
    TemperatureReading,
)
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.task_scheduler import sync_organization_tasks
from ops.temperatures import (
    create_measurement_position,
    record_temperature,
    set_cold_spot_active,
    update_cold_spot_config,
)
from ops.temperature_duty import (
    close_temperature_duty_if_complete,
    ensure_temperature_duty_obligations,
    exempt_obligation,
)
from organizations.archiving import archive_organization, reactivate_organization
from organizations.models import Industry, Organization, OrganizationLifecycleEvent, Room

DAY1 = datetime(2026, 11, 16, 9, 0, tzinfo=BELGRADE)  # pon
DAY2 = datetime(2026, 11, 17, 9, 0, tzinfo=BELGRADE)
DAY3 = datetime(2026, 11, 18, 9, 0, tzinfo=BELGRADE)
DAY4 = datetime(2026, 11, 19, 9, 0, tzinfo=BELGRADE)
DAY5 = datetime(2026, 11, 20, 9, 0, tzinfo=BELGRADE)
DAY5_END = datetime(2026, 11, 20, 23, 59, tzinfo=BELGRADE)
DAY6 = datetime(2026, 11, 21, 9, 0, tzinfo=BELGRADE)
DAY7 = datetime(2026, 11, 22, 9, 0, tzinfo=BELGRADE)
DAY7_REACT = datetime(2026, 11, 22, 15, 0, tzinfo=BELGRADE)


class B9T1SevenDayLifecycleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        self.org = Organization.objects.create(
            name='B9 Lifecycle',
            industry=self.industry,
            tasks_started_on=DAY1.date(),
        )
        self.other = Organization.objects.create(
            name='B9 Other',
            industry=self.industry,
            tasks_started_on=DAY1.date(),
        )
        self.owner = User.objects.create_user(
            username='b9-owner',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
        )
        self.staff = User.objects.create_user(
            username='b9-staff',
            password='test-pass',
            organization=self.org,
            role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=DAY1.date())
        assign_organization_tasks(self.other, on_date=DAY1.date())
        room = Room.objects.create(
            organization=self.org,
            name='B9 sala',
            sort_order=1,
        )
        self.spots = []
        for i in range(5):
            spot = create_measurement_position(
                self.org,
                self.owner,
                f'B9 pozicija {i + 1}',
                room=room,
                when=DAY1,
            )
            self.spots.append(spot)

    def _t1(self, day):
        return TaskOccurrence.objects.get(
            organization=self.org,
            organization_task__definition__code='t1',
            period_start=day,
        )

    def _sync(self, when):
        with patch('django.utils.timezone.now', return_value=when):
            sync_organization_tasks(self.org, as_of=when.date(), now=when)
            ensure_occurrences(self.org, today=when.date())
            ensure_temperature_duty_obligations(
                self.org, when.date(), today=when.date(), now=when,
            )

    def test_seven_day_manual_lifecycle(self):
        # Dan 1: sva merenja → DONE
        self._sync(DAY1)
        for spot in self.spots:
            record_temperature(self.org, self.staff, spot, '4.0', when=DAY1)
        close_temperature_duty_if_complete(self.org, self.staff, DAY1, day=DAY1.date())
        self.assertEqual(self._t1(DAY1.date()).status, TaskOccurrence.Status.DONE)
        day1_evidence = list(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=DAY1.date(),
            ).values_list('pk', 'satisfied_reading_id', 'evidence_min_c', 'evidence_max_c')
        )

        # Dan 2: OOR + DONE, incident ostaje otvoren
        self._sync(DAY2)
        for spot in self.spots[:-1]:
            record_temperature(self.org, self.staff, spot, '4.0', when=DAY2)
        record_temperature(self.org, self.staff, self.spots[-1], '12.0', when=DAY2)
        close_temperature_duty_if_complete(self.org, self.staff, DAY2, day=DAY2.date())
        self.assertEqual(self._t1(DAY2.date()).status, TaskOccurrence.Status.DONE)
        open_eps = AlarmEpisode.objects.filter(
            organization=self.org, recovered_at__isnull=True,
        )
        self.assertTrue(open_eps.exists())

        # Dan 3: mešoviti režim — sensor mode zamrznut; backup manual sa kontekstom
        self._sync(DAY3)
        # Obriši današnje obaveze da se evidence_mode zamrzne nakon monitoring izmene.
        TemperatureDutyObligation.objects.filter(
            organization=self.org, work_date=DAY3.date(),
        ).unsafe_hard_delete()
        sensor_spot = self.spots[0]
        update_cold_spot_config(
            self.org,
            self.owner,
            sensor_spot,
            monitoring_enabled=True,
            device_id='B9-SENSOR-1',
            reason='B9 mešoviti režim',
            when=DAY3,
        )
        ensure_temperature_duty_obligations(
            self.org, DAY3.date(), today=DAY3.date(), now=DAY3,
        )
        sensor_obl = TemperatureDutyObligation.objects.get(
            cold_spot=sensor_spot, work_date=DAY3.date(),
        )
        self.assertEqual(
            sensor_obl.evidence_mode,
            TemperatureDutyObligation.EvidenceMode.SENSOR,
        )
        sensor_fault = AlarmEpisode.objects.create(
            organization=self.org,
            cold_spot=sensor_spot,
            parameter='temperature',
            type=AlarmEpisode.Type.SENSOR_FAULT,
            source=AlarmEpisode.Source.SENSOR,
            started_at=DAY3,
            triggered_at=DAY3,
            snapshot_min_c=Decimal('2.0'),
            snapshot_max_c=Decimal('8.0'),
        )
        for spot in self.spots[1:]:
            record_temperature(self.org, self.staff, spot, '4.0', when=DAY3)
        # Rezervni manual (nema IoT ingest) — ne zatvara senzorski incident.
        record_temperature(
            self.org,
            self.staff,
            sensor_spot,
            '4.0',
            when=DAY3,
            manual_context='sensor_outage',
        )
        close_temperature_duty_if_complete(self.org, self.staff, DAY3, day=DAY3.date())
        self.assertEqual(self._t1(DAY3.date()).status, TaskOccurrence.Status.DONE)
        sensor_fault.refresh_from_db()
        self.assertIsNone(sensor_fault.recovered_at)

        # Dan 4: deaktivacija neizmerene + izuzeće → DONE
        self._sync(DAY4)
        unused = self.spots[-1]
        for spot in self.spots[:-1]:
            record_temperature(
                self.org,
                self.staff,
                spot,
                '4.0',
                when=DAY4,
                manual_context='sensor_outage' if spot.monitoring_enabled else '',
            )
        set_cold_spot_active(
            self.org, self.owner, unused, is_active=False, when=DAY4, reason='Servis B9',
        )
        row = TemperatureDutyObligation.objects.get(
            organization=self.org, cold_spot=unused, work_date=DAY4.date(),
        )
        if row.satisfied_reading_id is None and row.exempted_at is None:
            exempt_obligation(row, self.owner, reason='temporarily_unused', when=DAY4)
        close_temperature_duty_if_complete(self.org, self.staff, DAY4, day=DAY4.date())
        self.assertEqual(self._t1(DAY4.date()).status, TaskOccurrence.Status.DONE)
        set_cold_spot_active(
            self.org, self.owner, unused, is_active=True, when=DAY4, reason='povratak',
        )

        # Dan 5: bez prijave — scheduler formira obaveze; MISSED se vidi sledećeg dana
        self._sync(DAY5)
        self.assertTrue(
            TemperatureDutyObligation.objects.filter(
                organization=self.org, work_date=DAY5.date(),
            ).exists()
        )
        self.assertEqual(self._t1(DAY5.date()).status, TaskOccurrence.Status.OPEN)

        # Dan 6: catch-up → Dan 5 MISSED; promena konfiguracije + audit
        # A2e: granice samo bez otvorene epizode (sensor_fault na spots[0] blokira granice).
        self._sync(DAY6)
        self.assertEqual(self._t1(DAY5.date()).status, TaskOccurrence.Status.MISSED)
        for spot in self.spots[:2]:
            has_open = AlarmEpisode.objects.filter(
                organization=self.org,
                cold_spot=spot,
                recovered_at__isnull=True,
            ).exists()
            fields = {
                'monitoring_enabled': True,
                'reason': 'B9 usklađivanje granica',
                'when': DAY6,
            }
            if not has_open:
                fields['temp_min_c'] = Decimal('0.0')
                fields['temp_max_c'] = Decimal('5.0')
            update_cold_spot_config(self.org, self.owner, spot, **fields)
        self.assertTrue(
            ColdSpotConfigurationEvent.objects.filter(
                organization=self.org,
                event_type=ColdSpotConfigurationEvent.EventType.UPDATED,
                reason='B9 usklađivanje granica',
            ).exists()
        )
        self.assertEqual(
            list(
                TemperatureDutyObligation.objects.filter(
                    organization=self.org, work_date=DAY1.date(),
                ).values_list('pk', 'satisfied_reading_id', 'evidence_min_c', 'evidence_max_c')
            ),
            day1_evidence,
        )
        for spot in ColdSpot.objects.filter(organization=self.org, is_active=True):
            spot.refresh_from_db()
            record_temperature(
                self.org,
                self.staff,
                spot,
                '3.0',
                when=DAY6,
                manual_context='sensor_outage' if spot.monitoring_enabled else '',
            )
        close_temperature_duty_if_complete(self.org, self.staff, DAY6, day=DAY6.date())
        self.assertEqual(self._t1(DAY6.date()).status, TaskOccurrence.Status.DONE)

        # Dan 7: arhiva → read-only; reaktivacija bez lažnog MISSED u arhivnom gap-u
        self._sync(DAY7)
        for spot in ColdSpot.objects.filter(organization=self.org, is_active=True):
            spot.refresh_from_db()
            record_temperature(
                self.org,
                self.staff,
                spot,
                '4.0',
                when=DAY7,
                manual_context='sensor_outage' if spot.monitoring_enabled else '',
            )
        close_temperature_duty_if_complete(self.org, self.staff, DAY7, day=DAY7.date())
        # Pomeri OPEN due i zatvori alarme da arhiva ne bude blokirana.
        TaskOccurrence.objects.filter(
            organization=self.org, status=TaskOccurrence.Status.OPEN,
        ).update(due_at=DAY7 + timedelta(hours=8))
        for ep in AlarmEpisode.objects.filter(organization=self.org):
            if ep.recovered_at is None:
                AlarmEpisode.objects.filter(pk=ep.pk).update(recovered_at=DAY7)
            if not ep.reactions.exists():
                AlarmEpisodeReaction.objects.create(
                    episode=ep,
                    note='B9 QA zatvaranje pre arhive',
                    reacted_by=self.owner,
                )
        archive_organization(self.org, self.owner, reason='B9 sezona', now=DAY7)
        self.org.refresh_from_db()
        self.assertTrue(self.org.is_archived)
        with self.assertRaises(ValidationError):
            record_temperature(self.org, self.staff, self.spots[0], '4.0', when=DAY7)
        self.assertTrue(
            OrganizationLifecycleEvent.objects.filter(
                organization=self.org,
                event_type=OrganizationLifecycleEvent.EventType.ARCHIVED,
            ).exists()
        )
        # Istorija audita ostaje.
        self.assertTrue(
            ColdSpotConfigurationEvent.objects.filter(organization=self.org).exists()
        )
        reactivate_organization(self.org, self.owner, now=DAY7_REACT)
        self.org.refresh_from_db()
        self.assertFalse(self.org.is_archived)
        # Nema novog MISSED za dan arhive zbog gap-a.
        missed_after = TaskOccurrence.objects.filter(
            organization=self.org,
            organization_task__definition__code='t1',
            status=TaskOccurrence.Status.MISSED,
            period_start=DAY7.date(),
        )
        # Dan 7 je već DONE pre arhive — ostaje DONE.
        self.assertEqual(self._t1(DAY7.date()).status, TaskOccurrence.Status.DONE)
        self.assertFalse(missed_after.exists())

        # Tenant: druga org nije dirana.
        self.assertFalse(
            TemperatureDutyObligation.objects.filter(organization=self.other).exists()
        )

    def test_settings_history_reachable_for_owner(self):
        self.client.force_login(self.owner)
        page = self.client.get(reverse('settings_section', args=['temperatura']))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Istorija promena')
        self.assertNotContains(page, 'Potvrdi')
