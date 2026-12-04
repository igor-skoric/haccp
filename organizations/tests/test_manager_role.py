"""ADMIN-2: manager uloga — paritet sa owner (bez formalnog vlasništva)."""

from datetime import date
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import User
from accounts.permissions import can_configure, can_manage_members, can_operate
from ops.corrective_actions import create_draft_from_goods_receipt
from ops.models import GoodsReceiptLine
from ops.receiving import (
    add_goods_receipt_line,
    complete_goods_receipt,
    create_goods_receipt,
    verify_goods_receipt,
)
from ops.scheduling import assign_organization_tasks
from ops.temperatures import seed_default_cold_spots, update_cold_spot_config
from organizations.access import accessible_locations, can_add_location
from organizations.members import (
    can_assign_owner_role,
    can_manage_company_users,
    create_company_user,
    deactivate_company_member,
    update_company_user,
)
from organizations.models import Industry, Membership, Organization
from organizations.roles import (
    CAP_CONFIGURE,
    CAP_MANAGE_USERS,
    CAP_OPERATE,
    role_has_cap,
    user_role_for_membership_role,
)

DAY = date(2026, 11, 1)


class ManagerRoleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.create(code='mgr-role', name='Kafić')
        cls.home = Organization.objects.create(
            name='Mgr Home',
            industry=industry,
            tasks_started_on=DAY,
        )
        cls.company = cls.home.company
        cls.branch = Organization.objects.create(
            name='Mgr Branch',
            industry=industry,
            company=cls.company,
            tasks_started_on=DAY,
        )
        cls.other = Organization.objects.create(
            name='Other Co',
            industry=industry,
            tasks_started_on=DAY,
        )
        cls.owner = User.objects.create_user(
            username='mgr-owner',
            password='test-pass-123',
            organization=cls.home,
            role=User.Role.OWNER,
        )
        cls.manager = User.objects.create_user(
            username='mgr-manager',
            password='test-pass-123',
            organization=cls.home,
            role=User.Role.MANAGER,
        )
        cls.staff = User.objects.create_user(
            username='mgr-staff',
            password='test-pass-123',
            organization=cls.home,
            role=User.Role.STAFF,
        )
        cls.other_owner = User.objects.create_user(
            username='mgr-other-owner',
            password='test-pass-123',
            organization=cls.other,
            role=User.Role.OWNER,
        )
        cls.admin = User.objects.create_user(
            username='mgr-admin',
            password='test-pass-123',
            role=User.Role.PLATFORM_ADMIN,
        )
        for org in (cls.home, cls.branch):
            assign_organization_tasks(org, on_date=DAY)
            seed_default_cold_spots(org)

    def test_caps_and_user_role_mapping(self):
        self.assertTrue(role_has_cap(Membership.Role.MANAGER, CAP_OPERATE))
        self.assertTrue(role_has_cap(Membership.Role.MANAGER, CAP_CONFIGURE))
        self.assertTrue(role_has_cap(Membership.Role.MANAGER, CAP_MANAGE_USERS))
        self.assertEqual(
            user_role_for_membership_role(Membership.Role.MANAGER),
            User.Role.MANAGER,
        )
        membership = Membership.objects.get(user=self.manager, company=self.company)
        self.assertEqual(membership.role, Membership.Role.MANAGER)
        self.assertIsNone(membership.location_id)

    def test_manager_configure_operate_parity_with_owner(self):
        for user in (self.owner, self.manager):
            self.assertTrue(can_operate(user, self.home))
            self.assertTrue(can_operate(user, self.branch))
            self.assertTrue(can_configure(user, self.home))
            self.assertTrue(can_configure(user, self.branch))
            self.assertTrue(can_manage_members(user, self.home))
            self.assertTrue(can_manage_company_users(user, self.company))
            self.assertTrue(can_add_location(user, self.company))
        self.assertFalse(can_configure(self.staff, self.home))
        self.assertFalse(can_manage_company_users(self.staff, self.company))

    def test_manager_sees_all_company_locations_not_other_tenant(self):
        locs = list(accessible_locations(self.manager))
        self.assertEqual({loc.pk for loc in locs}, {self.home.pk, self.branch.pk})
        self.assertFalse(can_operate(self.manager, self.other))
        self.assertFalse(can_configure(self.manager, self.other))
        self.assertFalse(can_manage_company_users(self.manager, self.other.company))

    def test_manager_cannot_assign_or_change_owner(self):
        self.assertFalse(can_assign_owner_role(self.manager, self.company))
        self.assertTrue(can_assign_owner_role(self.owner, self.company))
        with self.assertRaises(ValidationError):
            create_company_user(
                self.company,
                self.manager,
                username='mgr-new-owner',
                password='test-pass-12345',
                role=Membership.Role.OWNER,
                all_locations=True,
            )
        with self.assertRaises(ValidationError):
            update_company_user(
                self.company,
                self.manager,
                self.owner,
                role=Membership.Role.STAFF,
            )
        with self.assertRaises(ValidationError):
            update_company_user(
                self.company,
                self.manager,
                self.staff,
                role=Membership.Role.OWNER,
                all_locations=True,
            )

    def test_manager_cannot_deactivate_owner(self):
        with self.assertRaises(ValidationError):
            deactivate_company_member(self.company, self.manager, user=self.owner)

    def test_manager_can_create_staff_and_manager(self):
        staff_m = create_company_user(
            self.company,
            self.manager,
            username='mgr-created-staff',
            password='test-pass-12345',
            role=Membership.Role.STAFF,
            locations=[self.branch],
        )
        self.assertEqual(staff_m.role, Membership.Role.STAFF)
        self.assertEqual(staff_m.location_id, self.branch.pk)

        mgr_m = create_company_user(
            self.company,
            self.manager,
            username='mgr-created-mgr',
            password='test-pass-12345',
            role=Membership.Role.MANAGER,
            all_locations=True,
        )
        self.assertEqual(mgr_m.role, Membership.Role.MANAGER)
        self.assertIsNone(mgr_m.location_id)
        self.assertEqual(mgr_m.user.role, User.Role.MANAGER)

    def test_manager_settings_and_users_ui(self):
        client = Client()
        client.force_login(self.manager)
        settings_page = client.get(reverse('settings'))
        self.assertEqual(settings_page.status_code, 200)
        self.assertContains(settings_page, 'Konfiguracija')
        self.assertContains(settings_page, reverse('settings_users'))

        users_page = client.get(reverse('settings_users'))
        self.assertEqual(users_page.status_code, 200)
        self.assertContains(users_page, 'Menadžer')
        self.assertContains(users_page, 'Zaposleni')
        add_form = users_page.context['add_form']
        self.assertNotIn(
            Membership.Role.OWNER,
            [value for value, _label in add_form.fields['role'].choices],
        )
        # Unauthorized owner promote via POST is rejected by backend.
        denied = client.post(reverse('settings_users'), {
            'action': 'add_member',
            'username': 'mgr-fake-owner',
            'password1': 'test-pass-12345',
            'password2': 'test-pass-12345',
            'role': Membership.Role.OWNER,
            'all_locations': 'on',
        })
        self.assertEqual(denied.status_code, 200)
        self.assertFalse(User.objects.filter(username='mgr-fake-owner').exists())

        account = client.get(reverse('account'))
        self.assertContains(account, 'Menadžer')
        self.assertContains(account, 'Menadžer / podešavanje')

    def test_manager_unauthorized_other_company_service(self):
        with self.assertRaises(PermissionDenied):
            create_company_user(
                self.other.company,
                self.manager,
                username='cross-tenant',
                password='test-pass-12345',
                role=Membership.Role.STAFF,
                all_locations=True,
            )

    def test_manager_goods_receipt_verify_and_ob01(self):
        receipt = create_goods_receipt(self.home, self.staff, received_on=DAY)
        add_goods_receipt_line(
            self.home, self.staff, receipt,
            raw_material='Brašno', manufacturer='Mlin', lot_number='L1',
            quantity='1', visual_check=GoodsReceiptLine.Check.NOT_OK,
            product_safety=GoodsReceiptLine.Check.OK, note='vlaga',
        )
        complete_goods_receipt(self.home, self.staff, receipt)
        verified = verify_goods_receipt(
            self.home, self.manager, receipt, verifier_role='Menadžer',
        )
        self.assertTrue(verified._verification_complete())
        action = create_draft_from_goods_receipt(self.home, self.manager, receipt)
        opened = action.__class__.objects.get(pk=action.pk)
        # open path may need separate open — draft is enough for create rights
        self.assertEqual(opened.goods_receipt_id, receipt.pk)

        # Self-verify ban still applies.
        own = create_goods_receipt(self.home, self.manager, received_on=DAY)
        add_goods_receipt_line(
            self.home, self.manager, own,
            raw_material='So', manufacturer='X', lot_number='L2',
            quantity='1', visual_check=GoodsReceiptLine.Check.OK,
            product_safety=GoodsReceiptLine.Check.OK, note='',
        )
        complete_goods_receipt(self.home, self.manager, own)
        with self.assertRaises(ValidationError):
            verify_goods_receipt(self.home, self.manager, own, verifier_role='Menadžer')

    def test_manager_temperature_config(self):
        spot = self.home.cold_spots.filter(is_active=True).first()
        self.assertIsNotNone(spot)
        update_cold_spot_config(
            self.home,
            self.manager,
            spot,
            temp_min_c=Decimal('1.0'),
            temp_max_c=Decimal('6.0'),
            reason='Manager update',
        )
        spot.refresh_from_db()
        self.assertEqual(spot.temp_max_c, Decimal('6.0'))

    def test_manager_archive_permission_gate(self):
        # Manager has manage_users → can_add_location (isti gate kao owner za arhivu).
        self.assertTrue(can_add_location(self.manager, self.company))
        self.assertFalse(can_add_location(self.manager, self.other.company))

    def test_existing_owner_staff_unchanged(self):
        self.assertEqual(self.owner.role, User.Role.OWNER)
        self.assertEqual(
            Membership.objects.get(user=self.owner, company=self.company).role,
            Membership.Role.OWNER,
        )
        self.assertEqual(self.staff.role, User.Role.STAFF)

    def test_platform_admin_still_assigns_owner(self):
        created = create_company_user(
            self.company,
            self.admin,
            username='mgr-admin-owner2',
            password='test-pass-12345',
            role=Membership.Role.OWNER,
            all_locations=True,
        )
        self.assertEqual(created.role, Membership.Role.OWNER)
