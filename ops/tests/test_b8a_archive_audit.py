"""B8A/B8B: destruktivni rizici HACCP istorije — sada moraju prolaziti."""

from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import User
from ops.models import (
    AlarmEpisode,
    ColdSpot,
    CorrectiveAction,
    TemperatureDutyObligation,
    TemperatureReading,
)
from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
from ops.temperatures import seed_default_cold_spots, record_temperature
from organizations.models import Company, Industry, Organization
from organizations.rooms import ensure_room

NOW = datetime(2026, 11, 18, 13, 0, tzinfo=BELGRADE)
TODAY = NOW.date()


class B8AArchiveAuditBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        self.company = Company.objects.create(name='B8A Firma')
        self.org = Organization.objects.create(
            name='B8A Aktivni objekat',
            company=self.company,
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.sibling = Organization.objects.create(
            name='B8A Druga lokacija',
            company=self.company,
            industry=self.industry,
            tasks_started_on=TODAY,
        )
        self.owner = User.objects.create_user(
            username='b8a-owner',
            password='test-pass',
            organization=self.org,
            role=User.Role.OWNER,
        )
        self.platform = User.objects.create_user(
            username='b8a-platform',
            password='test-pass',
            role=User.Role.PLATFORM_ADMIN,
        )
        assign_organization_tasks(self.org, on_date=TODAY)
        with patch('django.utils.timezone.now', return_value=NOW):
            seed_default_cold_spots(self.org)
        ensure_occurrences(self.org, today=TODAY)

    def spots(self):
        return list(
            ColdSpot.objects.filter(organization=self.org, is_active=True)
            .order_by('sort_order', 'pk')
        )

    def seed_haccp_history(self):
        spot = self.spots()[0]
        reading = record_temperature(self.org, self.owner, spot, '4.0', when=NOW)
        episode = AlarmEpisode.objects.create(
            organization=self.org,
            cold_spot=spot,
            parameter='temperature',
            type=AlarmEpisode.Type.TEMP_HIGH,
            started_at=NOW,
            triggered_at=NOW,
            snapshot_min_c=Decimal('2.0'),
            snapshot_max_c=Decimal('8.0'),
        )
        return reading, episode


class B8ADestructivePathRiskTests(B8AArchiveAuditBase):
    def test_risk_owner_location_delete_must_not_wipe_haccp_history(self):
        """Owner delete_location ne sme brisati HACCP istoriju."""
        reading, episode = self.seed_haccp_history()
        reading_id, episode_id = reading.pk, episode.pk
        obl_ids = list(
            TemperatureDutyObligation.objects.filter(organization=self.org)
            .values_list('pk', flat=True)
        )
        self.assertTrue(obl_ids)

        self.client.force_login(self.owner)
        url = reverse('settings_location_detail', args=[self.org.pk])
        response = self.client.post(url, {'action': 'delete_location'})
        self.assertIn(response.status_code, {302, 403})

        self.assertTrue(TemperatureReading.objects.filter(pk=reading_id).exists())
        self.assertTrue(AlarmEpisode.objects.filter(pk=episode_id).exists())
        self.assertTrue(
            TemperatureDutyObligation.objects.filter(pk__in=obl_ids).exists()
        )
        self.assertTrue(Organization.objects.filter(pk=self.org.pk).exists())
        self.org.refresh_from_db()
        self.assertFalse(self.org.is_archived)

    def test_risk_platform_delete_client_must_not_wipe_without_archive(self):
        """Platform delete_client ne sme hard-wipe; objekat ostaje."""
        reading, _ = self.seed_haccp_history()
        reading_id = reading.pk
        self.client.force_login(self.platform)
        url = reverse('platform_client_detail', args=[self.company.pk])
        response = self.client.post(
            url,
            {'action': 'delete_client', 'confirm': 'yes'},
        )
        self.assertIn(response.status_code, {302, 403})
        self.assertTrue(TemperatureReading.objects.filter(pk=reading_id).exists())
        self.assertTrue(Organization.objects.filter(pk=self.org.pk).exists())

    def test_risk_wipe_helper_destroys_locked_t1_evidence(self):
        """Wipe bez HASAP_ALLOW_DESTRUCTIVE_WIPE je blokiran; dokaz ostaje."""
        from organizations.clients import _wipe_location_data

        reading, _ = self.seed_haccp_history()
        obl = TemperatureDutyObligation.objects.filter(
            organization=self.org, satisfied_reading=reading,
        ).first()
        if obl is None:
            for spot in self.spots():
                record_temperature(self.org, self.owner, spot, '4.0', when=NOW)
            obl = TemperatureDutyObligation.objects.filter(
                organization=self.org, satisfied_reading__isnull=False,
            ).first()
        self.assertIsNotNone(obl)
        locked_reading_id = obl.satisfied_reading_id
        self.assertIsNotNone(locked_reading_id)

        with self.assertRaises(PermissionDenied):
            _wipe_location_data(self.org)

        self.assertTrue(TemperatureReading.objects.filter(pk=locked_reading_id).exists())
        self.assertTrue(TemperatureDutyObligation.objects.filter(pk=obl.pk).exists())

    def test_risk_queryset_update_bypasses_locked_reading_save(self):
        """QuerySet.update na zaključanom merenju je blokiran."""
        for spot in self.spots():
            record_temperature(self.org, self.owner, spot, '4.0', when=NOW)
        obl = TemperatureDutyObligation.objects.filter(
            organization=self.org, satisfied_reading__isnull=False,
        ).first()
        self.assertIsNotNone(obl)
        reading = obl.satisfied_reading
        original = reading.value_c
        snapshot = obl.evidence_value_c

        with self.assertRaises(ValidationError):
            TemperatureReading.objects.filter(pk=reading.pk).update(value_c=Decimal('99.9'))
        reading.refresh_from_db()
        self.assertEqual(reading.value_c, original)
        obl.refresh_from_db()
        self.assertEqual(obl.evidence_value_c, snapshot)

    def test_risk_corrective_action_bulk_delete_bypasses_model_guard(self):
        """QuerySet.delete na CorrectiveAction je blokiran."""
        _, episode = self.seed_haccp_history()
        ca = CorrectiveAction.objects.create(
            organization=self.org,
            source_type=CorrectiveAction.SourceType.ALARM_EPISODE,
            alarm_episode=episode,
            status=CorrectiveAction.Status.DRAFT,
            detected_at=NOW,
            created_by=self.owner,
            nonconformity_description='B8A audit rizik',
        )

        with self.assertRaises(ValidationError):
            CorrectiveAction.objects.filter(pk=ca.pk).delete()
        self.assertTrue(CorrectiveAction.objects.filter(pk=ca.pk).exists())


class B8ARoomAndSpotAuditTests(B8AArchiveAuditBase):
    def test_room_delete_blocked_while_spots_exist(self):
        from organizations.rooms import delete_room

        room = ensure_room(self.org, 'B8A Room')
        ColdSpot.objects.filter(organization=self.org).update(room=room)
        with self.assertRaises(ValidationError):
            delete_room(self.org, self.owner, room)

    def test_organization_has_archive_fields(self):
        field_names = {f.name for f in Organization._meta.get_fields()}
        self.assertIn('archived_at', field_names)
        self.assertIn('archived_by', field_names)
        self.assertIn('archive_reason', field_names)
