"""DOCS-2 — resolve DocumentVariable vrednosti i merge u DOCX za preview.

Extensible: čita aktivan registar DocumentVariable + override-e; path binding
ide kroz kontekst (company / organization / document), ne hardkodovanu listu ključeva.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from django.db.models import Q
from django.utils import timezone

from .models import (
    ClientManagedDocument,
    DocumentVariable,
    DocumentVariableOverride,
    ManagedDocument,
)

# Opioni path handleri: pun path -> callable(context) -> any
# Omogućava proširenje bez menjanja jezgra resolvera.
PATH_HANDLERS: dict[str, Callable[[Mapping[str, Any]], Any]] = {}


def register_path_handler(path: str, handler: Callable[[Mapping[str, Any]], Any]):
    """Registruj specijalan resolver za binding.path (npr. budući HACCP tim)."""
    PATH_HANDLERS[path] = handler


@dataclass
class ResolvedVariable:
    key: str
    label: str
    text: str
    value_kind: str
    placeholder: str = ''
    docproperty: str = ''
    source: str = 'empty'  # override | path | empty
    raw: Any = None


@dataclass
class MergeResult:
    content: bytes
    values: list[ResolvedVariable] = field(default_factory=list)
    merged: bool = True
    note: str = ''


def build_resolve_context(
    *,
    company=None,
    organization=None,
    library_document: Optional[ManagedDocument] = None,
    client_document: Optional[ClientManagedDocument] = None,
    extra: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """Kontekst za binding.path — proširiv dict, ne zatvorena lista polja."""
    if organization is not None and company is None:
        company = getattr(organization, 'company', None)
    if client_document is not None:
        company = company or client_document.company
        if organization is None and client_document.organization_id:
            organization = client_document.organization
        if library_document is None:
            library_document = client_document.source_document
    document = client_document or library_document
    ctx: dict[str, Any] = {
        'company': company,
        'organization': organization,
        'document': document,
        'library_document': library_document,
        'client_document': client_document,
        'today': timezone.localdate(),
    }
    if extra:
        ctx.update(extra)
    return ctx


def _resolve_attr_path(root: Any, parts: list[str]) -> Any:
    current = root
    for part in parts:
        if current is None:
            return None
        if isinstance(current, Mapping):
            current = current.get(part)
            continue
        if not hasattr(current, part):
            return None
        current = getattr(current, part)
        if callable(current) and not isinstance(current, type):
            # Related managers / methods bez argumenata — ne zovi proizvoljno;
            # samo property-like callables bez __self__ skip. RelatedManager je ok via all().
            manager = getattr(current, 'all', None)
            if callable(manager):
                current = list(manager())
            elif not hasattr(current, '__self__'):
                pass
            else:
                # bound method bez argumenata — ne pozivaj automatski
                return None
    return current


def resolve_binding_path(context: Mapping[str, Any], path: str) -> Any:
    path = (path or '').strip()
    if not path:
        return None
    if path in PATH_HANDLERS:
        return PATH_HANDLERS[path](context)
    parts = path.split('.')
    if not parts:
        return None
    root_key = parts[0]
    if root_key not in context:
        return None
    return _resolve_attr_path(context[root_key], parts[1:])


def format_resolved_value(raw: Any, value_kind: str) -> str:
    if raw is None:
        return ''
    if value_kind == DocumentVariable.ValueKind.DATE:
        if isinstance(raw, datetime):
            raw = timezone.localtime(raw).date() if timezone.is_aware(raw) else raw.date()
        if isinstance(raw, date):
            return raw.strftime('%d.%m.%Y.')
        return str(raw).strip()
    if value_kind == DocumentVariable.ValueKind.TABLE:
        return _format_table_as_text(raw)
    if isinstance(raw, (list, tuple)):
        return ', '.join(str(item).strip() for item in raw if str(item).strip())
    if isinstance(raw, bool):
        return 'da' if raw else 'ne'
    return str(raw).strip()


def _format_table_as_text(raw: Any) -> str:
    """Tekstualni fallback za TABLE — pravi Word tabele nisu u ovom slice-u."""
    if raw is None:
        return ''
    if isinstance(raw, str):
        return raw.strip()
    rows = raw
    if hasattr(raw, 'all') and callable(raw.all):
        rows = list(raw.all())
    if not isinstance(rows, (list, tuple)):
        return str(raw).strip()
    lines = []
    for row in rows:
        if isinstance(row, Mapping):
            parts = [str(v).strip() for v in row.values() if str(v).strip()]
            lines.append(' — '.join(parts) if parts else '')
        else:
            # objekat sa tipičnim atributima ili __str__
            name = getattr(row, 'name', None) or getattr(row, 'ime', None)
            role = getattr(row, 'role', None) or getattr(row, 'uloga', None)
            if name or role:
                lines.append(' — '.join(p for p in (str(name or ''), str(role or '')) if p))
            else:
                text = str(row).strip()
                if text:
                    lines.append(text)
    return '\n'.join(line for line in lines if line)


def _override_rank(override: DocumentVariableOverride) -> tuple:
    """Veći = specifičniji."""
    return (
        1 if override.client_document_id else 0,
        1 if override.library_document_id else 0,
        1 if override.company_id else 0,
        override.pk or 0,
    )


def _load_overrides(
    *,
    company=None,
    library_document=None,
    client_document=None,
) -> dict[int, DocumentVariableOverride]:
    q = Q()
    if client_document is not None:
        q |= Q(client_document=client_document)
    if library_document is not None:
        q |= Q(library_document=library_document, company__isnull=True, client_document__isnull=True)
        if company is not None:
            q |= Q(library_document=library_document, company=company, client_document__isnull=True)
    if company is not None:
        q |= Q(company=company, library_document__isnull=True, client_document__isnull=True)
    if q == Q():
        return {}
    best: dict[int, DocumentVariableOverride] = {}
    for item in DocumentVariableOverride.objects.filter(q).select_related('variable'):
        current = best.get(item.variable_id)
        if current is None or _override_rank(item) >= _override_rank(current):
            best[item.variable_id] = item
    return best


def resolve_document_variables(
    *,
    company=None,
    organization=None,
    library_document: Optional[ManagedDocument] = None,
    client_document: Optional[ClientManagedDocument] = None,
    extra: Optional[Mapping[str, Any]] = None,
    variables: Optional[Iterable[DocumentVariable]] = None,
) -> list[ResolvedVariable]:
    """
    Resolve sve aktivne promenljive za dati kontekst.

    Prioritet vrednosti:
    1) DocumentVariableOverride (client > library+company > company > library)
    2) binding.path nad kontekstom
    3) prazan string
    """
    context = build_resolve_context(
        company=company,
        organization=organization,
        library_document=library_document,
        client_document=client_document,
        extra=extra,
    )
    company = context.get('company')
    library_document = context.get('library_document')
    client_document = context.get('client_document')

    if variables is None:
        variables = list(
            DocumentVariable.objects.filter(is_active=True).order_by('sort_order', 'key')
        )
    else:
        variables = list(variables)

    overrides = _load_overrides(
        company=company,
        library_document=library_document,
        client_document=client_document,
    )

    resolved: list[ResolvedVariable] = []
    for var in variables:
        override = overrides.get(var.pk)
        binding = dict(var.binding or {})
        if override and override.binding_override:
            binding.update(override.binding_override)

        placeholder = str(binding.get('placeholder') or f'{{{{{var.key}}}}}').strip()
        docproperty = str(binding.get('docproperty') or '').strip()
        path = str(binding.get('path') or '').strip()
        value_kind = var.value_kind

        if override is not None and (override.value or '').strip() != '':
            text = format_resolved_value(override.value, value_kind)
            source = 'override'
            raw = override.value
        else:
            raw = resolve_binding_path(context, path) if path else None
            text = format_resolved_value(raw, value_kind)
            source = 'path' if raw is not None and text != '' else ('path' if raw is not None else 'empty')
            if raw is None:
                source = 'empty'

        resolved.append(
            ResolvedVariable(
                key=var.key,
                label=var.label,
                text=text,
                value_kind=value_kind,
                placeholder=placeholder,
                docproperty=docproperty,
                source=source,
                raw=raw,
            )
        )
    return resolved


def placeholder_map(values: Iterable[ResolvedVariable]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for item in values:
        if item.placeholder:
            mapping[item.placeholder] = item.text
        # Alternativni token bez razmaka oko ključa
        mapping[f'{{{{{item.key}}}}}'] = item.text
    return mapping


def docproperty_map(values: Iterable[ResolvedVariable]) -> dict[str, str]:
    return {
        item.docproperty: item.text
        for item in values
        if item.docproperty
    }


_DOCPROPERTY_INSTR_RE = re.compile(
    r'DOCPROPERTY\s+"?(?P<name>[^"\\]+?)"?(?:\s+\\\*\s*MERGEFORMAT)?',
    re.IGNORECASE,
)


def _iter_paragraphs(container):
    for paragraph in getattr(container, 'paragraphs', []) or []:
        yield paragraph
    for table in getattr(container, 'tables', []) or []:
        for row in table.rows:
            for cell in row.cells:
                yield from _iter_paragraphs(cell)


def _replace_in_paragraph(paragraph, mapping: Mapping[str, str]) -> bool:
    if not mapping:
        return False
    full = paragraph.text or ''
    if not full:
        return False
    if not any(token in full for token in mapping):
        return False
    new_text = full
    # Duži tokeni prvi — sprečava delimične zamene.
    for token in sorted(mapping.keys(), key=len, reverse=True):
        if token and token in new_text:
            new_text = new_text.replace(token, mapping[token])
    if new_text == full:
        return False
    runs = paragraph.runs
    if not runs:
        paragraph.add_run(new_text)
        return True
    runs[0].text = new_text
    for run in runs[1:]:
        run.text = ''
    return True


def _replace_placeholders_in_document(document, mapping: Mapping[str, str]) -> int:
    changed = 0
    targets = [document]
    for section in document.sections:
        targets.extend([
            section.header,
            section.footer,
            section.first_page_header,
            section.first_page_footer,
            section.even_page_header,
            section.even_page_footer,
        ])
    for target in targets:
        if target is None:
            continue
        for paragraph in _iter_paragraphs(target):
            if _replace_in_paragraph(paragraph, mapping):
                changed += 1
    return changed


def _set_custom_properties(document, props: Mapping[str, str]) -> int:
    """Upis custom document properties ako python-docx / opc to dozvoljava."""
    if not props:
        return 0
    custom = getattr(document, 'custom_properties', None)
    if custom is None:
        part = getattr(document, 'part', None)
        custom = getattr(part, 'custom_properties', None) if part is not None else None
    if custom is None:
        return 0
    count = 0
    for name, value in props.items():
        try:
            custom[name] = value
            count += 1
        except Exception:
            try:
                # neke verzije koriste .set / atribuciju
                if hasattr(custom, 'set'):
                    custom.set(name, value)
                    count += 1
            except Exception:
                continue
    return count


def _update_docproperty_field_results(document, props: Mapping[str, str]) -> int:
    """Ažuriraj keširani rezultat DOCPROPERTY polja u XML (bez Word refresh-a)."""
    if not props:
        return 0
    # Normalizuj imena (case-insensitive).
    by_lower = {name.lower(): value for name, value in props.items()}
    changed = 0

    from docx.oxml.ns import qn

    def process_element(root):
        nonlocal changed
        if root is None:
            return
        # Simple fields
        for fld in root.iter(qn('w:fldSimple')):
            instr = fld.get(qn('w:instr')) or ''
            match = _DOCPROPERTY_INSTR_RE.search(instr)
            if not match:
                continue
            name = match.group('name').strip()
            if name.lower() not in by_lower:
                continue
            value = by_lower[name.lower()]
            texts = list(fld.iter(qn('w:t')))
            if texts:
                texts[0].text = value
                for extra in texts[1:]:
                    extra.text = ''
            else:
                # ubaci run/t ako nema
                from docx.oxml import OxmlElement
                r = OxmlElement('w:r')
                t = OxmlElement('w:t')
                t.text = value
                r.append(t)
                fld.append(r)
            changed += 1

        # Complex fields: walk fldChar begin → instrText → separate → result → end
        instr_nodes = list(root.iter(qn('w:instrText')))
        for instr_node in instr_nodes:
            instr = instr_node.text or ''
            match = _DOCPROPERTY_INSTR_RE.search(instr)
            if not match:
                continue
            name = match.group('name').strip()
            if name.lower() not in by_lower:
                continue
            value = by_lower[name.lower()]
            # Pronađi parent paragraph i ažuriraj text čvorove posle separate.
            para = instr_node.getparent()
            while para is not None and para.tag != qn('w:p'):
                para = para.getparent()
            if para is None:
                continue
            # Skupi run elemente u paragrafu; nađi separate pa prvi w:t posle.
            seen_separate = False
            updated = False
            for child in para.iter():
                if child.tag == qn('w:fldChar') and child.get(qn('w:fldCharType')) == 'separate':
                    seen_separate = True
                    continue
                if not seen_separate:
                    continue
                if child.tag == qn('w:fldChar') and child.get(qn('w:fldCharType')) == 'end':
                    break
                if child.tag == qn('w:t'):
                    if not updated:
                        child.text = value
                        updated = True
                    else:
                        child.text = ''
            if updated:
                changed += 1

    # document body
    process_element(document.element)
    for section in document.sections:
        for part_name in (
            'header', 'footer', 'first_page_header', 'first_page_footer',
            'even_page_header', 'even_page_footer',
        ):
            part = getattr(section, part_name, None)
            if part is not None and hasattr(part, '_element'):
                process_element(part._element)
    return changed


def merge_docx(
    source,
    values: Iterable[ResolvedVariable] | None = None,
    *,
    company=None,
    organization=None,
    library_document=None,
    client_document=None,
    extra=None,
) -> MergeResult:
    """
    Popuni DOCX: tekstualni placeholdere (npr. {{pib}}) + jednostavan DOCPROPERTY.

    source: path, Path, file-like ili Django FieldFile.
    """
    from docx import Document

    if values is None:
        values = resolve_document_variables(
            company=company,
            organization=organization,
            library_document=library_document,
            client_document=client_document,
            extra=extra,
        )
    values = list(values)
    placeholders = placeholder_map(values)
    properties = docproperty_map(values)

    stream = _open_binary(source)
    document = Document(stream)

    _replace_placeholders_in_document(document, placeholders)
    _set_custom_properties(document, properties)
    _update_docproperty_field_results(document, properties)

    out = io.BytesIO()
    document.save(out)
    payload = out.getvalue()
    return MergeResult(
        content=payload,
        values=values,
        merged=True,
        note='DOCX merge: placeholderi + DOCPROPERTY (rezultat polja).',
    )


def _open_binary(source):
    if hasattr(source, 'open') and hasattr(source, 'read'):
        # Django FieldFile
        handle = source.open('rb')
        data = handle.read()
        try:
            handle.close()
        except Exception:
            pass
        return io.BytesIO(data)
    if hasattr(source, 'read'):
        data = source.read()
        if isinstance(data, str):
            data = data.encode('utf-8')
        return io.BytesIO(data)
    path = Path(source)
    return io.BytesIO(path.read_bytes())


def is_docx_name(*names: str) -> bool:
    for name in names:
        text = (name or '').strip().lower()
        if text.endswith('.docx'):
            return True
    return False


def is_pdf_name(*names: str) -> bool:
    for name in names:
        text = (name or '').strip().lower()
        if text.endswith('.pdf'):
            return True
    return False
