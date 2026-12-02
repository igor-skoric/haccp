"""Etapa 1 OB-01: modeli, ograničenja integriteta, numeracija, verifikacija.

Bez UI i bez statusnog servisa — samo model/clean/DB constraint ponašanje.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from accounts.models import User
from ops.alarm_episodes import ObservationInput, process_observations
from ops.models import (
    AlarmEpisode,
    CorrectiveAction,
    CorrectiveActionEvent,
    GoodsReceipt,
    GoodsReceiptLine,
    HygieneCheck,
    MeasurementParameter,
    TemperatureReading,
)
from ops.temperatures import seed_default_cold_spots, record_temperature
from organizations.models import Industry, Organization, OrganizationSettings

BELGRADE = ZoneInfo('Europe/Belgrade')


class CorrectiveActionModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry, _ = Industry.objects.get_or_create(
            code='ob01-m', defaults={'name': 'OB01 Models'},
        )
        cls.org = Organization.objects.create(name='OB01 Org', industry=industry)
        cls.org_b = Organization.objects.create(name='OB01 Other', industry=industry)
        OrganizationSettings.objects.create(
            organization=cls.org,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        OrganizationSettings.objects.create(
            organization=cls.org_b,
            temp_min_c=Decimal('2.0'),
            temp_max_c=Decimal('8.0'),
        )
        cls.owner = User.objects.create_user(
            username='ob01-owner', password='x',
            organization=cls.org, role=User.Role.OWNER,
        )
        cls.staff = User.objects.create_user(
            username='ob01-staff', password='x',
            organization=cls.org, role=User.Role.STAFF,
        )
        cls.staff_b = User.objects.create_user(
            username='ob01-staff-b', password='x',
            organization=cls.org_b, role=User.Role.STAFF,
        )
        seed_default_cold_spots(cls.org)
        seed_default_cold_spots(cls.org_b)
        cls.spot = cls.org.cold_spots.order_by('pk').first()
        cls.spot_b = cls.org_b.cold_spots.order_by('pk').first()

    def setUp(self):
        self.t0 = datetime(2026, 11, 17, 10, 0, tzinfo=BELGRADE)

    def _manual(self, **overrides):
        data = {
            'organization': self.org,
            'status': CorrectiveAction.Status.DRAFT,
            'detected_at': self.t0,
            'source_type': CorrectiveAction.SourceType.MANUAL,
            'nonconformity_description': 'Ručno uočena neusaglašenost',
            'created_by': self.staff,
        }
        data.update(overrides)
        return CorrectiveAction(**data)

    def _alarm_episode(self):
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot,
                value=Decimal('12'),
                measured_at=self.t0,
                parameter=MeasurementParameter.TEMPERATURE,
                external_measurement_id='ob01-a1',
            ),
            ObservationInput(
                cold_spot=self.spot,
                value=Decimal('13'),
                measured_at=self.t0 + timedelta(minutes=10),
                parameter=MeasurementParameter.TEMPERATURE,
                external_measurement_id='ob01-a2',
            ),
        ])
        return AlarmEpisode.objects.get(organization=self.org, cold_spot=self.spot)

    def _reading(self, org=None, spot=None, user=None):
        org = org or self.org
        spot = spot or self.spot
        user = user or self.staff
        return record_temperature(org, user, spot, Decimal('11.0'), when=self.t0)

    def _hygiene(self, org=None, user=None):
        org = org or self.org
        user = user or self.staff
        return HygieneCheck.objects.create(
            organization=org,
            work_date=self.t0.date(),
            created_by=user,
        )

    def _receipt(self, org=None, user=None):
        org = org or self.org
        user = user or self.staff
        receipt = GoodsReceipt.objects.create(
            organization=org,
            received_on=self.t0.date(),
            created_by=user,
        )
        GoodsReceiptLine.objects.create(
            goods_receipt=receipt,
            sort_order=1,
            raw_material='Brašno',
            manufacturer='Mlin',
            lot_number='L1',
            quantity='10 kg',
            visual_check=GoodsReceiptLine.Check.NOT_OK,
            product_safety=GoodsReceiptLine.Check.OK,
        )
        return receipt

    def test_manual_draft_create(self):
        action = self._manual()
        action.save()
        self.assertEqual(action.status, CorrectiveAction.Status.DRAFT)
        self.assertEqual(action.number, '')
        self.assertIsNone(action.number_year)
        self.assertTrue(action.is_active)
        self.assertIsNone(action.primary_source)

    def test_number_unique_per_organization_and_year(self):
        a = self._manual(
            number='2026-001',
            number_year=2026,
            status=CorrectiveAction.Status.OPEN,
        )
        a.save()
        dup = self._manual(
            number='2026-001',
            number_year=2026,
            status=CorrectiveAction.Status.OPEN,
            nonconformity_description='Drugi',
        )
        with self.assertRaises(ValidationError):
            dup.save()
        other_year = self._manual(
            number='2025-001',
            number_year=2025,
            status=CorrectiveAction.Status.OPEN,
            nonconformity_description='Prošla godina',
        )
        other_year.save()
        other_org = self._manual(
            organization=self.org_b,
            created_by=self.staff_b,
            number='2026-001',
            number_year=2026,
            status=CorrectiveAction.Status.OPEN,
            nonconformity_description='Drugi objekat',
        )
        other_org.save()
        self.assertEqual(
            CorrectiveAction.objects.filter(number='2026-001').count(),
            2,
        )

    def test_source_alarm_episode_same_org(self):
        ep = self._alarm_episode()
        action = self._manual(
            source_type=CorrectiveAction.SourceType.ALARM_EPISODE,
            alarm_episode=ep,
            nonconformity_description='Temperatura iznad granice',
        )
        action.save()
        self.assertEqual(action.primary_source, ep)

    def test_source_wrong_org_rejected(self):
        reading_b = self._reading(org=self.org_b, spot=self.spot_b, user=self.staff_b)
        action = self._manual(
            source_type=CorrectiveAction.SourceType.TEMPERATURE_READING,
            temperature_reading=reading_b,
            nonconformity_description='Tuđi OB-10',
        )
        with self.assertRaises(ValidationError) as ctx:
            action.save()
        self.assertIn('temperature_reading', ctx.exception.message_dict)

    def test_exactly_one_primary_source(self):
        ep = self._alarm_episode()
        reading = self._reading()
        action = self._manual(
            source_type=CorrectiveAction.SourceType.ALARM_EPISODE,
            alarm_episode=ep,
            temperature_reading=reading,
            nonconformity_description='Dva izvora',
        )
        with self.assertRaises((ValidationError, IntegrityError)):
            with transaction.atomic():
                action.save()

    def test_manual_cannot_have_source_fk(self):
        ep = self._alarm_episode()
        action = self._manual(alarm_episode=ep)
        with self.assertRaises((ValidationError, IntegrityError)):
            with transaction.atomic():
                action.save()

    def test_one_active_ob01_per_source(self):
        ep = self._alarm_episode()
        first = self._manual(
            source_type=CorrectiveAction.SourceType.ALARM_EPISODE,
            alarm_episode=ep,
            number='2026-010',
            number_year=2026,
            status=CorrectiveAction.Status.OPEN,
            nonconformity_description='Prvi',
        )
        first.save()
        with self.assertRaises((ValidationError, IntegrityError)):
            with transaction.atomic():
                CorrectiveAction.objects.create(
                    organization=self.org,
                    number='2026-011',
                    number_year=2026,
                    status=CorrectiveAction.Status.DRAFT,
                    detected_at=self.t0,
                    source_type=CorrectiveAction.SourceType.ALARM_EPISODE,
                    alarm_episode=ep,
                    nonconformity_description='Duplikat aktivan',
                    created_by=self.staff,
                )

    def test_closed_source_allows_new_active(self):
        ep = self._alarm_episode()
        closed = self._manual(
            source_type=CorrectiveAction.SourceType.ALARM_EPISODE,
            alarm_episode=ep,
            number='2026-020',
            number_year=2026,
            status=CorrectiveAction.Status.CLOSED,
            nonconformity_description='Zatvoren',
            food_impact_assessment='Procenjeno',
            planned_action='Odbačeno',
            executed_by=self.staff,
            executed_at=self.t0 + timedelta(hours=1),
            execution_note='Urađeno',
            verification_result=CorrectiveAction.VerificationResult.PASSED,
            verification_note='OK',
            verified_by=self.owner,
            verified_at=self.t0 + timedelta(hours=2),
            closed_at=self.t0 + timedelta(hours=2),
        )
        closed.save()
        nxt = self._manual(
            source_type=CorrectiveAction.SourceType.ALARM_EPISODE,
            alarm_episode=ep,
            number='2026-021',
            number_year=2026,
            status=CorrectiveAction.Status.OPEN,
            nonconformity_description='Novi nalog posle zatvaranja',
        )
        nxt.save()
        self.assertEqual(
            CorrectiveAction.objects.filter(alarm_episode=ep).count(),
            2,
        )

    def test_cannot_hard_delete_action(self):
        action = self._manual()
        action.save()
        with self.assertRaises(ValidationError):
            action.delete()
        self.assertTrue(CorrectiveAction.objects.filter(pk=action.pk).exists())

    def test_executor_cannot_verify_own_measure(self):
        action = self._manual(
            number='2026-030',
            number_year=2026,
            status=CorrectiveAction.Status.EXECUTED,
            planned_action='Mere',
            executed_by=self.staff,
            executed_at=self.t0,
            execution_note='Sprovedeno',
            verification_result=CorrectiveAction.VerificationResult.PASSED,
            verified_by=self.staff,
            verified_at=self.t0 + timedelta(minutes=5),
        )
        with self.assertRaises(ValidationError) as ctx:
            action.save()
        self.assertIn('verified_by', ctx.exception.message_dict)

    def test_successful_verification_can_close(self):
        action = self._manual(
            number='2026-031',
            number_year=2026,
            status=CorrectiveAction.Status.CLOSED,
            food_impact_assessment='Nema rizika posle mere',
            planned_action='Korektivna mera',
            executed_by=self.staff,
            executed_at=self.t0,
            execution_note='Sprovedeno',
            verification_result=CorrectiveAction.VerificationResult.PASSED,
            verification_note='Efikasno',
            verified_by=self.owner,
            verified_at=self.t0 + timedelta(hours=1),
            closed_at=self.t0 + timedelta(hours=1),
        )
        action.save()
        self.assertFalse(action.is_active)
        self.assertEqual(action.verification_result, 'passed')

    def test_failed_verification_does_not_close(self):
        action = self._manual(
            number='2026-032',
            number_year=2026,
            status=CorrectiveAction.Status.CLOSED,
            food_impact_assessment='Rizik',
            planned_action='Mere',
            executed_by=self.staff,
            executed_at=self.t0,
            execution_note='Sprovedeno',
            verification_result=CorrectiveAction.VerificationResult.FAILED,
            verification_note='Nije efikasno',
            verified_by=self.owner,
            verified_at=self.t0 + timedelta(hours=1),
            closed_at=self.t0 + timedelta(hours=1),
        )
        with self.assertRaises(ValidationError):
            action.save()

        kept_open = self._manual(
            number='2026-033',
            number_year=2026,
            status=CorrectiveAction.Status.EXECUTED,
            food_impact_assessment='Rizik',
            planned_action='Mere',
            executed_by=self.staff,
            executed_at=self.t0,
            execution_note='Sprovedeno',
            verification_result=CorrectiveAction.VerificationResult.FAILED,
            verification_note='Nije efikasno',
            verified_by=self.owner,
            verified_at=self.t0 + timedelta(hours=1),
        )
        kept_open.save()
        self.assertTrue(kept_open.is_active)

    def test_sources_ob10_ob11_ob15(self):
        reading = self._reading()
        hygiene = self._hygiene()
        receipt = self._receipt()
        r = self._manual(
            source_type=CorrectiveAction.SourceType.TEMPERATURE_READING,
            temperature_reading=reading,
            nonconformity_description='OB-10',
        )
        r.save()
        h = self._manual(
            source_type=CorrectiveAction.SourceType.HYGIENE_CHECK,
            hygiene_check=hygiene,
            nonconformity_description='OB-11',
        )
        h.save()
        g = self._manual(
            source_type=CorrectiveAction.SourceType.GOODS_RECEIPT,
            goods_receipt=receipt,
            nonconformity_description='OB-15',
        )
        g.save()
        self.assertEqual(r.primary_source, reading)
        self.assertEqual(h.primary_source, hygiene)
        self.assertEqual(g.primary_source, receipt)

    def test_event_append_only(self):
        action = self._manual()
        action.save()
        event = CorrectiveActionEvent.objects.create(
            corrective_action=action,
            event_type=CorrectiveActionEvent.EventType.CREATED,
            actor=self.staff,
            payload={'status': 'draft'},
        )
        event.payload = {'status': 'tampered'}
        with self.assertRaises(ValidationError):
            event.save()
        with self.assertRaises(ValidationError):
            event.delete()
        event.refresh_from_db()
        self.assertEqual(event.payload, {'status': 'draft'})

    def test_tenant_isolation_queryset(self):
        self._manual().save()
        self._manual(
            organization=self.org_b,
            created_by=self.staff_b,
            nonconformity_description='Tuđi',
        ).save()
        self.assertEqual(
            CorrectiveAction.objects.filter(organization=self.org).count(),
            1,
        )
        self.assertEqual(
            CorrectiveAction.objects.filter(organization=self.org_b).count(),
            1,
        )
