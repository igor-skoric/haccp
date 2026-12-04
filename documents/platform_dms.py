"""Platform admin views za centralni DMS — samo platform_admin hub."""

from __future__ import annotations

import mimetypes
import os

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET, require_http_methods

from accounts.permissions import is_platform_admin
from organizations.models import Company

from .dms import (
    activate_library_document,
    add_client_version,
    add_library_version,
    all_client_documents,
    approve_client_version,
    approve_library_version,
    archive_client_document,
    archive_library_document,
    assign_library_to_all_clients,
    assign_library_to_client,
    delete_library_document,
    client_documents_for_company,
    create_category,
    create_client_only_document,
    create_custom_variable,
    create_library_document,
    ensure_dms_defaults,
    file_extension,
    record_audit,
    search_library,
    set_client_document_active,
    update_client_document_metadata,
    update_library_metadata,
)
from .dms_forms import (
    AssignFromLibraryForm,
    CategoryForm,
    ClientMetadataForm,
    ClientOnlyDocumentForm,
    ClientVersionForm,
    LibraryDocumentForm,
    LibraryMetadataForm,
    LibraryVersionForm,
    VariableForm,
)
from .general import (
    build_docx_bytes_preview_html,
    build_office_preview_html,
    document_preview_kind,
)
from .merge import (
    is_docx_name,
    is_pdf_name,
    merge_docx,
)
from .models import (
    ClientManagedDocument,
    ClientManagedDocumentVersion,
    DocumentAuditEvent,
    DocumentLibraryCategory,
    DocumentVariable,
    ManagedDocument,
    ManagedDocumentVersion,
)


def _require_hub(request):
    if getattr(request, 'impersonator', None) is not None:
        return False
    return is_platform_admin(request.user)


def _flatten_errors(exc):
    if hasattr(exc, 'message_dict'):
        items = []
        for messages_list in exc.message_dict.values():
            items.extend(str(item) for item in messages_list)
        return items
    if hasattr(exc, 'messages'):
        return [str(item) for item in exc.messages]
    return [str(exc)]


def _tabs(active):
    return [
        {
            'key': 'library',
            'label': 'Centralna biblioteka',
            'url': reverse('platform_documents') + '?tab=library',
            'on': active == 'library',
        },
        {
            'key': 'clients',
            'label': 'Dokumentacija klijenata',
            'url': reverse('platform_documents') + '?tab=clients',
            'on': active == 'clients',
        },
        {
            'key': 'variables',
            'label': 'Promenljiva polja',
            'url': reverse('platform_documents') + '?tab=variables',
            'on': active == 'variables',
        },
        {
            'key': 'history',
            'label': 'Istorija izmena',
            'url': reverse('platform_documents') + '?tab=history',
            'on': active == 'history',
        },
    ]


@login_required
@require_http_methods(['GET', 'POST'])
def platform_documents(request):
    if not _require_hub(request):
        return HttpResponseForbidden()
    from organizations.views import _clear_work_mode
    _clear_work_mode(request)
    ensure_dms_defaults()

    tab = (request.GET.get('tab') or 'library').strip()
    if tab not in {'library', 'clients', 'variables', 'history'}:
        tab = 'library'

    if request.method == 'POST':
        return _hub_post(request, tab)

    context = {
        'nav': 'documents',
        'dms_tabs': _tabs(tab),
        'dms_tab': tab,
        'categories': list(
            DocumentLibraryCategory.objects.filter(is_active=True).order_by('sort_order', 'name')
        ),
    }

    if tab == 'library':
        q = (request.GET.get('q') or '').strip()
        category_id = request.GET.get('category') or ''
        status = (request.GET.get('status') or '').strip()
        cat_pk = int(category_id) if str(category_id).isdigit() else None
        documents = list(search_library(q=q, category_id=cat_pk, status=status)[:200])
        context.update({
            'documents': documents,
            'q': q,
            'filter_category': category_id,
            'filter_status': status,
            'create_form': LibraryDocumentForm(),
            'category_form': CategoryForm(),
            'status_choices': ManagedDocument.TemplateStatus.choices,
        })
    elif tab == 'clients':
        q = (request.GET.get('q') or '').strip()
        company_id = request.GET.get('company') or ''
        active = request.GET.get('active')
        active_flag = None
        if active == '1':
            active_flag = True
        elif active == '0':
            active_flag = False
        co_pk = int(company_id) if str(company_id).isdigit() else None
        context.update({
            'client_docs': list(
                all_client_documents(q=q, company_id=co_pk, active=active_flag)[:300]
            ),
            'companies': list(Company.objects.order_by('name')[:500]),
            'q': q,
            'filter_company': company_id,
            'filter_active': active or '',
        })
    elif tab == 'variables':
        context.update({
            'variables': list(DocumentVariable.objects.order_by('sort_order', 'key')),
            'variable_form': VariableForm(),
        })
    else:
        context['events'] = list(
            DocumentAuditEvent.objects.select_related('actor', 'company')[:200]
        )

    # Read-only legacy katalog (DocumentTemplate) — i dalje vidljiv u biblioteci kao referenca.
    if tab == 'library':
        from .models import DocumentTemplate
        context['catalog_templates'] = list(
            DocumentTemplate.objects.order_by('sort_order', 'code')[:100]
        )

    return render(request, 'organizations/platform_documents.html', context)


def _hub_post(request, tab):
    action = (request.POST.get('action') or '').strip()
    try:
        if action == 'create_library':
            form = LibraryDocumentForm(request.POST, request.FILES)
            if not form.is_valid():
                for err in form.errors.values():
                    messages.error(request, '; '.join(str(e) for e in err))
                return redirect(reverse('platform_documents') + '?tab=library')
            create_library_document(
                request.user,
                code=form.cleaned_data['code'],
                title=form.cleaned_data['title'],
                category=form.cleaned_data['category'],
                description=form.cleaned_data.get('description') or '',
                note=form.cleaned_data.get('note') or '',
                uploaded_file=form.cleaned_data.get('file'),
            )
            messages.success(request, 'Šablon je kreiran (nacrt).')
            return redirect(reverse('platform_documents') + '?tab=library')

        if action == 'create_category':
            form = CategoryForm(request.POST)
            if not form.is_valid():
                messages.error(request, 'Proveri polja kategorije.')
                return redirect(reverse('platform_documents') + '?tab=library')
            create_category(
                request.user,
                code=form.cleaned_data['code'],
                name=form.cleaned_data['name'],
                description=form.cleaned_data.get('description') or '',
            )
            messages.success(request, 'Kategorija je dodata.')
            return redirect(reverse('platform_documents') + '?tab=library')

        if action == 'create_variable':
            form = VariableForm(request.POST)
            if not form.is_valid():
                messages.error(request, 'Proveri polja promenljive.')
                return redirect(reverse('platform_documents') + '?tab=variables')
            create_custom_variable(
                request.user,
                key=form.cleaned_data['key'],
                label=form.cleaned_data['label'],
                description=form.cleaned_data.get('description') or '',
                value_kind=form.cleaned_data['value_kind'],
            )
            messages.success(request, 'Promenljiva je dodata.')
            return redirect(reverse('platform_documents') + '?tab=variables')

        messages.error(request, 'Nepoznata radnja.')
    except ValidationError as exc:
        messages.error(request, '; '.join(_flatten_errors(exc)))
    return redirect(reverse('platform_documents') + f'?tab={tab}')


@login_required
@require_http_methods(['GET', 'POST'])
def platform_library_detail(request, pk):
    if not _require_hub(request):
        return HttpResponseForbidden()
    from organizations.views import _clear_work_mode
    _clear_work_mode(request)
    ensure_dms_defaults()
    doc = get_object_or_404(
        ManagedDocument.objects.select_related('category', 'current_version'),
        pk=pk,
    )
    meta_form = LibraryMetadataForm(initial={
        'code': doc.code,
        'title': doc.title,
        'category': doc.category_id,
        'description': doc.description,
        'note': doc.note,
    })
    version_form = LibraryVersionForm()

    if request.method == 'POST':
        action = (request.POST.get('action') or '').strip()
        try:
            if action == 'update_meta':
                meta_form = LibraryMetadataForm(request.POST)
                if meta_form.is_valid():
                    update_library_metadata(
                        request.user,
                        doc,
                        code=meta_form.cleaned_data['code'],
                        title=meta_form.cleaned_data['title'],
                        category=meta_form.cleaned_data['category'],
                        description=meta_form.cleaned_data.get('description') or '',
                        note=meta_form.cleaned_data.get('note') or '',
                    )
                    messages.success(request, 'Metapodaci sačuvani.')
                    return redirect('platform_library_detail', pk=doc.pk)
            elif action == 'add_version':
                version_form = LibraryVersionForm(request.POST, request.FILES)
                if version_form.is_valid():
                    add_library_version(
                        request.user,
                        doc,
                        version_form.cleaned_data['file'],
                        change_note=version_form.cleaned_data.get('change_note') or '',
                        make_current=bool(version_form.cleaned_data.get('make_current')),
                    )
                    messages.success(request, 'Nova verzija je otpremljena.')
                    return redirect('platform_library_detail', pk=doc.pk)
            elif action == 'approve_version':
                version = get_object_or_404(
                    ManagedDocumentVersion,
                    pk=request.POST.get('version_id'),
                    document=doc,
                )
                approve_library_version(request.user, version)
                messages.success(request, 'Verzija je označena kao važeća.')
                return redirect('platform_library_detail', pk=doc.pk)
            elif action == 'activate':
                activate_library_document(request.user, doc)
                messages.success(request, 'Šablon je aktiviran.')
                return redirect('platform_library_detail', pk=doc.pk)
            elif action == 'archive':
                archive_library_document(request.user, doc)
                messages.success(request, 'Šablon je arhiviran.')
                return redirect('platform_library_detail', pk=doc.pk)
            elif action == 'assign_all_clients':
                activate = request.POST.get('activate') == 'on'
                created, skipped = assign_library_to_all_clients(
                    request.user,
                    doc,
                    activate=activate,
                )
                messages.success(
                    request,
                    (
                        f'Šablon dodeljen: {len(created)} novih firmi, '
                        f'{len(skipped)} već imalo kopiju.'
                        + (' Dokumenti su objavljeni klijentima.' if activate else '')
                    ),
                )
                return redirect('platform_library_detail', pk=doc.pk)
            elif action == 'delete_library':
                if request.POST.get('confirm_delete') != 'on':
                    raise ValidationError(
                        'Potvrdi brisanje šablona (checkbox „Razumem da je brisanje trajno“).'
                    )
                copy_count = doc.client_copies.count()
                cascade = request.POST.get('cascade_client_copies') == 'on'
                keep_copies = request.POST.get('keep_client_copies') == 'on'
                if copy_count and not cascade and not keep_copies:
                    raise ValidationError(
                        'Šablon ima klijentske kopije. Izaberi da li da ih ostaviš '
                        'odvezane ili da ih obrišeš zajedno sa šablonom.'
                    )
                delete_library_document(
                    request.user,
                    doc,
                    cascade_client_copies=cascade,
                )
                if cascade and copy_count:
                    messages.success(
                        request,
                        f'Šablon i {copy_count} klijentskih kopija su obrisani.',
                    )
                elif copy_count:
                    messages.success(
                        request,
                        f'Šablon obrisan. {copy_count} klijentskih dokumenata ostaje '
                        'nezavisno (odvezano od šablona).',
                    )
                else:
                    messages.success(request, 'Šablon je obrisan.')
                return redirect(reverse('platform_documents') + '?tab=library')
            else:
                messages.error(request, 'Nepoznata radnja.')
        except ValidationError as exc:
            messages.error(request, '; '.join(_flatten_errors(exc)))

    versions = list(doc.versions.select_related('created_by'))
    client_copies_count = doc.client_copies.count()
    client_copies = list(
        doc.client_copies.select_related('company', 'organization')[:50]
    )
    companies = list(
        Company.objects.filter(archived_at__isnull=True).order_by('name', 'id')[:500]
    )
    from organizations.models import Organization

    locations = list(
        Organization.objects
        .filter(company_id__in=[c.pk for c in companies], archived_at__isnull=True)
        .order_by('name', 'id')
        .values('id', 'name', 'company_id')
    )
    preview_company_locations = {}
    for loc in locations:
        preview_company_locations.setdefault(str(loc['company_id']), []).append({
            'id': loc['id'],
            'name': loc['name'],
        })
    return render(request, 'organizations/platform_library_detail.html', {
        'nav': 'documents',
        'dms_tabs': _tabs('library'),
        'doc': doc,
        'versions': versions,
        'client_copies': client_copies,
        'client_copies_count': client_copies_count,
        'meta_form': meta_form,
        'version_form': version_form,
        'preview_companies': companies,
        'preview_company_locations': preview_company_locations,
        'can_assign_all': (
            doc.status == ManagedDocument.TemplateStatus.ACTIVE
            and doc.current_version_id is not None
        ),
        'back_url': reverse('platform_documents') + '?tab=library',
    })


@login_required
@require_http_methods(['GET', 'POST'])
def platform_client_document_detail(request, pk):
    if not _require_hub(request):
        return HttpResponseForbidden()
    from organizations.views import _clear_work_mode
    _clear_work_mode(request)
    doc = get_object_or_404(
        ClientManagedDocument.objects.select_related(
            'company', 'organization', 'category', 'source_document', 'current_version',
        ),
        pk=pk,
    )
    meta_form = ClientMetadataForm(
        company=doc.company,
        initial={
            'title': doc.title,
            'code': doc.code,
            'category': doc.category_id,
            'organization': doc.organization_id,
            'description': doc.description,
        },
    )
    version_form = ClientVersionForm()

    if request.method == 'POST':
        action = (request.POST.get('action') or '').strip()
        try:
            if action == 'update_meta':
                meta_form = ClientMetadataForm(request.POST, company=doc.company)
                if meta_form.is_valid():
                    update_client_document_metadata(
                        request.user,
                        doc,
                        title=meta_form.cleaned_data['title'],
                        code=meta_form.cleaned_data.get('code') or '',
                        category=meta_form.cleaned_data.get('category'),
                        description=meta_form.cleaned_data.get('description') or '',
                        organization=meta_form.cleaned_data.get('organization'),
                    )
                    messages.success(request, 'Metapodaci dokumenta su sačuvani.')
                    return redirect('platform_client_document_detail', pk=doc.pk)
                messages.error(request, 'Proveri metapodatke dokumenta.')
            elif action == 'add_version':
                version_form = ClientVersionForm(request.POST, request.FILES)
                if version_form.is_valid():
                    add_client_version(
                        request.user,
                        doc,
                        version_form.cleaned_data['file'],
                        change_note=version_form.cleaned_data.get('change_note') or '',
                        make_current=bool(version_form.cleaned_data.get('make_current')),
                    )
                    messages.success(request, 'Nova verzija fajla je otpremljena.')
                    return redirect('platform_client_document_detail', pk=doc.pk)
                messages.error(request, 'Proveri fajl nove verzije.')
            elif action == 'approve_version':
                version = get_object_or_404(
                    ClientManagedDocumentVersion,
                    pk=request.POST.get('version_id'),
                    document=doc,
                    company=doc.company,
                )
                approve_client_version(request.user, version)
                messages.success(request, 'Verzija je označena kao važeća.')
                return redirect('platform_client_document_detail', pk=doc.pk)
            elif action == 'activate':
                set_client_document_active(request.user, doc, active=True)
                messages.success(request, 'Dokument je objavljen klijentu.')
                return redirect('platform_client_document_detail', pk=doc.pk)
            elif action == 'deactivate':
                set_client_document_active(request.user, doc, active=False)
                messages.success(request, 'Dokument je sakriven od klijenta.')
                return redirect('platform_client_document_detail', pk=doc.pk)
            elif action == 'archive':
                archive_client_document(request.user, doc)
                messages.success(request, 'Dokument je arhiviran.')
                return redirect('platform_client_document_detail', pk=doc.pk)
            else:
                messages.error(request, 'Nepoznata radnja.')
        except ValidationError as exc:
            messages.error(request, '; '.join(_flatten_errors(exc)))

    return render(request, 'organizations/platform_client_document_detail.html', {
        'nav': 'documents',
        'dms_tabs': _tabs('clients'),
        'doc': doc,
        'versions': list(doc.versions.select_related('created_by')),
        'meta_form': meta_form,
        'version_form': version_form,
        'back_url': reverse('platform_client_detail', args=[doc.company_id]),
    })


def handle_company_documentation_post(request, company):
    """POST akcije sa client detail sekcije Dokumentacija. Vraća redirect ili None."""
    action = (request.POST.get('action') or '').strip()
    if action not in {
        'assign_from_library',
        'create_client_document',
        'activate_client_document',
        'deactivate_client_document',
        'archive_client_document',
    }:
        return None

    ensure_dms_defaults()
    try:
        if action == 'assign_from_library':
            form = AssignFromLibraryForm(request.POST, company=company)
            if not form.is_valid():
                messages.error(request, 'Proveri izbor šablona.')
                return redirect('platform_client_detail', pk=company.pk)
            activated = bool(form.cleaned_data.get('activate'))
            assign_library_to_client(
                request.user,
                company=company,
                library_doc=form.cleaned_data['library_document'],
                organization=form.cleaned_data.get('organization'),
                activate=activated,
            )
            if activated:
                messages.success(
                    request,
                    'Dokument je dodat i objavljen klijentu na Opšti dokumenti.',
                )
            else:
                messages.success(
                    request,
                    'Dokument je dodat (neaktivan). Aktiviraj ga da ga klijent vidi.',
                )
            return redirect('platform_client_detail', pk=company.pk)

        if action == 'create_client_document':
            form = ClientOnlyDocumentForm(request.POST, request.FILES, company=company)
            if not form.is_valid():
                messages.error(request, 'Proveri polja dokumenta.')
                return redirect('platform_client_detail', pk=company.pk)
            create_client_only_document(
                request.user,
                company=company,
                title=form.cleaned_data['title'],
                uploaded_file=form.cleaned_data['file'],
                organization=form.cleaned_data.get('organization'),
                category=form.cleaned_data.get('category'),
                code=form.cleaned_data.get('code') or '',
                description=form.cleaned_data.get('description') or '',
            )
            messages.success(request, 'Dokument samo za ovog klijenta je sačuvan.')
            return redirect('platform_client_detail', pk=company.pk)

        doc = get_object_or_404(
            ClientManagedDocument,
            pk=request.POST.get('document_id'),
            company=company,
        )
        if action == 'activate_client_document':
            set_client_document_active(request.user, doc, active=True)
            messages.success(request, 'Dokument objavljen klijentu.')
        elif action == 'deactivate_client_document':
            set_client_document_active(request.user, doc, active=False)
            messages.success(request, 'Dokument sakriven od klijenta.')
        elif action == 'archive_client_document':
            archive_client_document(request.user, doc)
            messages.success(request, 'Dokument arhiviran.')
        return redirect('platform_client_detail', pk=company.pk)
    except ValidationError as exc:
        messages.error(request, '; '.join(_flatten_errors(exc)))
        return redirect('platform_client_detail', pk=company.pk)


def company_documentation_context(company):
    ensure_dms_defaults()
    return {
        'managed_docs': list(client_documents_for_company(company)),
        'assign_form': AssignFromLibraryForm(company=company),
        'client_doc_form': ClientOnlyDocumentForm(company=company),
        'library_active_count': ManagedDocument.objects.filter(
            status=ManagedDocument.TemplateStatus.ACTIVE,
        ).count(),
    }


def _serve_version_file(request, version, *, as_attachment, company=None, audit_action=None):
    if not version.file:
        raise Http404
    if company is not None and getattr(version, 'company_id', None) not in (None, company.pk):
        raise Http404
    filename = version.original_name or os.path.basename(version.file.name)
    content_type, _ = mimetypes.guess_type(filename)
    if not content_type:
        content_type, _ = mimetypes.guess_type(version.file.name)
    if not content_type:
        content_type = 'application/octet-stream'
    if audit_action:
        record_audit(
            action=audit_action,
            actor=request.user,
            company=company,
            entity_type=version.__class__.__name__,
            entity_id=version.pk,
            summary=f'{"Preuzimanje" if as_attachment else "Pregled"} · {filename}',
        )
    response = FileResponse(
        version.file.open('rb'),
        as_attachment=as_attachment,
        filename=filename,
        content_type=content_type,
    )
    if not as_attachment:
        response['Content-Disposition'] = f'inline; filename="{filename}"'
        response['X-Frame-Options'] = 'SAMEORIGIN'
        response.headers['X-Frame-Options'] = 'SAMEORIGIN'
    return response


@login_required
@require_GET
def platform_library_download(request, pk, version_id):
    if not _require_hub(request):
        return HttpResponseForbidden()
    version = get_object_or_404(
        ManagedDocumentVersion.objects.select_related('document'),
        pk=version_id,
        document_id=pk,
    )
    return _serve_version_file(
        request,
        version,
        as_attachment=True,
        audit_action=DocumentAuditEvent.Action.DOWNLOAD,
    )


@xframe_options_sameorigin
@login_required
@require_GET
def platform_library_preview(request, pk, version_id):
    if not _require_hub(request):
        return HttpResponseForbidden()
    version = get_object_or_404(
        ManagedDocumentVersion.objects.select_related('document'),
        pk=version_id,
        document_id=pk,
    )
    # Reuse general preview helpers via duck-typing (title/original_name/file).
    class _Proxy:
        pass
    proxy = _Proxy()
    proxy.title = version.document.title
    proxy.original_name = version.original_name
    proxy.file = version.file
    kind = document_preview_kind(proxy)
    record_audit(
        action=DocumentAuditEvent.Action.PREVIEW,
        actor=request.user,
        entity_type='ManagedDocumentVersion',
        entity_id=version.pk,
        summary=f'Pregled · {version.document.code}',
    )
    if kind == 'office' and file_extension(version.original_name or version.file.name) == 'docx':
        response = HttpResponse(
            build_office_preview_html(
                proxy,
                banner='Šablon bez merge-a. Za popunjena polja koristi „Pregled sa podacima“.',
            ),
            content_type='text/html; charset=utf-8',
        )
        response['X-Frame-Options'] = 'SAMEORIGIN'
        return response
    return _serve_version_file(request, version, as_attachment=False)


@xframe_options_sameorigin
@login_required
@require_GET
def platform_library_preview_filled(request, pk, version_id):
    """Pregled / preuzimanje DOCX sa popunjenim promenljivim (kontekst klijent/lokacija)."""
    if not _require_hub(request):
        return HttpResponseForbidden()
    version = get_object_or_404(
        ManagedDocumentVersion.objects.select_related('document'),
        pk=version_id,
        document_id=pk,
    )
    return _respond_filled_preview(
        request,
        version=version,
        title=version.document.title,
        library_document=version.document,
        company=_company_from_request(request),
        organization=_organization_from_request(request),
        require_company=True,
    )


@login_required
@require_GET
def platform_client_doc_download(request, pk, version_id):
    if not _require_hub(request):
        return HttpResponseForbidden()
    doc = get_object_or_404(ClientManagedDocument, pk=pk)
    version = get_object_or_404(
        ClientManagedDocumentVersion,
        pk=version_id,
        document=doc,
        company_id=doc.company_id,
    )
    return _serve_version_file(
        request,
        version,
        as_attachment=True,
        company=doc.company,
        audit_action=DocumentAuditEvent.Action.DOWNLOAD,
    )


@xframe_options_sameorigin
@login_required
@require_GET
def platform_client_doc_preview(request, pk, version_id):
    if not _require_hub(request):
        return HttpResponseForbidden()
    doc = get_object_or_404(ClientManagedDocument, pk=pk)
    version = get_object_or_404(
        ClientManagedDocumentVersion,
        pk=version_id,
        document=doc,
        company_id=doc.company_id,
    )

    class _Proxy:
        pass
    proxy = _Proxy()
    proxy.title = doc.title
    proxy.original_name = version.original_name
    proxy.file = version.file
    kind = document_preview_kind(proxy)
    record_audit(
        action=DocumentAuditEvent.Action.PREVIEW,
        actor=request.user,
        company=doc.company,
        entity_type='ClientManagedDocumentVersion',
        entity_id=version.pk,
        summary=f'Pregled · {doc.title}',
    )
    if kind == 'office' and file_extension(version.original_name or version.file.name) == 'docx':
        response = HttpResponse(
            build_office_preview_html(
                proxy,
                banner='Šablon bez merge-a. Za popunjena polja koristi „Pregled sa podacima“.',
            ),
            content_type='text/html; charset=utf-8',
        )
        response['X-Frame-Options'] = 'SAMEORIGIN'
        return response
    return _serve_version_file(request, version, as_attachment=False, company=doc.company)


@xframe_options_sameorigin
@login_required
@require_GET
def platform_client_doc_preview_filled(request, pk, version_id):
    if not _require_hub(request):
        return HttpResponseForbidden()
    doc = get_object_or_404(
        ClientManagedDocument.objects.select_related('company', 'organization', 'source_document'),
        pk=pk,
    )
    version = get_object_or_404(
        ClientManagedDocumentVersion,
        pk=version_id,
        document=doc,
        company_id=doc.company_id,
    )
    return _respond_filled_preview(
        request,
        version=version,
        title=doc.title,
        library_document=doc.source_document,
        client_document=doc,
        company=doc.company,
        organization=doc.organization,
        require_company=False,
    )


def _company_from_request(request):
    raw = (request.GET.get('company_id') or request.GET.get('company') or '').strip()
    if not raw.isdigit():
        return None
    return Company.objects.filter(pk=int(raw)).first()


def _organization_from_request(request):
    from organizations.models import Organization

    raw = (request.GET.get('organization_id') or request.GET.get('organization') or '').strip()
    if not raw.isdigit():
        return None
    return Organization.objects.select_related('company').filter(pk=int(raw)).first()


def _respond_filled_preview(
    request,
    *,
    version,
    title: str,
    company=None,
    organization=None,
    library_document=None,
    client_document=None,
    require_company: bool = False,
):
    filename = version.original_name or os.path.basename(version.file.name)
    as_docx = (request.GET.get('as') or '').strip().lower() in {'docx', 'file', 'download'}

    if organization is not None and company is not None:
        if organization.company_id != company.pk:
            return HttpResponse(
                'Lokacija ne pripada izabranoj firmi.',
                status=400,
                content_type='text/plain; charset=utf-8',
            )
    if organization is not None and company is None:
        company = organization.company
    if require_company and company is None:
        return HttpResponse(
            'Za pregled sa podacima izaberi klijenta (company_id).',
            status=400,
            content_type='text/plain; charset=utf-8',
        )

    record_audit(
        action=DocumentAuditEvent.Action.PREVIEW,
        actor=request.user,
        company=company,
        entity_type=version.__class__.__name__,
        entity_id=version.pk,
        summary=f'Pregled sa podacima · {title}',
        payload={
            'filled': True,
            'company_id': getattr(company, 'pk', None),
            'organization_id': getattr(organization, 'pk', None),
            'as': 'docx' if as_docx else 'html',
        },
    )

    if is_pdf_name(filename, getattr(version.file, 'name', '')):
        note = (
            'PDF pregled bez merge-a — promenljiva polja se ne popunjavaju u PDF-u. '
            'Koristi DOCX šablon za pregled sa podacima.'
        )
        if as_docx:
            return HttpResponse(note, status=415, content_type='text/plain; charset=utf-8')
        # Serviraj PDF inline uz jasnu napomenu u HTML omotaču nije pogodna —
        # vraćamo plain text banner + link nije; za admin UX: HTML poruka.
        html = (
            '<!doctype html><html lang="sr"><head><meta charset="utf-8">'
            f'<title>{title}</title></head><body style="font:15px/1.5 system-ui;padding:1.25rem">'
            f'<h1>{title}</h1><p>{note}</p>'
            '<p>Običan pregled PDF-a ostaje na dugmetu „Pregled“.</p>'
            '</body></html>'
        )
        return HttpResponse(html, content_type='text/html; charset=utf-8')

    if not is_docx_name(filename, getattr(version.file, 'name', '')):
        return HttpResponse(
            'Merge je podržan samo za DOCX.',
            status=415,
            content_type='text/plain; charset=utf-8',
        )

    if not version.file:
        raise Http404

    merged = merge_docx(
        version.file,
        company=company,
        organization=organization,
        library_document=library_document,
        client_document=client_document,
    )
    download_name = _filled_filename(filename)

    if as_docx:
        response = HttpResponse(
            merged.content,
            content_type=(
                'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
            ),
        )
        response['Content-Disposition'] = f'attachment; filename="{download_name}"'
        return response

    context_bits = []
    if company is not None:
        context_bits.append(company.name)
    if organization is not None:
        context_bits.append(organization.name)
    context_label = ' · '.join(context_bits) if context_bits else 'bez konteksta'
    filled_count = sum(1 for item in merged.values if (item.text or '').strip())
    banner = (
        f'Pregled sa podacima ({context_label}). '
        f'Popunjeno polja: {filled_count}/{len(merged.values)}. '
        'Preuzmi merge-ovani DOCX preko dugmeta „Preuzmi DOCX sa podacima“.'
    )
    html = build_docx_bytes_preview_html(
        merged.content,
        title=title,
        name=download_name,
        banner=banner,
    )
    response = HttpResponse(html, content_type='text/html; charset=utf-8')
    response['X-Frame-Options'] = 'SAMEORIGIN'
    return response


def _filled_filename(original: str) -> str:
    base = original or 'dokument.docx'
    if base.lower().endswith('.docx'):
        return base[:-5] + '-popunjeno.docx'
    return base + '-popunjeno.docx'
