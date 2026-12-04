from django.core.exceptions import PermissionDenied
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from documents.models import DocumentTemplate
from organizations.access import WORK_MODE_SESSION_KEY
from organizations.models import Industry, Membership, Organization, PlatformSupportEvent
from organizations.platform import create_platform_client, platform_overview_stats


class PlatformAdminPanelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.industry = Industry.objects.create(code='admin3', name='Kafić')
        cls.home = Organization.objects.create(
            name='Centar',
            industry=cls.industry,
            address='Ulica 1',
        )
        cls.company = cls.home.company
        cls.company.name = 'Demo firma'
        cls.company.save(update_fields=['name'])

        cls.admin = User.objects.create_user(
            username='plat-admin',
            password='test-pass-123',
            role=User.Role.PLATFORM_ADMIN,
        )
        cls.owner = User.objects.create_user(
            username='plat-owner',
            password='test-pass-123',
            organization=cls.home,
            role=User.Role.OWNER,
        )
        cls.manager = User.objects.create_user(
            username='plat-manager',
            password='test-pass-123',
            organization=cls.home,
            role=User.Role.MANAGER,
        )
        Membership.objects.filter(user=cls.manager).update(
            role=Membership.Role.MANAGER,
            location=None,
        )
        cls.staff = User.objects.create_user(
            username='plat-staff',
            password='test-pass-123',
            organization=cls.home,
            role=User.Role.STAFF,
        )
        DocumentTemplate.objects.create(
            code='OB-TEST',
            kind=DocumentTemplate.Kind.OB,
            title='Test obrazac',
            source_filename='test.docx',
            is_fixed=True,
            sort_order=1,
        )

    def test_non_platform_roles_forbidden_on_hub(self):
        clients = reverse('platform_clients')
        detail = reverse('platform_client_detail', args=[self.company.pk])
        docs = reverse('platform_documents')
        for user in (self.owner, self.manager, self.staff):
            self.client.force_login(user)
            self.assertEqual(self.client.get(clients).status_code, 403)
            self.assertEqual(self.client.get(detail).status_code, 403)
            self.assertEqual(self.client.get(docs).status_code, 403)
            self.assertEqual(
                self.client.post(clients, {'action': 'create_client'}).status_code,
                403,
            )

    def test_platform_admin_lists_clients_and_stats(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse('platform_clients'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Demo firma')
        self.assertContains(response, 'Novi klijent')
        self.assertContains(response, 'Aktivni')
        self.assertContains(response, 'Arhivirani')
        self.assertContains(response, 'clients-admin-desktop')
        self.assertContains(response, 'Brzi pregled')
        self.assertContains(response, 'Pretraži klijente')
        stats = platform_overview_stats()
        self.assertGreaterEqual(stats['active_companies'], 1)
        self.assertGreaterEqual(stats['users_total'], 1)
        self.assertGreaterEqual(stats['users_owner'], 1)
        self.assertContains(response, 'Korisnici')
        self.assertContains(response, str(stats['active_companies']))

    def test_platform_clients_search_filters_by_name(self):
        self.client.force_login(self.admin)
        hit = self.client.get(reverse('platform_clients'), {'q': 'Demo'})
        self.assertEqual(hit.status_code, 200)
        self.assertContains(hit, 'Demo firma')
        miss = self.client.get(reverse('platform_clients'), {'q': 'NepostojecaFirmaXYZ'})
        self.assertEqual(miss.status_code, 200)
        self.assertNotContains(miss, 'Demo firma')
        self.assertContains(miss, 'Prikazano 0')

    def test_platform_admin_creates_client(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('platform_clients'), {
            'action': 'create_client',
            'company_name': 'Nova pekara',
            'location_name': 'Glavni lokal',
            'address': 'Bulevar 10',
            'industry': self.industry.pk,
            'owner_username': 'nova.vlasnik',
            'owner_password1': 'Jakalozi1!',
            'owner_password2': 'Jakalozi1!',
            'owner_first_name': 'Ana',
            'owner_last_name': 'Pekar',
            'owner_email': 'ana@example.com',
        })
        self.assertEqual(response.status_code, 302)
        from organizations.models import Company
        company = Company.objects.get(name='Nova pekara')
        self.assertEqual(response.url, reverse('platform_client_detail', args=[company.pk]))
        owner = User.objects.get(username='nova.vlasnik')
        self.assertEqual(owner.role, User.Role.OWNER)
        self.assertTrue(
            Membership.objects.filter(
                user=owner,
                company=company,
                role=Membership.Role.OWNER,
                location__isnull=True,
            ).exists()
        )
        self.assertEqual(company.locations.count(), 1)

    def test_create_client_csrf_required(self):
        self.client.force_login(self.admin)
        self.client.handler.enforce_csrf_checks = True
        response = self.client.post(reverse('platform_clients'), {
            'action': 'create_client',
            'company_name': 'CSRF firma',
            'location_name': 'Lokal',
            'address': 'Adresa 1',
            'industry': self.industry.pk,
            'owner_username': 'csrf.owner',
            'owner_password1': 'Jakalozi1!',
            'owner_password2': 'Jakalozi1!',
        })
        self.assertEqual(response.status_code, 403)

    def test_client_detail_shows_members_and_can_add(self):
        self.client.force_login(self.admin)
        url = reverse('platform_client_detail', args=[self.company.pk])
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, self.owner.username)
        self.assertContains(page, 'Vlasnici')
        self.assertContains(page, 'Menadžeri')
        self.assertContains(page, 'Zaposleni')
        self.assertContains(page, 'Dodaj korisnika')
        self.assertContains(page, 'Uđi u rad')

        created = self.client.post(url, {
            'action': 'add_member',
            'username': 'novi.staff',
            'password1': 'Jakalozi1!',
            'password2': 'Jakalozi1!',
            'first_name': 'Milan',
            'last_name': 'Radnik',
            'role': Membership.Role.STAFF,
            'all_locations': 'on',
        })
        self.assertEqual(created.status_code, 302)
        self.assertTrue(User.objects.filter(username='novi.staff').exists())

        mgr = self.client.post(url, {
            'action': 'add_member',
            'username': 'novi.manager',
            'password1': 'Jakalozi1!',
            'password2': 'Jakalozi1!',
            'first_name': 'Maja',
            'last_name': 'Menadzer',
            'role': Membership.Role.MANAGER,
            'all_locations': 'on',
        })
        self.assertEqual(mgr.status_code, 302)
        self.assertTrue(
            Membership.objects.filter(
                user__username='novi.manager',
                company=self.company,
                role=Membership.Role.MANAGER,
            ).exists()
        )

    def test_cannot_remove_last_owner_via_panel(self):
        self.client.force_login(self.admin)
        url = reverse('platform_client_detail', args=[self.company.pk])
        response = self.client.post(url, {
            'action': 'remove_member',
            'user_id': self.owner.pk,
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            any(
                'Firma mora imati bar jednog vlasnika' in str(m)
                for m in response.context['messages']
            )
            or b'Firma mora imati bar jednog vlasnika' in response.content
        )
        self.assertTrue(
            Membership.objects.filter(
                user=self.owner,
                company=self.company,
                role=Membership.Role.OWNER,
            ).exists()
        )

    def test_archive_and_reactivate_company(self):
        self.client.force_login(self.admin)
        url = reverse('platform_client_detail', args=[self.company.pk])
        archived = self.client.post(url, {
            'action': 'archive_company',
            'confirm': 'yes',
            'archive_reason': 'Zatvaranje sezone',
        })
        self.assertEqual(archived.status_code, 302)
        self.company.refresh_from_db()
        self.home.refresh_from_db()
        self.assertTrue(self.company.is_archived)
        self.assertTrue(self.home.is_archived)

        page = self.client.get(url)
        self.assertContains(page, 'Ponovo aktiviraj')

        reactivated = self.client.post(url, {
            'action': 'reactivate_company',
            'reactivate_reason': 'Ponovno otvaranje',
        })
        self.assertEqual(reactivated.status_code, 302)
        self.company.refresh_from_db()
        self.home.refresh_from_db()
        self.assertFalse(self.company.is_archived)
        self.assertFalse(self.home.is_archived)

    def test_enter_and_leave_work_creates_support_events(self):
        self.client.force_login(self.admin)
        loc_url = reverse(
            'platform_location_detail',
            args=[self.company.pk, self.home.pk],
        )
        entered = self.client.post(loc_url, {'action': 'enter_location'})
        self.assertEqual(entered.status_code, 302)
        self.assertEqual(entered.url, reverse('today'))
        enter_events = PlatformSupportEvent.objects.filter(
            event_type=PlatformSupportEvent.EventType.ENTER_WORK,
            organization=self.home,
            actor=self.admin,
        )
        self.assertEqual(enter_events.count(), 1)
        self.assertEqual(self.client.session[WORK_MODE_SESSION_KEY], self.home.pk)

        today = self.client.get(reverse('today'))
        self.assertEqual(today.status_code, 200)
        self.assertContains(today, 'Podrška · administrator platforme')
        self.assertContains(today, 'Demo firma')
        self.assertContains(today, 'Centar')

        left = self.client.post(reverse('leave_location_work'))
        self.assertEqual(left.status_code, 302)
        self.assertEqual(
            left.url,
            reverse('platform_client_detail', args=[self.company.pk]),
        )
        leave_events = PlatformSupportEvent.objects.filter(
            event_type=PlatformSupportEvent.EventType.LEAVE_WORK,
            organization=self.home,
            actor=self.admin,
        )
        self.assertEqual(leave_events.count(), 1)

    def test_hub_visit_clears_work_mode_with_leave_event(self):
        self.client.force_login(self.admin)
        loc_url = reverse(
            'platform_location_detail',
            args=[self.company.pk, self.home.pk],
        )
        self.client.post(loc_url, {'action': 'enter_location'})
        self.assertEqual(self.client.session[WORK_MODE_SESSION_KEY], self.home.pk)

        hub = self.client.get(reverse('platform_clients'))
        self.assertEqual(hub.status_code, 200)
        self.assertNotIn(WORK_MODE_SESSION_KEY, self.client.session)
        self.assertNotIn('platform_org_id', self.client.session)
        self.assertEqual(
            PlatformSupportEvent.objects.filter(
                event_type=PlatformSupportEvent.EventType.LEAVE_WORK,
                organization=self.home,
                actor=self.admin,
            ).count(),
            1,
        )

    def test_documents_page_access(self):
        docs = reverse('platform_documents')
        self.client.force_login(self.admin)
        page = self.client.get(docs)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Centralna biblioteka')
        self.assertContains(page, 'OB-TEST')
        self.assertContains(page, 'DocumentTemplate')

        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(docs).status_code, 403)

    def test_create_platform_client_service_requires_platform_admin(self):
        with self.assertRaises(PermissionDenied):
            create_platform_client(
                self.owner,
                company_name='X',
                location_name='Y',
                address='Z',
                industry=self.industry,
                owner_username='x.owner',
                owner_password='Jakalozi1!',
            )
