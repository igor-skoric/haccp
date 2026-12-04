"""ADMIN-4: završni QA — tenant HTTP izolacija, privilege gates, support audit."""

from datetime import date

from django.contrib.auth import authenticate
from django.test import TestCase
from django.urls import reverse

from accounts.impersonation import VIEW_AS_SESSION_KEY
from accounts.models import User
from ops.models import TemperatureReading
from ops.scheduling import assign_organization_tasks
from ops.temperatures import ensure_cold_spots, seed_default_cold_spots
from organizations.access import WORK_MODE_SESSION_KEY
from organizations.members import create_company_user, deactivate_company_member
from organizations.models import Industry, Membership, Organization, PlatformSupportEvent
from organizations.platform import create_platform_client

DAY = date(2026, 11, 1)


class Admin4FinalQaTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.create(code='a4-qa', name='Kafić')
        cls.home = Organization.objects.create(
            name='A4 Home',
            industry=industry,
            address='Ulica 1',
            tasks_started_on=DAY,
        )
        cls.company = cls.home.company
        cls.company.name = 'Firma A'
        cls.company.save(update_fields=['name'])
        cls.branch = Organization.objects.create(
            name='A4 Branch',
            industry=industry,
            company=cls.company,
            address='Ulica 2',
            tasks_started_on=DAY,
        )
        cls.other = Organization.objects.create(
            name='Firma B lokal',
            industry=industry,
            address='Druga 9',
            tasks_started_on=DAY,
        )
        cls.other_company = cls.other.company
        cls.other_company.name = 'Firma B'
        cls.other_company.save(update_fields=['name'])

        cls.admin = User.objects.create_user(
            username='a4-admin',
            password='test-pass-123',
            role=User.Role.PLATFORM_ADMIN,
        )
        cls.owner = User.objects.create_user(
            username='a4-owner',
            password='test-pass-123',
            organization=cls.home,
            role=User.Role.OWNER,
        )
        cls.manager = User.objects.create_user(
            username='a4-manager',
            password='test-pass-123',
            organization=cls.home,
            role=User.Role.MANAGER,
        )
        Membership.objects.filter(user=cls.manager).update(
            role=Membership.Role.MANAGER,
            location=None,
        )
        cls.staff = User.objects.create_user(
            username='a4-staff',
            password='test-pass-123',
            organization=cls.home,
            role=User.Role.STAFF,
        )
        cls.other_owner = User.objects.create_user(
            username='a4-other-owner',
            password='test-pass-123',
            organization=cls.other,
            role=User.Role.OWNER,
        )
        cls.other_staff = User.objects.create_user(
            username='a4-other-staff',
            password='test-pass-123',
            organization=cls.other,
            role=User.Role.STAFF,
        )
        for org in (cls.home, cls.branch, cls.other):
            assign_organization_tasks(org, on_date=DAY)
            ensure_cold_spots(org)

    def test_owner_settings_users_cannot_mutate_other_company_user(self):
        self.client.force_login(self.owner)
        url = reverse('settings_users')
        before_active = self.other_staff.is_active
        removed = self.client.post(url, {
            'action': 'remove_member',
            'user_id': self.other_staff.pk,
        })
        self.assertEqual(removed.status_code, 404)
        self.other_staff.refresh_from_db()
        self.assertEqual(self.other_staff.is_active, before_active)
        self.assertTrue(
            Membership.objects.filter(
                user=self.other_staff,
                company=self.other_company,
            ).exists()
        )

        edited = self.client.post(url, {
            'action': 'edit_member',
            'user_id': self.other_owner.pk,
            f'u{self.other_owner.pk}-first_name': 'Hacked',
            f'u{self.other_owner.pk}-last_name': 'Name',
            f'u{self.other_owner.pk}-role': Membership.Role.OWNER,
            f'u{self.other_owner.pk}-all_locations': 'on',
            f'u{self.other_owner.pk}-password1': '',
            f'u{self.other_owner.pk}-password2': '',
        })
        self.assertIn(edited.status_code, (403, 404))
        self.other_owner.refresh_from_db()
        self.assertNotEqual(self.other_owner.first_name, 'Hacked')

    def test_owner_settings_location_foreign_pk_forbidden(self):
        self.client.force_login(self.owner)
        url = reverse('settings_location_detail', args=[self.other.pk])
        self.assertIn(self.client.get(url).status_code, (403, 404))
        edited = self.client.post(url, {
            'action': 'edit_location',
            'name': 'Tuđe',
            'address': 'X 1',
            'industry': self.other.industry_id,
        })
        self.assertIn(edited.status_code, (403, 404))
        self.other.refresh_from_db()
        self.assertEqual(self.other.name, 'Firma B lokal')

    def test_staff_cannot_switch_to_other_company_location(self):
        self.client.force_login(self.staff)
        denied = self.client.post(reverse('switch_location'), {'lokacija': self.other.pk})
        self.assertEqual(denied.status_code, 403)
        stayed = self.client.get(reverse('today'), {'lokacija': self.other.pk})
        self.assertEqual(stayed.status_code, 200)
        self.assertNotContains(stayed, 'today-hero-org">· Firma B lokal')

    def test_platform_location_company_pk_mismatch_404(self):
        self.client.force_login(self.admin)
        url = reverse(
            'platform_location_detail',
            args=[self.other_company.pk, self.home.pk],
        )
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_is_staff_alone_cannot_open_platform_hub(self):
        self.owner.is_staff = True
        self.owner.save(update_fields=['is_staff'])
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse('platform_clients')).status_code, 403)
        self.assertEqual(
            self.client.get(reverse('platform_client_detail', args=[self.company.pk])).status_code,
            403,
        )
        self.assertEqual(self.client.get(reverse('platform_documents')).status_code, 403)

    def test_member_cannot_create_platform_admin_via_users_post(self):
        self.client.force_login(self.owner)
        response = self.client.post(reverse('settings_users'), {
            'action': 'add_member',
            'username': 'fake-plat',
            'password1': 'Jakalozi1!',
            'password2': 'Jakalozi1!',
            'first_name': 'Fake',
            'last_name': 'Admin',
            'role': User.Role.PLATFORM_ADMIN,
            'all_locations': 'on',
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username='fake-plat').exists())

        self.client.force_login(self.manager)
        mgr = self.client.post(reverse('settings_users'), {
            'action': 'add_member',
            'username': 'fake-plat-mgr',
            'password1': 'Jakalozi1!',
            'password2': 'Jakalozi1!',
            'first_name': 'Fake',
            'last_name': 'Mgr',
            'role': User.Role.PLATFORM_ADMIN,
            'all_locations': 'on',
        })
        self.assertEqual(mgr.status_code, 200)
        self.assertFalse(User.objects.filter(username='fake-plat-mgr').exists())

    def test_manager_cannot_promote_self_or_staff_to_owner_via_post(self):
        self.client.force_login(self.manager)
        url = reverse('settings_users')
        promote_self = self.client.post(url, {
            'action': 'edit_member',
            'user_id': self.manager.pk,
            f'u{self.manager.pk}-first_name': 'Mgr',
            f'u{self.manager.pk}-last_name': 'X',
            f'u{self.manager.pk}-role': Membership.Role.OWNER,
            f'u{self.manager.pk}-all_locations': 'on',
            f'u{self.manager.pk}-password1': '',
            f'u{self.manager.pk}-password2': '',
        })
        # Edit liste sakriva sebe; ako stigne POST — i dalje ne sme postati OWNER.
        self.assertIn(promote_self.status_code, (200, 302, 403, 404))
        self.assertFalse(
            Membership.objects.filter(
                user=self.manager,
                company=self.company,
                role=Membership.Role.OWNER,
            ).exists()
        )

        promote_staff = self.client.post(url, {
            'action': 'edit_member',
            'user_id': self.staff.pk,
            f'u{self.staff.pk}-first_name': 'Staff',
            f'u{self.staff.pk}-last_name': 'X',
            f'u{self.staff.pk}-role': Membership.Role.OWNER,
            f'u{self.staff.pk}-all_locations': 'on',
            f'u{self.staff.pk}-password1': '',
            f'u{self.staff.pk}-password2': '',
        })
        self.assertIn(promote_staff.status_code, (200, 302))
        self.assertFalse(
            Membership.objects.filter(
                user=self.staff,
                company=self.company,
                role=Membership.Role.OWNER,
            ).exists()
        )
        remove_owner = self.client.post(url, {
            'action': 'remove_member',
            'user_id': self.owner.pk,
        }, follow=True)
        self.assertEqual(remove_owner.status_code, 200)
        self.assertTrue(
            Membership.objects.filter(
                user=self.owner,
                company=self.company,
                role=Membership.Role.OWNER,
            ).exists()
        )
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.is_active)

    def test_removed_member_cannot_login(self):
        create_company_user(
            self.company,
            self.owner,
            username='a4-temp-staff',
            password='Jakalozi1!',
            first_name='Temp',
            last_name='Staff',
            role=Membership.Role.STAFF,
            locations=[self.home],
            all_locations=False,
        )
        target = User.objects.get(username='a4-temp-staff')
        self.assertIsNotNone(authenticate(username='a4-temp-staff', password='Jakalozi1!'))
        deactivate_company_member(self.company, self.owner, user=target)
        target.refresh_from_db()
        self.assertFalse(target.is_active)
        self.assertIsNone(authenticate(username='a4-temp-staff', password='Jakalozi1!'))

        self.client.force_login(self.admin)
        denied = self.client.post(reverse('view_as_start', args=[target.pk]))
        self.assertEqual(denied.status_code, 403)

    def test_owner_password_reset_for_member_and_cross_tenant_denied(self):
        self.client.force_login(self.owner)
        url = reverse('settings_users')
        prefix = f'u{self.staff.pk}'
        changed = self.client.post(url, {
            'action': 'edit_member',
            'user_id': self.staff.pk,
            f'{prefix}-first_name': self.staff.first_name or 'Staff',
            f'{prefix}-last_name': self.staff.last_name or 'A',
            f'{prefix}-email': '',
            f'{prefix}-phone': '',
            f'{prefix}-role': Membership.Role.STAFF,
            f'{prefix}-locations': [self.home.pk],
            f'{prefix}-password1': 'NovaLozinka1!',
            f'{prefix}-password2': 'NovaLozinka1!',
        })
        self.assertEqual(changed.status_code, 302)
        self.assertIsNotNone(authenticate(username='a4-staff', password='NovaLozinka1!'))
        self.assertIsNone(authenticate(username='a4-staff', password='test-pass-123'))

        foreign = self.client.post(url, {
            'action': 'edit_member',
            'user_id': self.other_staff.pk,
            f'u{self.other_staff.pk}-first_name': 'X',
            f'u{self.other_staff.pk}-last_name': 'Y',
            f'u{self.other_staff.pk}-role': Membership.Role.STAFF,
            f'u{self.other_staff.pk}-all_locations': 'on',
            f'u{self.other_staff.pk}-password1': 'HackedPass1!',
            f'u{self.other_staff.pk}-password2': 'HackedPass1!',
        })
        self.assertIn(foreign.status_code, (403, 404))
        self.assertIsNone(authenticate(username='a4-other-staff', password='HackedPass1!'))

    def test_work_mode_temperature_attributes_to_platform_admin(self):
        self.client.force_login(self.admin)
        loc_url = reverse(
            'platform_location_detail',
            args=[self.company.pk, self.home.pk],
        )
        entered = self.client.post(loc_url, {'action': 'enter_location'})
        self.assertEqual(entered.status_code, 302)
        self.assertEqual(self.client.session[WORK_MODE_SESSION_KEY], self.home.pk)

        spot = seed_default_cold_spots(self.home)[0]
        hist = reverse('temperature_spot_history', args=[spot.pk])
        posted = self.client.post(hist, {
            'value_c': '4.2',
            'corrective_action': '',
            'manual_context': '',
        })
        self.assertEqual(posted.status_code, 302)
        reading = TemperatureReading.objects.filter(
            organization=self.home,
            cold_spot=spot,
        ).latest('pk')
        self.assertEqual(reading.recorded_by_id, self.admin.pk)
        self.assertNotEqual(reading.recorded_by_id, self.owner.pk)
        self.assertNotEqual(reading.recorded_by_id, self.staff.pk)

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

    def test_view_as_temperature_post_is_forbidden(self):
        """view_as je read-only — mutacije idu kroz work mode sa stvarnim adminom."""
        self.client.force_login(self.admin)
        started = self.client.post(reverse('view_as_start', args=[self.staff.pk]))
        self.assertEqual(started.status_code, 302)
        self.assertEqual(int(self.client.session[VIEW_AS_SESSION_KEY]), self.staff.pk)

        spot = seed_default_cold_spots(self.home)[0]
        before = TemperatureReading.objects.filter(organization=self.home).count()
        posted = self.client.post(reverse('temperature_spot_history', args=[spot.pk]), {
            'value_c': '3.8',
            'corrective_action': '',
            'manual_context': '',
        })
        self.assertEqual(posted.status_code, 403)
        self.assertEqual(
            TemperatureReading.objects.filter(organization=self.home).count(),
            before,
        )

    def test_enter_work_on_archived_location_blocked(self):
        from organizations.archiving import ArchivePreflight, archive_organization

        archive_organization(
            self.branch,
            self.admin,
            reason='A4 archive gate',
            force_preflight=ArchivePreflight(organization=self.branch),
        )
        self.client.force_login(self.admin)
        detail = reverse('platform_client_detail', args=[self.company.pk])
        blocked = self.client.post(detail, {
            'action': 'enter_location',
            'location_id': self.branch.pk,
        })
        self.assertEqual(blocked.status_code, 302)
        self.assertNotIn(WORK_MODE_SESSION_KEY, self.client.session)
        self.assertEqual(
            PlatformSupportEvent.objects.filter(
                event_type=PlatformSupportEvent.EventType.ENTER_WORK,
                organization=self.branch,
            ).count(),
            0,
        )

    def test_owner_manager_staff_forbidden_on_hub_and_create(self):
        clients = reverse('platform_clients')
        for user in (self.owner, self.manager, self.staff, self.other_owner):
            self.client.force_login(user)
            self.assertEqual(self.client.get(clients).status_code, 403)
            self.assertEqual(
                self.client.post(clients, {'action': 'create_client'}).status_code,
                403,
            )

    def test_platform_admin_end_to_end_client_workflow(self):
        self.client.force_login(self.admin)
        created = self.client.post(reverse('platform_clients'), {
            'action': 'create_client',
            'company_name': 'A4 Nova',
            'location_name': 'Centar A4',
            'address': 'Nova 1',
            'industry': self.home.industry_id,
            'owner_username': 'a4-nova-owner',
            'owner_password1': 'Jakalozi1!',
            'owner_password2': 'Jakalozi1!',
            'owner_first_name': 'Nova',
            'owner_last_name': 'Vlasnik',
        })
        self.assertEqual(created.status_code, 302)
        from organizations.models import Company
        company = Company.objects.get(name='A4 Nova')
        detail = reverse('platform_client_detail', args=[company.pk])
        self.assertEqual(created.url, detail)

        add_mgr = self.client.post(detail, {
            'action': 'add_member',
            'username': 'a4-nova-mgr',
            'password1': 'Jakalozi1!',
            'password2': 'Jakalozi1!',
            'first_name': 'Men',
            'last_name': 'Ager',
            'role': Membership.Role.MANAGER,
            'all_locations': 'on',
        })
        self.assertEqual(add_mgr.status_code, 302)
        add_staff = self.client.post(detail, {
            'action': 'add_member',
            'username': 'a4-nova-staff',
            'password1': 'Jakalozi1!',
            'password2': 'Jakalozi1!',
            'first_name': 'Zap',
            'last_name': 'Osleni',
            'role': Membership.Role.STAFF,
            'all_locations': 'on',
        })
        self.assertEqual(add_staff.status_code, 302)
        add_loc = self.client.post(detail, {
            'action': 'add_location',
            'name': 'Filijala A4',
            'address': 'Fil 2',
            'industry': self.home.industry_id,
        })
        self.assertEqual(add_loc.status_code, 302)
        loc = Organization.objects.get(company=company, name='Centar A4')
        entered = self.client.post(detail, {
            'action': 'enter_location',
            'location_id': loc.pk,
        })
        self.assertEqual(entered.status_code, 302)
        self.assertEqual(entered.url, reverse('today'))
        left = self.client.post(reverse('leave_location_work'))
        self.assertEqual(left.status_code, 302)
        self.assertEqual(left.url, detail)

        from unittest.mock import patch

        from organizations.archiving import ArchivePreflight

        with patch(
            'organizations.archiving.organization_archive_preflight',
            side_effect=lambda org, **kwargs: ArchivePreflight(organization=org),
        ):
            archived = self.client.post(detail, {
                'action': 'archive_company',
                'confirm': 'yes',
                'archive_reason': 'A4 QA',
            })
        self.assertEqual(archived.status_code, 302)
        company.refresh_from_db()
        self.assertTrue(company.is_archived)
        reactivated = self.client.post(detail, {
            'action': 'reactivate_company',
            'reactivate_reason': 'A4 reopen',
        })
        self.assertEqual(reactivated.status_code, 302)
        company.refresh_from_db()
        self.assertFalse(company.is_archived)

    def test_create_platform_client_service_still_denied_for_owner(self):
        from django.core.exceptions import PermissionDenied
        with self.assertRaises(PermissionDenied):
            create_platform_client(
                self.owner,
                company_name='X',
                location_name='Y',
                address='Z',
                industry=self.home.industry,
                owner_username='nope-owner',
                owner_password='Jakalozi1!',
            )
