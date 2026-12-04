from django.test import TestCase
from django.urls import reverse

from accounts.forms import RegistrationForm
from accounts.models import User
from accounts.permissions import can_configure, can_operate
from ops.models import TemperatureReading
from ops.temperatures import record_temperature, seed_default_cold_spots
from organizations.access import ACTIVE_LOCATION_SESSION_KEY, WORK_MODE_SESSION_KEY
from organizations.models import Company, Industry, Membership, Organization


class LocationAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.create(code='lokacije', name='Kafić')
        cls.home = Organization.objects.create(name='Centar', industry=industry)
        cls.company = cls.home.company
        cls.other_company_location = Organization.objects.create(name='Tuđa', industry=industry)
        cls.owner = User.objects.create_user(
            username='lok-owner',
            password='test-pass',
            organization=cls.home,
            role=User.Role.OWNER,
        )
        cls.staff = User.objects.create_user(
            username='lok-staff',
            password='test-pass',
            organization=cls.home,
            role=User.Role.STAFF,
        )
        cls.admin = User.objects.create_user(
            username='lok-admin',
            password='test-pass',
            role=User.Role.PLATFORM_ADMIN,
        )
        cls.branch = Organization.objects.create(
            name='Filijala',
            industry=industry,
            company=cls.company,
        )

    def test_new_organization_gets_its_own_company(self):
        self.assertIsInstance(self.home.company, Company)
        self.assertEqual(self.home.company.name, 'Centar')
        self.assertNotEqual(self.home.company_id, self.other_company_location.company_id)

    def test_owner_is_company_wide_and_staff_is_location_scoped(self):
        owner_membership = Membership.objects.get(user=self.owner)
        self.assertEqual(owner_membership.company_id, self.company.pk)
        self.assertIsNone(owner_membership.location_id)
        self.assertEqual(owner_membership.role, Membership.Role.OWNER)

        staff_membership = Membership.objects.get(user=self.staff)
        self.assertEqual(staff_membership.location_id, self.home.pk)
        self.assertEqual(staff_membership.role, Membership.Role.STAFF)

        self.assertTrue(can_operate(self.owner, self.branch))
        self.assertTrue(can_configure(self.owner, self.branch))
        self.assertFalse(can_operate(self.staff, self.branch))
        self.assertFalse(can_configure(self.staff, self.branch))
        self.assertFalse(can_operate(self.owner, self.other_company_location))

    def test_location_scoped_owner_cannot_open_another_location(self):
        Membership.objects.filter(user=self.owner).delete()
        Membership.objects.create(
            user=self.owner,
            company=self.company,
            location=self.home,
            role=Membership.Role.OWNER,
        )
        self.assertTrue(can_configure(self.owner, self.home))
        self.assertFalse(can_operate(self.owner, self.branch))

        self.client.force_login(self.owner)
        response = self.client.get(reverse('today'), {'lokacija': self.branch.pk})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'today-hero-org">· Centar')
        self.assertNotContains(response, 'today-hero-org">· Filijala')
        self.assertNotEqual(
            self.client.session.get(ACTIVE_LOCATION_SESSION_KEY),
            self.branch.pk,
        )

    def test_owner_switches_location_and_staff_cannot(self):
        self.client.force_login(self.owner)
        switched = self.client.get(reverse('today'), {'lokacija': self.branch.pk})
        self.assertEqual(switched.status_code, 200)
        self.assertContains(switched, 'today-hero-org">· Filijala')
        self.assertEqual(self.client.session[ACTIVE_LOCATION_SESSION_KEY], self.branch.pk)
        again = self.client.get(reverse('today'))
        self.assertContains(again, 'today-hero-org">· Filijala')
        self.assertEqual(self.client.get(reverse('settings_config')).status_code, 200)

        self.client.force_login(self.staff)
        stayed = self.client.get(reverse('today'), {'lokacija': self.branch.pk})
        self.assertContains(stayed, 'today-hero-org">· Centar')
        self.assertNotContains(stayed, 'today-hero-org">· Filijala')
        denied = self.client.post(reverse('switch_location'), {'lokacija': self.branch.pk})
        self.assertEqual(denied.status_code, 403)

    def test_owner_adds_location_and_staff_cannot(self):
        self.client.force_login(self.staff)
        denied = self.client.post(reverse('settings_locations'), {
            'action': 'add_location',
            'name': 'Magacin',
            'address': 'Magacinska 2',
            'industry': self.home.industry_id,
        })
        self.assertEqual(denied.status_code, 403)
        self.assertFalse(Organization.objects.filter(name='Magacin').exists())

        self.client.force_login(self.owner)
        settings_page = self.client.get(reverse('settings'))
        self.assertContains(settings_page, 'Lokacije')
        self.assertNotContains(settings_page, 'Dodaj lokaciju')
        page = self.client.get(reverse('settings_locations'))
        self.assertContains(page, 'Dodaj lokaciju')
        self.assertContains(page, 'Vlasnik firme već važi')
        self.assertContains(page, self.home.name)
        before = User.objects.count()
        created = self.client.post(reverse('settings_locations'), {
            'action': 'add_location',
            'name': 'Magacin',
            'address': 'Magacinska 2',
            'industry': self.home.industry_id,
        })
        self.assertEqual(created.status_code, 302)
        self.assertEqual(created.url, reverse('settings_locations'))
        added = Organization.objects.get(name='Magacin')
        self.assertEqual(added.company_id, self.company.pk)
        self.assertEqual(added.address, 'Magacinska 2')
        self.assertEqual(User.objects.count(), before)
        self.assertTrue(can_configure(self.owner, added))
        missing_address = self.client.post(reverse('settings_locations'), {
            'action': 'add_location',
            'name': 'Bez adrese',
            'address': '   ',
            'industry': self.home.industry_id,
        })
        self.assertEqual(missing_address.status_code, 200)
        self.assertContains(missing_address, 'Upiši adresu lokacije.')
        self.assertContains(missing_address, 'data-open')
        duplicate = self.client.post(reverse('settings_locations'), {
            'action': 'add_location',
            'name': 'magacin',
            'address': 'Druga 3',
            'industry': self.home.industry_id,
        })
        self.assertEqual(duplicate.status_code, 200)
        self.assertContains(duplicate, 'Firma već ima lokaciju sa tim nazivom.')

    def test_platform_admin_adds_location_on_client_page(self):
        self.client.force_login(self.admin)
        detail = self.client.get(reverse('platform_client_detail', args=[self.company.pk]))
        self.assertContains(detail, 'Filijala')
        self.assertContains(detail, 'Dodaj lokaciju')
        response = self.client.post(reverse('platform_client_detail', args=[self.company.pk]), {
            'action': 'add_location',
            'name': 'Šalter',
            'address': 'Trg 5',
            'industry': self.home.industry_id,
        })
        self.assertEqual(response.status_code, 302)
        added = Organization.objects.get(name='Šalter')
        self.assertEqual(added.company_id, self.company.pk)
        self.assertEqual(added.address, 'Trg 5')
        self.assertTrue(can_operate(self.owner, added))
        self.assertFalse(can_operate(self.staff, added))

    def test_registration_opens_company_owner_then_first_location(self):
        form = RegistrationForm(data={
            'company_name': 'Pekara Jutro',
            'first_name': 'Iva',
            'last_name': 'Vlasnik',
            'username': 'iva-jutro',
            'email': 'iva@example.com',
            'phone': '064 111 2222',
            'password1': 'Sigurna-lozinka-1',
            'password2': 'Sigurna-lozinka-1',
            'location_name': 'Centar',
            'address': 'Knez Mihailova 1',
            'industry': self.home.industry_id,
        })
        self.assertTrue(form.is_valid(), form.errors)
        user = form.save()
        self.assertEqual(user.email, 'iva@example.com')
        self.assertEqual(user.phone, '064 111 2222')
        self.assertEqual(user.role, User.Role.OWNER)
        self.assertEqual(user.organization.name, 'Centar')
        self.assertEqual(user.organization.address, 'Knez Mihailova 1')
        self.assertEqual(user.organization.company.name, 'Pekara Jutro')
        membership = Membership.objects.get(user=user)
        self.assertIsNone(membership.location_id)
        self.assertEqual(membership.role, Membership.Role.OWNER)
        self.assertEqual(User.objects.filter(organization__company=user.organization.company).count(), 1)

    def test_clients_list_is_one_row_per_company(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse('platform_clients'))
        company_url = reverse('platform_client_detail', args=[self.company.pk])
        # Mobile + desktop markup each link to the same company detail.
        self.assertEqual(response.content.decode().count(f'href="{company_url}"'), 2)
        self.assertContains(response, '2 aktivnih')
        self.assertNotContains(response, 'Filijala')
        self.assertNotContains(
            response,
            reverse('platform_location_detail', args=[self.company.pk, self.home.pk]),
        )

    def test_owner_cannot_edit_or_delete_from_client_page(self):
        self.client.force_login(self.owner)
        url = reverse('platform_client_detail', args=[self.company.pk])
        self.assertEqual(self.client.post(url, {'action': 'edit_client', 'name': 'Drugo'}).status_code, 403)
        self.assertEqual(
            self.client.post(url, {'action': 'delete_client', 'confirm': 'yes'}).status_code,
            403,
        )
        location_url = reverse('platform_location_detail', args=[self.company.pk, self.home.pk])
        self.assertEqual(self.client.post(location_url, {'action': 'edit_location'}).status_code, 403)
        self.assertTrue(Organization.objects.filter(pk=self.home.pk).exists())

    def test_platform_admin_edits_client(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse('platform_client_detail', args=[self.company.pk]), {
            'action': 'edit_client',
            'name': 'Centar DOO',
            'address': 'Sedište 1',
            'zip_code': '11080',
            'city': 'Zemun',
            'pib': '123456789',
            'mb': '98765432',
        })
        self.assertEqual(response.status_code, 302)
        saved = self.client.get(response.url)
        self.assertContains(saved, 'toast')
        self.assertContains(saved, 'Podaci firme su sačuvani.')
        self.assertNotContains(saved, 'class="messages"')
        location = self.client.post(
            reverse('platform_location_detail', args=[self.company.pk, self.home.pk]),
            {
                'action': 'edit_location',
                'name': 'Centar lokal',
                'address': 'Cara Dušana 10',
                'industry': self.home.industry_id,
                'responsible_person': 'Ana Anić',
                'haccp_team': 'Ana Anić — vođa\nMarko Marković — član',
            },
        )
        self.assertEqual(location.status_code, 302)
        self.home.refresh_from_db()
        self.company.refresh_from_db()
        self.assertEqual(self.company.name, 'Centar DOO')
        self.assertEqual(self.company.address, 'Sedište 1')
        self.assertEqual(self.company.zip_code, '11080')
        self.assertEqual(self.company.city, 'Zemun')
        self.assertEqual(self.company.pib, '123456789')
        self.assertEqual(self.company.mb, '98765432')
        self.assertEqual(self.home.name, 'Centar lokal')
        self.assertEqual(self.home.address, 'Cara Dušana 10')
        self.assertEqual(self.home.responsible_person, 'Ana Anić')
        self.assertIn('Marko Marković', self.home.haccp_team)

    def test_platform_admin_delete_location_is_rejected_history_kept(self):
        spot = seed_default_cold_spots(self.home)[0]
        reading = record_temperature(self.home, self.owner, spot, '4.0')
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse('platform_location_detail', args=[self.company.pk, self.home.pk]),
            {'action': 'delete_location'},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Organization.objects.filter(pk=self.home.pk).exists())
        self.assertTrue(TemperatureReading.objects.filter(pk=reading.pk).exists())
        self.home.refresh_from_db()
        self.assertFalse(self.home.is_archived)

    def test_platform_admin_archives_one_location_and_keeps_history(self):
        from datetime import timedelta
        from django.utils import timezone
        from ops.models import TaskOccurrence
        from ops.scheduling import assign_organization_tasks, ensure_occurrences

        assign_organization_tasks(self.home)
        ensure_occurrences(self.home, today=timezone.localdate())
        TaskOccurrence.objects.filter(
            organization=self.home,
            status=TaskOccurrence.Status.OPEN,
        ).update(due_at=timezone.now() + timedelta(hours=8))
        spot = seed_default_cold_spots(self.home)[0]
        reading = record_temperature(self.home, self.owner, spot, '4.0')
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse('platform_location_detail', args=[self.company.pk, self.home.pk]),
            {
                'action': 'archive_location',
                'confirm': 'yes',
                'archive_reason': 'Zatvaranje objekta',
            },
        )
        self.assertEqual(response.status_code, 302)
        self.home.refresh_from_db()
        self.assertTrue(self.home.is_archived)
        self.assertTrue(TemperatureReading.objects.filter(pk=reading.pk).exists())
        self.assertTrue(Organization.objects.filter(pk=self.branch.pk).exists())
        self.assertTrue(User.objects.filter(pk=self.owner.pk).exists())

    def test_platform_admin_delete_client_rejected_archive_keeps_company(self):
        from datetime import timedelta
        from django.utils import timezone
        from ops.models import TaskOccurrence
        from ops.scheduling import assign_organization_tasks, ensure_occurrences

        for loc in (self.home, self.branch):
            assign_organization_tasks(loc)
            ensure_occurrences(loc, today=timezone.localdate())
            TaskOccurrence.objects.filter(
                organization=loc,
                status=TaskOccurrence.Status.OPEN,
            ).update(due_at=timezone.now() + timedelta(hours=8))
        self.client.force_login(self.admin)
        kept = self.client.post(reverse('platform_client_detail', args=[self.company.pk]), {
            'action': 'delete_client',
            'confirm': 'yes',
        })
        self.assertEqual(kept.status_code, 302)
        self.assertTrue(Company.objects.filter(pk=self.company.pk).exists())
        response = self.client.post(reverse('platform_client_detail', args=[self.company.pk]), {
            'action': 'archive_company',
            'confirm': 'yes',
            'archive_reason': 'Kraj ugovora',
        })
        self.assertEqual(response.status_code, 302)
        self.company.refresh_from_db()
        self.assertTrue(self.company.is_archived)
        self.assertTrue(Organization.objects.filter(pk=self.home.pk).exists())
        self.assertTrue(Organization.objects.filter(pk=self.branch.pk).exists())
        self.assertTrue(User.objects.filter(pk=self.owner.pk).exists())
        self.assertTrue(Organization.objects.filter(pk=self.other_company_location.pk).exists())

    def test_location_click_opens_page_until_enter(self):
        self.client.force_login(self.owner)
        self.client.get(reverse('today'), {'lokacija': self.home.pk})
        listing = self.client.get(reverse('settings_locations'))
        detail_url = reverse('settings_location_detail', args=[self.branch.pk])
        self.assertContains(listing, detail_url)
        self.assertNotContains(listing, f'?lokacija={self.branch.pk}')

        page = self.client.get(detail_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Uđi u rad')
        self.assertContains(page, 'Izmeni')
        self.assertEqual(self.client.session[ACTIVE_LOCATION_SESSION_KEY], self.home.pk)

        entered = self.client.post(detail_url, {'action': 'enter_location'})
        self.assertEqual(entered.status_code, 302)
        self.assertEqual(entered.url, reverse('today'))
        self.assertEqual(self.client.session[ACTIVE_LOCATION_SESSION_KEY], self.branch.pk)
        self.assertNotIn(WORK_MODE_SESSION_KEY, self.client.session)
        self.assertContains(self.client.get(reverse('today')), 'today-hero-org">· Filijala')

    def test_owner_edits_location_from_settings_page(self):
        self.client.force_login(self.owner)
        url = reverse('settings_location_detail', args=[self.branch.pk])
        response = self.client.post(url, {
            'action': 'edit_location',
            'name': 'Filijala istok',
            'address': 'Bulevar 4',
            'industry': self.home.industry_id,
        })
        self.assertEqual(response.status_code, 302)
        self.branch.refresh_from_db()
        self.assertEqual(self.branch.name, 'Filijala istok')
        self.assertEqual(self.branch.address, 'Bulevar 4')

    def test_owner_manages_rooms_on_location_page(self):
        from organizations.models import Room

        self.client.force_login(self.owner)
        url = reverse('settings_location_detail', args=[self.home.pk])
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Prostorije')
        self.assertContains(page, 'Dodaj prostoriju')

        created = self.client.post(url, {
            'action': 'add_room',
            'name': 'Kuhinja',
        })
        self.assertEqual(created.status_code, 302)
        room = Room.objects.get(organization=self.home, name='Kuhinja')

        renamed = self.client.post(url, {
            'action': 'edit_room',
            'room_id': room.pk,
            f'r{room.pk}-name': 'Kuhinja topla',
        })
        self.assertEqual(renamed.status_code, 302)
        room.refresh_from_db()
        self.assertEqual(room.name, 'Kuhinja topla')
        page = self.client.get(url)
        self.assertContains(page, f'data-open-modal="edit-room-{room.pk}"')
        self.assertContains(page, 'Kuhinja topla')

        deleted = self.client.post(url, {
            'action': 'delete_room',
            'room_id': room.pk,
        })
        self.assertEqual(deleted.status_code, 302)
        self.assertFalse(Room.objects.filter(pk=room.pk).exists())

    def test_staff_can_open_own_location_but_not_edit_or_switch(self):
        self.client.force_login(self.staff)
        own = reverse('settings_location_detail', args=[self.home.pk])
        page = self.client.get(own)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Uđi u rad')
        self.assertNotContains(page, 'Izmeni')
        self.assertEqual(
            self.client.get(reverse('settings_location_detail', args=[self.branch.pk])).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(own, {
                'action': 'edit_location',
                'name': 'Tuđe',
                'address': 'Nigde 1',
                'industry': self.home.industry_id,
            }).status_code,
            403,
        )
        self.home.refresh_from_db()
        self.assertEqual(self.home.name, 'Centar')

    def test_platform_admin_enters_work_mode_only_from_the_button(self):
        self.client.force_login(self.admin)
        url = reverse('platform_location_detail', args=[self.company.pk, self.home.pk])
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Uđi u rad')
        self.assertNotIn('platform_org_id', self.client.session)
        self.assertEqual(self.client.get(reverse('today')).status_code, 403)

        entered = self.client.post(url, {'action': 'enter_location'})
        self.assertEqual(entered.status_code, 302)
        self.assertEqual(entered.url, reverse('today'))
        self.assertEqual(self.client.session['platform_org_id'], self.home.pk)
        self.assertEqual(self.client.session[WORK_MODE_SESSION_KEY], self.home.pk)
        today = self.client.get(reverse('today'))
        self.assertEqual(today.status_code, 200)
        self.assertContains(today, 'Početna')
        self.assertContains(today, 'Izađi')

        left = self.client.post(reverse('leave_location_work'))
        self.assertEqual(left.status_code, 302)
        self.assertEqual(
            left.url,
            reverse('platform_client_detail', args=[self.company.pk]),
        )
        self.assertNotIn(WORK_MODE_SESSION_KEY, self.client.session)
        self.assertEqual(self.client.get(reverse('today')).status_code, 403)
