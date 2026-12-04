"""Opšti dokumenti po objektu — fiksni slotovi i opcioni custom fajlovi."""

import os
import re
from html import escape
from pathlib import Path

from django.core.exceptions import ValidationError
from django.utils.html import escape as django_escape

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


def build_office_preview_html(document, *, badge: str = '', download_url: str = ''):
    """HTML pregled DOC/DOCX — A4 document layout."""
    ext = document_extension(document)
    path = Path(document.file.path)
    if ext == 'docx':
        body = _docx_to_html(path)
    elif ext == 'doc':
        body = _legacy_doc_to_html(path)
    else:
        body = '<p>Pregled nije dostupan.</p>'
    return wrap_document_preview_html(
        title=document.title or 'Dokument',
        filename=document.original_name or path.name,
        body=body,
        badge=badge,
        download_url=download_url,
    )


def build_docx_bytes_preview_html(
    content: bytes,
    *,
    title: str,
    name: str = '',
    badge: str = '',
    download_url: str = '',
    context_label: str = '',
    # Backward-compat: stari pozivi sa banner=... se ignorišu kao debug tekst.
    banner: str = '',
):
    """HTML pregled merge-ovanog DOCX — A4 layout + toolbar sa preuzimanjem."""
    del banner  # ne prikazuj debug poruke u UI
    body = _docx_bytes_to_html(content)
    return wrap_document_preview_html(
        title=title or 'Dokument',
        filename=name or 'dokument.docx',
        body=body,
        badge=badge or ('Sa podacima' if download_url else ''),
        download_url=download_url,
        context_label=context_label,
    )


def wrap_document_preview_html(
    *,
    title: str,
    filename: str,
    body: str,
    badge: str = '',
    download_url: str = '',
    context_label: str = '',
):
    """Word-like A4 preview: toolbar + papir, bez raw text dump-a."""
    safe_title = django_escape(title or 'Dokument')
    safe_name = django_escape(filename or '')
    safe_context = django_escape(context_label or '')
    safe_badge = django_escape(badge or '')
    safe_download = django_escape(download_url or '')

    badge_html = f'<span class="chip">{safe_badge}</span>' if safe_badge else ''
    context_html = (
        f'<span class="toolbar-context">{safe_context}</span>' if safe_context else ''
    )
    download_html = ''
    if download_url:
        download_html = (
            f'<a class="btn-primary" href="{safe_download}">Preuzmi DOCX</a>'
        )

    return (
        '<!doctype html><html lang="sr"><head><meta charset="utf-8">'
        f'<title>{safe_title}</title>'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<style>{_DOCUMENT_PREVIEW_CSS}</style>'
        '</head><body>'
        '<header class="toolbar" role="banner">'
        '<div class="toolbar-main">'
        f'<div class="toolbar-title">{safe_title}</div>'
        '<div class="toolbar-meta">'
        f'{badge_html}'
        f'<span class="toolbar-file">{safe_name}</span>'
        f'{context_html}'
        '</div></div>'
        f'<div class="toolbar-actions">{download_html}</div>'
        '</header>'
        '<main class="desk" role="main">'
        f'<article class="page doc-body">{body}</article>'
        '</main></body></html>'
    )


_DOCUMENT_PREVIEW_CSS = """
:root {
  --ink: #1a1f24;
  --muted: #667787;
  --line: #d7dee6;
  --desk: #e8edf2;
  --paper: #ffffff;
  --accent: #1f4d38;
  --accent-soft: #e7f2ec;
}
* { box-sizing: border-box; }
html, body { margin: 0; min-height: 100%; }
body {
  font-family: "Segoe UI", "Helvetica Neue", Arial, sans-serif;
  color: var(--ink);
  background: var(--desk);
}
.toolbar {
  position: sticky; top: 0; z-index: 5;
  display: flex; align-items: center; justify-content: space-between; gap: 1rem;
  padding: .75rem 1.1rem;
  background: rgba(255,255,255,.94);
  border-bottom: 1px solid var(--line);
  backdrop-filter: blur(8px);
}
.toolbar-main { min-width: 0; }
.toolbar-title {
  font-size: 1rem; font-weight: 650; line-height: 1.25;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.toolbar-meta {
  display: flex; flex-wrap: wrap; align-items: center; gap: .4rem .65rem;
  margin-top: .2rem; color: var(--muted); font-size: .78rem;
}
.toolbar-file { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
.toolbar-context::before { content: "·"; margin-right: .45rem; color: #9aabba; }
.chip {
  display: inline-flex; align-items: center;
  padding: .12rem .45rem; border-radius: 999px;
  background: var(--accent-soft); color: var(--accent);
  font-weight: 600; font-size: .72rem; letter-spacing: .01em;
}
.toolbar-actions { flex-shrink: 0; }
.btn-primary {
  display: inline-flex; align-items: center; justify-content: center;
  padding: .5rem .9rem; border-radius: .55rem;
  background: var(--accent); color: #fff; text-decoration: none;
  font-size: .86rem; font-weight: 600;
}
.btn-primary:hover { filter: brightness(1.05); }
.desk {
  padding: 1.5rem 1rem 2.5rem;
  display: flex; justify-content: center;
}
.page {
  width: min(210mm, 100%);
  min-height: 297mm;
  background: var(--paper);
  color: var(--ink);
  padding: 22mm 20mm;
  box-shadow:
    0 1px 2px rgba(20, 35, 50, .06),
    0 18px 40px rgba(20, 35, 50, .12);
  border: 1px solid #dfe6ee;
}
.doc-body {
  font-family: "Times New Roman", Times, "Liberation Serif", serif;
  font-size: 12pt;
  line-height: 1.45;
}
.doc-body > :first-child { margin-top: 0; }
.doc-body h1, .doc-body h2, .doc-body h3, .doc-body h4 {
  font-family: "Segoe UI", "Helvetica Neue", Arial, sans-serif;
  line-height: 1.25; margin: 1.1em 0 .45em; color: var(--ink);
}
.doc-body h1 { font-size: 18pt; }
.doc-body h2 { font-size: 14pt; }
.doc-body h3 { font-size: 12.5pt; }
.doc-body p { margin: 0 0 .7em; }
.doc-body ul, .doc-body ol { margin: 0 0 .8em; padding-left: 1.35em; }
.doc-body li { margin: 0 0 .25em; }
.doc-body table {
  width: 100%; border-collapse: collapse; margin: .8em 0 1em;
  font-size: 11pt;
}
.doc-body th, .doc-body td {
  border: 1px solid #b8c2cc; padding: .35em .5em; vertical-align: top;
}
.doc-body th { background: #f3f6f9; font-weight: 650; }
.doc-body img { max-width: 100%; height: auto; }
@media (max-width: 720px) {
  .desk { padding: .75rem .5rem 1.5rem; }
  .page { min-height: auto; padding: 14mm 12mm; }
  .toolbar { flex-wrap: wrap; }
}
""".replace('\n', '')


def _docx_to_html(path):
    with path.open('rb') as handle:
        return _docx_bytes_to_html(handle.read())


def _docx_bytes_to_html(content: bytes):
    import io

    import mammoth

    result = mammoth.convert_to_html(
        io.BytesIO(content),
        style_map='\n'.join([
            "p[style-name='Title'] => h1:fresh",
            "p[style-name='Heading 1'] => h1:fresh",
            "p[style-name='Heading 2'] => h2:fresh",
            "p[style-name='Heading 3'] => h3:fresh",
            "r[style-name='Strong'] => strong",
            "table => table.document-table",
        ]),
    )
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
