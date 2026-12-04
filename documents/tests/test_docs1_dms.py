"""DOCS-1 — centralni DMS: dodela klijentima, bez uticaja na Task Engine / checklist."""

import tempfile
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import User
from documents.dms import (
    activate_library_document,
    add_library_version,
    assign_library_to_all_clients,
    assign_library_to_client,
    create_library_document,
    ensure_dms_defaults,
)
from documents.models import (
    ClientManagedDocument,
    DocumentAuditEvent,
    DocumentLibraryCategory,
    DocumentLifecycleStatus,
    DocumentTemplate,
    DocumentVariable,
    ManagedDocument,
    OrganizationGeneralDocument,
)
from ops.models import TaskDefinition
from organizations.models import Company, Industry, Organization, OrganizationSettings

_MEDIA = tempfile.TemporaryDirectory()


def _pdf(name='dok.pdf', content=b'%PDF-1.4 test'):
    return SimpleUploadedFile(name, content, content_type='application/pdf')


def _docx(name='dok.docx'):
    # Minimalni zip/docx nije neophodan za upload validaciju po ekstenziji.
    return SimpleUploadedFile(
        name,
        b'PK\x03\x04fake-docx-content',
        content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    )


@override_settings(
    MEDIA_ROOT=Path(_MEDIA.name),
    SECURE_SSL_REDIRECT=False,
)
class Docs1DmsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        ensure_dms_defaults()
        industry = Industry.objects.create(code='dms-test', name='DMS Test')
        cls.company = Company.objects.create(name='DMS Firma')
        cls.org = Organization.objects.create(
            company=cls.company,
            name='DMS Lokacija',
            industry=industry,
            address='Ulica 1',
        )
        OrganizationSettings.objects.create(organization=cls.org)
        cls.other_company = Company.objects.create(name='Druga Firma')
        cls.other_org = Organization.objects.create(
            company=cls.other_company,
            name='Druga Lokacija',
            industry=industry,
        )
        OrganizationSettings.objects.create(organization=cls.other_org)

        cls.admin = User.objects.create_user(
            username='dms-admin',
            password='test-pass',
            role=User.Role.PLATFORM_ADMIN,
            organization=None,
        )
        cls.owner = User.objects.create_user(
            username='dms-owner',
            password='test-pass',
            role=User.Role.OWNER,
            organization=cls.org,
        )
        cls.staff = User.objects.create_user(
            username='dms-staff',
            password='test-pass',
            role=User.Role.STAFF,
            organization=cls.org,
        )
        cls.category = DocumentLibraryCategory.objects.get(code='procedure')
        cls.catalog = DocumentTemplate.objects.create(
            code='OB-DMS',
            kind=DocumentTemplate.Kind.OB,
            title='Katalog obrazac',
            source_filename='x.docx',
            is_fixed=True,
            sort_order=99,
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def test_hub_tabs_and_platform_only_access(self):
        url = reverse('platform_documents')
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Centralna biblioteka')
        self.assertContains(page, 'Dokumentacija klijenata')
        self.assertContains(page, 'Promenljiva polja')
        self.assertContains(page, 'Istorija izmena')
        self.assertContains(page, 'vidi se klijentu na Opšti dokumenti')

        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_builtin_variables_seeded(self):
        keys = set(DocumentVariable.objects.values_list('key', flat=True))
        for expected in (
            'company_name', 'company_address', 'pib', 'mb',
            'location_name', 'location_address', 'responsible_person',
            'haccp_team', 'application_date',
        ):
            self.assertIn(expected, keys)
        var = DocumentVariable.objects.get(key='pib')
        self.assertEqual(var.binding.get('docproperty'), 'PIB')
        self.assertEqual(var.binding.get('placeholder'), '{{pib}}')

    def test_library_upload_version_activate_and_protected_download(self):
        create_url = reverse('platform_documents')
        response = self.client.post(create_url + '?tab=library', {
            'action': 'create_library',
            'code': 'PR-DMS-1',
            'title': 'Procedura čišćenja',
            'category': self.category.pk,
            'description': 'Opis',
            'note': '',
            'file': _pdf('proc-v1.pdf'),
        })
        self.assertEqual(response.status_code, 302)
        doc = ManagedDocument.objects.get(code='PR-DMS-1')
        self.assertEqual(doc.status, ManagedDocument.TemplateStatus.DRAFT)
        self.assertEqual(doc.versions.count(), 1)
        self.assertEqual(doc.current_version.status, DocumentLifecycleStatus.DRAFT)

        detail = reverse('platform_library_detail', args=[doc.pk])
        v2 = self.client.post(detail, {
            'action': 'add_version',
            'file': _docx('proc-v2.docx'),
            'change_note': 'Ispravka',
            'make_current': False,
        })
        self.assertEqual(v2.status_code, 302)
        self.assertEqual(doc.versions.count(), 2)
        new_ver = doc.versions.order_by('-version_number').first()
        self.assertEqual(new_ver.status, DocumentLifecycleStatus.DRAFT)

        approve = self.client.post(detail, {
            'action': 'approve_version',
            'version_id': new_ver.pk,
        })
        self.assertEqual(approve.status_code, 302)
        doc.refresh_from_db()
        self.assertEqual(doc.current_version_id, new_ver.pk)
        self.assertEqual(doc.current_version.status, DocumentLifecycleStatus.CURRENT)
        self.assertEqual(doc.status, ManagedDocument.TemplateStatus.ACTIVE)

        download = self.client.get(
            reverse('platform_library_download', args=[doc.pk, new_ver.pk])
        )
        self.assertEqual(download.status_code, 200)
        self.assertIn('attachment', download.get('Content-Disposition', ''))

        # Ne-admin ne sme da preuzme.
        self.client.force_login(self.staff)
        self.assertEqual(
            self.client.get(
                reverse('platform_library_download', args=[doc.pk, new_ver.pk])
            ).status_code,
            403,
        )

    def test_assign_to_client_is_independent_snapshot(self):
        doc = create_library_document(
            self.admin,
            code='UP-DMS-1',
            title='Uputstvo',
            category=self.category,
            uploaded_file=_pdf('up-v1.pdf'),
        )
        activate_library_document(self.admin, doc)
        client_doc = assign_library_to_client(
            self.admin,
            company=self.company,
            library_doc=doc,
            organization=self.org,
            activate=True,
        )
        self.assertTrue(client_doc.is_active)
        self.assertEqual(client_doc.source_document_id, doc.pk)
        self.assertEqual(client_doc.company_id, self.company.pk)
        self.assertEqual(client_doc.organization_id, self.org.pk)
        old_name = client_doc.current_version.file.name

        # Nova verzija biblioteke ne menja klijentski fajl.
        add_library_version(
            self.admin,
            doc,
            _pdf('up-v2.pdf'),
            change_note='nova',
            make_current=True,
        )
        client_doc.refresh_from_db()
        self.assertEqual(client_doc.current_version.file.name, old_name)
        self.assertNotEqual(
            doc.current_version.file.name,
            client_doc.current_version.file.name,
        )

        # Nije u klijentskim opštim dokumentima.
        self.assertFalse(
            OrganizationGeneralDocument.objects.filter(organization=self.org).exists()
        )

    def test_active_client_docs_visible_on_general_page(self):
        doc = create_library_document(
            self.admin,
            code='OB-DMS-X',
            title='Obrazac X',
            category=self.category,
            uploaded_file=_pdf('ob.pdf'),
        )
        activate_library_document(self.admin, doc)
        client_doc = assign_library_to_client(
            self.admin,
            company=self.company,
            library_doc=doc,
            activate=True,
        )
        self.client.force_login(self.staff)
        page = self.client.get(reverse('general_documents'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Dokumenti iz sistema')
        self.assertContains(page, 'Obrazac X')
        self.assertContains(page, 'OB-DMS-X')
        download = self.client.get(
            reverse('managed_document_download', args=[client_doc.pk])
        )
        self.assertEqual(download.status_code, 200)
        self.assertIn('attachment', download.get('Content-Disposition', ''))

        # Neaktivan = sakriven.
        client_doc.is_active = False
        client_doc.save(update_fields=['is_active'])
        hidden = self.client.get(reverse('general_documents'))
        self.assertNotContains(hidden, 'Obrazac X')
        client_doc.is_active = True
        client_doc.save(update_fields=['is_active'])

        # Drugi tenant ne vidi tuđi dokument (čak i ako je aktivan).
        other_staff = User.objects.create_user(
            username='dms-other-staff',
            password='test-pass',
            role=User.Role.STAFF,
            organization=self.other_org,
        )
        self.client.force_login(other_staff)
        other_page = self.client.get(reverse('general_documents'))
        self.assertEqual(other_page.status_code, 200)
        self.assertNotContains(other_page, 'Obrazac X')
        self.assertEqual(
            self.client.get(
                reverse('managed_document_download', args=[client_doc.pk])
            ).status_code,
            404,
        )

    def test_assign_library_to_all_clients(self):
        doc = create_library_document(
            self.admin,
            code='PR-ALL',
            title='Za sve firme',
            category=self.category,
            uploaded_file=_pdf('all.pdf'),
        )
        activate_library_document(self.admin, doc)
        detail = reverse('platform_library_detail', args=[doc.pk])
        page = self.client.get(detail)
        self.assertContains(page, 'Dodeli svim klijentima')

        response = self.client.post(detail, {
            'action': 'assign_all_clients',
            'activate': 'on',
        })
        self.assertEqual(response.status_code, 302)
        for company in (self.company, self.other_company):
            copy = ClientManagedDocument.objects.get(
                company=company,
                source_document=doc,
                organization__isnull=True,
            )
            self.assertTrue(copy.is_active)

        # Idempotentno — drugi poziv ne duplira.
        self.client.post(detail, {
            'action': 'assign_all_clients',
            'activate': 'on',
        })
        self.assertEqual(
            ClientManagedDocument.objects.filter(source_document=doc).count(),
            2,
        )

        created, skipped = assign_library_to_all_clients(
            self.admin, doc, activate=True,
        )
        self.assertEqual(created, [])
        self.assertEqual(len(skipped), 2)

        # Custom Opšti dokumenti ostaju netaknuti.
        self.assertFalse(
            OrganizationGeneralDocument.objects.filter(organization=self.org).exists()
        )

    def test_company_detail_documentation_section(self):
        doc = create_library_document(
            self.admin,
            code='PR-CO',
            title='Procedura firme',
            category=self.category,
            uploaded_file=_pdf('co.pdf'),
        )
        activate_library_document(self.admin, doc)
        detail = reverse('platform_client_detail', args=[self.company.pk])
        page = self.client.get(detail)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Dokumentacija')
        self.assertContains(page, 'Iz biblioteke')

        assign = self.client.post(detail, {
            'action': 'assign_from_library',
            'library_document': doc.pk,
            'organization': '',
            'activate': 'on',
        })
        self.assertEqual(assign.status_code, 302)
        self.assertEqual(
            ClientManagedDocument.objects.filter(company=self.company).count(),
            1,
        )
        refreshed = self.client.get(detail)
        self.assertContains(refreshed, 'Procedura firme')
        client_doc = ClientManagedDocument.objects.get(company=self.company)
        self.assertContains(
            refreshed,
            reverse('platform_client_document_detail', args=[client_doc.pk]),
        )

        # Tenant izolacija — drugi klijent nema ovaj klijentski zapis
        # (šablon i dalje može biti u globalnom „Iz biblioteke“ select-u).
        self.assertFalse(
            ClientManagedDocument.objects.filter(company=self.other_company).exists()
        )
        other = self.client.get(reverse('platform_client_detail', args=[self.other_company.pk]))
        self.assertNotContains(
            other,
            reverse('platform_client_document_detail', args=[client_doc.pk]),
        )

    def test_client_only_document_and_audit_trail(self):
        detail = reverse('platform_client_detail', args=[self.company.pk])
        response = self.client.post(detail, {
            'action': 'create_client_document',
            'title': 'Interni ugovor',
            'code': 'INT-1',
            'category': self.category.pk,
            'organization': '',
            'description': '',
            'file': _docx('ugovor.docx'),
        })
        self.assertEqual(response.status_code, 302)
        doc = ClientManagedDocument.objects.get(company=self.company, title='Interni ugovor')
        self.assertFalse(doc.is_active)
        self.assertIsNone(doc.source_document_id)
        self.assertTrue(
            DocumentAuditEvent.objects.filter(
                action=DocumentAuditEvent.Action.CLIENT_CREATE,
                entity_id=doc.pk,
            ).exists()
        )
        history = self.client.get(reverse('platform_documents') + '?tab=history')
        self.assertContains(history, 'Kreiran klijentski dokument')

    def test_does_not_touch_task_document_assignments(self):
        before = list(
            TaskDefinition.objects.filter(document__isnull=False)
            .values_list('id', 'document_id')
        )
        doc = create_library_document(
            self.admin,
            code='PR-TASK',
            title='Ne diraj taskove',
            category=self.category,
            uploaded_file=_pdf('t.pdf'),
        )
        activate_library_document(self.admin, doc)
        assign_library_to_client(
            self.admin,
            company=self.company,
            library_doc=doc,
            activate=True,
        )
        after = list(
            TaskDefinition.objects.filter(document__isnull=False)
            .values_list('id', 'document_id')
        )
        self.assertEqual(before, after)
        # Katalog DocumentTemplate ostaje netaknut.
        self.assertTrue(DocumentTemplate.objects.filter(code='OB-DMS').exists())

    def test_upload_rejects_disallowed_extension(self):
        response = self.client.post(reverse('platform_documents') + '?tab=library', {
            'action': 'create_library',
            'code': 'BAD-1',
            'title': 'Loš fajl',
            'category': self.category.pk,
            'description': '',
            'note': '',
            'file': SimpleUploadedFile('x.exe', b'MZ', content_type='application/octet-stream'),
        })
        self.assertEqual(response.status_code, 302)
        self.assertFalse(ManagedDocument.objects.filter(code='BAD-1').exists())

    def test_delete_library_keeps_or_cascades_client_copies(self):
        doc = create_library_document(
            self.admin,
            code='PR-DEL',
            title='Za brisanje',
            category=self.category,
            uploaded_file=_pdf('del.pdf'),
        )
        activate_library_document(self.admin, doc)
        client_doc = assign_library_to_client(
            self.admin,
            company=self.company,
            library_doc=doc,
            activate=True,
        )
        detail = reverse('platform_library_detail', args=[doc.pk])
        page = self.client.get(detail)
        self.assertContains(page, 'Obriši šablon')

        # Bez potvrde — blokada (re-render sa greškom).
        blocked = self.client.post(detail, {'action': 'delete_library'})
        self.assertEqual(blocked.status_code, 200)
        self.assertTrue(ManagedDocument.objects.filter(pk=doc.pk).exists())

        # Sa kopijama, bez keep/cascade — blokada.
        blocked2 = self.client.post(detail, {
            'action': 'delete_library',
            'confirm_delete': 'on',
        })
        self.assertEqual(blocked2.status_code, 200)
        self.assertTrue(ManagedDocument.objects.filter(pk=doc.pk).exists())

        # Ostavi klijentske kopije (odveži).
        kept = self.client.post(detail, {
            'action': 'delete_library',
            'confirm_delete': 'on',
            'keep_client_copies': 'on',
        })
        self.assertEqual(kept.status_code, 302)
        self.assertFalse(ManagedDocument.objects.filter(pk=doc.pk).exists())
        client_doc.refresh_from_db()
        self.assertIsNone(client_doc.source_document_id)
        self.assertTrue(client_doc.is_active)

        # Cascade putanja.
        doc2 = create_library_document(
            self.admin,
            code='PR-DEL2',
            title='Cascade',
            category=self.category,
            uploaded_file=_pdf('del2.pdf'),
        )
        activate_library_document(self.admin, doc2)
        copy2 = assign_library_to_client(
            self.admin,
            company=self.company,
            library_doc=doc2,
            activate=True,
        )
        cascaded = self.client.post(
            reverse('platform_library_detail', args=[doc2.pk]),
            {
                'action': 'delete_library',
                'confirm_delete': 'on',
                'cascade_client_copies': 'on',
            },
        )
        self.assertEqual(cascaded.status_code, 302)
        self.assertFalse(ManagedDocument.objects.filter(pk=doc2.pk).exists())
        self.assertFalse(ClientManagedDocument.objects.filter(pk=copy2.pk).exists())
        self.assertTrue(
            DocumentAuditEvent.objects.filter(
                action=DocumentAuditEvent.Action.LIBRARY_DELETE,
            ).exists()
        )

        # Bez kopija — dovoljna potvrda.
        doc3 = create_library_document(
            self.admin,
            code='PR-DEL3',
            title='Bez kopija',
            category=self.category,
            uploaded_file=_pdf('del3.pdf'),
        )
        ok = self.client.post(
            reverse('platform_library_detail', args=[doc3.pk]),
            {'action': 'delete_library', 'confirm_delete': 'on'},
        )
        self.assertEqual(ok.status_code, 302)
        self.assertFalse(ManagedDocument.objects.filter(pk=doc3.pk).exists())

    def test_edit_assigned_client_document_metadata_and_version(self):
        lib = create_library_document(
            self.admin,
            code='UP-EDIT',
            title='Uputstvo izvor',
            category=self.category,
            uploaded_file=_pdf('src.pdf'),
        )
        activate_library_document(self.admin, lib)
        client_doc = assign_library_to_client(
            self.admin,
            company=self.company,
            library_doc=lib,
            organization=self.org,
            activate=True,
        )
        detail = reverse('platform_client_document_detail', args=[client_doc.pk])
        page = self.client.get(detail)
        self.assertContains(page, 'Metapodaci')
        self.assertContains(page, 'Zameni fajl')

        meta = self.client.post(detail, {
            'action': 'update_meta',
            'title': 'Uputstvo izmenjeno',
            'code': 'UP-EDIT-C',
            'category': self.category.pk,
            'organization': self.org.pk,
            'description': 'Prilagođeno klijentu',
        })
        self.assertEqual(meta.status_code, 302)
        client_doc.refresh_from_db()
        self.assertEqual(client_doc.title, 'Uputstvo izmenjeno')
        self.assertEqual(client_doc.code, 'UP-EDIT-C')
        self.assertEqual(client_doc.description, 'Prilagođeno klijentu')
        self.assertEqual(client_doc.source_document_id, lib.pk)
        self.assertTrue(
            DocumentAuditEvent.objects.filter(
                action=DocumentAuditEvent.Action.CLIENT_UPDATE,
                entity_id=client_doc.pk,
            ).exists()
        )

        old_version_id = client_doc.current_version_id
        ver = self.client.post(detail, {
            'action': 'add_version',
            'file': _docx('nova.docx'),
            'change_note': 'Zamena za klijenta',
            'make_current': 'on',
        })
        self.assertEqual(ver.status_code, 302)
        client_doc.refresh_from_db()
        self.assertNotEqual(client_doc.current_version_id, old_version_id)
        self.assertEqual(client_doc.versions.count(), 2)
        self.assertEqual(
            client_doc.current_version.status,
            DocumentLifecycleStatus.CURRENT,
        )
        # Centralni šablon nepromenjen.
        lib.refresh_from_db()
        self.assertEqual(lib.versions.count(), 1)
