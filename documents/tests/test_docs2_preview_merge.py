"""DOCS-2 — resolve promenljivih + DOCX merge + preview sa podacima."""

import io
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from docx import Document

from accounts.models import User
from documents.dms import (
    activate_library_document,
    assign_library_to_client,
    create_library_document,
    ensure_dms_defaults,
)
from documents.merge import (
    merge_docx,
    resolve_document_variables,
)
from documents.models import (
    DocumentLibraryCategory,
    DocumentVariable,
    DocumentVariableOverride,
    ManagedDocument,
)
from organizations.models import Company, Industry, Organization, OrganizationSettings

_MEDIA = tempfile.TemporaryDirectory()
W_NS = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}


def _make_docx_bytes(paragraphs=None, placeholders=None):
    doc = Document()
    for text in paragraphs or []:
        doc.add_paragraph(text)
    if placeholders:
        for token in placeholders:
            doc.add_paragraph(f'Sablon polje: {token}')
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _docx_upload(name='sablon.docx', paragraphs=None, placeholders=None):
    payload = _make_docx_bytes(paragraphs=paragraphs, placeholders=placeholders)
    return SimpleUploadedFile(
        name,
        payload,
        content_type=(
            'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
        ),
    )


def _docx_xml_texts(content: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        xml = zf.read('word/document.xml')
    root = ET.fromstring(xml)
    return ' '.join(node.text or '' for node in root.findall('.//w:t', W_NS))


@override_settings(
    MEDIA_ROOT=Path(_MEDIA.name),
    SECURE_SSL_REDIRECT=False,
)
class Docs2PreviewMergeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        ensure_dms_defaults()
        industry = Industry.objects.create(code='docs2-test', name='DOCS2 Test')
        cls.company = Company.objects.create(name='Firma Merge')
        cls.org = Organization.objects.create(
            company=cls.company,
            name='Lokacija Merge',
            industry=industry,
            address='Bulevar 9',
        )
        OrganizationSettings.objects.create(organization=cls.org)
        cls.other = Company.objects.create(name='Druga Merge')
        cls.admin = User.objects.create_user(
            username='docs2-admin',
            password='test-pass',
            role=User.Role.PLATFORM_ADMIN,
            organization=None,
        )
        cls.owner = User.objects.create_user(
            username='docs2-owner',
            password='test-pass',
            role=User.Role.OWNER,
            organization=cls.org,
        )
        cls.category = DocumentLibraryCategory.objects.get(code='procedure')

    def setUp(self):
        self.client.force_login(self.admin)

    def test_resolve_uses_path_and_override_not_hardcoded_keys(self):
        DocumentVariable.objects.create(
            key='custom_greeting',
            label='Pozdrav',
            source_kind=DocumentVariable.SourceKind.CUSTOM,
            value_kind=DocumentVariable.ValueKind.TEXT,
            binding={'path': 'company.name', 'placeholder': '{{custom_greeting}}'},
            sort_order=900,
            is_active=True,
        )
        values = {
            item.key: item
            for item in resolve_document_variables(
                company=self.company,
                organization=self.org,
            )
        }
        self.assertEqual(values['company_name'].text, 'Firma Merge')
        self.assertEqual(values['location_name'].text, 'Lokacija Merge')
        self.assertEqual(values['location_address'].text, 'Bulevar 9')
        self.assertEqual(values['custom_greeting'].text, 'Firma Merge')
        # PIB/MB bez unosa — prazan string sa path-a; ne ruši resolve.
        self.assertEqual(values['pib'].text, '')
        self.assertIn(values['pib'].source, {'empty', 'path'})

        DocumentVariableOverride.objects.create(
            variable=DocumentVariable.objects.get(key='pib'),
            company=self.company,
            value='123456789',
        )
        values = {
            item.key: item
            for item in resolve_document_variables(
                company=self.company,
                organization=self.org,
            )
        }
        self.assertEqual(values['pib'].text, '123456789')
        self.assertEqual(values['pib'].source, 'override')

    def test_merge_docx_replaces_placeholders(self):
        raw = _make_docx_bytes(placeholders=['{{company_name}}', '{{location_address}}'])
        result = merge_docx(
            io.BytesIO(raw),
            company=self.company,
            organization=self.org,
        )
        text = _docx_xml_texts(result.content)
        self.assertIn('Firma Merge', text)
        self.assertIn('Bulevar 9', text)
        self.assertNotIn('{{company_name}}', text)
        self.assertNotIn('{{location_address}}', text)

    def test_library_filled_preview_html_and_docx_download(self):
        doc = create_library_document(
            self.admin,
            code='PR-MERGE-1',
            title='Procedura merge',
            category=self.category,
            uploaded_file=_docx_upload(
                placeholders=['{{company_name}}', '{{location_name}}'],
            ),
        )
        activate_library_document(self.admin, doc)
        version = doc.current_version
        DocumentVariableOverride.objects.create(
            variable=DocumentVariable.objects.get(key='company_name'),
            company=self.company,
            library_document=doc,
            value='Override Firma',
        )

        detail = self.client.get(reverse('platform_library_detail', args=[doc.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, 'Pregled sa podacima')

        preview = self.client.get(
            reverse('platform_library_preview_filled', args=[doc.pk, version.pk]),
            {'company_id': self.company.pk, 'organization_id': self.org.pk},
        )
        self.assertEqual(preview.status_code, 200)
        self.assertIn(
            'wordprocessingml.document',
            preview['Content-Type'],
        )
        self.assertIn('inline', preview['Content-Disposition'])
        preview_bytes = (
            b''.join(preview.streaming_content)
            if hasattr(preview, 'streaming_content')
            else preview.content
        )
        text = _docx_xml_texts(preview_bytes)
        self.assertIn('Override Firma', text)
        self.assertIn('Lokacija Merge', text)
        self.assertNotIn('{{company_name}}', text)

        missing = self.client.get(
            reverse('platform_library_preview_filled', args=[doc.pk, version.pk]),
        )
        self.assertEqual(missing.status_code, 400)

        download = self.client.get(
            reverse('platform_library_preview_filled', args=[doc.pk, version.pk]),
            {
                'company_id': self.company.pk,
                'organization_id': self.org.pk,
                'as': 'download',
            },
        )
        self.assertEqual(download.status_code, 200)
        self.assertIn('attachment', download['Content-Disposition'])
        text = _docx_xml_texts(b''.join(download.streaming_content)
                               if hasattr(download, 'streaming_content')
                               else download.content)
        self.assertIn('Override Firma', text)
        self.assertNotIn('{{company_name}}', text)

        html = self.client.get(
            reverse('platform_library_preview_filled', args=[doc.pk, version.pk]),
            {
                'company_id': self.company.pk,
                'organization_id': self.org.pk,
                'as': 'html',
            },
        )
        self.assertEqual(html.status_code, 200)
        self.assertIn('text/html', html['Content-Type'])
        self.assertContains(html, 'class="page doc-body"')
        self.assertContains(html, 'Override Firma')

    def test_pdf_filled_preview_explains_no_merge(self):
        pdf = SimpleUploadedFile('x.pdf', b'%PDF-1.4 test', content_type='application/pdf')
        doc = create_library_document(
            self.admin,
            code='PR-MERGE-PDF',
            title='PDF sablon',
            category=self.category,
            uploaded_file=pdf,
        )
        activate_library_document(self.admin, doc)
        version = doc.current_version
        page = self.client.get(
            reverse('platform_library_preview_filled', args=[doc.pk, version.pk]),
            {'company_id': self.company.pk},
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'PDF nema merge')
        self.assertContains(page, 'class="page doc-body"')

    def test_client_doc_filled_preview_and_tenant_merge(self):
        doc = create_library_document(
            self.admin,
            code='UP-MERGE-1',
            title='Uputstvo merge',
            category=self.category,
            uploaded_file=_docx_upload(placeholders=['{{company_name}}']),
        )
        activate_library_document(self.admin, doc)
        client_doc = assign_library_to_client(
            self.admin,
            company=self.company,
            library_doc=doc,
            organization=self.org,
            activate=True,
        )
        version = client_doc.current_version

        admin_preview = self.client.get(
            reverse('platform_client_doc_preview_filled', args=[client_doc.pk, version.pk]),
        )
        self.assertEqual(admin_preview.status_code, 200)
        self.assertIn('wordprocessingml.document', admin_preview['Content-Type'])
        admin_bytes = (
            b''.join(admin_preview.streaming_content)
            if hasattr(admin_preview, 'streaming_content')
            else admin_preview.content
        )
        self.assertIn('Firma Merge', _docx_xml_texts(admin_bytes))

        self.client.force_login(self.owner)
        tenant_preview = self.client.get(
            reverse('managed_document_preview', args=[client_doc.pk]),
        )
        self.assertEqual(tenant_preview.status_code, 200)
        self.assertIn('wordprocessingml.document', tenant_preview['Content-Type'])
        tenant_bytes = (
            b''.join(tenant_preview.streaming_content)
            if hasattr(tenant_preview, 'streaming_content')
            else tenant_preview.content
        )
        self.assertIn('Firma Merge', _docx_xml_texts(tenant_bytes))

        # Ne-admin ne sme admin filled endpoint.
        self.assertEqual(
            self.client.get(
                reverse(
                    'platform_client_doc_preview_filled',
                    args=[client_doc.pk, version.pk],
                )
            ).status_code,
            403,
        )

    def test_raw_preview_serves_real_docx_file(self):
        doc = create_library_document(
            self.admin,
            code='PR-RAW-1',
            title='Raw',
            category=self.category,
            uploaded_file=_docx_upload(placeholders=['{{company_name}}']),
        )
        version = doc.current_version
        page = self.client.get(
            reverse('platform_library_preview', args=[doc.pk, version.pk]),
        )
        self.assertEqual(page.status_code, 200)
        self.assertIn('wordprocessingml.document', page['Content-Type'])
        payload = (
            b''.join(page.streaming_content)
            if hasattr(page, 'streaming_content')
            else page.content
        )
        self.assertIn('{{company_name}}', _docx_xml_texts(payload))

        html = self.client.get(
            reverse('platform_library_preview', args=[doc.pk, version.pk]),
            {'as': 'html'},
        )
        self.assertEqual(html.status_code, 200)
        self.assertIn('text/html', html['Content-Type'])
        self.assertContains(html, 'class="page doc-body"')
        self.assertContains(html, '{{company_name}}')
