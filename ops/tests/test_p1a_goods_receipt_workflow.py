"""P1a / P1c: završavanje na detalju, razlog otkazivanja, OB-01 CTA."""

from __future__ import annotations

import threading
import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse

from accounts.models import User
from ops.corrective_actions import (
    create_draft_from_goods_receipt,
    goods_receipt_default_description,
)
from django.apps import apps

from ops.models import CorrectiveAction, GoodsReceipt, GoodsReceiptLine, TaskOccurrence
from ops.receiving import (
    add_goods_receipt_line,
    complete_goods_receipt,
    create_goods_receipt,
)
from ops.scheduling import BELGRADE, assign_organization_tasks
from ops.task_catalog import seed_task_catalog
from organizations.models import Industry, Organization

NOW = datetime(2026, 10, 20, 10, 0, tzinfo=BELGRADE)
DAY = date(2026, 10, 20)


def _is_postgres():
    return connection.vendor == 'postgresql'


class P1aGoodsReceiptWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.get(code='kafic')

    def setUp(self):
        started = date(2026, 10, 1)
        self.org = Organization.objects.create(
            name='P1a Prijem',
            industry=self.industry,
            tasks_started_on=started,
        )
        self.other = Organization.objects.create(
            name='P1a Other',
            industry=self.industry,
            tasks_started_on=started,
        )
        self.owner = User.objects.create_user(
            username='p1a-owner', password='x',
            organization=self.org, role=User.Role.OWNER,
            first_name='Ana', last_name='Vlasnik',
        )
        self.staff = User.objects.create_user(
            username='p1a-staff', password='x',
            organization=self.org, role=User.Role.STAFF,
            first_name='Mila', last_name='Radnik',
        )
        self.other_staff = User.objects.create_user(
            username='p1a-other', password='x',
            organization=self.other, role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=started)
        assign_organization_tasks(self.other, on_date=started)
        self.client.force_login(self.staff)

    def at_now(self, when=NOW):
        return patch('ops.models.timezone.now', return_value=when)

    def line_data(self, **overrides):
        data = {
            'raw_material': 'Brašno',
            'manufacturer': 'Mlin',
            'lot_number': 'LOT-1',
            'quantity': '10 kg',
            'visual_check': GoodsReceiptLine.Check.OK,
            'product_safety': GoodsReceiptLine.Check.OK,
            'note': '',
        }
        data.update(overrides)
        return data

    def open_receipt(self, when=NOW):
        with patch('ops.task_board.timezone.now', return_value=when):
            return create_goods_receipt(self.org, self.staff, received_on=when.date())

    def test_detail_complete_button_and_single_line(self):
        receipt = self.open_receipt()
        detail = reverse('receiving_detail', args=[receipt.pk])
        page = self.client.get(detail)
        self.assertContains(page, 'Završi prijem')
        self.assertContains(page, 'name="action" value="complete"')

        add_goods_receipt_line(self.org, self.staff, receipt, **self.line_data())
        with self.at_now():
            response = self.client.post(detail, {'action': 'complete', 'from': 'receiving_list'})
        self.assertEqual(response.status_code, 302)
        self.assertIn(detail, response.url)
        receipt.refresh_from_db()
        self.assertEqual(receipt.status, GoodsReceipt.Status.DONE)
        self.assertEqual(receipt.control_result(), TaskOccurrence.Result.PASSED)
        self.assertEqual(receipt.task_occurrence.result, TaskOccurrence.Result.PASSED)
        done_page = self.client.get(detail)
        self.assertContains(done_page, 'Ispravno')
        self.assertNotContains(done_page, 'Završi prijem')

    def test_detail_complete_multi_line_and_failed(self):
        receipt = self.open_receipt()
        detail = reverse('receiving_detail', args=[receipt.pk])
        add_goods_receipt_line(self.org, self.staff, receipt, **self.line_data())
        add_goods_receipt_line(
            self.org, self.staff, receipt,
            **self.line_data(
                raw_material='Ulje',
                visual_check=GoodsReceiptLine.Check.NOT_OK,
                note='curenje',
            ),
        )
        with self.at_now():
            self.client.post(detail, {'action': 'complete'})
        receipt.refresh_from_db()
        self.assertEqual(receipt.status, GoodsReceipt.Status.DONE)
        self.assertEqual(receipt.control_result(), TaskOccurrence.Result.FAILED)
        page = self.client.get(detail)
        self.assertContains(page, 'Neispravno')
        self.assertContains(page, 'Kreiraj korektivnu meru (OB-01)')

    def test_detail_complete_empty_or_incomplete_stays_open(self):
        receipt = self.open_receipt()
        detail = reverse('receiving_detail', args=[receipt.pk])
        empty = self.client.post(detail, {'action': 'complete'})
        self.assertEqual(empty.status_code, 302)
        receipt.refresh_from_db()
        self.assertEqual(receipt.status, GoodsReceipt.Status.OPEN)

        add_goods_receipt_line(self.org, self.staff, receipt, **self.line_data())
        GoodsReceiptLine.objects.filter(goods_receipt=receipt).update(lot_number='')
        incomplete = self.client.post(detail, {'action': 'complete'})
        self.assertEqual(incomplete.status_code, 302)
        receipt.refresh_from_db()
        self.assertEqual(receipt.status, GoodsReceipt.Status.OPEN)

    def test_double_complete_idempotent(self):
        receipt = self.open_receipt()
        detail = reverse('receiving_detail', args=[receipt.pk])
        add_goods_receipt_line(self.org, self.staff, receipt, **self.line_data())
        with self.at_now():
            self.client.post(detail, {'action': 'complete'})
        first_at = GoodsReceipt.objects.get(pk=receipt.pk).completed_at
        later = NOW + timedelta(hours=2)
        with self.at_now(later):
            self.client.force_login(self.owner)
            self.client.post(detail, {'action': 'complete'})
        receipt.refresh_from_db()
        self.assertEqual(receipt.completed_by, self.staff)
        self.assertEqual(receipt.completed_at, first_at)

    def test_session_gotovo_still_works(self):
        receipt = self.open_receipt()
        detail = reverse('receiving_detail', args=[receipt.pk])
        add_goods_receipt_line(self.org, self.staff, receipt, **self.line_data())
        with self.at_now():
            response = self.client.post(detail, {
                'action': 'complete', 'session': '1', 'next': 'tasks',
            })
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('tasks'), response.url)
        receipt.refresh_from_db()
        self.assertEqual(receipt.status, GoodsReceipt.Status.DONE)

    def test_cross_day_complete_keeps_received_on(self):
        start = datetime(2026, 10, 20, 22, 0, tzinfo=BELGRADE)
        finish = datetime(2026, 10, 21, 8, 0, tzinfo=BELGRADE)
        receipt = self.open_receipt(when=start)
        add_goods_receipt_line(self.org, self.staff, receipt, **self.line_data())
        complete_goods_receipt(self.org, self.staff, receipt, when=finish)
        receipt.refresh_from_db()
        self.assertEqual(receipt.received_on, start.date())
        self.assertEqual(receipt.completed_at, finish)
        self.assertEqual(receipt.status, GoodsReceipt.Status.DONE)
        self.assertEqual(receipt.task_occurrence.period_start, start.date())

    def test_multiple_receipts_same_day(self):
        first = self.open_receipt()
        second = self.open_receipt()
        self.assertNotEqual(first.pk, second.pk)
        self.assertNotEqual(first.task_occurrence_id, second.task_occurrence_id)
        add_goods_receipt_line(self.org, self.staff, first, **self.line_data())
        add_goods_receipt_line(
            self.org, self.staff, second,
            **self.line_data(raw_material='Šećer'),
        )
        complete_goods_receipt(self.org, self.staff, first, when=NOW)
        complete_goods_receipt(self.org, self.staff, second, when=NOW + timedelta(minutes=5))
        self.assertEqual(
            GoodsReceipt.objects.filter(
                organization=self.org, received_on=DAY, status=GoodsReceipt.Status.DONE,
            ).count(),
            2,
        )

    def test_cancel_with_lines_requires_reason_and_persists(self):
        receipt = self.open_receipt()
        detail = reverse('receiving_detail', args=[receipt.pk])
        add_goods_receipt_line(self.org, self.staff, receipt, **self.line_data())
        page = self.client.get(detail)
        self.assertContains(page, 'Razlog otkazivanja')
        denied = self.client.post(detail, {
            'action': 'cancel',
            'confirm_cancel': 'on',
            'from': 'receiving_list',
        })
        self.assertEqual(denied.status_code, 200)
        receipt.refresh_from_db()
        self.assertEqual(receipt.status, GoodsReceipt.Status.OPEN)

        ok = self.client.post(detail, {
            'action': 'cancel',
            'confirm_cancel': 'on',
            'cancellation_reason': 'Otvoreno greškom',
            'from': 'receiving_list',
        })
        self.assertEqual(ok.status_code, 302)
        receipt.refresh_from_db()
        self.assertEqual(receipt.status, GoodsReceipt.Status.CANCELLED)
        self.assertEqual(receipt.cancellation_reason, 'Otvoreno greškom')
        self.assertEqual(receipt.cancelled_by, self.staff)
        self.assertIsNone(receipt.control_result())
        history = self.client.get(reverse('receiving_list') + '?tab=history')
        self.assertContains(history, 'Otkazano')
        cancelled_page = self.client.get(detail)
        self.assertContains(cancelled_page, 'Otvoreno greškom')

    def test_cancel_empty_still_deletes_without_reason(self):
        receipt = self.open_receipt()
        detail = reverse('receiving_detail', args=[receipt.pk])
        response = self.client.post(detail, {
            'action': 'cancel',
            'confirm_cancel': 'on',
            'from': 'receiving_list',
        })
        self.assertEqual(response.status_code, 302)
        self.assertFalse(GoodsReceipt.objects.filter(pk=receipt.pk).exists())

    def test_cannot_cancel_done_or_verified(self):
        receipt = self.open_receipt()
        detail = reverse('receiving_detail', args=[receipt.pk])
        add_goods_receipt_line(self.org, self.staff, receipt, **self.line_data())
        complete_goods_receipt(self.org, self.staff, receipt, when=NOW)
        response = self.client.post(detail, {
            'action': 'cancel',
            'confirm_cancel': 'on',
            'cancellation_reason': 'kasno',
        })
        self.assertEqual(response.status_code, 302)
        receipt.refresh_from_db()
        self.assertEqual(receipt.status, GoodsReceipt.Status.DONE)

    def test_ob01_create_from_failed_receipt(self):
        receipt = self.open_receipt()
        detail = reverse('receiving_detail', args=[receipt.pk])
        add_goods_receipt_line(
            self.org, self.staff, receipt,
            **self.line_data(
                visual_check=GoodsReceiptLine.Check.NOT_OK,
                note='vlažno',
            ),
        )
        complete_goods_receipt(self.org, self.staff, receipt, when=NOW)
        page = self.client.get(detail)
        self.assertContains(page, 'Kreiraj korektivnu meru (OB-01)')
        self.assertContains(page, reverse('receiving_create_corrective', args=[receipt.pk]))

        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.staff)
        denied = csrf.post(reverse('receiving_create_corrective', args=[receipt.pk]))
        self.assertEqual(denied.status_code, 403)

        response = self.client.post(reverse('receiving_create_corrective', args=[receipt.pk]))
        self.assertEqual(response.status_code, 302)
        action = CorrectiveAction.objects.get(organization=self.org, goods_receipt=receipt)
        self.assertEqual(action.source_type, CorrectiveAction.SourceType.GOODS_RECEIPT)
        self.assertIn('Brašno', action.nonconformity_description)
        self.assertIn('vlažno', action.nonconformity_description)
        self.assertEqual(action.status, CorrectiveAction.Status.DRAFT)
        self.assertIn(reverse('corrective_detail', args=[action.pk]), response.url)

        receipt.refresh_from_db()
        self.assertEqual(receipt.control_result(), TaskOccurrence.Result.FAILED)

        again = self.client.post(reverse('receiving_create_corrective', args=[receipt.pk]))
        self.assertEqual(again.status_code, 302)
        self.assertEqual(
            CorrectiveAction.objects.filter(goods_receipt=receipt).count(),
            1,
        )
        detail_after = self.client.get(detail)
        self.assertContains(detail_after, 'Otvori OB-01')
        self.assertNotContains(detail_after, 'Kreiraj korektivnu meru (OB-01)')

        ca_page = self.client.get(reverse('corrective_detail', args=[action.pk]))
        self.assertContains(ca_page, 'Izvorni prijem')
        self.assertContains(ca_page, reverse('receiving_detail', args=[receipt.pk]))

    def test_ob01_not_on_passed_or_open(self):
        receipt = self.open_receipt()
        detail = reverse('receiving_detail', args=[receipt.pk])
        self.assertNotContains(self.client.get(detail), 'Kreiraj korektivnu meru')
        add_goods_receipt_line(self.org, self.staff, receipt, **self.line_data())
        complete_goods_receipt(self.org, self.staff, receipt, when=NOW)
        self.assertNotContains(self.client.get(detail), 'Kreiraj korektivnu meru')
        with self.assertRaises(ValidationError):
            create_draft_from_goods_receipt(self.org, self.staff, receipt)

    def test_ob01_tenant_isolation(self):
        receipt = self.open_receipt()
        add_goods_receipt_line(
            self.org, self.staff, receipt,
            **self.line_data(visual_check=GoodsReceiptLine.Check.NOT_OK),
        )
        complete_goods_receipt(self.org, self.staff, receipt, when=NOW)
        self.client.force_login(self.other_staff)
        response = self.client.post(reverse('receiving_create_corrective', args=[receipt.pk]))
        self.assertEqual(response.status_code, 404)
        self.assertFalse(
            CorrectiveAction.objects.filter(goods_receipt=receipt).exists()
        )

    def test_default_description_uses_failed_lines_only(self):
        receipt = self.open_receipt()
        add_goods_receipt_line(self.org, self.staff, receipt, **self.line_data())
        add_goods_receipt_line(
            self.org, self.staff, receipt,
            **self.line_data(
                raw_material='Mleko',
                product_safety=GoodsReceiptLine.Check.NOT_OK,
                note='toplo',
            ),
        )
        complete_goods_receipt(self.org, self.staff, receipt, when=NOW)
        text = goods_receipt_default_description(receipt)
        self.assertIn('Mleko', text)
        self.assertIn('toplo', text)
        self.assertNotIn('Brašno', text)


@unittest.skipUnless(_is_postgres(), 'P1a concurrency zahteva PostgreSQL')
class P1aGoodsReceiptConcurrencyTests(TransactionTestCase):
    def setUp(self):
        # TransactionTestCase flush briše data-migration seed; vrati katalog.
        seed_task_catalog(apps)
        industry, _ = Industry.objects.get_or_create(
            code='kafic', defaults={'name': 'Kafić'},
        )
        started = date(2026, 10, 1)
        self.org = Organization.objects.create(
            name=f'P1a Conc {datetime.now().timestamp()}',
            industry=industry,
            tasks_started_on=started,
        )
        self.owner = User.objects.create_user(
            username=f'p1a-c-owner-{self.org.pk}', password='x',
            organization=self.org, role=User.Role.OWNER,
        )
        self.staff = User.objects.create_user(
            username=f'p1a-c-staff-{self.org.pk}', password='x',
            organization=self.org, role=User.Role.STAFF,
        )
        assign_organization_tasks(self.org, on_date=started)
        self.receipt = create_goods_receipt(self.org, self.staff, received_on=DAY)
        add_goods_receipt_line(
            self.org, self.staff, self.receipt,
            raw_material='Brašno', manufacturer='Mlin', lot_number='L',
            quantity='1', visual_check=GoodsReceiptLine.Check.NOT_OK,
            product_safety=GoodsReceiptLine.Check.OK, note='x',
        )

    def test_parallel_complete_idempotent(self):
        errors = []
        barrier = threading.Barrier(2)
        actors = []

        def worker(user):
            connection.close()
            try:
                barrier.wait(timeout=5)
                complete_goods_receipt(self.org, user, self.receipt, when=NOW)
                actors.append(user.pk)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                connection.close()

        t1 = threading.Thread(target=worker, args=(self.staff,))
        t2 = threading.Thread(target=worker, args=(self.owner,))
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)
        self.assertFalse(t1.is_alive() or t2.is_alive())
        self.assertEqual(errors, [])
        self.receipt.refresh_from_db()
        self.assertEqual(self.receipt.status, GoodsReceipt.Status.DONE)
        self.assertEqual(self.receipt.control_result(), TaskOccurrence.Result.FAILED)

    def test_parallel_ob01_create_single_active(self):
        complete_goods_receipt(self.org, self.staff, self.receipt, when=NOW)
        errors = []
        barrier = threading.Barrier(2)
        results = []

        def worker(user):
            connection.close()
            try:
                barrier.wait(timeout=5)
                action = create_draft_from_goods_receipt(self.org, user, self.receipt)
                results.append(action.pk)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                connection.close()

        t1 = threading.Thread(target=worker, args=(self.staff,))
        t2 = threading.Thread(target=worker, args=(self.owner,))
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)
        self.assertFalse(t1.is_alive() or t2.is_alive())
        self.assertTrue(results)
        self.assertEqual(len(set(results)), 1)
        self.assertEqual(
            CorrectiveAction.objects.filter(goods_receipt=self.receipt).count(),
            1,
        )
