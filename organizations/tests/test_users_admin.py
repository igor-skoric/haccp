from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse

from accounts.impersonation import VIEW_AS_SESSION_KEY
from accounts.models import User
from accounts.permissions import can_configure, can_operate
from organizations.access import accessible_locations
from organizations.members import (
    can_manage_company_users,
    create_company_user,
    list_company_members,
    update_company_user,
)
from organizations.models import Industry, Membership, Organization
from organizations.roles import CAP_CONFIGURE, CAP_MANAGE_USERS, CAP_OPERATE, role_has_cap


class CompanyUsersAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.create(code='users-admin', name='Kafić')
        cls.home = Organization.objects.create(name='Centar', industry=industry)
        cls.company = cls.home.company
        cls.branch = Organization.objects.create(
            name='Filijala',
            industry=industry,
            company=cls.company,
        )
        cls.third = Organization.objects.create(
            name='Depo',
            industry=industry,
            company=cls.company,
        )
        cls.other = Organization.objects.create(name='Tuđa firma', industry=industry)
        cls.owner = User.objects.create_user(
            username='users-owner',
            password='test-pass-123',
            organization=cls.home,
            role=User.Role.OWNER,
        )
        cls.staff = User.objects.create_user(
            username='users-staff',
            password='test-pass-123',
            organization=cls.home,
            role=User.Role.STAFF,
        )
        cls.other_owner = User.objects.create_user(
            username='users-other',
            password='test-pass-123',
            organization=cls.other,
            role=User.Role.OWNER,
        )

    def test_role_caps_are_extensible(self):
        self.assertTrue(role_has_cap(Membership.Role.OWNER, CAP_MANAGE_USERS))
        self.assertTrue(role_has_cap(Membership.Role.OWNER, CAP_CONFIGURE))
        self.assertTrue(role_has_cap(Membership.Role.MANAGER, CAP_MANAGE_USERS))
        self.assertTrue(role_has_cap(Membership.Role.MANAGER, CAP_CONFIGURE))
        self.assertTrue(role_has_cap(Membership.Role.STAFF, CAP_OPERATE))
        self.assertFalse(role_has_cap(Membership.Role.STAFF, CAP_CONFIGURE))
        self.assertFalse(role_has_cap(Membership.Role.STAFF, CAP_MANAGE_USERS))

    def test_only_company_owner_can_manage_users(self):
        self.assertTrue(can_manage_company_users(self.owner, self.company))
        self.assertFalse(can_manage_company_users(self.staff, self.company))
        self.assertFalse(can_manage_company_users(self.other_owner, self.company))

    def test_settings_link_and_page_for_owner(self):
        self.client.force_login(self.owner)
        settings_page = self.client.get(reverse('settings'))
        self.assertContains(settings_page, reverse('settings_users'))
        self.assertContains(settings_page, 'Korisnici i pristup')

        page = self.client.get(reverse('settings_users'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Korisnici i pristup')
        self.assertContains(
            page,
            'Dodajte članove tima i upravljajte njihovim pristupom lokacijama.',
        )
        self.assertContains(page, 'Dodaj korisnika')
        self.assertNotContains(page, self.owner.username)
        self.assertContains(page, self.staff.username)
        self.assertContains(page, 'Sve lokacije')

    def test_users_page_hides_self_when_only_member(self):
        solo_home = Organization.objects.create(name='Solo objekat', industry=self.home.industry)
        solo_owner = User.objects.create_user(
            username='solo-owner',
            password='test-pass-123',
            organization=solo_home,
            role=User.Role.OWNER,
        )
        self.client.force_login(solo_owner)
        page = self.client.get(reverse('settings_users'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Još nema dodatih članova tima')
        self.assertContains(page, 'Dodaj korisnika')
        self.assertNotContains(page, solo_owner.username)
        self.assertNotContains(page, 'Članovi')
        self.assertEqual(
            Membership.objects.filter(user=solo_owner, company=solo_home.company).count(),
            1,
        )

    def test_users_page_lists_other_members_only(self):
        create_company_user(
            self.company,
            self.owner,
            username='ana.tim',
            password='Jakalozi1!',
            first_name='Ana',
            last_name='Tim',
            role=Membership.Role.STAFF,
            locations=[self.branch],
        )
        self.client.force_login(self.owner)
        page = self.client.get(reverse('settings_users'))
        self.assertContains(page, 'Ana Tim')
        self.assertContains(page, self.staff.username)
        self.assertNotContains(page, self.owner.username)
        self.assertContains(page, 'Članovi')
        self.assertContains(page, 'loc-detail-count">2')

    def test_view_as_owner_excludes_effective_user(self):
        admin = User.objects.create_user(
            username='users-platform',
            password='test-pass-123',
            role=User.Role.PLATFORM_ADMIN,
        )
        self.client.force_login(admin)
        self.assertEqual(
            self.client.post(reverse('view_as_start', args=[self.owner.pk])).status_code,
            302,
        )
        self.assertEqual(self.client.session[VIEW_AS_SESSION_KEY], self.owner.pk)

        page = self.client.get(reverse('settings_users'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Pregled kao')
        self.assertContains(page, self.owner.username)  # banner: pregled kao owner
        self.assertContains(page, 'loc-detail-count">1')
        self.assertContains(page, 'loc-detail-card-title">users-staff')
        self.assertNotContains(page, 'loc-detail-card-title">users-owner')
        self.assertNotContains(page, f'edit-member-{self.owner.pk}')

    def test_staff_cannot_open_users_page(self):
        self.client.force_login(self.staff)
        settings_page = self.client.get(reverse('settings'))
        self.assertNotContains(settings_page, reverse('settings_users'))
        self.assertEqual(self.client.get(reverse('settings_users')).status_code, 403)

    def test_account_profile_still_available(self):
        self.client.force_login(self.owner)
        account = self.client.get(reverse('account'))
        self.assertEqual(account.status_code, 200)
        self.assertContains(account, self.owner.username)

    def test_owner_creates_staff_for_own_company(self):
        self.client.force_login(self.owner)
        response = self.client.post(reverse('settings_users'), {
            'action': 'add_member',
            'first_name': 'Ana',
            'last_name': 'Petrović',
            'username': 'ana.petrovic',
            'email': 'ana@example.com',
            'phone': '',
            'role': Membership.Role.STAFF,
            'locations': [self.branch.pk],
            'password1': 'Jakalozi1!',
            'password2': 'Jakalozi1!',
        })
        self.assertEqual(response.status_code, 302)
        user = User.objects.get(username='ana.petrovic')
        self.assertEqual(user.role, User.Role.STAFF)
        self.assertEqual(user.organization_id, self.branch.pk)
        membership = Membership.objects.get(user=user, company=self.company)
        self.assertEqual(membership.role, Membership.Role.STAFF)
        self.assertEqual(membership.location_id, self.branch.pk)

    def test_owner_creates_staff_with_multiple_locations(self):
        membership = create_company_user(
            self.company,
            self.owner,
            username='multi.loc',
            password='Jakalozi1!',
            role=Membership.Role.STAFF,
            locations=[self.home, self.branch],
        )
        user = membership.user
        locs = set(
            Membership.objects.filter(user=user, company=self.company)
            .values_list('location_id', flat=True)
        )
        self.assertEqual(locs, {self.home.pk, self.branch.pk})
        accessible = set(accessible_locations(user).values_list('pk', flat=True))
        self.assertEqual(accessible, {self.home.pk, self.branch.pk})
        self.assertTrue(can_operate(user, self.home))
        self.assertTrue(can_operate(user, self.branch))
        self.assertFalse(can_operate(user, self.third))
        self.assertFalse(can_configure(user, self.home))

        grouped = {row['user'].pk: row for row in list_company_members(self.company)}
        self.assertFalse(grouped[user.pk]['all_locations'])
        self.assertIn('Centar', grouped[user.pk]['scope_label'])
        self.assertIn('Filijala', grouped[user.pk]['scope_label'])

    def test_all_locations_creates_company_wide_membership(self):
        membership = create_company_user(
            self.company,
            self.owner,
            username='wide.staff',
            password='Jakalozi1!',
            role=Membership.Role.STAFF,
            all_locations=True,
        )
        self.assertIsNone(membership.location_id)
        self.assertEqual(
            Membership.objects.filter(user=membership.user, company=self.company).count(),
            1,
        )
        accessible = set(accessible_locations(membership.user).values_list('pk', flat=True))
        self.assertEqual(accessible, {self.home.pk, self.branch.pk, self.third.pk})

    def test_owner_cannot_create_user_in_other_company_via_service(self):
        with self.assertRaises(PermissionDenied):
            create_company_user(
                self.other.company,
                self.owner,
                username='hacker',
                password='Jakalozi1!',
                role=Membership.Role.STAFF,
                all_locations=True,
            )

    def test_owner_updates_role_and_scope(self):
        updated = update_company_user(
            self.company,
            self.owner,
            self.staff,
            role=Membership.Role.STAFF,
            locations=[self.branch, self.third],
            first_name='Marko',
            last_name='Radnik',
        )
        self.staff.refresh_from_db()
        locs = set(
            Membership.objects.filter(user=self.staff, company=self.company)
            .values_list('location_id', flat=True)
        )
        self.assertEqual(locs, {self.branch.pk, self.third.pk})
        self.assertEqual(self.staff.first_name, 'Marko')
        self.assertIn(self.staff.organization_id, {self.branch.pk, self.third.pk})
        self.assertEqual(updated.role, Membership.Role.STAFF)

    def test_cannot_remove_last_owner(self):
        with self.assertRaises(ValidationError):
            update_company_user(
                self.company,
                self.owner,
                self.owner,
                role=Membership.Role.STAFF,
                locations=[self.home],
            )

    def test_owner_removes_staff(self):
        self.client.force_login(self.owner)
        response = self.client.post(reverse('settings_users'), {
            'action': 'remove_member',
            'user_id': self.staff.pk,
        })
        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            Membership.objects.filter(user=self.staff, company=self.company).exists()
        )
        self.staff.refresh_from_db()
        self.assertFalse(self.staff.is_active)

    def test_edit_member_via_form_posts_multiple_locations(self):
        self.client.force_login(self.owner)
        prefix = f'u{self.staff.pk}'
        response = self.client.post(reverse('settings_users'), {
            'action': 'edit_member',
            'user_id': self.staff.pk,
            f'{prefix}-first_name': 'Petar',
            f'{prefix}-last_name': 'Radnik',
            f'{prefix}-email': '',
            f'{prefix}-phone': '',
            f'{prefix}-role': Membership.Role.STAFF,
            f'{prefix}-locations': [self.home.pk, self.third.pk],
            f'{prefix}-password1': '',
            f'{prefix}-password2': '',
        })
        self.assertEqual(response.status_code, 302)
        locs = set(
            Membership.objects.filter(user=self.staff, company=self.company)
            .values_list('location_id', flat=True)
        )
        self.assertEqual(locs, {self.home.pk, self.third.pk})
