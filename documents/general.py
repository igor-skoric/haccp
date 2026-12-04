"""Opšti dokumenti po objektu — fiksni slotovi i opcioni custom fajlovi."""

import os
import re
from html import escape
from pathlib import Path

from django.core.exceptions import ValidationError

from .models import OrganizationGeneralDocument


_IMAGE_EXTS = frozenset({'jpg', 'jpeg', 'png', 'gif', 'webp'})
_PDF_EXTS = frozenset({'pdf'})
_OFFICE_EXTS = frozenset({'doc', 'docx'})
_DOC_CHAR_RE = re.compile(
    r"[0-9A-Za-zÀ-ÖØ-öø-ÿĐđŠšČčĆćŽž .,;:!?()\-\/\"'„”“–—\n]+"
)


def _file_extension(*names):
    for name in names:
        text = (name or '').strip().lower()
        if not text:
            continue
        ext = os.path.splitext(text)[1].lstrip('.')
        if ext:
            return ext
    return ''


def document_extension(document):
    return _file_extension(
        getattr(document, 'original_name', ''),
        getattr(getattr(document, 'file', None), 'name', ''),
    )


def document_preview_kind(document):
    """Vrati image|pdf|office|file za UI preview."""
    ext = document_extension(document)
    if ext in _IMAGE_EXTS:
        return 'image'
    if ext in _PDF_EXTS:
        return 'pdf'
    if ext in _OFFICE_EXTS:
        return 'office'
    return 'file'


def annotate_preview(document):
    if document is None:
        return None
    document.preview_kind = document_preview_kind(document)
    document.preview_ext = document_extension(document).upper() or 'FILE'
    return document


def build_office_preview_html(document, *, banner: str = ''):
    """HTML telo za pregled DOC/DOCX u modalu."""
    ext = document_extension(document)
    path = Path(document.file.path)
    if ext == 'docx':
        body = _docx_to_html(path)
    elif ext == 'doc':
        body = _legacy_doc_to_html(path)
    else:
        body = '<p>Pregled nije dostupan.</p>'
    title = escape(document.title or 'Dokument')
    name = escape(document.original_name or path.name)
    return _wrap_office_preview_html(title=title, name=name, body=body, banner=banner)


def build_docx_bytes_preview_html(content: bytes, *, title: str, name: str, banner: str = ''):
    """HTML pregled iz već merge-ovanog DOCX sadržaja (mammoth)."""
    body = _docx_bytes_to_html(content)
    return _wrap_office_preview_html(
        title=escape(title or 'Dokument'),
        name=escape(name or 'dokument.docx'),
        body=body,
        banner=banner,
    )


def _wrap_office_preview_html(*, title: str, name: str, body: str, banner: str = ''):
    banner_html = ''
    if banner:
        banner_html = (
            f'<p class="banner">{escape(banner)}</p>'
        )
    return (
        '<!doctype html><html lang="sr"><head><meta charset="utf-8">'
        f'<title>{title}</title>'
        '<style>'
        'body{margin:0;padding:1.1rem 1.25rem;font:15px/1.5 system-ui,sans-serif;'
        'color:#17212b;background:#fff}'
        'h1{font-size:1.05rem;margin:0 0 .35rem}'
        '.meta{color:#667787;font:12px/1.4 ui-monospace,monospace;margin:0 0 1rem}'
        '.banner{background:#eef6f1;border:1px solid #c5ddd0;color:#1f4d38;'
        'padding:.55rem .75rem;margin:0 0 1rem;font-size:.9rem}'
        'p{margin:0 0 .7rem;white-space:pre-wrap}'
        '</style></head><body>'
        f'<h1>{title}</h1><p class="meta">{name}</p>{banner_html}{body}</body></html>'
    )


def _docx_to_html(path):
    with path.open('rb') as handle:
        return _docx_bytes_to_html(handle.read())


def _docx_bytes_to_html(content: bytes):
    import io

    import mammoth

    result = mammoth.convert_to_html(io.BytesIO(content))
    html = (result.value or '').strip()
    return html or '<p>Dokument je prazan.</p>'


def _legacy_doc_to_html(path):
    raw = path.read_bytes()
    decoded = raw.decode('utf-16le', errors='ignore')
    chunks = []
    for match in _DOC_CHAR_RE.findall(decoded):
        line = re.sub(r'[ \t]+', ' ', match).strip()
        if len(line) < 4:
            continue
        letters = sum(ch.isalpha() for ch in line)
        if letters < max(3, len(line) // 4):
            continue
        if line not in chunks:
            chunks.append(line)
    if not chunks:
        return '<p>Nije moguće izvući tekst iz ovog .doc fajla. Preuzmi ga da ga otvoriš.</p>'
    return ''.join(f'<p>{escape(chunk)}</p>' for chunk in chunks)

FIXED_GENERAL_SLOTS = (
    {
        'key': OrganizationGeneralDocument.Slot.APR,
        'label': OrganizationGeneralDocument.Slot.APR.label,
    },
    {
        'key': OrganizationGeneralDocument.Slot.CR_SUBJECT,
        'label': OrganizationGeneralDocument.Slot.CR_SUBJECT.label,
    },
    {
        'key': OrganizationGeneralDocument.Slot.CR_OBJECT,
        'label': OrganizationGeneralDocument.Slot.CR_OBJECT.label,
    },
    {
        'key': OrganizationGeneralDocument.Slot.DDD,
        'label': OrganizationGeneralDocument.Slot.DDD.label,
    },
    {
        'key': OrganizationGeneralDocument.Slot.LAB,
        'label': OrganizationGeneralDocument.Slot.LAB.label,
    },
)

FIXED_SLOT_KEYS = tuple(item['key'] for item in FIXED_GENERAL_SLOTS)
FIXED_SLOT_TOTAL = len(FIXED_GENERAL_SLOTS)


def general_slot_board(organization):
    """Vrati fiksne slotove + custom dokumente za UI."""
    docs = list(
        OrganizationGeneralDocument.objects.filter(organization=organization)
        .select_related('uploaded_by')
        .order_by('slot', 'title', '-uploaded_at', '-id')
    )
    for doc in docs:
        annotate_preview(doc)
    by_slot = {
        doc.slot: doc
        for doc in docs
        if doc.slot != OrganizationGeneralDocument.Slot.CUSTOM
    }
    slots = []
    for item in FIXED_GENERAL_SLOTS:
        slots.append({
            **item,
            'document': by_slot.get(item['key']),
        })
    custom = [
        doc for doc in docs
        if doc.slot == OrganizationGeneralDocument.Slot.CUSTOM
    ]
    filled = sum(1 for item in slots if item['document'] is not None)
    return {
        'slots': slots,
        'custom': custom,
        'filled': filled,
        'total': FIXED_SLOT_TOTAL,
    }


def replace_document_file(organization, user, document, uploaded_file):
    """Zameni fajl postojećeg dokumenta (fiksni ili custom)."""
    if uploaded_file is None:
        raise ValidationError({'file': 'Izaberi fajl.'})
    if document.organization_id != organization.pk:
        raise ValidationError('Dokument nije dostupan.')
    old_name = document.file.name if document.file else ''
    document.file = uploaded_file
    document.uploaded_by = user
    document.original_name = getattr(uploaded_file, 'name', '') or ''
    if document.slot != OrganizationGeneralDocument.Slot.CUSTOM:
        document.title = OrganizationGeneralDocument.Slot(document.slot).label
    document.save()
    if old_name and old_name != document.file.name:
        document.file.storage.delete(old_name)
    return document


def upsert_fixed_document(organization, user, *, slot, uploaded_file):
    if slot not in FIXED_SLOT_KEYS:
        raise ValidationError({'slot': 'Nepoznato mesto dokumenta.'})
    if uploaded_file is None:
        raise ValidationError({'file': 'Izaberi fajl.'})

    existing = (
        OrganizationGeneralDocument.objects
        .filter(organization=organization, slot=slot)
        .first()
    )
    if existing is None:
        doc = OrganizationGeneralDocument(
            organization=organization,
            slot=slot,
            title=OrganizationGeneralDocument.Slot(slot).label,
            file=uploaded_file,
            uploaded_by=user,
            original_name=getattr(uploaded_file, 'name', '') or '',
        )
        doc.save()
        return doc

    old_name = existing.file.name if existing.file else ''
    existing.file = uploaded_file
    existing.uploaded_by = user
    existing.original_name = getattr(uploaded_file, 'name', '') or ''
    existing.title = OrganizationGeneralDocument.Slot(slot).label
    existing.save()
    if old_name and old_name != existing.file.name:
        existing.file.storage.delete(old_name)
    return existing


def add_custom_document(organization, user, *, title, uploaded_file):
    name = (title or '').strip()
    if not name:
        raise ValidationError({'title': 'Upiši naziv dokumenta.'})
    if uploaded_file is None:
        raise ValidationError({'file': 'Izaberi fajl.'})
    doc = OrganizationGeneralDocument(
        organization=organization,
        slot=OrganizationGeneralDocument.Slot.CUSTOM,
        title=name,
        file=uploaded_file,
        uploaded_by=user,
        original_name=getattr(uploaded_file, 'name', '') or '',
    )
    doc.save()
    return doc
