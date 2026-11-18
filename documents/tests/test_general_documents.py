import tempfile
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import User
from documents.general import FIXED_SLOT_TOTAL, general_slot_board
from documents.models import OrganizationGeneralDocument
from documents.views import library_counts
from organizations.models import Industry, Organization, OrganizationSettings

_MEDIA = tempfile.TemporaryDirectory()


@override_settings(MEDIA_ROOT=Path(_MEDIA.name))
class GeneralDocumentsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        industry = Industry.objects.create(code='test-pekara', name='Pekara')
        cls.org_a = Organization.objects.create(name='Alfa', industry=industry)
        cls.org_b = Organization.objects.create(name='Beta', industry=industry)
        OrganizationSettings.objects.create(organization=cls.org_a)
        OrganizationSettings.objects.create(organization=cls.org_b)
        cls.staff_a = User.objects.create_user(
            username='staff-a-og',
            password='test-pass',
            organization=cls.org_a,
            role=User.Role.STAFF,
        )
        cls.staff_b = User.objects.create_user(
            username='staff-b-og',
            password='test-pass',
            organization=cls.org_b,
            role=User.Role.STAFF,
        )

    def setUp(self):
        self.client.force_login(self.staff_a)

    def _pdf(self, name='dok.pdf', content=b'%PDF-1.4 test'):
        return SimpleUploadedFile(name, content, content_type='application/pdf')

    def test_hub_card_is_first_and_shows_empty_count(self):
        response = self.client.get(reverse('dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Opšti dokumenti')
        self.assertContains(response, '0/5 obaveznih')
        cards = library_counts(organization=self.org_a)
        self.assertEqual(cards[0]['code'], 'OG')
        self.assertEqual(cards[0]['url_name'], 'general_documents')

    def test_empty_page_shows_reserved_slots(self):
        response = self.client.get(reverse('general_documents'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Rešenje APR')
        self.assertContains(response, 'Potvrda o upisu subjekta u CR')
        self.assertContains(response, 'Potvrda o upisu objekta u CR')
        self.assertContains(response, 'Potvrda o izvršenim DDD merama')
        self.assertContains(response, 'Izveštaji o laboratorijskom ispitivanju')
        self.assertContains(response, 'Dodaj fajl')
        self.assertContains(response, 'Dodaj drugi dokument')
        board = general_slot_board(self.org_a)
        self.assertEqual(board['filled'], 0)
        self.assertEqual(board['total'], FIXED_SLOT_TOTAL)
        self.assertEqual(len(board['slots']), FIXED_SLOT_TOTAL)

    def test_upload_replace_and_download_fixed_slot(self):
        url = reverse('general_documents')
        upload = self.client.post(url, {
            'action': 'upload',
            'slot': OrganizationGeneralDocument.Slot.APR,
            'file': self._pdf('apr-v1.pdf'),
        })
        self.assertEqual(upload.status_code, 302)
        doc = OrganizationGeneralDocument.objects.get(
            organization=self.org_a,
            slot=OrganizationGeneralDocument.Slot.APR,
        )
        self.assertEqual(doc.title, 'Rešenje APR')
        self.assertEqual(doc.original_name, 'apr-v1.pdf')

        page = self.client.get(url)
        self.assertContains(page, '1/5 obaveznih')
        self.assertContains(page, 'apr-v1.pdf')

        replace = self.client.post(url, {
            'action': 'replace',
            'document_id': doc.pk,
            'file': self._pdf('apr-v2.pdf'),
        })
        self.assertEqual(replace.status_code, 302)
        self.assertEqual(
            OrganizationGeneralDocument.objects.filter(
                organization=self.org_a,
                slot=OrganizationGeneralDocument.Slot.APR,
            ).count(),
            1,
        )
        doc.refresh_from_db()
        self.assertEqual(doc.original_name, 'apr-v2.pdf')

        page = self.client.get(url)
        self.assertContains(page, reverse('general_document_preview', args=[doc.pk]))
        self.assertContains(page, 'general-file-open')
        self.assertContains(page, 'general-icon-actions')
        self.assertContains(page, 'general-preview-dialog')

        preview = self.client.get(reverse('general_document_preview', args=[doc.pk]))
        self.assertEqual(preview.status_code, 200)
        self.assertNotIn('attachment', (preview.get('Content-Disposition') or '').lower())

        download = self.client.get(reverse('general_document_download', args=[doc.pk]))
        self.assertEqual(download.status_code, 200)
        self.assertIn('apr-v2.pdf', download.get('Content-Disposition', ''))

    def test_custom_document_requires_title(self):
        url = reverse('general_documents')
        bad = self.client.post(url, {
            'action': 'add_custom',
            'title': '',
            'file': self._pdf('extra.pdf'),
        })
        self.assertEqual(bad.status_code, 200)
        self.assertEqual(
            OrganizationGeneralDocument.objects.filter(
                organization=self.org_a,
                slot=OrganizationGeneralDocument.Slot.CUSTOM,
            ).count(),
            0,
        )

        ok = self.client.post(url, {
            'action': 'add_custom',
            'title': 'Ugovor o zakupu',
            'file': self._pdf('ugovor.pdf'),
        })
        self.assertEqual(ok.status_code, 302)
        custom = OrganizationGeneralDocument.objects.get(
            organization=self.org_a,
            slot=OrganizationGeneralDocument.Slot.CUSTOM,
        )
        self.assertEqual(custom.title, 'Ugovor o zakupu')
        page = self.client.get(url)
        self.assertContains(page, 'Ugovor o zakupu')
        # custom does not count toward required 5
        self.assertContains(page, '0/5 obaveznih')

    def test_office_doc_preview_returns_html(self):
        payload = (
            b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1' + b'\x00' * 100
            + 'IZJAVA POSETIOCA'.encode('utf-16le')
            + b'\x00' * 40
            + 'Higijena objekta test tekst'.encode('utf-16le')
        )
        doc = OrganizationGeneralDocument.objects.create(
            organization=self.org_a,
            slot=OrganizationGeneralDocument.Slot.APR,
            title='Rešenje APR',
            file=SimpleUploadedFile('izjava.doc', payload, content_type='application/msword'),
            uploaded_by=self.staff_a,
            original_name='izjava.doc',
        )
        preview = self.client.get(reverse('general_document_preview', args=[doc.pk]))
        self.assertEqual(preview.status_code, 200)
        self.assertIn('text/html', preview['Content-Type'])
        self.assertContains(preview, 'IZJAVA POSETIOCA')

    def test_tenant_isolation_blocks_foreign_download_and_delete(self):
        doc = OrganizationGeneralDocument.objects.create(
            organization=self.org_a,
            slot=OrganizationGeneralDocument.Slot.DDD,
            title='Potvrda o izvršenim DDD merama',
            file=self._pdf('ddd.pdf'),
            uploaded_by=self.staff_a,
            original_name='ddd.pdf',
        )
        self.client.force_login(self.staff_b)
        download = self.client.get(reverse('general_document_download', args=[doc.pk]))
        self.assertEqual(download.status_code, 404)
        delete = self.client.post(reverse('general_documents'), {
            'action': 'delete',
            'document_id': doc.pk,
        })
        self.assertEqual(delete.status_code, 404)
        self.assertTrue(
            OrganizationGeneralDocument.objects.filter(pk=doc.pk).exists()
        )
