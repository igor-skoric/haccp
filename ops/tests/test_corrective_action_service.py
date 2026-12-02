"""Etapa 2 OB-01: servis poslovnog toka (bez UI)."""

from __future__ import annotations

import threading
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from accounts.models import User
from ops.alarm_episodes import ObservationInput, process_observations
from ops.corrective_actions import (
    create_draft_from_alarm_episode,
    create_draft_from_goods_receipt,
    create_draft_from_hygiene_check,
    create_draft_from_temperature_reading,
    create_draft_manual,
    execute_corrective_action,
    open_corrective_action,
    update_corrective_action_draft,
    verify_corrective_action,
)
from ops.models import (
    AlarmEpisode,
    CorrectiveAction,
    CorrectiveActionEvent,
    GoodsReceipt,
    GoodsReceiptLine,
    HygieneCheck,
    MeasurementParameter,
)
from ops.temperatures import seed_default_cold_spots, record_temperature
from organizations.models import Industry, Organization, OrganizationSettings

BELGRADE = ZoneInfo('Europe/Belgrade')


def _is_postgres() -> bool:
    return connection.vendor == 'postgresql'


class _Ob01ServiceFixtures:
    @classmethod
    def _build(cls):
        industry, _ = Industry.objects.get_or_create(
            code='ob01-svc', defaults={'name': 'OB01 Service'},
        )
        org = Organization.objects.create(name='OB01 Svc Org', industry=industry)
        org_b = Organization.objects.create(name='OB01 Svc Other', industry=industry)
        for o in (org, org_b):
            OrganizationSettings.objects.create(
                organization=o,
                temp_min_c=Decimal('2.0'),
                temp_max_c=Decimal('8.0'),
            )
        owner = User.objects.create_user(
            username=f'ob01s-owner-{org.pk}', password='x',
            organization=org, role=User.Role.OWNER,
        )
        staff = User.objects.create_user(
            username=f'ob01s-staff-{org.pk}', password='x',
            organization=org, role=User.Role.STAFF,
        )
        staff_b = User.objects.create_user(
            username=f'ob01s-staff-b-{org_b.pk}', password='x',
            organization=org_b, role=User.Role.STAFF,
        )
        admin = User.objects.create_user(
            username=f'ob01s-admin-{org.pk}', password='x',
            organization=None, role=User.Role.PLATFORM_ADMIN,
        )
        seed_default_cold_spots(org)
        seed_default_cold_spots(org_b)
        spot = org.cold_spots.order_by('pk').first()
        spot_b = org_b.cold_spots.order_by('pk').first()
        return org, org_b, owner, staff, staff_b, admin, spot, spot_b

    def _alarm(self):
        process_observations(self.org, [
            ObservationInput(
                cold_spot=self.spot, value=Decimal('12'), measured_at=self.t0,
                external_measurement_id=f'svc-a-{timezone.now().timestamp()}',
            ),
            ObservationInput(
                cold_spot=self.spot, value=Decimal('13'),
                measured_at=self.t0 + timedelta(minutes=10),
                external_measurement_id=f'svc-b-{timezone.now().timestamp()}',
            ),
        ])
        return AlarmEpisode.objects.get(organization=self.org, cold_spot=self.spot)

    def _reading(self):
        return record_temperature(
            self.org, self.staff, self.spot, Decimal('11.0'), when=self.t0,
        )

    def _hygiene(self):
        return HygieneCheck.objects.create(
            organization=self.org, work_date=self.t0.date(), created_by=self.staff,
        )

    def _receipt(self):
        receipt = GoodsReceipt.objects.create(
            organization=self.org, received_on=self.t0.date(), created_by=self.staff,
        )
        GoodsReceiptLine.objects.create(
            goods_receipt=receipt, sort_order=1,
            raw_material='Brašno', manufacturer='Mlin', lot_number='L1',
            quantity='10 kg',
            visual_check=GoodsReceiptLine.Check.NOT_OK,
            product_safety=GoodsReceiptLine.Check.OK,
            note='oštećena ambalaža',
        )
        receipt.status = GoodsReceipt.Status.DONE
        receipt.completed_by = self.staff
        receipt.completed_at = self.t0
        receipt.save()
        return receipt

    def _open_ready(self, draft, **overrides):
        kwargs = {
            'food_impact_assessment': 'Procenjen rizik za skladištenu robu',
            'planned_action': 'Izdvojiti i oceniti proizvod',
            'responsible_user': self.staff,
            'due_at': self.t0 + timedelta(days=2),
            'when': self.t0 + timedelta(hours=1),
        }
        kwargs.update(overrides)
        return open_corrective_action(self.org, self.staff, draft, **kwargs)


class CorrectiveActionServiceTests(TestCase, _Ob01ServiceFixtures):
    @classmethod
    def setUpTestData(cls):
        (
            cls.org, cls.org_b, cls.owner, cls.staff, cls.staff_b,
            cls.admin, cls.spot, cls.spot_b,
        ) = cls._build()

    def setUp(self):
        self.t0 = datetime(2026, 11, 17, 11, 0, tzinfo=BELGRADE)
        CorrectiveActionEvent.objects.filter(
            corrective_action__organization__in=(self.org, self.org_b),
        ).delete()
        CorrectiveAction.objects.filter(
            organization__in=(self.org, self.org_b),
        ).unsafe_hard_delete()
        AlarmEpisode.objects.filter(organization__in=(self.org, self.org_b)).delete()

    def test_full_happy_path_flow(self):
        draft = create_draft_manual(
            self.org, self.staff,
            nonconformity_description='Ručni problem',
            detected_at=self.t0,
        )
        self.assertEqual(draft.status, CorrectiveAction.Status.DRAFT)
        opened = self._open_ready(draft)
        self.assertEqual(opened.status, CorrectiveAction.Status.OPEN)
        self.assertEqual(opened.number, '2026-001')
        self.assertEqual(opened.number_year, 2026)
        opened_ev = CorrectiveActionEvent.objects.filter(
            corrective_action=opened,
            event_type=CorrectiveActionEvent.EventType.OPENED,
        ).get()
        self.assertEqual(opened_ev.payload.get('opened_by_id'), self.staff.pk)
        self.assertIn('opened_at', opened_ev.payload)

        executed = execute_corrective_action(
            self.org, self.staff, opened,
            execution_note='Proizvod izdvojen i uništen',
            when=self.t0 + timedelta(hours=3),
        )
        self.assertEqual(executed.status, CorrectiveAction.Status.EXECUTED)

        closed = verify_corrective_action(
            self.org, self.owner, executed,
            passed=True,
            note='Mere su efikasne',
            when=self.t0 + timedelta(hours=4),
        )
        self.assertEqual(closed.status, CorrectiveAction.Status.CLOSED)
        self.assertEqual(closed.verification_result, 'passed')
        types = list(
            CorrectiveActionEvent.objects.filter(corrective_action=closed)
            .order_by('at', 'pk')
            .values_list('event_type', flat=True)
        )
        self.assertEqual(
            types,
            ['created', 'opened', 'executed', 'verified_passed', 'closed'],
        )

    def test_create_from_all_source_types(self):
        ep = self._alarm()
        reading = self._reading()
        hygiene = self._hygiene()
        receipt = self._receipt()
        a = create_draft_from_alarm_episode(self.org, self.staff, ep)
        r = create_draft_from_temperature_reading(self.org, self.staff, reading)
        h = create_draft_from_hygiene_check(self.org, self.staff, hygiene)
        g = create_draft_from_goods_receipt(self.org, self.staff, receipt)
        self.assertEqual(a.source_type, 'alarm_episode')
        self.assertEqual(r.source_type, 'temperature_reading')
        self.assertEqual(h.source_type, 'hygiene_check')
        self.assertEqual(g.source_type, 'goods_receipt')
        self.assertEqual(a.alarm_episode_id, ep.pk)

    def test_idempotent_create_from_source(self):
        ep = self._alarm()
        first = create_draft_from_alarm_episode(self.org, self.staff, ep)
        second = create_draft_from_alarm_episode(
            self.org, self.owner, ep,
            nonconformity_description='Drugi pokušaj',
        )
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(
            CorrectiveAction.objects.filter(alarm_episode=ep).count(),
            1,
        )

    def test_wrong_org_source_rejected(self):
        reading_b = record_temperature(
            self.org_b, self.staff_b, self.spot_b, Decimal('11.0'), when=self.t0,
        )
        with self.assertRaises(ValidationError):
            create_draft_from_temperature_reading(self.org, self.staff, reading_b)

    def test_invalid_transitions(self):
        draft = create_draft_manual(
            self.org, self.staff,
            nonconformity_description='X', detected_at=self.t0,
        )
        with self.assertRaises(ValidationError):
            execute_corrective_action(
                self.org, self.staff, draft, execution_note='Premature',
            )
        opened = self._open_ready(draft)
        with self.assertRaises(ValidationError):
            verify_corrective_action(
                self.org, self.owner, opened, passed=True, note='Premature',
            )
        with self.assertRaises(ValidationError):
            open_corrective_action(
                self.org, self.staff, opened,
                food_impact_assessment='a', planned_action='b',
                responsible_user=self.staff, due_at=self.t0,
            )

    def test_open_requires_business_fields(self):
        draft = create_draft_manual(
            self.org, self.staff,
            nonconformity_description='X', detected_at=self.t0,
        )
        with self.assertRaises(ValidationError) as ctx:
            open_corrective_action(self.org, self.staff, draft)
        self.assertIn('food_impact_assessment', ctx.exception.message_dict)

    def test_self_verification_forbidden(self):
        draft = create_draft_manual(
            self.org, self.staff,
            nonconformity_description='X', detected_at=self.t0,
        )
        opened = self._open_ready(draft)
        executed = execute_corrective_action(
            self.org, self.staff, opened, execution_note='Urađeno',
        )
        # Staff nema can_configure — verifikacija zabranjena pre self-check-a.
        with self.assertRaises(PermissionDenied):
            verify_corrective_action(
                self.org, self.staff, executed, passed=True, note='Self',
            )
        with self.assertRaises(PermissionDenied):
            verify_corrective_action(
                self.org, self.staff_b, executed, passed=True, note='Tuđi tenant',
            )

    def test_failed_verification_reopens_for_retry(self):
        draft = create_draft_manual(
            self.org, self.staff,
            nonconformity_description='X', detected_at=self.t0,
        )
        opened = self._open_ready(draft)
        executed = execute_corrective_action(
            self.org, self.staff, opened, execution_note='Prvi pokušaj',
        )
        reopened = verify_corrective_action(
            self.org, self.owner, executed,
            passed=False, note='Nije dovoljno',
        )
        self.assertEqual(reopened.status, CorrectiveAction.Status.OPEN)
        self.assertEqual(reopened.verification_result, 'failed')
        failed_events = CorrectiveActionEvent.objects.filter(
            corrective_action=reopened,
            event_type=CorrectiveActionEvent.EventType.VERIFIED_FAILED,
        )
        self.assertEqual(failed_events.count(), 1)
        self.assertTrue(failed_events.get().payload.get('reopened'))

        executed2 = execute_corrective_action(
            self.org, self.staff, reopened, execution_note='Ispravka',
        )
        self.assertEqual(executed2.status, CorrectiveAction.Status.EXECUTED)
        self.assertEqual(executed2.execution_note, 'Ispravka')
        self.assertEqual(executed2.verification_result, '')
        closed = verify_corrective_action(
            self.org, self.owner, executed2, passed=True, note='Sada OK',
        )
        self.assertEqual(closed.status, CorrectiveAction.Status.CLOSED)
        self.assertGreaterEqual(
            CorrectiveActionEvent.objects.filter(corrective_action=closed).count(),
            6,
        )

    def test_permissions_operate_and_configure(self):
        draft = create_draft_manual(
            self.org, self.staff,
            nonconformity_description='X', detected_at=self.t0,
        )
        opened = self._open_ready(draft)
        executed = execute_corrective_action(
            self.org, self.staff, opened, execution_note='Urađeno',
        )
        with self.assertRaises(PermissionDenied):
            verify_corrective_action(
                self.org, self.staff, executed, passed=True, note='no',
            )
        closed = verify_corrective_action(
            self.org, self.owner, executed, passed=True, note='ok',
        )
        self.assertEqual(closed.status, CorrectiveAction.Status.CLOSED)

        with self.assertRaises(PermissionDenied):
            create_draft_manual(
                self.org_b, self.staff,
                nonconformity_description='Tuđi org',
            )

    def test_platform_admin_with_selected_tenant(self):
        draft = create_draft_manual(
            self.org, self.admin,
            nonconformity_description='Admin nacrt',
            detected_at=self.t0,
        )
        self.assertEqual(draft.organization_id, self.org.pk)
        opened = open_corrective_action(
            self.org, self.admin, draft,
            food_impact_assessment='Rizik',
            planned_action='Mere',
            responsible_user=self.staff,
            due_at=self.t0 + timedelta(days=1),
        )
        executed = execute_corrective_action(
            self.org, self.staff, opened, execution_note='Staff radi',
        )
        closed = verify_corrective_action(
            self.org, self.admin, executed, passed=True, note='Admin verify',
        )
        self.assertEqual(closed.status, CorrectiveAction.Status.CLOSED)

    def test_tenant_isolation(self):
        a = create_draft_manual(
            self.org, self.staff,
            nonconformity_description='A', detected_at=self.t0,
        )
        b = create_draft_manual(
            self.org_b, self.staff_b,
            nonconformity_description='B', detected_at=self.t0,
        )
        with self.assertRaises(CorrectiveAction.DoesNotExist):
            open_corrective_action(
                self.org_b, self.staff_b, a,
                food_impact_assessment='x', planned_action='y',
                responsible_user=self.staff_b, due_at=self.t0,
            )
        self.assertEqual(
            CorrectiveAction.objects.filter(organization=self.org).count(),
            1,
        )
        self.assertEqual(b.organization_id, self.org_b.pk)

    def test_yearly_number_sequence(self):
        d1 = create_draft_manual(
            self.org, self.staff, nonconformity_description='1', detected_at=self.t0,
        )
        d2 = create_draft_manual(
            self.org, self.staff, nonconformity_description='2', detected_at=self.t0,
        )
        o1 = self._open_ready(d1)
        o2 = self._open_ready(d2)
        self.assertEqual(o1.number, '2026-001')
        self.assertEqual(o2.number, '2026-002')

    def test_alarm_episode_unchanged_by_ob01(self):
        ep = self._alarm()
        started = ep.started_at
        triggered = ep.triggered_at
        count = ep.violating_reading_count
        draft = create_draft_from_alarm_episode(self.org, self.staff, ep)
        opened = self._open_ready(draft)
        execute_corrective_action(
            self.org, self.staff, opened, execution_note='Mere',
        )
        ep.refresh_from_db()
        self.assertEqual(ep.started_at, started)
        self.assertEqual(ep.triggered_at, triggered)
        self.assertEqual(ep.violating_reading_count, count)
        self.assertIsNone(ep.recovered_at)

    def test_audit_events_immutable(self):
        draft = create_draft_manual(
            self.org, self.staff, nonconformity_description='X', detected_at=self.t0,
        )
        ev = CorrectiveActionEvent.objects.get(corrective_action=draft)
        with self.assertRaises(ValidationError):
            ev.payload = {'hack': True}
            ev.save()

    def test_update_draft_fields_and_audit(self):
        draft = create_draft_manual(
            self.org, self.staff,
            nonconformity_description='Stari opis',
            detected_at=self.t0,
            food_impact_assessment='Stari uticaj',
        )
        source = draft.source_type
        org_id = draft.organization_id
        updated = update_corrective_action_draft(
            self.org, self.staff, draft,
            nonconformity_description='Novi opis',
            food_impact_assessment='Novi uticaj',
            immediate_actions='Odmah izolovano',
            planned_action='Plan A',
            responsible_user=self.owner,
            due_at=self.t0 + timedelta(days=1),
        )
        self.assertEqual(updated.nonconformity_description, 'Novi opis')
        self.assertEqual(updated.food_impact_assessment, 'Novi uticaj')
        self.assertEqual(updated.immediate_actions, 'Odmah izolovano')
        self.assertEqual(updated.planned_action, 'Plan A')
        self.assertEqual(updated.responsible_user_id, self.owner.pk)
        self.assertEqual(updated.source_type, source)
        self.assertEqual(updated.organization_id, org_id)
        self.assertEqual(
            CorrectiveActionEvent.objects.filter(
                corrective_action=updated,
                event_type=CorrectiveActionEvent.EventType.UPDATED,
            ).count(),
            1,
        )
        cleared = update_corrective_action_draft(
            self.org, self.staff, updated,
            nonconformity_description='Ostaje opis',
            clear_responsible=True,
            clear_due_at=True,
        )
        self.assertIsNone(cleared.responsible_user_id)
        self.assertIsNone(cleared.due_at)

    def test_update_draft_rejects_non_draft_and_foreign_tenant(self):
        draft = create_draft_manual(
            self.org, self.staff,
            nonconformity_description='X', detected_at=self.t0,
        )
        opened = self._open_ready(draft)
        with self.assertRaises(ValidationError):
            update_corrective_action_draft(
                self.org, self.staff, opened,
                nonconformity_description='Ne sme',
            )
        executed = execute_corrective_action(
            self.org, self.staff, opened, execution_note='Urađeno',
        )
        closed = verify_corrective_action(
            self.org, self.owner, executed, passed=True, note='OK',
        )
        with self.assertRaises(ValidationError):
            update_corrective_action_draft(
                self.org, self.staff, closed,
                nonconformity_description='Zatvoreno',
            )
        other = create_draft_manual(
            self.org_b, self.staff_b,
            nonconformity_description='Tuđi', detected_at=self.t0,
        )
        with self.assertRaises(CorrectiveAction.DoesNotExist):
            update_corrective_action_draft(
                self.org, self.staff, other,
                nonconformity_description='Hak',
            )
        with self.assertRaises(PermissionDenied):
            update_corrective_action_draft(
                self.org_b, self.staff, other,
                nonconformity_description='Hak',
            )


class CorrectiveActionFailedVerifyFixTests(TestCase, _Ob01ServiceFixtures):
    """Ispravka scenarija: staff izvršava, owner verifikuje."""

    @classmethod
    def setUpTestData(cls):
        (
            cls.org, cls.org_b, cls.owner, cls.staff, cls.staff_b,
            cls.admin, cls.spot, cls.spot_b,
        ) = cls._build()

    def setUp(self):
        self.t0 = datetime(2026, 11, 17, 12, 0, tzinfo=BELGRADE)
        CorrectiveActionEvent.objects.filter(
            corrective_action__organization=self.org,
        ).delete()
        CorrectiveAction.objects.filter(organization=self.org).unsafe_hard_delete()

    def test_owner_cannot_self_verify_own_execution(self):
        draft = create_draft_manual(
            self.org, self.owner,
            nonconformity_description='X', detected_at=self.t0,
        )
        opened = open_corrective_action(
            self.org, self.owner, draft,
            food_impact_assessment='Rizik',
            planned_action='Mere',
            responsible_user=self.owner,
            due_at=self.t0 + timedelta(days=1),
        )
        executed = execute_corrective_action(
            self.org, self.owner, opened, execution_note='Owner uradio',
        )
        with self.assertRaises(ValidationError):
            verify_corrective_action(
                self.org, self.owner, executed, passed=True, note='Self',
            )


@unittest.skipUnless(_is_postgres(), 'Paralelna numeracija se meri na PostgreSQL.')
class CorrectiveActionNumberConcurrencyTests(TransactionTestCase, _Ob01ServiceFixtures):
    def setUp(self):
        (
            self.org, self.org_b, self.owner, self.staff, self.staff_b,
            self.admin, self.spot, self.spot_b,
        ) = self._build()
        self.t0 = datetime(2026, 11, 17, 13, 0, tzinfo=BELGRADE)

    def test_parallel_open_assigns_unique_numbers(self):
        d1 = create_draft_manual(
            self.org, self.staff, nonconformity_description='P1', detected_at=self.t0,
        )
        d2 = create_draft_manual(
            self.org, self.owner, nonconformity_description='P2', detected_at=self.t0,
        )
        errors = []
        barrier = threading.Barrier(2)

        def worker(action, user):
            connection.close()
            try:
                barrier.wait(timeout=5)
                open_corrective_action(
                    self.org, user, action,
                    food_impact_assessment='Rizik',
                    planned_action='Mere',
                    responsible_user=self.staff,
                    due_at=self.t0 + timedelta(days=1),
                    when=self.t0,
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                connection.close()

        t1 = threading.Thread(target=worker, args=(d1, self.staff))
        t2 = threading.Thread(target=worker, args=(d2, self.owner))
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)
        self.assertFalse(t1.is_alive() or t2.is_alive())
        self.assertEqual(errors, [])
        numbers = set(
            CorrectiveAction.objects.filter(organization=self.org)
            .exclude(number='')
            .values_list('number', flat=True)
        )
        self.assertEqual(numbers, {'2026-001', '2026-002'})
