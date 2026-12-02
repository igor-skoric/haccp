"""B9: integritet HACCP istorije — ORM zaštite i legitimne putanje."""

from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

from django.contrib.admin.sites import AdminSite
from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase

from accounts.models import User
from ops.admin import ColdSpotConfigurationEventAdmin, TemperatureReadingAdmin
from ops.models import (
    AlarmEpisode,
    AlarmEpisodeReaction,
    ColdSpot,
    ColdSpotConfigurationEvent,
    TemperatureDutyObligation,
    TemperatureReading,
)
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.temperatures import seed_default_cold_spots, record_temperature, update_cold_spot_config
from ops.temperature_duty import ensure_temperature_duty_obligations, exempt_obligation
from organizations.archiving import archive_organization
from organizations.models import Industry, Organization, OrganizationLifecycleEvent

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=BELGRADE)
TODAY = NOW.date()


class B9HistoryIntegrityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        self.org = Organization.objects.create(
            name='B9 Integrity',
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.owner = User.objects.create_user(
            username='b9-int-owner',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
        )
        assign_organization_tasks(self.org, on_date=TODAY)
        with patch('django.utils.timezone.now', return_value=NOW):
            seed_default_cold_spots(self.org)
        ensure_occurrences(self.org, today=TODAY)
        ensure_temperature_duty_obligations(self.org, TODAY, today=TODAY, now=NOW)
        self.spot = ColdSpot.objects.filter(organization=self.org, is_active=True).first()
        self.reading = record_temperature(
            self.org, self.owner, self.spot, '4.0', when=NOW,
        )
        self.obl = TemperatureDutyObligation.objects.get(
            organization=self.org, cold_spot=self.spot, work_date=TODAY,
        )
        self.assertIsNotNone(self.obl.satisfied_reading_id)

    def test_locked_reading_blocked(self):
        with self.assertRaises(ValidationError):
            self.reading.value_c = Decimal('99')
            self.reading.save()
        with self.assertRaises(ValidationError):
            TemperatureReading.objects.filter(pk=self.reading.pk).update(value_c=Decimal('1'))
        with self.assertRaises(ValidationError):
            TemperatureReading.objects.filter(pk=self.reading.pk).delete()
        with self.assertRaises(ValidationError):
            self.reading.delete()

    def test_locked_obligation_blocked_but_exemption_path_works(self):
        with self.assertRaises(ValidationError):
            TemperatureDutyObligation.objects.filter(pk=self.obl.pk).update(
                evidence_value_c=Decimal('1.0'),
            )
        other = (
            TemperatureDutyObligation.objects
            .filter(organization=self.org, satisfied_reading__isnull=True)
            .first()
        )
        if other is None:
            # Izmeri sve pa napravi novi dan nije cilj — samo proveri da measured ne može exempt.
            with self.assertRaises(ValidationError):
                exempt_obligation(self.obl, self.owner, reason='removed', when=NOW)
        else:
            exempt_obligation(other, self.owner, reason='temporarily_unused', when=NOW)
            other.refresh_from_db()
            self.assertIsNotNone(other.exempted_at)
            with self.assertRaises(ValidationError):
                TemperatureDutyObligation.objects.filter(pk=other.pk).update(
                    exemption_reason='hack',
                )

    def test_configuration_event_append_only(self):
        update_cold_spot_config(
            self.org,
            self.owner,
            self.spot,
            label=f'{self.spot.label} B9',
            when=NOW,
        )
        ev = ColdSpotConfigurationEvent.objects.filter(cold_spot=self.spot).latest('pk')
        with self.assertRaises(ValidationError):
            ev.reason = 'x'
            ev.save()
        with self.assertRaises(ValidationError):
            ColdSpotConfigurationEvent.objects.filter(pk=ev.pk).update(reason='y')
        with self.assertRaises(ValidationError):
            ColdSpotConfigurationEvent.objects.filter(pk=ev.pk).delete()

    def test_admin_denies_delete_for_locked_and_audit(self):
        request = RequestFactory().get('/')
        request.user = self.owner
        reading_admin = TemperatureReadingAdmin(TemperatureReading, AdminSite())
        self.assertFalse(reading_admin.has_delete_permission(request, self.reading))
        cfg_admin = ColdSpotConfigurationEventAdmin(
            ColdSpotConfigurationEvent, AdminSite(),
        )
        self.assertFalse(cfg_admin.has_add_permission(request))
        self.assertFalse(cfg_admin.has_change_permission(request))
        self.assertFalse(cfg_admin.has_delete_permission(request))

    def test_alarm_reaction_survives_and_config_change_does_not_recover(self):
        episode = AlarmEpisode.objects.create(
            organization=self.org,
            cold_spot=self.spot,
            parameter='temperature',
            type=AlarmEpisode.Type.TEMP_HIGH,
            started_at=NOW,
            triggered_at=NOW,
            snapshot_min_c=Decimal('2.0'),
            snapshot_max_c=Decimal('8.0'),
        )
        AlarmEpisodeReaction.objects.create(
            episode=episode,
            note='Reakcija B9',
            reacted_by=self.owner,
        )
        # A2e: promena granica blokirana dok je epizoda otvorena.
        with self.assertRaises(ValidationError):
            update_cold_spot_config(
                self.org,
                self.owner,
                self.spot,
                temp_min_c=Decimal('0.0'),
                temp_max_c=Decimal('4.0'),
                reason='B9 granice',
                when=NOW,
            )
        # Dozvoljena ne-granica izmena ne sme da „oporavi“ alarm ni obriše reakciju.
        update_cold_spot_config(
            self.org,
            self.owner,
            self.spot,
            label=f'{self.spot.label} B9',
            when=NOW,
        )
        episode.refresh_from_db()
        self.assertIsNone(episode.recovered_at)
        self.assertEqual(episode.reactions.count(), 1)

    def test_lifecycle_event_created_on_archive(self):
        from ops.models import TaskOccurrence
        from datetime import timedelta
        for spot in ColdSpot.objects.filter(organization=self.org, is_active=True):
            if not TemperatureDutyObligation.objects.filter(
                organization=self.org, cold_spot=spot, work_date=TODAY,
                satisfied_reading__isnull=False,
            ).exists():
                record_temperature(self.org, self.owner, spot, '4.0', when=NOW)
        TaskOccurrence.objects.filter(
            organization=self.org, status=TaskOccurrence.Status.OPEN,
        ).update(due_at=NOW + timedelta(hours=8))
        archive_organization(self.org, self.owner, reason='B9 QA', now=NOW)
        self.assertTrue(
            OrganizationLifecycleEvent.objects.filter(
                organization=self.org,
                event_type=OrganizationLifecycleEvent.EventType.ARCHIVED,
            ).exists()
        )
