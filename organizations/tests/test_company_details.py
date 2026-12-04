"""HP-20 — detalji firme/lokacije za DMS merge (PIB, MB, sedište, odgovorno lice)."""

from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import User
from documents.dms import ensure_dms_defaults
from documents.merge import resolve_document_variables
from organizations.access import can_edit_company_details
from organizations.models import Company, Industry, Membership, Organization, OrganizationSettings


@override_settings(SECURE_SSL_REDIRECT=False)
class CompanyDetailsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        ensure_dms_defaults()
        industry = Industry.objects.create(code='co-det', name='Company Details')
        cls.company = Company.objects.create(name='Detalj Firma')
        cls.org = Organization.objects.create(
            company=cls.company,
            name='Detalj Lokacija',
            industry=industry,
            address='Ulica 1',
        )
        OrganizationSettings.objects.create(organization=cls.org)
        cls.admin = User.objects.create_user(
            username='co-admin',
            password='test-pass',
            role=User.Role.PLATFORM_ADMIN,
            organization=None,
        )
        cls.owner = User.objects.create_user(
            username='co-owner',
            password='test-pass',
            role=User.Role.OWNER,
            organization=cls.org,
        )
        Membership.objects.update_or_create(
            user=cls.owner,
            company=cls.company,
            defaults={'location': None, 'role': Membership.Role.OWNER},
        )
        cls.manager = User.objects.create_user(
            username='co-manager',
            password='test-pass',
            role=User.Role.MANAGER,
            organization=cls.org,
        )
        Membership.objects.update_or_create(
            user=cls.manager,
            company=cls.company,
            defaults={'location': None, 'role': Membership.Role.MANAGER},
        )
        cls.staff = User.objects.create_user(
            username='co-staff',
            password='test-pass',
            role=User.Role.STAFF,
            organization=cls.org,
        )
        Membership.objects.update_or_create(
            user=cls.staff,
            company=cls.company,
            defaults={'location': cls.org, 'role': Membership.Role.STAFF},
        )

    def test_permissions_owner_and_admin_only(self):
        self.assertTrue(can_edit_company_details(self.admin, self.company))
        self.assertTrue(can_edit_company_details(self.owner, self.company))
        self.assertFalse(can_edit_company_details(self.manager, self.company))
        self.assertFalse(can_edit_company_details(self.staff, self.company))

    def test_owner_edits_company_from_settings(self):
        self.client.force_login(self.owner)
        page = self.client.get(reverse('settings'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, reverse('settings_company'))
        self.assertContains(page, 'PIB, MB, sedište')

        form_page = self.client.get(reverse('settings_company'))
        self.assertEqual(form_page.status_code, 200)
        self.assertContains(form_page, 'PIB')
        self.assertContains(form_page, 'Matični broj')

        saved = self.client.post(reverse('settings_company'), {
            'name': 'Detalj Firma DOO',
            'address': 'Beogradska 5',
            'zip_code': '11000',
            'city': 'Beograd',
            'pib': '111222333',
            'mb': '55566677',
        })
        self.assertEqual(saved.status_code, 302)
        self.company.refresh_from_db()
        self.assertEqual(self.company.name, 'Detalj Firma DOO')
        self.assertEqual(self.company.address, 'Beogradska 5')
        self.assertEqual(self.company.zip_code, '11000')
        self.assertEqual(self.company.city, 'Beograd')
        self.assertEqual(self.company.pib, '111222333')
        self.assertEqual(self.company.mb, '55566677')

        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(reverse('settings_company')).status_code, 403)
        self.assertEqual(
            self.client.post(reverse('settings_company'), {
                'name': 'Haker',
                'address': '',
                'zip_code': '',
                'city': '',
                'pib': '',
                'mb': '',
            }).status_code,
            403,
        )

    def test_merge_reads_new_company_and_location_fields(self):
        self.company.address = 'Sedište 9'
        self.company.zip_code = '21000'
        self.company.city = 'Novi Sad'
        self.company.pib = '999888777'
        self.company.mb = '12312312'
        self.company.save(update_fields=['address', 'zip_code', 'city', 'pib', 'mb'])
        self.org.responsible_person = 'Petar Petrović'
        self.org.haccp_team = 'Petar Petrović — vođa\nIvana Ilić — član'
        self.org.save(update_fields=['responsible_person', 'haccp_team'])

        values = {
            item.key: item.text
            for item in resolve_document_variables(
                company=self.company,
                organization=self.org,
            )
        }
        self.assertEqual(values['company_name'], 'Detalj Firma')
        self.assertEqual(values['company_address'], 'Sedište 9')
        self.assertEqual(values['company_zipcode'], '21000')
        self.assertEqual(values['company_city'], 'Novi Sad')
        self.assertEqual(values['pib'], '999888777')
        self.assertEqual(values['mb'], '12312312')
        self.assertEqual(values['location_address'], 'Ulica 1')
        self.assertEqual(values['responsible_person'], 'Petar Petrović')
        self.assertIn('Ivana Ilić', values['haccp_team'])
