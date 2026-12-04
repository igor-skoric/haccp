"""DOCS-1 — servisi za centralni Document Management System.

File-based DMS (biblioteka + dodele klijentima). Odvojeno od Task Engine,
InspectionRecord / checklist i OrganizationGeneralDocument fiksnih slotova.
Aktiviran ClientManagedDocument je vidljiv klijentu na Opšti dokumenti.
"""

from __future__ import annotations

import os
from typing import Optional

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from .models import (
    ClientManagedDocument,
    ClientManagedDocumentVersion,
    DocumentAuditEvent,
    DocumentLibraryCategory,
    DocumentLifecycleStatus,
    DocumentVariable,
    DocumentVariableOverride,
    ManagedDocument,
    ManagedDocumentVersion,
)


BUILTIN_VARIABLES = (
    {
        'key': 'company_name',
        'label': 'Naziv firme',
        'description': 'Zvanični naziv firme (Company.name).',
        'value_kind': DocumentVariable.ValueKind.TEXT,
        'binding': {
            'path': 'company.name',
            'placeholder': '{{company_name}}',
            'docproperty': 'CompanyName',
        },
        'sort_order': 10,
    },
    {
        'key': 'company_address',
        'label': 'Adresa firme',
        'description': 'Sedište / adresa firme (Company.address).',
        'value_kind': DocumentVariable.ValueKind.TEXT,
        'binding': {
            'path': 'company.address',
            'placeholder': '{{company_address}}',
            'docproperty': 'CompanyAddress',
        },
        'sort_order': 20,
    },
    {
        'key': 'company_zipcode',
        'label': 'Poštanski broj firme',
        'description': 'Poštanski broj sedišta firme (Company.zip_code).',
        'value_kind': DocumentVariable.ValueKind.TEXT,
        'binding': {
            'path': 'company.zip_code',
            'placeholder': '{{company_zipcode}}',
            'docproperty': 'CompanyZipCode',
        },
        'sort_order': 25,
    },
    {
        'key': 'company_city',
        'label': 'Grad firme',
        'description': 'Grad sedišta firme (Company.city).',
        'value_kind': DocumentVariable.ValueKind.TEXT,
        'binding': {
            'path': 'company.city',
            'placeholder': '{{company_city}}',
            'docproperty': 'CompanyCity',
        },
        'sort_order': 27,
    },
    {
        'key': 'pib',
        'label': 'PIB',
        'description': 'Poreski identifikacioni broj firme.',
        'value_kind': DocumentVariable.ValueKind.TEXT,
        'binding': {
            'path': 'company.pib',
            'placeholder': '{{pib}}',
            'docproperty': 'PIB',
        },
        'sort_order': 30,
    },
    {
        'key': 'mb',
        'label': 'Matični broj',
        'description': 'Matični broj firme.',
        'value_kind': DocumentVariable.ValueKind.TEXT,
        'binding': {
            'path': 'company.mb',
            'placeholder': '{{mb}}',
            'docproperty': 'MB',
        },
        'sort_order': 40,
    },
    {
        'key': 'location_name',
        'label': 'Naziv objekta',
        'description': 'Naziv lokacije (Organization.name).',
        'value_kind': DocumentVariable.ValueKind.TEXT,
        'binding': {
            'path': 'organization.name',
            'placeholder': '{{location_name}}',
            'docproperty': 'LocationName',
        },
        'sort_order': 50,
    },
    {
        'key': 'location_address',
        'label': 'Adresa objekta',
        'description': 'Adresa lokacije (Organization.address).',
        'value_kind': DocumentVariable.ValueKind.TEXT,
        'binding': {
            'path': 'organization.address',
            'placeholder': '{{location_address}}',
            'docproperty': 'LocationAddress',
        },
        'sort_order': 60,
    },
    {
        'key': 'responsible_person',
        'label': 'Odgovorno lice',
        'description': 'Odgovorno lice za HACCP / objekat.',
        'value_kind': DocumentVariable.ValueKind.TEXT,
        'binding': {
            'path': 'organization.responsible_person',
            'placeholder': '{{responsible_person}}',
            'docproperty': 'ResponsiblePerson',
        },
        'sort_order': 70,
    },
    {
        'key': 'haccp_team',
        'label': 'HACCP tim',
        'description': 'Članovi HACCP tima (tabela ili tekst).',
        'value_kind': DocumentVariable.ValueKind.TABLE,
        'binding': {
            'path': 'organization.haccp_team',
            'placeholder': '{{haccp_team}}',
            'table': {'columns': ['ime', 'uloga']},
        },
        'sort_order': 80,
    },
    {
        'key': 'application_date',
        'label': 'Datum primene',
        'description': 'Datum od kog dokument važi.',
        'value_kind': DocumentVariable.ValueKind.DATE,
        'binding': {
            'path': 'document.application_date',
            'placeholder': '{{application_date}}',
            'docproperty': 'ApplicationDate',
        },
        'sort_order': 90,
    },
)

DEFAULT_CATEGORIES = (
    ('procedure', 'Procedure', 10),
    ('uputstvo', 'Uputstva', 20),
    ('obrazac', 'Obrasci', 30),
    ('studija', 'Studije', 40),
    ('ostalo', 'Ostalo', 90),
)


def ensure_dms_defaults():
    """Idempotent seed kategorija i ugrađenih promenljivih."""
    for code, name, order in DEFAULT_CATEGORIES:
        DocumentLibraryCategory.objects.get_or_create(
            code=code,
            defaults={'name': name, 'sort_order': order, 'is_active': True},
        )
    for item in BUILTIN_VARIABLES:
        DocumentVariable.objects.get_or_create(
            key=item['key'],
            defaults={
                'label': item['label'],
                'description': item['description'],
                'source_kind': DocumentVariable.SourceKind.BUILTIN,
                'value_kind': item['value_kind'],
                'binding': item['binding'],
                'sort_order': item['sort_order'],
                'is_active': True,
            },
        )


def record_audit(
    *,
    action: str,
    actor=None,
    company=None,
    entity_type: str = '',
    entity_id: Optional[int] = None,
    summary: str = '',
    payload: Optional[dict] = None,
):
    return DocumentAuditEvent.objects.create(
        action=action,
        actor=actor,
        company=company,
        entity_type=entity_type,
        entity_id=entity_id,
        summary=summary[:255],
        payload=payload or {},
    )


def _validate_extension(uploaded_file, allowed):
    if uploaded_file is None:
        raise ValidationError({'file': 'Izaberi fajl.'})
    name = (getattr(uploaded_file, 'name', '') or '').lower()
    ext = name.rsplit('.', 1)[-1] if '.' in name else ''
    if ext not in allowed:
        raise ValidationError({
            'file': f'Dozvoljeni formati: {", ".join(x.upper() for x in allowed)}.',
        })
    # Osnovna veličina (25 MB) — sprečava slučajne ogromne upload-e.
    size = getattr(uploaded_file, 'size', None)
    if size is not None and size > 25 * 1024 * 1024:
        raise ValidationError({'file': 'Fajl je veći od 25 MB.'})
    return uploaded_file


def _next_version_number(queryset):
    current = queryset.aggregate(m=Max('version_number'))['m']
    return (current or 0) + 1


@transaction.atomic
def create_library_document(
    actor,
    *,
    code: str,
    title: str,
    category: DocumentLibraryCategory,
    description: str = '',
    note: str = '',
    uploaded_file=None,
    activate: bool = False,
):
    code = (code or '').strip().upper()
    title = (title or '').strip()
    if not code:
        raise ValidationError({'code': 'Upiši šifru.'})
    if not title:
        raise ValidationError({'title': 'Upiši naziv.'})
    if ManagedDocument.objects.filter(code__iexact=code).exists():
        raise ValidationError({'code': 'Šifra već postoji.'})

    doc = ManagedDocument(
        code=code,
        title=title,
        category=category,
        description=(description or '').strip(),
        note=(note or '').strip(),
        status=ManagedDocument.TemplateStatus.DRAFT,
        created_by=actor,
        updated_by=actor,
    )
    doc.save()

    version = None
    if uploaded_file is not None:
        _validate_extension(uploaded_file, ('pdf', 'docx'))
        version = ManagedDocumentVersion(
            document=doc,
            version_number=1,
            file=uploaded_file,
            original_name=getattr(uploaded_file, 'name', '') or '',
            status=DocumentLifecycleStatus.DRAFT,
            change_note='Inicijalni upload',
            created_by=actor,
        )
        version.save()
        doc.current_version = version
        doc.save(update_fields=['current_version', 'updated_at'])

    if activate:
        activate_library_document(actor, doc)

    record_audit(
        action=DocumentAuditEvent.Action.LIBRARY_CREATE,
        actor=actor,
        entity_type='ManagedDocument',
        entity_id=doc.pk,
        summary=f'Kreiran šablon {doc.code}',
        payload={'code': doc.code, 'title': doc.title},
    )
    return doc


@transaction.atomic
def update_library_metadata(actor, doc: ManagedDocument, *, title=None, code=None,
                            category=None, description=None, note=None):
    changed = {}
    if title is not None:
        title = title.strip()
        if not title:
            raise ValidationError({'title': 'Upiši naziv.'})
        if title != doc.title:
            changed['title'] = title
            doc.title = title
    if code is not None:
        code = code.strip().upper()
        if not code:
            raise ValidationError({'code': 'Upiši šifru.'})
        if ManagedDocument.objects.filter(code__iexact=code).exclude(pk=doc.pk).exists():
            raise ValidationError({'code': 'Šifra već postoji.'})
        if code != doc.code:
            changed['code'] = code
            doc.code = code
    if category is not None and category.pk != doc.category_id:
        changed['category_id'] = category.pk
        doc.category = category
    if description is not None:
        description = description.strip()
        if description != doc.description:
            changed['description'] = description
            doc.description = description
    if note is not None:
        note = note.strip()
        if note != doc.note:
            changed['note'] = note
            doc.note = note
    if not changed:
        return doc
    doc.updated_by = actor
    doc.save()
    record_audit(
        action=DocumentAuditEvent.Action.LIBRARY_UPDATE,
        actor=actor,
        entity_type='ManagedDocument',
        entity_id=doc.pk,
        summary=f'Izmenjen šablon {doc.code}',
        payload=changed,
    )
    return doc


@transaction.atomic
def add_library_version(actor, doc: ManagedDocument, uploaded_file, *, change_note='',
                        make_current: bool = False):
    """Zamena fajla = nova verzija. Ne menja klijentske dokumente."""
    _validate_extension(uploaded_file, ('pdf', 'docx'))
    number = _next_version_number(doc.versions.all())
    version = ManagedDocumentVersion(
        document=doc,
        version_number=number,
        file=uploaded_file,
        original_name=getattr(uploaded_file, 'name', '') or '',
        status=DocumentLifecycleStatus.DRAFT,
        change_note=(change_note or '').strip() or f'Verzija {number}',
        created_by=actor,
    )
    version.save()
    doc.updated_by = actor
    doc.updated_at = timezone.now()
    doc.save(update_fields=['updated_by', 'updated_at'])
    record_audit(
        action=DocumentAuditEvent.Action.LIBRARY_VERSION,
        actor=actor,
        entity_type='ManagedDocumentVersion',
        entity_id=version.pk,
        summary=f'Nova verzija {doc.code} v{number}',
        payload={'document_id': doc.pk, 'version': number, 'make_current': make_current},
    )
    if make_current:
        approve_library_version(actor, version)
    return version


@transaction.atomic
def approve_library_version(actor, version: ManagedDocumentVersion):
    """Označi verziju kao važeću; prethodna važeća → previous. Upload ≠ auto-approve."""
    doc = version.document
    previous = (
        ManagedDocumentVersion.objects
        .filter(document=doc, status=DocumentLifecycleStatus.CURRENT)
        .exclude(pk=version.pk)
    )
    previous.update(status=DocumentLifecycleStatus.PREVIOUS)
    version.status = DocumentLifecycleStatus.CURRENT
    version.save(update_fields=['status'])
    doc.current_version = version
    if doc.status == ManagedDocument.TemplateStatus.DRAFT:
        doc.status = ManagedDocument.TemplateStatus.ACTIVE
    doc.updated_by = actor
    doc.save(update_fields=['current_version', 'status', 'updated_by', 'updated_at'])
    record_audit(
        action=DocumentAuditEvent.Action.LIBRARY_VERSION_APPROVE,
        actor=actor,
        entity_type='ManagedDocumentVersion',
        entity_id=version.pk,
        summary=f'Odobrena verzija {doc.code} v{version.version_number}',
    )
    return version


@transaction.atomic
def activate_library_document(actor, doc: ManagedDocument):
    if doc.current_version_id is None:
        raise ValidationError('Šablon nema verziju fajla za aktivaciju.')
    if doc.current_version.status != DocumentLifecycleStatus.CURRENT:
        approve_library_version(actor, doc.current_version)
    doc.status = ManagedDocument.TemplateStatus.ACTIVE
    doc.updated_by = actor
    doc.save(update_fields=['status', 'updated_by', 'updated_at'])
    record_audit(
        action=DocumentAuditEvent.Action.LIBRARY_ACTIVATE,
        actor=actor,
        entity_type='ManagedDocument',
        entity_id=doc.pk,
        summary=f'Aktiviran šablon {doc.code}',
    )
    return doc


@transaction.atomic
def archive_library_document(actor, doc: ManagedDocument):
    doc.status = ManagedDocument.TemplateStatus.ARCHIVED
    doc.updated_by = actor
    doc.save(update_fields=['status', 'updated_by', 'updated_at'])
    if doc.current_version_id:
        ManagedDocumentVersion.objects.filter(pk=doc.current_version_id).update(
            status=DocumentLifecycleStatus.ARCHIVED,
        )
    record_audit(
        action=DocumentAuditEvent.Action.LIBRARY_ARCHIVE,
        actor=actor,
        entity_type='ManagedDocument',
        entity_id=doc.pk,
        summary=f'Arhiviran šablon {doc.code}',
    )
    return doc


def _collect_file_names(versions_qs):
    names = []
    for version in versions_qs:
        name = getattr(getattr(version, 'file', None), 'name', '') or ''
        if name:
            names.append((version.file.storage, name))
    return names


def _delete_stored_files(file_entries):
    for storage, name in file_entries:
        try:
            if storage.exists(name):
                storage.delete(name)
        except Exception:
            # Brisanje DB zapisa je primarno; orphan fajl ne sme da ruši transakciju UX-a.
            pass


@transaction.atomic
def delete_library_document(actor, doc: ManagedDocument, *, cascade_client_copies: bool = False):
    """
    Trajno briše šablon iz biblioteke.

    - Bez cascade: klijentske kopije ostaju (source_document → NULL); mora biti
      eksplicitna odluka admina u UI (upozorenje).
    - Sa cascade: briše i sve ClientManagedDocument kopije + njihove fajlove.
    """
    code = doc.code
    doc_id = doc.pk
    copies_qs = ClientManagedDocument.objects.filter(source_document=doc)
    copy_count = copies_qs.count()
    copy_ids = list(copies_qs.values_list('pk', flat=True))

    library_files = _collect_file_names(doc.versions.all())
    client_files = []
    if cascade_client_copies and copy_count:
        for client_doc in copies_qs.prefetch_related('versions'):
            client_files.extend(_collect_file_names(client_doc.versions.all()))
            # current_version FK SET_NULL — očisti pre brisanja verzija/dokumenta
            if client_doc.current_version_id:
                client_doc.current_version = None
                client_doc.save(update_fields=['current_version'])
            client_doc.delete()
    elif copy_count and not cascade_client_copies:
        # Eksplicitno odvezivanje — SET_NULL bi i samo uradio, ali audit beleži broj.
        copies_qs.update(source_document=None, source_version=None)

    if doc.current_version_id:
        doc.current_version = None
        doc.save(update_fields=['current_version'])
    doc.delete()

    record_audit(
        action=DocumentAuditEvent.Action.LIBRARY_DELETE,
        actor=actor,
        entity_type='ManagedDocument',
        entity_id=doc_id,
        summary=(
            f'Obrisan šablon {code}'
            + (
                f' (+ {copy_count} klijentskih kopija)'
                if cascade_client_copies and copy_count
                else (
                    f' (odvezano {copy_count} klijentskih kopija)'
                    if copy_count
                    else ''
                )
            )
        ),
        payload={
            'code': code,
            'cascade_client_copies': cascade_client_copies,
            'client_copy_ids': copy_ids,
        },
    )
    transaction.on_commit(lambda: _delete_stored_files(library_files + client_files))
    return doc_id


@transaction.atomic
def update_client_document_metadata(
    actor,
    doc: ClientManagedDocument,
    *,
    title: str,
    code: str = '',
    category=None,
    description: str = '',
    organization=None,
):
    """Izmena metapodataka klijentskog DMS dokumenta (uključujući dodele iz šablona)."""
    title = (title or '').strip()
    if not title:
        raise ValidationError({'title': 'Upiši naziv.'})
    code = (code or '').strip().upper()
    description = (description or '').strip()
    if organization is not None and organization.company_id != doc.company_id:
        raise ValidationError({'organization': 'Lokacija ne pripada firmi dokumenta.'})

    changed = {}
    if title != doc.title:
        changed['title'] = title
        doc.title = title
    if code != doc.code:
        changed['code'] = code
        doc.code = code
    new_category_id = category.pk if category is not None else None
    if new_category_id != doc.category_id:
        changed['category_id'] = new_category_id
        doc.category = category
    if description != doc.description:
        changed['description'] = description
        doc.description = description
    new_org_id = organization.pk if organization is not None else None
    if new_org_id != doc.organization_id:
        changed['organization_id'] = new_org_id
        doc.organization = organization

    if not changed:
        return doc

    doc.updated_by = actor
    doc.full_clean()
    doc.save()
    record_audit(
        action=DocumentAuditEvent.Action.CLIENT_UPDATE,
        actor=actor,
        company=doc.company,
        entity_type='ClientManagedDocument',
        entity_id=doc.pk,
        summary=f'Izmenjen klijentski dokument · {doc.title}',
        payload=changed,
    )
    return doc


def search_library(*, q='', category_id=None, status='', kind_filter=''):
    qs = (
        ManagedDocument.objects
        .select_related('category', 'current_version', 'created_by', 'updated_by')
        .all()
    )
    q = (q or '').strip()
    if q:
        qs = qs.filter(
            Q(code__icontains=q)
            | Q(title__icontains=q)
            | Q(description__icontains=q)
            | Q(note__icontains=q)
        )
    if category_id:
        qs = qs.filter(category_id=category_id)
    if status:
        qs = qs.filter(status=status)
    return qs.order_by('code', 'title')


@transaction.atomic
def assign_library_to_client(
    actor,
    *,
    company,
    library_doc: ManagedDocument,
    organization=None,
    activate: bool = False,
):
    """
    Kopira (snapshot) biblioteku u klijentski dokument.
    Izmena centralnog šablona kasnije NE prepisuje ovaj zapis.
    """
    if organization is not None and organization.company_id != company.pk:
        raise ValidationError({'organization': 'Lokacija ne pripada firmi.'})
    if library_doc.current_version_id is None or not library_doc.current_version.file:
        raise ValidationError('Šablon nema fajl za dodelu.')

    source_version = library_doc.current_version
    client_doc = ClientManagedDocument(
        company=company,
        organization=organization,
        source_document=library_doc,
        source_version=source_version,
        code=library_doc.code,
        title=library_doc.title,
        category=library_doc.category,
        description=library_doc.description,
        is_active=False,
        status=DocumentLifecycleStatus.DRAFT,
        created_by=actor,
        updated_by=actor,
    )
    client_doc.full_clean()
    client_doc.save()

    # Fizička kopija fajla — klijent dobija nezavisan blob.
    new_version = ClientManagedDocumentVersion(
        document=client_doc,
        company=company,
        version_number=1,
        status=DocumentLifecycleStatus.DRAFT,
        change_note=f'Kopija iz biblioteke {library_doc.code} v{source_version.version_number}',
        created_by=actor,
        original_name=source_version.original_name,
    )
    src_name = source_version.file.name
    base = os.path.basename(src_name)
    new_version.file.save(base, source_version.file.open('rb'), save=False)
    new_version.save()
    client_doc.current_version = new_version
    client_doc.save(update_fields=['current_version', 'updated_at'])

    record_audit(
        action=DocumentAuditEvent.Action.CLIENT_ASSIGN,
        actor=actor,
        company=company,
        entity_type='ClientManagedDocument',
        entity_id=client_doc.pk,
        summary=f'Dodeljen {library_doc.code} → {company.name}',
        payload={
            'library_id': library_doc.pk,
            'library_version_id': source_version.pk,
            'organization_id': organization.pk if organization else None,
        },
    )
    if activate:
        set_client_document_active(actor, client_doc, active=True)
        approve_client_version(actor, new_version)
    return client_doc


@transaction.atomic
def create_client_only_document(
    actor,
    *,
    company,
    title: str,
    uploaded_file,
    organization=None,
    category=None,
    code: str = '',
    description: str = '',
):
    title = (title or '').strip()
    if not title:
        raise ValidationError({'title': 'Upiši naziv.'})
    _validate_extension(uploaded_file, ('pdf', 'docx'))
    if organization is not None and organization.company_id != company.pk:
        raise ValidationError({'organization': 'Lokacija ne pripada firmi.'})

    client_doc = ClientManagedDocument(
        company=company,
        organization=organization,
        code=(code or '').strip().upper(),
        title=title,
        category=category,
        description=(description or '').strip(),
        is_active=False,
        status=DocumentLifecycleStatus.DRAFT,
        created_by=actor,
        updated_by=actor,
    )
    client_doc.full_clean()
    client_doc.save()
    version = ClientManagedDocumentVersion(
        document=client_doc,
        company=company,
        version_number=1,
        file=uploaded_file,
        original_name=getattr(uploaded_file, 'name', '') or '',
        status=DocumentLifecycleStatus.DRAFT,
        change_note='Dokument samo za klijenta',
        created_by=actor,
    )
    version.save()
    client_doc.current_version = version
    client_doc.save(update_fields=['current_version', 'updated_at'])
    record_audit(
        action=DocumentAuditEvent.Action.CLIENT_CREATE,
        actor=actor,
        company=company,
        entity_type='ClientManagedDocument',
        entity_id=client_doc.pk,
        summary=f'Kreiran klijentski dokument {title}',
    )
    return client_doc


@transaction.atomic
def add_client_version(actor, doc: ClientManagedDocument, uploaded_file, *, change_note='',
                       make_current: bool = False):
    _validate_extension(uploaded_file, ('pdf', 'docx'))
    number = _next_version_number(doc.versions.all())
    version = ClientManagedDocumentVersion(
        document=doc,
        company_id=doc.company_id,
        version_number=number,
        file=uploaded_file,
        original_name=getattr(uploaded_file, 'name', '') or '',
        status=DocumentLifecycleStatus.DRAFT,
        change_note=(change_note or '').strip() or f'Verzija {number}',
        created_by=actor,
    )
    version.save()
    doc.updated_by = actor
    doc.save(update_fields=['updated_by', 'updated_at'])
    record_audit(
        action=DocumentAuditEvent.Action.CLIENT_VERSION,
        actor=actor,
        company=doc.company,
        entity_type='ClientManagedDocumentVersion',
        entity_id=version.pk,
        summary=f'Nova klijentska verzija {doc.title} v{number}',
    )
    if make_current:
        approve_client_version(actor, version)
    return version


@transaction.atomic
def approve_client_version(actor, version: ClientManagedDocumentVersion):
    doc = version.document
    ClientManagedDocumentVersion.objects.filter(
        document=doc,
        status=DocumentLifecycleStatus.CURRENT,
    ).exclude(pk=version.pk).update(status=DocumentLifecycleStatus.PREVIOUS)
    version.status = DocumentLifecycleStatus.CURRENT
    version.save(update_fields=['status'])
    doc.current_version = version
    doc.status = DocumentLifecycleStatus.CURRENT
    doc.updated_by = actor
    doc.save(update_fields=['current_version', 'status', 'updated_by', 'updated_at'])
    return version


@transaction.atomic
def set_client_document_active(actor, doc: ClientManagedDocument, *, active: bool):
    """Admin aktivacija = objavi klijentu (Opšti dokumenti). Ne dira Task Engine."""
    doc.is_active = active
    doc.updated_by = actor
    doc.save(update_fields=['is_active', 'updated_by', 'updated_at'])
    action = (
        DocumentAuditEvent.Action.CLIENT_ACTIVATE
        if active
        else DocumentAuditEvent.Action.CLIENT_DEACTIVATE
    )
    record_audit(
        action=action,
        actor=actor,
        company=doc.company,
        entity_type='ClientManagedDocument',
        entity_id=doc.pk,
        summary=('Aktiviran' if active else 'Deaktiviran') + f' · {doc.title}',
    )
    return doc


@transaction.atomic
def assign_library_to_all_clients(actor, library_doc: ManagedDocument, *, activate: bool = True):
    """
    Dodeli šablon svim aktivnim firmama (nivo firme).
    Idempotentno: postojeća ne-arhivirana kopija se ne duplira; po želji se aktivira.
    """
    from organizations.models import Company

    if library_doc.current_version_id is None or not library_doc.current_version.file:
        raise ValidationError('Šablon nema fajl za dodelu.')

    companies = list(
        Company.objects.filter(archived_at__isnull=True).order_by('name', 'id')
    )
    created = []
    skipped = []
    for company in companies:
        existing = (
            ClientManagedDocument.objects
            .filter(
                company=company,
                source_document=library_doc,
                organization__isnull=True,
            )
            .exclude(status=DocumentLifecycleStatus.ARCHIVED)
            .select_related('current_version')
            .first()
        )
        if existing is not None:
            skipped.append(existing)
            if activate and not existing.is_active:
                set_client_document_active(actor, existing, active=True)
            if (
                activate
                and existing.current_version_id
                and existing.current_version.status != DocumentLifecycleStatus.CURRENT
            ):
                approve_client_version(actor, existing.current_version)
            continue
        created.append(
            assign_library_to_client(
                actor,
                company=company,
                library_doc=library_doc,
                organization=None,
                activate=activate,
            )
        )

    record_audit(
        action=DocumentAuditEvent.Action.CLIENT_ASSIGN_ALL,
        actor=actor,
        entity_type='ManagedDocument',
        entity_id=library_doc.pk,
        summary=(
            f'Dodeljen {library_doc.code} svim klijentima '
            f'({len(created)} novo, {len(skipped)} već postoji)'
        ),
        payload={
            'created_ids': [doc.pk for doc in created],
            'skipped_ids': [doc.pk for doc in skipped],
            'activate': activate,
        },
    )
    return created, skipped


def visible_client_documents_for_tenant(organization):
    """
    Aktivni DMS dokumenti vidljivi klijentu na lokaciji:
    nivo firme (organization IS NULL) + dokumenti te lokacije.
    """
    if organization is None or organization.company_id is None:
        return ClientManagedDocument.objects.none()
    return (
        ClientManagedDocument.objects
        .filter(
            company_id=organization.company_id,
            is_active=True,
        )
        .exclude(status=DocumentLifecycleStatus.ARCHIVED)
        .filter(
            Q(organization__isnull=True) | Q(organization=organization)
        )
        .select_related('category', 'current_version', 'source_document', 'organization')
        .order_by('title', '-id')
    )


@transaction.atomic
def archive_client_document(actor, doc: ClientManagedDocument):
    doc.status = DocumentLifecycleStatus.ARCHIVED
    doc.is_active = False
    doc.updated_by = actor
    doc.save(update_fields=['status', 'is_active', 'updated_by', 'updated_at'])
    if doc.current_version_id:
        ClientManagedDocumentVersion.objects.filter(pk=doc.current_version_id).update(
            status=DocumentLifecycleStatus.ARCHIVED,
        )
    record_audit(
        action=DocumentAuditEvent.Action.CLIENT_ARCHIVE,
        actor=actor,
        company=doc.company,
        entity_type='ClientManagedDocument',
        entity_id=doc.pk,
        summary=f'Arhiviran · {doc.title}',
    )
    return doc


def client_documents_for_company(company):
    return (
        ClientManagedDocument.objects
        .filter(company=company)
        .select_related(
            'organization',
            'category',
            'source_document',
            'source_version',
            'current_version',
        )
        .order_by('title', '-id')
    )


def all_client_documents(*, q='', company_id=None, active=None):
    qs = (
        ClientManagedDocument.objects
        .select_related('company', 'organization', 'category', 'current_version', 'source_document')
    )
    q = (q or '').strip()
    if q:
        qs = qs.filter(
            Q(title__icontains=q)
            | Q(code__icontains=q)
            | Q(company__name__icontains=q)
        )
    if company_id:
        qs = qs.filter(company_id=company_id)
    if active is True:
        qs = qs.filter(is_active=True)
    elif active is False:
        qs = qs.filter(is_active=False)
    return qs.order_by('company__name', 'title')


@transaction.atomic
def create_custom_variable(actor, *, key, label, description='', value_kind=None,
                           binding=None):
    key = (key or '').strip().lower().replace(' ', '_')
    label = (label or '').strip()
    if not key:
        raise ValidationError({'key': 'Upiši ključ.'})
    if not label:
        raise ValidationError({'label': 'Upiši naziv.'})
    if DocumentVariable.objects.filter(key=key).exists():
        raise ValidationError({'key': 'Ključ već postoji.'})
    var = DocumentVariable(
        key=key,
        label=label,
        description=(description or '').strip(),
        source_kind=DocumentVariable.SourceKind.CUSTOM,
        value_kind=value_kind or DocumentVariable.ValueKind.TEXT,
        binding=binding or {
            'placeholder': '{{' + key + '}}',
            'docproperty': key.replace('_', ' ').title().replace(' ', ''),
        },
        sort_order=500,
        is_active=True,
    )
    var.save()
    record_audit(
        action=DocumentAuditEvent.Action.VARIABLE_CREATE,
        actor=actor,
        entity_type='DocumentVariable',
        entity_id=var.pk,
        summary=f'Kreirana promenljiva {var.key}',
    )
    return var


@transaction.atomic
def create_category(actor, *, code, name, description=''):
    code = (code or '').strip().lower()
    name = (name or '').strip()
    if not code or not name:
        raise ValidationError('Šifra i naziv su obavezni.')
    if DocumentLibraryCategory.objects.filter(code=code).exists():
        raise ValidationError({'code': 'Kategorija već postoji.'})
    cat = DocumentLibraryCategory.objects.create(
        code=code,
        name=name,
        description=(description or '').strip(),
        sort_order=100,
        is_active=True,
    )
    record_audit(
        action=DocumentAuditEvent.Action.CATEGORY_CREATE,
        actor=actor,
        entity_type='DocumentLibraryCategory',
        entity_id=cat.pk,
        summary=f'Kreirana kategorija {cat.code}',
    )
    return cat


def file_extension(name: str) -> str:
    return os.path.splitext(name or '')[1].lstrip('.').lower()
