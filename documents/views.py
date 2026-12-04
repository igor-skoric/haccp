import copy
import mimetypes
import os

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.models import Count, Q
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.permissions import can_operate, require_tenant

from .checklist import (
    annotate_progress,
    clean_answers,
    clean_notes,
    is_checklist,
    is_complete,
    present_run,
    progress_counts,
)
from .dms import visible_client_documents_for_tenant
from .forms import CustomGeneralDocumentForm, GeneralDocumentUploadForm
from .formatting import format_fixed_document
from .general import (
    FIXED_SLOT_TOTAL,
    add_custom_document,
    annotate_preview,
    build_docx_bytes_preview_html,
    build_office_preview_html,
    document_preview_kind,
    general_slot_board,
    replace_document_file,
    upsert_fixed_document,
)
from .merge import is_docx_name, is_pdf_name, merge_docx
from .kinds import KIND_BY_CODE, KINDS
from .models import DocumentTemplate, InspectionRecord, OrganizationGeneralDocument


@login_required
def library(request, kind):
    meta = KIND_BY_CODE[kind]
    documents = list(
        DocumentTemplate.objects.filter(kind=kind).order_by('-is_fixed', 'sort_order')
    )
    annotate_progress(documents, getattr(request, 'tenant', None))
    return render(request, 'documents/list.html', {
        'meta': meta,
        'documents': documents,
        'nav': 'docs',
        'back_url': reverse('dashboard'),
    })


@login_required
@require_http_methods(['GET', 'POST'])
def detail(request, code):
    document = get_object_or_404(DocumentTemplate, code=code)
    if is_checklist(document):
        return _checklist_index(request, document)
    meta = KIND_BY_CODE[document.kind]
    view = {'mode': 'empty', 'blocks': []}
    if document.is_fixed and (document.body or document.checklist):
        view = format_fixed_document(
            document.code,
            document.body,
            kind=document.kind,
            checklist=document.checklist,
            party=request.GET.get('tip'),
        )
    return render(request, 'documents/detail.html', {
        'document': document,
        'meta': meta,
        'nav': 'docs',
        'back_url': reverse(meta['url_name']),
        'view': view,
    })


def _checklist_index(request, document):
    meta = KIND_BY_CODE[document.kind]
    tenant = getattr(request, 'tenant', None)
    writable = can_operate(request.user, tenant)
    if request.method == 'POST':
        if not writable or request.POST.get('action') != 'start':
            return render(request, '403.html', status=403)
        record = InspectionRecord.objects.create(
            organization=tenant,
            template=document,
            snapshot=copy.deepcopy(document.checklist),
            created_by=request.user,
            updated_by=request.user,
            status=InspectionRecord.Status.OPEN,
        )
        return redirect('inspection_run', code=document.code, pk=record.pk)
    runs = []
    if tenant is not None:
        runs = list(
            InspectionRecord.objects.filter(organization=tenant, template=document)
            .select_related('created_by', 'completed_by')
        )
        for run in runs:
            run.progress_done, run.progress_total = progress_counts(
                run.snapshot or document.checklist,
                run.answers,
            )
    return render(request, 'documents/detail.html', {
        'document': document,
        'meta': meta,
        'nav': 'docs',
        'back_url': reverse(meta['url_name']),
        'runs': runs,
        'writable': writable,
        'view': {
            'mode': 'checklist_index',
            'subject': tenant.name if tenant else '',
        },
    })


@login_required
@require_http_methods(['GET', 'POST'])
def inspection_run(request, code, pk):
    document = get_object_or_404(DocumentTemplate, code=code)
    if not is_checklist(document):
        raise Http404
    tenant = getattr(request, 'tenant', None)
    if tenant is None:
        raise Http404
    if request.method == 'POST':
        return _save_run(request, document, pk, tenant)
    record = get_object_or_404(
        InspectionRecord.objects.select_related('created_by', 'completed_by'),
        pk=pk,
        template=document,
        organization=tenant,
    )
    return _render_run(request, document, record, tenant)


def _save_run(request, document, pk, tenant):
    if not can_operate(request.user, tenant):
        return render(request, '403.html', status=403)
    with transaction.atomic():
        queryset = InspectionRecord.objects.filter(
            pk=pk,
            template=document,
            organization=tenant,
        )
        if connection.features.has_select_for_update:
            queryset = queryset.select_for_update()
        record = queryset.first()
        if record is None:
            raise Http404
        if record.status != InspectionRecord.Status.OPEN:
            return render(request, '403.html', status=403)
        checklist = record.snapshot or document.checklist
        answers = clean_answers(checklist, request.POST)
        notes = clean_notes(checklist, request.POST)
        remarks = (request.POST.get('remarks') or '').strip()
        record.answers = answers
        record.notes = notes
        record.remarks = remarks
        record.updated_by = request.user
        if request.POST.get('action') == 'complete':
            if not is_complete(checklist, answers):
                record.save(update_fields=[
                    'answers', 'notes', 'remarks', 'updated_at', 'updated_by',
                ])
                messages.error(
                    request,
                    'Kontrola može da se završi tek kada su sva pitanja odgovorena.',
                )
                return redirect('inspection_run', code=document.code, pk=record.pk)
            record.status = InspectionRecord.Status.DONE
            record.completed_by = request.user
            record.completed_at = timezone.now()
            record.save(update_fields=[
                'answers', 'notes', 'remarks', 'status',
                'completed_by', 'completed_at', 'updated_at', 'updated_by',
            ])
            messages.success(request, 'Kontrola je završena.')
            return redirect('document', code=document.code)
        record.save(update_fields=[
            'answers', 'notes', 'remarks', 'updated_at', 'updated_by',
        ])
    messages.success(request, 'Kontrola je sačuvana.')
    return redirect('document', code=document.code)


def _render_run(request, document, record, tenant):
    meta = KIND_BY_CODE[document.kind]
    writable = (
        can_operate(request.user, tenant)
        and record.status == InspectionRecord.Status.OPEN
    )
    return render(request, 'documents/inspection_run.html', {
        'document': document,
        'run': record,
        'meta': meta,
        'nav': 'docs',
        'back_url': reverse('document', args=[document.code]),
        'view': present_run(document, record, tenant=tenant, writable=writable),
    })


def library_counts(organization=None):
    rows = (
        DocumentTemplate.objects.values('kind')
        .annotate(
            total=Count('id'),
            fixed=Count('id', filter=Q(is_fixed=True)),
        )
    )
    by_kind = {row['kind']: row for row in rows}
    filled = 0
    if organization is not None:
        filled = (
            OrganizationGeneralDocument.objects
            .filter(
                organization=organization,
                slot__in=OrganizationGeneralDocument.FIXED_SLOTS,
            )
            .count()
        )
    cards = [{
        'code': 'OG',
        'label': 'Opšti dokumenti',
        'url_name': 'general_documents',
        'fixed': filled,
        'total': FIXED_SLOT_TOTAL,
        'stat_label': f'{filled}/{FIXED_SLOT_TOTAL} obaveznih',
    }]
    for item in KINDS:
        stats = by_kind.get(item['code'], {'total': 0, 'fixed': 0})
        cards.append({**item, **stats})
    return cards


@login_required
@require_tenant
@require_http_methods(['GET', 'POST'])
def general_documents(request):
    org = request.tenant
    writable = can_operate(request.user, org)
    upload_form = GeneralDocumentUploadForm()
    custom_form = CustomGeneralDocumentForm()

    if request.method == 'POST':
        if not writable:
            return render(request, '403.html', status=403)
        action = request.POST.get('action')
        if action == 'upload':
            upload_form = GeneralDocumentUploadForm(request.POST, request.FILES)
            slot = (request.POST.get('slot') or '').strip()
            if upload_form.is_valid():
                try:
                    upsert_fixed_document(
                        org,
                        request.user,
                        slot=slot,
                        uploaded_file=upload_form.cleaned_data['file'],
                    )
                except ValidationError as exc:
                    messages.error(request, '; '.join(_flatten_errors(exc)))
                else:
                    messages.success(request, 'Dokument je sačuvan.')
                    return redirect('general_documents')
        elif action == 'replace':
            upload_form = GeneralDocumentUploadForm(request.POST, request.FILES)
            doc = get_object_or_404(
                OrganizationGeneralDocument,
                pk=request.POST.get('document_id'),
                organization=org,
            )
            if upload_form.is_valid():
                try:
                    replace_document_file(
                        org,
                        request.user,
                        doc,
                        upload_form.cleaned_data['file'],
                    )
                except ValidationError as exc:
                    messages.error(request, '; '.join(_flatten_errors(exc)))
                else:
                    messages.success(request, 'Dokument je zamenjen.')
                    return redirect('general_documents')
        elif action == 'add_custom':
            custom_form = CustomGeneralDocumentForm(request.POST, request.FILES)
            if custom_form.is_valid():
                try:
                    add_custom_document(
                        org,
                        request.user,
                        title=custom_form.cleaned_data['title'],
                        uploaded_file=custom_form.cleaned_data['file'],
                    )
                except ValidationError as exc:
                    messages.error(request, '; '.join(_flatten_errors(exc)))
                else:
                    messages.success(request, 'Dokument je dodat.')
                    return redirect('general_documents')
        elif action == 'delete':
            doc = get_object_or_404(
                OrganizationGeneralDocument,
                pk=request.POST.get('document_id'),
                organization=org,
            )
            doc.delete()
            messages.success(request, 'Dokument je obrisan.')
            return redirect('general_documents')
        else:
            messages.error(request, 'Nepoznata radnja.')

    board = general_slot_board(org)
    managed_docs = _annotate_managed_docs_for_client(
        visible_client_documents_for_tenant(org)
    )
    return render(request, 'documents/general.html', {
        'nav': 'docs',
        'back_url': reverse('dashboard'),
        'writable': writable,
        'board': board,
        'managed_docs': managed_docs,
        'upload_form': upload_form,
        'custom_form': custom_form,
        'show_custom_form': custom_form.is_bound and custom_form.errors,
    })


def _annotate_managed_docs_for_client(queryset):
    """Pripremi DMS dokumente za isti preview UX kao Opšti dokumenti."""
    docs = list(queryset)
    for doc in docs:
        version = doc.current_version
        if version is None or not version.file:
            doc.preview_kind = 'file'
            doc.preview_ext = 'FILE'
            doc.original_name = ''
            doc.file = None
            continue
        # Privremeno mapiranje na interfejs koji general.annotate_preview očekuje.
        doc.file = version.file
        doc.original_name = version.original_name or os.path.basename(version.file.name)
        annotate_preview(doc)
    return docs


def _client_managed_document_for_tenant(organization, pk):
    return get_object_or_404(
        visible_client_documents_for_tenant(organization),
        pk=pk,
    )


@xframe_options_sameorigin
@require_tenant
@require_GET
def general_document_preview(request, pk):
    org = request.tenant
    doc = get_object_or_404(
        OrganizationGeneralDocument,
        pk=pk,
        organization=org,
    )
    if not doc.file:
        raise Http404
    if document_preview_kind(doc) == 'office':
        response = HttpResponse(
            build_office_preview_html(doc),
            content_type='text/html; charset=utf-8',
        )
        response['X-Frame-Options'] = 'SAMEORIGIN'
        return response
    return _serve_general_document(request, pk, as_attachment=False)


@login_required
@require_tenant
@require_GET
def general_document_download(request, pk):
    return _serve_general_document(request, pk, as_attachment=True)


@xframe_options_sameorigin
@login_required
@require_tenant
@require_GET
def managed_document_preview(request, pk):
    org = request.tenant
    doc = _client_managed_document_for_tenant(org, pk)
    version = doc.current_version
    if version is None or not version.file:
        raise Http404
    # Adapter za office preview helper.
    adapter = type('ManagedPreview', (), {})()
    adapter.file = version.file
    adapter.original_name = version.original_name or ''
    adapter.title = doc.title
    filename = version.original_name or getattr(version.file, 'name', '')
    # DOCX: merge promenljivih za tenant (firma/lokacija) pa HTML pregled.
    if is_docx_name(filename) and document_preview_kind(adapter) == 'office':
        as_docx = (request.GET.get('as') or '').strip().lower() in {'docx', 'file', 'download'}
        merged = merge_docx(
            version.file,
            company=org.company,
            organization=org,
            library_document=doc.source_document,
            client_document=doc,
        )
        download_name = (
            (filename[:-5] + '-popunjeno.docx')
            if filename.lower().endswith('.docx')
            else (filename + '-popunjeno.docx')
        )
        if as_docx:
            response = HttpResponse(
                merged.content,
                content_type=(
                    'application/vnd.openxmlformats-officedocument'
                    '.wordprocessingml.document'
                ),
            )
            response['Content-Disposition'] = f'attachment; filename="{download_name}"'
            return response
        filled = sum(1 for item in merged.values if (item.text or '').strip())
        html = build_docx_bytes_preview_html(
            merged.content,
            title=doc.title,
            name=download_name,
            banner=(
                f'Pregled sa podacima objekta. Popunjeno: {filled}/{len(merged.values)}.'
            ),
        )
        response = HttpResponse(html, content_type='text/html; charset=utf-8')
        response['X-Frame-Options'] = 'SAMEORIGIN'
        return response
    if is_pdf_name(filename):
        # PDF nema merge — jasno u HTML banneru nije; servi fajl kao i ranije.
        pass
    if document_preview_kind(adapter) == 'office':
        response = HttpResponse(
            build_office_preview_html(adapter),
            content_type='text/html; charset=utf-8',
        )
        response['X-Frame-Options'] = 'SAMEORIGIN'
        return response
    return _serve_managed_document_version(version, as_attachment=False)


@login_required
@require_tenant
@require_GET
def managed_document_download(request, pk):
    org = request.tenant
    doc = _client_managed_document_for_tenant(org, pk)
    version = doc.current_version
    if version is None or not version.file:
        raise Http404
    return _serve_managed_document_version(version, as_attachment=True)


def _serve_general_document(request, pk, *, as_attachment):
    org = request.tenant
    doc = get_object_or_404(
        OrganizationGeneralDocument,
        pk=pk,
        organization=org,
    )
    if not doc.file:
        raise Http404
    filename = doc.original_name or os.path.basename(doc.file.name)
    content_type, _ = mimetypes.guess_type(filename)
    if not content_type:
        content_type, _ = mimetypes.guess_type(doc.file.name)
    if not content_type:
        content_type = 'application/octet-stream'
    response = FileResponse(
        doc.file.open('rb'),
        as_attachment=as_attachment,
        filename=filename,
        content_type=content_type,
    )
    if not as_attachment:
        response['Content-Disposition'] = f'inline; filename="{filename}"'
        response['X-Frame-Options'] = 'SAMEORIGIN'
        # FileResponse može da prosledi middleware DENY ako header kasnije nestane.
        response.headers['X-Frame-Options'] = 'SAMEORIGIN'
    return response


def _serve_managed_document_version(version, *, as_attachment):
    filename = version.original_name or os.path.basename(version.file.name)
    content_type, _ = mimetypes.guess_type(filename)
    if not content_type:
        content_type, _ = mimetypes.guess_type(version.file.name)
    if not content_type:
        content_type = 'application/octet-stream'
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


def _flatten_errors(exc):
    if hasattr(exc, 'message_dict'):
        items = []
        for messages_list in exc.message_dict.values():
            items.extend(str(item) for item in messages_list)
        return items
    if hasattr(exc, 'messages'):
        return [str(item) for item in exc.messages]
    return [str(exc)]
