"""Etapa 3 OB-01: korisnički interfejs (lista, detalj, POST akcije)."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from ops.corrective_actions import (
    create_draft_manual,
    execute_corrective_action,
    open_corrective_action,
    verify_corrective_action,
)
from ops.models import CorrectiveAction, CorrectiveActionEvent
from ops.views import HISTORY_PAGE_SIZE
from organizations.models import Industry, Organization, OrganizationSettings

BELGRADE = ZoneInfo('Europe/Belgrade')


class CorrectiveActionUITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.create(code='ob01-ui', name='OB01 UI')
        cls.org = Organization.objects.create(name='OB01 UI Org', industry=industry)
        cls.org_b = Organization.objects.create(name='OB01 UI Other', industry=industry)
        for o in (cls.org, cls.org_b):
            OrganizationSettings.objects.create(
                organization=o,
                temp_min_c=Decimal('2.0'),
                temp_max_c=Decimal('8.0'),
            )
        cls.owner = User.objects.create_user(
            username='ob01ui-owner', password='x',
            organization=cls.org, role=User.Role.OWNER,
        )
        cls.staff = User.objects.create_user(
            username='ob01ui-staff', password='x',
            organization=cls.org, role=User.Role.STAFF,
        )
        cls.staff2 = User.objects.create_user(
            username='ob01ui-staff2', password='x',
            organization=cls.org, role=User.Role.STAFF,
        )
        cls.other_staff = User.objects.create_user(
            username='ob01ui-other', password='x',
            organization=cls.org_b, role=User.Role.STAFF,
        )
        cls.admin = User.objects.create_user(
            username='ob01ui-admin', password='x',
            organization=None, role=User.Role.PLATFORM_ADMIN,
        )

    def setUp(self):
        self.t0 = datetime(2026, 11, 17, 10, 0, tzinfo=BELGRADE)
        CorrectiveActionEvent.objects.filter(
            corrective_action__organization__in=(self.org, self.org_b),
        ).delete()
        CorrectiveAction.objects.filter(
            organization__in=(self.org, self.org_b),
        ).unsafe_hard_delete()
        self.client.force_login(self.staff)

    def _due(self, days=2):
        return (self.t0 + timedelta(days=days)).strftime('%Y-%m-%dT%H:%M')

    def _draft(self, **kwargs):
        data = {
            'nonconformity_description': 'Ručni problem',
            'detected_at': self.t0,
        }
        data.update(kwargs)
        return create_draft_manual(self.org, self.staff, **data)

    def _opened(self, draft=None):
        draft = draft or self._draft()
        return open_corrective_action(
            self.org, self.staff, draft,
            food_impact_assessment='Rizik za robu',
            planned_action='Izdvojiti i oceniti',
            responsible_user=self.staff,
            due_at=self.t0 + timedelta(days=2),
            when=self.t0 + timedelta(hours=1),
        )

    def _executed(self, opened=None):
        opened = opened or self._opened()
        return execute_corrective_action(
            self.org, self.staff, opened,
            execution_note='Proizvod izdvojen',
            when=self.t0 + timedelta(hours=2),
        )

    def test_list_tabs_and_counts(self):
        draft = self._draft(nonconformity_description='Nacrt A')
        opened = self._opened(self._draft(nonconformity_description='Otvoren B'))
        executed = self._executed(self._opened(self._draft(nonconformity_description='Za proveru C')))
        closed = verify_corrective_action(
            self.org, self.owner, self._executed(
                self._opened(self._draft(nonconformity_description='Zatvoren D')),
            ),
            passed=True, note='OK',
        )

        page = self.client.get(reverse('corrective_list'))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context['corrective_tab'], 'open')
        counts = page.context['corrective_counts']
        self.assertEqual(counts['draft'], 1)
        self.assertEqual(counts['open_only'], 1)
        self.assertEqual(counts['open'], 2)
        self.assertEqual(counts['executed'], 1)
        self.assertEqual(counts['closed'], 1)
        self.assertContains(page, 'alerts-stats')
        self.assertContains(page, 'corrective-tabs')
        self.assertContains(page, '+ Nova korektivna mera')
        self.assertContains(page, 'Nacrt')
        self.assertContains(page, opened.number)
        self.assertNotContains(page, executed.number)
        self.assertNotContains(page, closed.number)
        self.assertContains(page, 'Otvorene: 1 nacrta')

        executed_tab = self.client.get(reverse('corrective_list') + '?tab=executed')
        self.assertEqual(executed_tab.context['corrective_tab'], 'executed')
        self.assertEqual(len(executed_tab.context['corrective_rows']), 1)
        self.assertContains(executed_tab, executed.number)

        closed_tab = self.client.get(reverse('corrective_list') + '?tab=closed')
        self.assertEqual(closed_tab.context['corrective_tab'], 'closed')
        self.assertEqual(len(closed_tab.context['corrective_rows']), 1)
        self.assertContains(closed_tab, closed.number)

        bad = self.client.get(reverse('corrective_list') + '?tab=xyz')
        self.assertEqual(bad.context['corrective_tab'], 'open')
        self.assertEqual(draft.status, CorrectiveAction.Status.DRAFT)

    def test_history_pagination(self):
        for i in range(HISTORY_PAGE_SIZE + 3):
            draft = self._draft(nonconformity_description=f'Zatvoren {i}')
            opened = self._opened(draft)
            executed = execute_corrective_action(
                self.org, self.staff, opened, execution_note=f'Izvršeno {i}',
            )
            verify_corrective_action(
                self.org, self.owner, executed, passed=True, note=f'OK {i}',
            )
        page1 = self.client.get(reverse('corrective_list') + '?tab=closed&page=1')
        page2 = self.client.get(reverse('corrective_list') + '?tab=closed&page=2')
        self.assertEqual(page1.context['page_obj'].paginator.per_page, HISTORY_PAGE_SIZE)
        self.assertTrue(page1.context['page_obj'].has_next())
        self.assertEqual(len(page1.context['corrective_rows']), HISTORY_PAGE_SIZE)
        self.assertEqual(page2.context['page_obj'].number, 2)
        self.assertEqual(len(page2.context['corrective_rows']), 3)
        self.assertContains(page1, 'tab=closed&page=2')
        self.assertEqual(page1.context['corrective_counts']['closed'], HISTORY_PAGE_SIZE + 3)

    def test_manual_create_edit_open_execute_verify(self):
        create_get = self.client.get(reverse('corrective_create'))
        self.assertEqual(create_get.status_code, 200)
        self.assertContains(create_get, 'Nova korektivna mera')

        created = self.client.post(reverse('corrective_create'), {
            'nonconformity_description': 'Curenje u hladnjači',
            'food_impact_assessment': '',
            'immediate_actions': 'Odmah brisano',
            'planned_action': '',
            'responsible_user': '',
            'due_at': '',
        })
        self.assertEqual(created.status_code, 302)
        draft = CorrectiveAction.objects.get(organization=self.org)
        self.assertEqual(draft.status, CorrectiveAction.Status.DRAFT)
        self.assertEqual(draft.source_type, CorrectiveAction.SourceType.MANUAL)
        self.assertEqual(created.url, reverse('corrective_detail', args=[draft.pk]))

        detail = self.client.get(reverse('corrective_detail', args=[draft.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertTrue(detail.context['show_edit'])
        self.assertTrue(detail.context['show_open'])
        self.assertFalse(detail.context['show_execute'])
        self.assertFalse(detail.context['show_verify'])
        self.assertContains(detail, 'Uredi nacrt')
        self.assertContains(detail, 'Otvori OB-01')
        self.assertContains(detail, 'Istorija događaja')

        updated = self.client.post(reverse('corrective_update_draft', args=[draft.pk]), {
            'nonconformity_description': 'Curenje ispod komore 2',
            'food_impact_assessment': 'Moguć kontakt sa robom',
            'immediate_actions': 'Odmah brisano i izolovano',
            'planned_action': 'Zamena zaptivke',
            'responsible_user': self.staff.pk,
            'due_at': self._due(),
        })
        self.assertEqual(updated.status_code, 302)
        draft.refresh_from_db()
        self.assertEqual(draft.nonconformity_description, 'Curenje ispod komore 2')
        self.assertEqual(
            CorrectiveActionEvent.objects.filter(
                corrective_action=draft,
                event_type=CorrectiveActionEvent.EventType.UPDATED,
            ).count(),
            1,
        )

        opened = self.client.post(reverse('corrective_open', args=[draft.pk]), {
            'food_impact_assessment': 'Moguć kontakt sa robom',
            'planned_action': 'Zamena zaptivke',
            'responsible_user': self.staff.pk,
            'due_at': self._due(),
            'immediate_actions': 'Odmah brisano i izolovano',
        })
        self.assertEqual(opened.status_code, 302)
        draft.refresh_from_db()
        self.assertEqual(draft.status, CorrectiveAction.Status.OPEN)
        self.assertEqual(draft.number, '2026-001')

        open_detail = self.client.get(reverse('corrective_detail', args=[draft.pk]))
        self.assertTrue(open_detail.context['show_execute'])
        self.assertFalse(open_detail.context['show_edit'])
        self.assertContains(open_detail, 'Evidentiraj izvršenje')

        executed = self.client.post(reverse('corrective_execute', args=[draft.pk]), {
            'execution_note': 'Zaptivka zamenjena, prostor očišćen',
        })
        self.assertEqual(executed.status_code, 302)
        draft.refresh_from_db()
        self.assertEqual(draft.status, CorrectiveAction.Status.EXECUTED)

        staff_detail = self.client.get(reverse('corrective_detail', args=[draft.pk]))
        self.assertFalse(staff_detail.context['show_verify'])
        self.assertNotContains(staff_detail, 'Uspešna verifikacija')

        self.client.force_login(self.owner)
        owner_detail = self.client.get(reverse('corrective_detail', args=[draft.pk]))
        self.assertTrue(owner_detail.context['show_verify'])
        self.assertContains(owner_detail, 'Uspešna verifikacija')

        failed = self.client.post(reverse('corrective_verify', args=[draft.pk]), {
            'outcome': 'failed',
            'note': 'Još ima curenja',
        })
        self.assertEqual(failed.status_code, 302)
        draft.refresh_from_db()
        self.assertEqual(draft.status, CorrectiveAction.Status.OPEN)
        self.assertEqual(draft.verification_result, 'failed')

        self.client.force_login(self.staff)
        again = self.client.post(reverse('corrective_execute', args=[draft.pk]), {
            'execution_note': 'Dodatna popravka završena',
        })
        self.assertEqual(again.status_code, 302)

        self.client.force_login(self.owner)
        passed = self.client.post(reverse('corrective_verify', args=[draft.pk]), {
            'outcome': 'passed',
            'note': 'Sada je suvo i bezbedno',
        })
        self.assertEqual(passed.status_code, 302)
        draft.refresh_from_db()
        self.assertEqual(draft.status, CorrectiveAction.Status.CLOSED)
        types = list(
            CorrectiveActionEvent.objects.filter(corrective_action=draft)
            .order_by('at', 'pk')
            .values_list('event_type', flat=True)
        )
        self.assertIn(CorrectiveActionEvent.EventType.CREATED, types)
        self.assertIn(CorrectiveActionEvent.EventType.UPDATED, types)
        self.assertIn(CorrectiveActionEvent.EventType.OPENED, types)
        self.assertIn(CorrectiveActionEvent.EventType.EXECUTED, types)
        self.assertIn(CorrectiveActionEvent.EventType.VERIFIED_FAILED, types)
        self.assertIn(CorrectiveActionEvent.EventType.VERIFIED_PASSED, types)
        self.assertIn(CorrectiveActionEvent.EventType.CLOSED, types)

    def test_permissions_and_tenant_isolation(self):
        draft = self._draft()
        foreign = create_draft_manual(
            self.org_b, self.other_staff,
            nonconformity_description='Tuđi nacrt',
            detected_at=self.t0,
        )
        detail = reverse('corrective_detail', args=[draft.pk])
        foreign_detail = reverse('corrective_detail', args=[foreign.pk])

        self.assertEqual(self.client.get(foreign_detail).status_code, 404)
        self.assertEqual(
            self.client.post(reverse('corrective_update_draft', args=[foreign.pk]), {
                'nonconformity_description': 'Hak',
            }).status_code,
            404,
        )

        self.client.force_login(self.other_staff)
        other_list = self.client.get(reverse('corrective_list'))
        self.assertEqual(other_list.status_code, 200)
        other_rows = other_list.context['corrective_rows']
        self.assertEqual(len(other_rows), 1)
        self.assertEqual(other_rows[0].pk, foreign.pk)
        self.assertNotContains(other_list, draft.nonconformity_description)
        self.assertEqual(self.client.get(detail).status_code, 404)
        self.assertEqual(
            self.client.post(reverse('corrective_create'), {
                'nonconformity_description': 'Kod drugog',
            }).status_code,
            302,
        )
        self.assertTrue(
            CorrectiveAction.objects.filter(
                organization=self.org_b, nonconformity_description='Kod drugog',
            ).exists()
        )
        self.assertFalse(
            CorrectiveAction.objects.filter(
                organization=self.org, nonconformity_description='Kod drugog',
            ).exists()
        )

        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse('corrective_list')).status_code, 403)
        chosen = self.client.get(reverse('corrective_list'), {'objekat': self.org.pk})
        self.assertEqual(chosen.status_code, 200)
        created = self.client.post(
            reverse('corrective_create'),
            {'nonconformity_description': 'Admin nacrt'},
        )
        self.assertEqual(created.status_code, 302)
        self.assertTrue(
            CorrectiveAction.objects.filter(
                organization=self.org, nonconformity_description='Admin nacrt',
            ).exists()
        )

        executed = self._executed()
        self.client.force_login(self.staff)
        staff_verify = self.client.post(reverse('corrective_verify', args=[executed.pk]), {
            'outcome': 'passed',
            'note': 'Staff ne sme',
        })
        self.assertEqual(staff_verify.status_code, 403)
        executed.refresh_from_db()
        self.assertEqual(executed.status, CorrectiveAction.Status.EXECUTED)

        self.client.force_login(self.owner)
        owner_exec = execute_corrective_action(
            self.org, self.owner, self._opened(),
            execution_note='Owner sam izvršio',
        )
        owner_detail = self.client.get(reverse('corrective_detail', args=[owner_exec.pk]))
        self.assertFalse(owner_detail.context['show_verify'])
        self_verify = self.client.post(reverse('corrective_verify', args=[owner_exec.pk]), {
            'outcome': 'passed',
            'note': 'Self',
        })
        self.assertEqual(self_verify.status_code, 200)
        owner_exec.refresh_from_db()
        self.assertEqual(owner_exec.status, CorrectiveAction.Status.EXECUTED)

    def test_get_has_no_side_effects_and_csrf(self):
        draft = self._draft(nonconformity_description='GET safe')
        before = CorrectiveActionEvent.objects.filter(corrective_action=draft).count()
        self.assertEqual(self.client.get(reverse('corrective_detail', args=[draft.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse('corrective_update_draft', args=[draft.pk])).status_code, 405)
        self.assertEqual(self.client.get(reverse('corrective_open', args=[draft.pk])).status_code, 405)
        self.assertEqual(self.client.get(reverse('corrective_execute', args=[draft.pk])).status_code, 405)
        self.assertEqual(self.client.get(reverse('corrective_verify', args=[draft.pk])).status_code, 405)
        draft.refresh_from_db()
        self.assertEqual(draft.nonconformity_description, 'GET safe')
        self.assertEqual(
            CorrectiveActionEvent.objects.filter(corrective_action=draft).count(),
            before,
        )

        csrf_client = self.client_class(enforce_csrf_checks=True)
        csrf_client.force_login(self.staff)
        bare = csrf_client.post(reverse('corrective_create'), {
            'nonconformity_description': 'Bez CSRF',
        })
        self.assertEqual(bare.status_code, 403)
        self.assertFalse(
            CorrectiveAction.objects.filter(nonconformity_description='Bez CSRF').exists()
        )
        page = csrf_client.get(reverse('corrective_create'))
        token = str(page.context['csrf_token'])
        ok = csrf_client.post(reverse('corrective_create'), {
            'nonconformity_description': 'Sa CSRF',
            'csrfmiddlewaretoken': token,
        })
        self.assertEqual(ok.status_code, 302)
        self.assertTrue(
            CorrectiveAction.objects.filter(nonconformity_description='Sa CSRF').exists()
        )

    def test_closed_cannot_be_edited_and_audit_preserved(self):
        closed = verify_corrective_action(
            self.org, self.owner, self._executed(),
            passed=True, note='Zatvoreno',
        )
        events_before = list(
            CorrectiveActionEvent.objects.filter(corrective_action=closed)
            .order_by('pk')
            .values_list('pk', 'event_type', 'payload')
        )
        detail = self.client.get(reverse('corrective_detail', args=[closed.pk]))
        self.assertFalse(detail.context['show_edit'])
        self.assertFalse(detail.context['show_open'])
        self.assertFalse(detail.context['show_execute'])
        self.assertFalse(detail.context['show_verify'])
        self.assertNotContains(detail, 'Uredi nacrt')

        response = self.client.post(reverse('corrective_update_draft', args=[closed.pk]), {
            'nonconformity_description': 'Pokušaj izmene zatvorenog',
            'food_impact_assessment': 'x',
            'immediate_actions': '',
            'planned_action': '',
            'responsible_user': '',
            'due_at': '',
        })
        self.assertEqual(response.status_code, 200)
        closed.refresh_from_db()
        self.assertNotEqual(closed.nonconformity_description, 'Pokušaj izmene zatvorenog')
        self.assertEqual(closed.status, CorrectiveAction.Status.CLOSED)
        events_after = list(
            CorrectiveActionEvent.objects.filter(corrective_action=closed)
            .order_by('pk')
            .values_list('pk', 'event_type', 'payload')
        )
        self.assertEqual(events_before, events_after)

    def test_failed_verify_requires_note(self):
        executed = self._executed()
        self.client.force_login(self.owner)
        response = self.client.post(reverse('corrective_verify', args=[executed.pk]), {
            'outcome': 'failed',
            'note': '',
        })
        self.assertEqual(response.status_code, 200)
        executed.refresh_from_db()
        self.assertEqual(executed.status, CorrectiveAction.Status.EXECUTED)
        self.assertContains(response, 'Ovo polje se mora popuniti.')
        self.assertContains(response, 'Napomena verifikacije')
