from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import User
from accounts.permissions import can_configure, is_platform_admin, require_configure
from ops.models import ColdSpot, OrganizationTask
from ops.scheduling import assign_organization_tasks
from ops.temperatures import (
    create_measurement_position,
    ensure_cold_spots,
    limits_for_spot,
    set_cold_spot_active,
    update_cold_spot_config,
)

from .access import (
    ACTIVE_LOCATION_SESSION_KEY,
    WORK_MODE_SESSION_KEY,
    accessible_locations,
    can_add_location,
    can_edit_company_details,
)
from .archiving import (
    archive_company,
    archive_organization,
    organization_archive_preflight,
    reactivate_organization,
)
from .forms import (
    AlarmsSettingsForm,
    ColdSpotConfigForm,
    CompanyMemberEditForm,
    CompanyMemberForm,
    MeasurementPositionForm,
    CompanyNameForm,
    LocationForm,
    CustomOrganizationTaskForm,
    OrganizationTaskSettingsForm,
    PlatformCreateClientForm,
    RoomForm,
    SensorSettingsForm,
    TemperatureSettingsForm,
)
from .models import (
    Company,
    Membership,
    Organization,
    OrganizationSettings,
    PlatformSupportEvent,
    Room,
)
from .locations import create_location
from .members import (
    can_manage_company_users,
    create_company_user,
    deactivate_company_member,
    list_company_members,
    update_company_user,
)
from .platform import (
    companies_with_location_counts,
    create_platform_client,
    platform_overview_stats,
    platform_recent_activities,
    reactivate_company,
)
from .rooms import create_room, delete_room, list_rooms, update_room


def _summary_alarms(cfg):
    return 'Uključeni' if cfg.alarms_enabled else 'Isključeni'


def _summary_temperature(cfg):
    return f'{cfg.temp_min_c}–{cfg.temp_max_c} °C'


def _summary_sensors(cfg):
    return f'{cfg.sensor_stale_minutes} min'


SECTIONS = (
    {
        'slug': 'alarmi',
        'title': 'Alarmi',
        'icon': 'bell',
        'form': AlarmsSettingsForm,
        'summary': _summary_alarms,
    },
    {
        'slug': 'temperatura',
        'title': 'Temperatura',
        'icon': 'thermometer',
        'form': TemperatureSettingsForm,
        'summary': _summary_temperature,
    },
    {
        'slug': 'senzori',
        'title': 'Senzori',
        'icon': 'sensor',
        'form': SensorSettingsForm,
        'summary': _summary_sensors,
    },
)
SECTION_BY_SLUG = {item['slug']: item for item in SECTIONS}


def _settings_target(request):
    user = request.user
    if user.organization_id is None and (
        user.is_superuser or user.role == User.Role.PLATFORM_ADMIN
    ):
        organizations = list(
            Organization.objects.select_related('industry', 'company').order_by('name')
        )
        return request.tenant, organizations
    return request.tenant, None


def _location_context(request, org):
    if org is None or not org.company_id:
        return [], None, None
    company = org.company
    locations = list(company.locations.select_related('industry').order_by('name', 'pk'))
    form = None
    if can_add_location(request.user, company):
        form = LocationForm(company=company, initial={'industry': org.industry_id})
    return locations, form, company


def _save_location(request, company, *, auto_id=None):
    extra = {'auto_id': auto_id} if auto_id else {}
    form = LocationForm(request.POST, company=company, **extra)
    if not form.is_valid():
        return None, form
    location = create_location(
        company,
        form.cleaned_data['name'],
        form.cleaned_data['industry'],
        form.cleaned_data['address'],
    )
    messages.success(request, f'Dodata je lokacija {location.name}.')
    return location, form


def _with_org(url, organizations, org):
    if organizations is not None and org is not None:
        return f'{url}?objekat={org.pk}'
    return url


def _task_summary(org):
    tasks = OrganizationTask.objects.filter(organization=org)
    total = tasks.count()
    if total == 0:
        return 'Nema dodeljenih'
    enabled = tasks.filter(enabled=True).count()
    return f'{enabled} od {total}'


def _activation_label(task):
    windows = list(task.activations.all())
    opened = next((item for item in windows if item.ended_on is None), None)
    if opened is not None and opened.started_on != task.active_from:
        return f'Trenutno uključenje od {opened.started_on:%d.%m.%Y.}'
    if opened is None and windows:
        last = max(windows, key=lambda item: (item.ended_on or item.started_on, item.pk))
        if last.ended_on is not None:
            return f'Isključeno {last.ended_on:%d.%m.%Y.}'
    return ''


def _task_meta(task):
    definition = task.definition
    if definition.is_custom:
        parts = ['Svoj', definition.get_cadence_display()]
    else:
        parts = ['Standardni', definition.get_cadence_display()]
        if definition.document_id:
            parts.append(definition.document.code)
    return ' · '.join(parts)


def _section_links(cfg, organizations, org):
    return [
        {
            'slug': item['slug'],
            'title': item['title'],
            'icon': item['icon'],
            'summary': item['summary'](cfg),
            'url': _with_org(
                reverse('settings_section', args=[item['slug']]),
                organizations,
                org,
            ),
        }
        for item in SECTIONS
    ]


def _require_platform_hub(request):
    if getattr(request, 'impersonator', None) is not None:
        return False
    return is_platform_admin(request.user)


def _record_support_event(actor, org, event_type):
    if org is None or actor is None:
        return
    PlatformSupportEvent.objects.create(
        actor=actor,
        organization=org,
        company_id=org.company_id,
        event_type=event_type,
        at=timezone.now(),
    )


@login_required
def platform_clients(request):
    if not _require_platform_hub(request):
        return HttpResponseForbidden()
    _clear_work_mode(request)

    tab = (request.GET.get('tab') or 'active').strip().lower()
    if tab not in {'active', 'archived'}:
        tab = 'active'

    create_form = PlatformCreateClientForm(auto_id='new-client-%s')
    if request.method == 'POST' and request.POST.get('action') == 'create_client':
        create_form = PlatformCreateClientForm(request.POST, auto_id='new-client-%s')
        if create_form.is_valid():
            try:
                company, _loc, _membership = create_platform_client(
                    request.user,
                    company_name=create_form.cleaned_data['company_name'],
                    location_name=create_form.cleaned_data['location_name'],
                    address=create_form.cleaned_data['address'],
                    industry=create_form.cleaned_data['industry'],
                    owner_username=create_form.cleaned_data['owner_username'],
                    owner_password=create_form.cleaned_data['owner_password1'],
                    owner_first_name=create_form.cleaned_data.get('owner_first_name') or '',
                    owner_last_name=create_form.cleaned_data.get('owner_last_name') or '',
                    owner_email=create_form.cleaned_data.get('owner_email') or '',
                    owner_phone=create_form.cleaned_data.get('owner_phone') or '',
                )
            except ValidationError as exc:
                _apply_form_validation_error(create_form, exc)
            except PermissionDenied:
                return HttpResponseForbidden()
            else:
                messages.success(request, f'Klijent {company.name} je kreiran.')
                return redirect('platform_client_detail', pk=company.pk)

    search_q = (request.GET.get('q') or '').strip()
    companies = companies_with_location_counts(archived=(tab == 'archived'))
    if search_q:
        companies = companies.filter(name__icontains=search_q)
    companies = list(companies)
    stats = platform_overview_stats()
    recent_activities = platform_recent_activities(limit=8)
    return render(request, 'organizations/platform_clients.html', {
        'nav': 'clients',
        'companies': companies,
        'companies_count': len(companies),
        'clients_tab': tab,
        'clients_search': search_q,
        'stats': stats,
        'quick_totals': {
            'companies': stats['active_companies'] + stats['archived_companies'],
            'locations': stats['locations_active'] + stats['locations_archived'],
            'users': stats['users_total'],
        },
        'recent_activities': recent_activities,
        'create_form': create_form,
    })


# DOCS-1/2: platform DMS views žive u documents.platform_dms (re-export ovde).
from documents.platform_dms import (  # noqa: E402
    platform_client_doc_download,
    platform_client_doc_preview,
    platform_client_doc_preview_filled,
    platform_client_document_detail,
    platform_documents,
    platform_library_detail,
    platform_library_download,
    platform_library_preview,
    platform_library_preview_filled,
)


@login_required
def platform_client_detail(request, pk):
    from accounts.profile import user_initials

    if not _require_platform_hub(request):
        return HttpResponseForbidden()
    company = get_object_or_404(Company, pk=pk)
    _clear_work_mode(request)
    locations = list(company.locations.select_related('industry').order_by('name', 'pk'))
    can_edit = can_add_location(request.user, company)
    can_users = can_manage_company_users(request.user, company)
    location_form = None
    if can_edit and not company.is_archived:
        industry_id = locations[0].industry_id if locations else None
        location_form = LocationForm(
            company=company,
            initial={'industry': industry_id},
            auto_id='loc-%s',
        )
    can_edit_company = can_edit_company_details(request.user, company)
    edit_form = CompanyNameForm(
        initial={
            'name': company.name,
            'address': company.address,
            'zip_code': company.zip_code,
            'city': company.city,
            'pib': company.pib,
            'mb': company.mb,
        },
        auto_id='company-%s',
    ) if can_edit_company else None
    add_form = CompanyMemberForm(company=company, actor=request.user) if can_users else None
    edit_member_form = None
    edit_user_id = None
    success_url = reverse('platform_client_detail', args=[company.pk])

    if request.method == 'POST':
        action = (request.POST.get('action') or '').strip()
        from documents.platform_dms import handle_company_documentation_post
        docs_redirect = handle_company_documentation_post(request, company)
        if docs_redirect is not None:
            return docs_redirect
        if action == 'enter_location':
            raw = request.POST.get('location_id')
            if raw is None or not str(raw).isdigit():
                return HttpResponseForbidden()
            org = get_object_or_404(Organization, pk=int(raw), company=company)
            if org.is_archived:
                messages.error(request, 'Ne možeš ući u rad na arhiviranoj lokaciji.')
                return redirect(success_url)
            return _enter_location_work(request, org)
        if action == 'add_location':
            if not can_edit or company.is_archived:
                return HttpResponseForbidden()
            created, location_form = _save_location(request, company, auto_id='loc-%s')
            if created is not None:
                return redirect(success_url)
            locations = list(company.locations.select_related('industry').order_by('name', 'pk'))
        elif action == 'edit_client':
            if not can_edit_company:
                return HttpResponseForbidden()
            edit_form = CompanyNameForm(request.POST, auto_id='company-%s')
            if edit_form.is_valid():
                _apply_company_details(company, edit_form.cleaned_data)
                messages.success(request, 'Podaci firme su sačuvani.')
                return redirect(success_url)
        elif action == 'add_member':
            if not can_users or company.is_archived:
                return HttpResponseForbidden()
            add_form = CompanyMemberForm(request.POST, company=company, actor=request.user)
            if add_form.is_valid():
                try:
                    create_company_user(
                        company,
                        request.user,
                        username=add_form.cleaned_data['username'],
                        password=add_form.cleaned_data['password1'],
                        first_name=add_form.cleaned_data['first_name'],
                        last_name=add_form.cleaned_data['last_name'],
                        email=add_form.cleaned_data.get('email') or '',
                        phone=add_form.cleaned_data.get('phone') or '',
                        role=add_form.cleaned_data['role'],
                        locations=add_form.cleaned_data.get('locations') or [],
                        all_locations=bool(add_form.cleaned_data.get('all_locations')),
                    )
                except ValidationError as exc:
                    _apply_form_validation_error(add_form, exc)
                else:
                    messages.success(request, 'Korisnik je dodat.')
                    return redirect(success_url)
        elif action == 'edit_member':
            if not can_users:
                return HttpResponseForbidden()
            member_user = get_object_or_404(User, pk=request.POST.get('user_id'))
            if not Membership.objects.filter(user=member_user, company=company).exists():
                raise Http404
            current_role = (
                Membership.objects
                .filter(user=member_user, company=company)
                .order_by('pk')
                .values_list('role', flat=True)
                .first()
            )
            if Membership.objects.filter(
                user=member_user,
                company=company,
                role=Membership.Role.OWNER,
                location__isnull=True,
            ).exists():
                current_role = Membership.Role.OWNER
            edit_member_form = CompanyMemberEditForm(
                request.POST,
                company=company,
                member_user=member_user,
                actor=request.user,
                current_role=current_role,
                prefix=f'u{member_user.pk}',
            )
            edit_user_id = member_user.pk
            if edit_member_form.is_valid():
                try:
                    update_company_user(
                        company,
                        request.user,
                        member_user,
                        first_name=edit_member_form.cleaned_data['first_name'],
                        last_name=edit_member_form.cleaned_data['last_name'],
                        email=edit_member_form.cleaned_data.get('email') or '',
                        phone=edit_member_form.cleaned_data.get('phone') or '',
                        role=edit_member_form.cleaned_data['role'],
                        locations=edit_member_form.cleaned_data.get('locations') or [],
                        all_locations=bool(edit_member_form.cleaned_data.get('all_locations')),
                        password=edit_member_form.cleaned_data.get('password1') or None,
                    )
                except ValidationError as exc:
                    _apply_form_validation_error(edit_member_form, exc)
                else:
                    messages.success(request, 'Korisnik je sačuvan.')
                    return redirect(success_url)
        elif action == 'remove_member':
            if not can_users:
                return HttpResponseForbidden()
            member_user = get_object_or_404(User, pk=request.POST.get('user_id'))
            if not Membership.objects.filter(user=member_user, company=company).exists():
                raise Http404
            try:
                deactivate_company_member(company, request.user, user=member_user)
            except ValidationError as exc:
                messages.error(
                    request,
                    exc.messages[0] if getattr(exc, 'messages', None) else str(exc),
                )
            except PermissionDenied:
                return HttpResponseForbidden()
            else:
                messages.success(request, 'Korisnik je uklonjen.')
            return redirect(success_url)
        elif action in {'delete_client', 'archive_company'}:
            if action == 'delete_client':
                messages.error(
                    request,
                    'Trajno brisanje je onemogućeno. Koristi arhiviranje firme.',
                )
                return redirect(success_url)
            reason = (request.POST.get('archive_reason') or '').strip()
            confirm = request.POST.get('confirm') == 'yes'
            if not confirm or not reason:
                messages.error(request, 'Potvrdi arhiviranje i upiši razlog.')
                return redirect(success_url)
            try:
                archive_company(company, request.user, reason=reason)
            except PermissionDenied:
                return HttpResponseForbidden()
            except ValidationError as exc:
                messages.error(
                    request,
                    exc.messages[0] if getattr(exc, 'messages', None) else str(exc),
                )
                return redirect(success_url)
            messages.success(request, f'Firma {company.name} je arhivirana.')
            return redirect(success_url)
        elif action == 'reactivate_company':
            reason = (
                request.POST.get('reactivate_reason')
                or request.POST.get('archive_reason')
                or ''
            ).strip()
            try:
                reactivate_company(company, request.user, reason=reason)
            except PermissionDenied:
                return HttpResponseForbidden()
            except ValidationError as exc:
                messages.error(
                    request,
                    exc.messages[0] if getattr(exc, 'messages', None) else str(exc),
                )
                return redirect(success_url)
            messages.success(request, f'Firma {company.name} je ponovo aktivna.')
            return redirect(success_url)

    owners, managers, staff_members = [], [], []
    for item in list_company_members(company):
        member_user = item['user']
        if member_user.role == User.Role.PLATFORM_ADMIN:
            continue
        form_obj = (
            edit_member_form
            if edit_member_form is not None and edit_user_id == member_user.pk
            else CompanyMemberEditForm(
                company=company,
                member_user=member_user,
                actor=request.user,
                current_role=item['role'],
                prefix=f'u{member_user.pk}',
                initial={
                    'first_name': member_user.first_name,
                    'last_name': member_user.last_name,
                    'email': member_user.email,
                    'phone': member_user.phone,
                    'role': item['role'],
                    'all_locations': item['all_locations'],
                    'locations': [loc.pk for loc in item['locations']],
                },
            )
        ) if can_users else None
        row = {
            'user': member_user,
            'initials': user_initials(member_user),
            'display_name': member_user.get_full_name() or member_user.username,
            'role_label': item['role_label'],
            'scope_label': item['scope_label'],
            'edit_form': form_obj,
            'edit_modal_id': f'edit-member-{member_user.pk}',
            'remove_modal_id': f'remove-member-{member_user.pk}',
        }
        if item['role'] == Membership.Role.OWNER:
            owners.append(row)
        elif item['role'] == Membership.Role.MANAGER:
            managers.append(row)
        else:
            staff_members.append(row)

    from documents.platform_dms import company_documentation_context
    docs_ctx = company_documentation_context(company)

    return render(request, 'organizations/platform_client_detail.html', {
        'nav': 'clients',
        'company': company,
        'locations': locations,
        'location_form': location_form,
        'edit_form': edit_form if not company.is_archived else None,
        'add_form': add_form if not company.is_archived else None,
        'owners': owners,
        'managers': managers,
        'staff_members': staff_members,
        'member_count': len(owners) + len(managers) + len(staff_members),
        'can_manage_users': can_users and not company.is_archived,
        'can_edit_company': can_edit_company and not company.is_archived,
        'can_archive_company': can_edit and not company.is_archived,
        'can_reactivate_company': can_edit and company.is_archived,
        'back_url': reverse('platform_clients'),
        **docs_ctx,
    })


def _apply_company_details(company, cleaned):
    company.name = cleaned['name']
    company.address = cleaned.get('address') or ''
    company.zip_code = cleaned.get('zip_code') or ''
    company.city = cleaned.get('city') or ''
    company.pib = cleaned.get('pib') or ''
    company.mb = cleaned.get('mb') or ''
    company.save(update_fields=['name', 'address', 'zip_code', 'city', 'pib', 'mb'])


def _clear_work_mode(request):
    org_id = request.session.pop(WORK_MODE_SESSION_KEY, None)
    # Hub leave must drop tenant selection too (parity with leave_location_work).
    if org_id is not None:
        request.session.pop('platform_org_id', None)
    if org_id and is_platform_admin(request.user):
        org = Organization.objects.filter(pk=org_id).select_related('company').first()
        if org is not None:
            _record_support_event(
                request.user,
                org,
                PlatformSupportEvent.EventType.LEAVE_WORK,
            )


def _enter_location_work(request, org):
    user = request.user
    if user.organization_id is None and is_platform_admin(user):
        request.session['platform_org_id'] = org.pk
        request.session[WORK_MODE_SESSION_KEY] = org.pk
        _record_support_event(user, org, PlatformSupportEvent.EventType.ENTER_WORK)
        return redirect('today')
    if not accessible_locations(user).filter(pk=org.pk).exists():
        return HttpResponseForbidden()
    request.session[ACTIVE_LOCATION_SESSION_KEY] = org.pk
    return redirect('today')


def _location_page(request, org, company, *, back_url, nav, show_members, success_url):
    if request.method != 'POST':
        _clear_work_mode(request)
    can_edit = can_add_location(request.user, company)
    can_rooms = can_configure(request.user, org)
    edit_form = None
    room_form = RoomForm(organization=org) if can_rooms else None
    edit_room_form = None
    edit_room_id = None
    if can_edit:
        edit_form = LocationForm(
            company=company,
            location=org,
            initial={
                'name': org.name,
                'address': org.address,
                'industry': org.industry_id,
                'responsible_person': org.responsible_person,
                'haccp_team': org.haccp_team,
            },
        )
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'enter_location':
            return _enter_location_work(request, org)
        if action == 'add_room':
            if not can_rooms:
                return HttpResponseForbidden()
            room_form = RoomForm(request.POST, organization=org)
            if room_form.is_valid():
                create_room(org, request.user, room_form.cleaned_data['name'])
                messages.success(request, 'Prostorija je dodata.')
                return redirect(success_url)
        elif action == 'edit_room':
            if not can_rooms:
                return HttpResponseForbidden()
            room = get_object_or_404(Room, pk=request.POST.get('room_id'), organization=org)
            edit_room_form = RoomForm(
                request.POST,
                organization=org,
                room=room,
                prefix=f'r{room.pk}',
            )
            edit_room_id = room.pk
            if edit_room_form.is_valid():
                update_room(org, request.user, room, edit_room_form.cleaned_data['name'])
                messages.success(request, 'Prostorija je sačuvana.')
                return redirect(success_url)
        elif action == 'delete_room':
            if not can_rooms:
                return HttpResponseForbidden()
            room = get_object_or_404(Room, pk=request.POST.get('room_id'), organization=org)
            try:
                delete_room(org, request.user, room)
            except ValidationError as exc:
                messages.error(request, exc.messages[0] if getattr(exc, 'messages', None) else str(exc))
            else:
                messages.success(request, f'Prostorija {room.name} je obrisana.')
            return redirect(success_url)
        elif not can_edit:
            return HttpResponseForbidden()
        elif action == 'edit_location':
            edit_form = LocationForm(request.POST, company=company, location=org)
            if edit_form.is_valid():
                org.name = edit_form.cleaned_data['name']
                org.address = edit_form.cleaned_data['address']
                org.industry = edit_form.cleaned_data['industry']
                org.responsible_person = edit_form.cleaned_data.get('responsible_person') or ''
                org.haccp_team = edit_form.cleaned_data.get('haccp_team') or ''
                org.full_clean()
                org.save()
                messages.success(request, 'Podaci lokacije su sačuvani.')
                return redirect(success_url)
        elif action == 'delete_location':
            messages.error(
                request,
                'Trajno brisanje lokacije je onemogućeno. Koristi arhiviranje objekta.',
            )
            return redirect(success_url)
        elif action in {'archive_location', 'archive_organization'}:
            reason = (request.POST.get('archive_reason') or '').strip()
            confirm = request.POST.get('confirm') == 'yes'
            if not confirm or not reason:
                messages.error(request, 'Potvrdi arhiviranje i upiši razlog.')
                return redirect(success_url)
            try:
                archive_organization(org, request.user, reason=reason)
            except PermissionDenied:
                return HttpResponseForbidden()
            except ValidationError as exc:
                messages.error(
                    request,
                    exc.messages[0] if getattr(exc, 'messages', None) else str(exc),
                )
                return redirect(success_url)
            messages.success(request, f'Objekat {org.name} je arhiviran.')
            return redirect(success_url)
        elif action in {'reactivate_location', 'reactivate_organization'}:
            reason = (request.POST.get('archive_reason') or request.POST.get('reactivate_reason') or '').strip()
            try:
                _org, effective = reactivate_organization(org, request.user, reason=reason)
            except PermissionDenied:
                return HttpResponseForbidden()
            except ValidationError as exc:
                messages.error(
                    request,
                    exc.messages[0] if getattr(exc, 'messages', None) else str(exc),
                )
                return redirect(success_url)
            messages.success(
                request,
                f'Objekat {org.name} je ponovo aktivan od {effective.isoformat()}.',
            )
            return redirect(success_url)
    rooms = list_rooms(org)
    room_rows = []
    for room in rooms:
        form_obj = (
            edit_room_form
            if edit_room_form is not None and edit_room_id == room.pk
            else RoomForm(
                organization=org,
                room=room,
                prefix=f'r{room.pk}',
                initial={'name': room.name},
            )
        ) if can_rooms else None
        room_rows.append({
            'room': room,
            'edit_form': form_obj,
            'edit_modal_id': f'edit-room-{room.pk}',
            'delete_modal_id': f'delete-room-{room.pk}',
        })
    member_rows = []
    if show_members:
        from accounts.profile import user_initials
        members = list(
            User.objects.filter(
                Q(organization=org)
                | Q(memberships__company=company, memberships__location__isnull=True)
                | Q(memberships__location=org)
            ).distinct().order_by('role', 'username')
        )
        for member in members:
            member_rows.append({
                'user': member,
                'initials': user_initials(member),
                'display_name': member.get_full_name() or member.username,
                'role_key': member.role,
                'role_label': member.get_role_display(),
            })
    org.refresh_from_db()
    preflight = None
    if can_edit and not org.is_archived:
        preflight = organization_archive_preflight(org)
    return render(request, 'organizations/platform_location_detail.html', {
        'nav': nav,
        'organization': org,
        'company': company,
        'edit_form': edit_form if not org.is_archived else None,
        'can_edit': can_edit and not org.is_archived,
        'can_rooms': can_rooms and not org.is_archived,
        'room_form': room_form if not org.is_archived else None,
        'rooms': rooms,
        'room_rows': room_rows if not org.is_archived else [
            {**row, 'edit_form': None} for row in room_rows
        ],
        'can_archive_location': can_edit and not org.is_archived,
        'can_reactivate_location': can_edit and org.is_archived,
        'archive_preflight': preflight,
        'is_archived': org.is_archived,
        'show_members': show_members,
        'member_rows': member_rows,
        'back_url': back_url,
    })


@login_required
def platform_location_detail(request, company_pk, pk):
    if not _require_platform_hub(request):
        return HttpResponseForbidden()
    company = get_object_or_404(Company, pk=company_pk)
    org = get_object_or_404(
        Organization.objects.select_related('industry', 'company'),
        pk=pk,
        company=company,
    )
    return _location_page(
        request,
        org,
        company,
        back_url=reverse('platform_client_detail', args=[company.pk]),
        nav='clients',
        show_members=True,
        success_url=reverse('platform_location_detail', args=[company.pk, org.pk]),
    )


@login_required
def settings_location_detail(request, pk):
    org, organizations = _settings_target(request)
    _locations, _form, company = _location_context(request, org)
    if company is None:
        return redirect('settings')
    location = get_object_or_404(
        Organization.objects.select_related('industry', 'company'),
        pk=pk,
        company=company,
    )
    user = request.user
    platform = user.organization_id is None and is_platform_admin(user)
    if not platform and not accessible_locations(user).filter(pk=location.pk).exists():
        return HttpResponseForbidden()
    return _location_page(
        request,
        location,
        company,
        back_url=_with_org(reverse('settings_locations'), organizations, org),
        nav='settings',
        show_members=platform,
        success_url=reverse('settings_location_detail', args=[location.pk]),
    )


@login_required
@require_POST
def leave_location_work(request):
    org_id = request.session.pop(WORK_MODE_SESSION_KEY, None)
    request.session.pop('platform_org_id', None)
    org = (
        Organization.objects.select_related('company').filter(pk=org_id).first()
        if org_id else None
    )
    if org is not None and is_platform_admin(request.user):
        _record_support_event(
            request.user,
            org,
            PlatformSupportEvent.EventType.LEAVE_WORK,
        )
    if org is not None and org.company_id and is_platform_admin(request.user):
        return redirect('platform_client_detail', pk=org.company_id)
    return redirect('settings')


def _forget_platform_org(request, org_id):
    if request.session.get('platform_org_id') == org_id:
        request.session.pop('platform_org_id', None)
    if request.session.get(ACTIVE_LOCATION_SESSION_KEY) == org_id:
        request.session.pop(ACTIVE_LOCATION_SESSION_KEY, None)


@login_required
def settings_page(request):
    from accounts.profile import membership_for, user_initials

    org, organizations = _settings_target(request)
    locations, _location_form, company = _location_context(request, org)
    user = request.user
    membership = membership_for(user, org)
    if membership is not None:
        profile_role = membership.get_role_display()
    else:
        profile_role = user.get_role_display()
    can_users = can_manage_company_users(user, company)
    can_company = can_edit_company_details(user, company) if company else False
    return render(request, 'organizations/settings.html', {
        'nav': 'settings',
        'config_url': _with_org(reverse('settings_config'), organizations, org),
        'locations_url': _with_org(reverse('settings_locations'), organizations, org),
        'company_url': (
            _with_org(reverse('settings_company'), organizations, org)
            if can_company else ''
        ),
        'users_url': _with_org(reverse('settings_users'), organizations, org) if can_users else '',
        'can_manage_users': can_users,
        'can_edit_company': can_company,
        'company': company,
        'locations': locations,
        'profile_name': user.get_full_name() or user.username,
        'profile_initials': user_initials(user),
        'profile_role': profile_role,
    })


@login_required
def settings_company(request):
    """Vlasnik (i platform admin u tenant kontekstu) uređuje PIB/MB/sedište firme."""
    org, organizations = _settings_target(request)
    _locations, _location_form, company = _location_context(request, org)
    if company is None:
        return redirect('settings')
    if not can_edit_company_details(request.user, company):
        return HttpResponseForbidden()
    if company.is_archived:
        messages.error(request, 'Arhivirana firma se ne menja.')
        return redirect(_with_org(reverse('settings'), organizations, org))

    success_url = _with_org(reverse('settings_company'), organizations, org)
    form = CompanyNameForm(
        initial={
            'name': company.name,
            'address': company.address,
            'zip_code': company.zip_code,
            'city': company.city,
            'pib': company.pib,
            'mb': company.mb,
        },
    )
    if request.method == 'POST':
        form = CompanyNameForm(request.POST)
        if form.is_valid():
            _apply_company_details(company, form.cleaned_data)
            messages.success(request, 'Podaci firme su sačuvani.')
            return redirect(success_url)
    return render(request, 'organizations/settings_company.html', {
        'nav': 'settings',
        'company': company,
        'form': form,
        'back_url': _with_org(reverse('settings'), organizations, org),
    })


@login_required
def settings_locations(request):
    org, organizations = _settings_target(request)
    locations, location_form, company = _location_context(request, org)
    if company is None:
        return redirect('settings')
    user = request.user
    platform = user.organization_id is None and is_platform_admin(user)
    tab = (request.GET.get('tab') or 'active').strip().lower()
    if tab not in {'active', 'archived'}:
        tab = 'active'
    if platform:
        open_ids = {item.pk for item in locations}
    else:
        open_ids = set(accessible_locations(user).values_list('pk', flat=True))
    if request.method == 'POST' and request.POST.get('action') == 'add_location':
        if not can_add_location(request.user, company) or company.is_archived:
            return HttpResponseForbidden()
        created, location_form = _save_location(request, company)
        if created is not None:
            return redirect(_with_org(reverse('settings_locations'), organizations, org))
        locations = list(company.locations.select_related('industry').order_by('name', 'pk'))
    if tab == 'archived':
        locations = [loc for loc in locations if loc.is_archived]
    else:
        locations = [loc for loc in locations if not loc.is_archived]
    if company.is_archived:
        location_form = None
    return render(request, 'organizations/settings_locations.html', {
        'nav': 'settings',
        'company': company,
        'locations': locations,
        'locations_tab': tab,
        'open_ids': open_ids,
        'location_form': location_form,
        'back_url': _with_org(reverse('settings'), organizations, org),
    })


def _apply_form_validation_error(form, exc):
    if hasattr(exc, 'message_dict'):
        for field, errs in exc.message_dict.items():
            key = field if field in form.fields else None
            for err in errs:
                form.add_error(key, err)
        return
    form.add_error(None, exc.messages[0] if getattr(exc, 'messages', None) else str(exc))


@login_required
def settings_users(request):
    from accounts.profile import user_initials

    org, organizations = _settings_target(request)
    _locations, _form, company = _location_context(request, org)
    if company is None:
        return redirect('settings')
    if not can_manage_company_users(request.user, company):
        return HttpResponseForbidden()

    success_url = _with_org(reverse('settings_users'), organizations, org)
    add_form = CompanyMemberForm(company=company, actor=request.user)
    edit_form = None
    edit_user_id = None

    if request.method == 'POST':
        action = (request.POST.get('action') or '').strip()
        if action == 'add_member':
            add_form = CompanyMemberForm(request.POST, company=company, actor=request.user)
            if add_form.is_valid():
                try:
                    create_company_user(
                        company,
                        request.user,
                        username=add_form.cleaned_data['username'],
                        password=add_form.cleaned_data['password1'],
                        first_name=add_form.cleaned_data['first_name'],
                        last_name=add_form.cleaned_data['last_name'],
                        email=add_form.cleaned_data.get('email') or '',
                        phone=add_form.cleaned_data.get('phone') or '',
                        role=add_form.cleaned_data['role'],
                        locations=add_form.cleaned_data.get('locations') or [],
                        all_locations=bool(add_form.cleaned_data.get('all_locations')),
                    )
                except ValidationError as exc:
                    _apply_form_validation_error(add_form, exc)
                else:
                    messages.success(request, 'Korisnik je dodat.')
                    return redirect(success_url)
        elif action == 'edit_member':
            member_user = get_object_or_404(User, pk=request.POST.get('user_id'))
            if not Membership.objects.filter(user=member_user, company=company).exists():
                raise Http404
            current_role = (
                Membership.objects
                .filter(user=member_user, company=company)
                .order_by('pk')
                .values_list('role', flat=True)
                .first()
            )
            if Membership.objects.filter(
                user=member_user,
                company=company,
                role=Membership.Role.OWNER,
                location__isnull=True,
            ).exists():
                current_role = Membership.Role.OWNER
            edit_form = CompanyMemberEditForm(
                request.POST,
                company=company,
                member_user=member_user,
                actor=request.user,
                current_role=current_role,
                prefix=f'u{member_user.pk}',
            )
            edit_user_id = member_user.pk
            if edit_form.is_valid():
                try:
                    update_company_user(
                        company,
                        request.user,
                        member_user,
                        first_name=edit_form.cleaned_data['first_name'],
                        last_name=edit_form.cleaned_data['last_name'],
                        email=edit_form.cleaned_data.get('email') or '',
                        phone=edit_form.cleaned_data.get('phone') or '',
                        role=edit_form.cleaned_data['role'],
                        locations=edit_form.cleaned_data.get('locations') or [],
                        all_locations=bool(edit_form.cleaned_data.get('all_locations')),
                        password=edit_form.cleaned_data.get('password1') or None,
                    )
                except ValidationError as exc:
                    _apply_form_validation_error(edit_form, exc)
                else:
                    messages.success(request, 'Korisnik je sačuvan.')
                    return redirect(success_url)
        elif action == 'remove_member':
            member_user = get_object_or_404(User, pk=request.POST.get('user_id'))
            if not Membership.objects.filter(user=member_user, company=company).exists():
                raise Http404
            try:
                deactivate_company_member(company, request.user, user=member_user)
            except ValidationError as exc:
                messages.error(
                    request,
                    exc.messages[0] if getattr(exc, 'messages', None) else str(exc),
                )
            except PermissionDenied:
                return HttpResponseForbidden()
            else:
                messages.success(request, 'Korisnik je uklonjen.')
            return redirect(success_url)

    # request.user is already the effective account (impersonation swaps it).
    effective_user_id = request.user.pk
    member_rows = []
    for item in list_company_members(company):
        member_user = item['user']
        if member_user.pk == effective_user_id:
            continue
        form_obj = (
            edit_form
            if edit_form is not None and edit_user_id == member_user.pk
            else CompanyMemberEditForm(
                company=company,
                member_user=member_user,
                actor=request.user,
                current_role=item['role'],
                prefix=f'u{member_user.pk}',
                initial={
                    'first_name': member_user.first_name,
                    'last_name': member_user.last_name,
                    'email': member_user.email,
                    'phone': member_user.phone,
                    'role': item['role'],
                    'all_locations': item['all_locations'],
                    'locations': [loc.pk for loc in item['locations']],
                },
            )
        )
        member_rows.append({
            'user': member_user,
            'initials': user_initials(member_user),
            'display_name': member_user.get_full_name() or member_user.username,
            'role_label': item['role_label'],
            'scope_label': item['scope_label'],
            'edit_form': form_obj,
            'edit_modal_id': f'edit-member-{member_user.pk}',
            'remove_modal_id': f'remove-member-{member_user.pk}',
        })

    return render(request, 'organizations/settings_users.html', {
        'nav': 'settings',
        'company': company,
        'member_rows': member_rows,
        'add_form': add_form,
        'back_url': _with_org(reverse('settings'), organizations, org),
    })


@login_required
@require_POST
def switch_location(request):
    raw = request.POST.get('lokacija')
    if raw is None or not str(raw).isdigit():
        return HttpResponseForbidden()
    chosen = accessible_locations(request.user).filter(pk=int(raw)).first()
    if chosen is None:
        return HttpResponseForbidden()
    request.session[ACTIVE_LOCATION_SESSION_KEY] = chosen.pk
    target = request.POST.get('next') or ''
    if not target.startswith('/') or target.startswith('//'):
        target = reverse('today')
    return redirect(target)


@login_required
def settings_config(request):
    org, organizations = _settings_target(request)
    picker_only = organizations is not None and org is None
    if not can_configure(request.user, org) and not picker_only:
        return HttpResponseForbidden()
    sections = []
    if org is not None:
        cfg, _created = OrganizationSettings.objects.get_or_create(organization=org)
        sections = _section_links(cfg, organizations, org)
        sections.append({
            'slug': 'zadaci',
            'title': 'Zadaci',
            'icon': 'tasks',
            'summary': _task_summary(org),
            'url': _with_org(reverse('task_settings'), organizations, org),
        })
    return render(request, 'organizations/settings_config.html', {
        'nav': 'settings',
        'organization': org,
        'organizations': organizations,
        'sections': sections,
        'back_url': _with_org(reverse('settings'), organizations, org),
    })


@require_configure
def settings_section(request, section):
    spec = SECTION_BY_SLUG.get(section)
    if spec is None:
        return redirect('settings')

    org, organizations = _settings_target(request)
    if org is None:
        return redirect('settings')

    cfg, _created = OrganizationSettings.objects.get_or_create(organization=org)
    back_url = _with_org(reverse('settings_config'), organizations, org)
    spot_rows = []
    spot_form = None
    add_form = None

    if section == 'temperatura':
        ensure_cold_spots(org)
        form = spec['form'](instance=cfg)
        add_form = MeasurementPositionForm(organization=org)
        action = (request.POST.get('action') or '').strip() if request.method == 'POST' else ''
        if action == 'save_spot':
            spot = get_object_or_404(
                ColdSpot,
                pk=request.POST.get('spot_id'),
                organization=org,
            )
            spot_form = ColdSpotConfigForm(
                request.POST,
                instance=spot,
                prefix=f's{spot.pk}',
                organization=org,
            )
            if spot_form.is_valid():
                try:
                    update_cold_spot_config(
                        org,
                        request.user,
                        spot,
                        reason=(request.POST.get('config_change_reason') or '').strip(),
                        **spot_form.cleaned_data,
                    )
                except ValidationError as exc:
                    seen = set()
                    if hasattr(exc, 'message_dict'):
                        for msgs in exc.message_dict.values():
                            for msg in msgs:
                                if msg not in seen:
                                    messages.error(request, msg)
                                    seen.add(msg)
                    elif getattr(exc, 'messages', None):
                        for msg in exc.messages:
                            if msg not in seen:
                                messages.error(request, msg)
                                seen.add(msg)
                    else:
                        messages.error(request, str(exc))
                else:
                    messages.success(request, f'Sačuvano: {spot}.')
                    return redirect(_with_org(
                        reverse('settings_section', args=[section]),
                        organizations,
                        org,
                    ))
        elif action == 'add_spot':
            add_form = MeasurementPositionForm(request.POST, organization=org)
            if add_form.is_valid():
                spot = create_measurement_position(
                    org,
                    request.user,
                    add_form.cleaned_data['name'],
                    description=add_form.cleaned_data['description'],
                    device_id=add_form.cleaned_data['device_id'],
                    room=add_form.cleaned_data['room'],
                    temp_min_c=add_form.cleaned_data['temp_min_c'],
                    temp_max_c=add_form.cleaned_data['temp_max_c'],
                )
                messages.success(request, f'Dodata je pozicija {spot.display_name}.')
                return redirect(_with_org(
                    reverse('settings_section', args=[section]),
                    organizations,
                    org,
                ))
        elif action == 'set_spot_active':
            spot = get_object_or_404(
                ColdSpot,
                pk=request.POST.get('spot_id'),
                organization=org,
            )
            want_active = (request.POST.get('is_active') or '').strip() == '1'
            reason = (request.POST.get('active_change_reason') or '').strip()
            try:
                set_cold_spot_active(
                    org,
                    request.user,
                    spot,
                    is_active=want_active,
                    reason=reason,
                )
            except ValidationError as exc:
                messages.error(
                    request,
                    exc.messages[0] if getattr(exc, 'messages', None) else str(exc),
                )
                if hasattr(exc, 'message_dict'):
                    for msgs in exc.message_dict.values():
                        for msg in msgs:
                            messages.error(request, msg)
            else:
                if want_active:
                    messages.success(request, f'Aktivirana je pozicija {spot.display_name}.')
                else:
                    messages.success(request, f'Deaktivirana je pozicija {spot.display_name}.')
            return redirect(_with_org(
                reverse('settings_section', args=[section]),
                organizations,
                org,
            ))
        elif request.method == 'POST':
            form = spec['form'](request.POST, instance=cfg)
            if form.is_valid():
                form.save()
                messages.success(request, 'Sačuvano.')
                return redirect(_with_org(
                    reverse('settings_section', args=[section]),
                    organizations,
                    org,
                ))

        from ops.cold_spot_config import format_change_lines, list_configuration_events
        from ops.models import ColdSpotConfigurationEvent

        for spot in (
            ColdSpot.objects
            .filter(organization=org)
            .select_related('room')
            .order_by('-is_active', 'sort_order', 'pk')
        ):
            form_obj = (
                spot_form
                if spot_form is not None and spot_form.instance.pk == spot.pk
                else ColdSpotConfigForm(instance=spot, prefix=f's{spot.pk}', organization=org)
            )
            eff_min, eff_max, _alarms = limits_for_spot(org, spot)
            history_rows = []
            for event in list_configuration_events(org, spot, limit=20):
                history_rows.append({
                    'event': event,
                    'type_label': event.get_event_type_display(),
                    'lines': format_change_lines(event.changes or {}),
                    'actor_label': (
                        (event.actor.get_full_name() or event.actor.username)
                        if event.actor_id
                        else (
                            'Sistem'
                            if event.source == ColdSpotConfigurationEvent.Source.SYSTEM
                            else '—'
                        )
                    ),
                })
            spot_rows.append({
                'spot': spot,
                'form': form_obj,
                'edit_modal_id': f'edit-spot-{spot.pk}',
                'history_modal_id': f'history-spot-{spot.pk}',
                'effective_min': eff_min,
                'effective_max': eff_max,
                'uses_default': spot.temp_min_c is None,
                'history_rows': history_rows,
            })
    elif request.method == 'POST':
        form = spec['form'](request.POST, instance=cfg)
        if form.is_valid():
            form.save()
            messages.success(request, 'Sačuvano.')
            return redirect(_with_org(
                reverse('settings_section', args=[section]),
                organizations,
                org,
            ))
    else:
        form = spec['form'](instance=cfg)

    return render(request, 'organizations/settings_section.html', {
        'nav': 'settings',
        'organization': org,
        'section': spec,
        'form': form,
        'spot_rows': spot_rows,
        'add_form': add_form,
        'back_url': back_url,
    })


@require_configure
def task_settings(request):
    from ops.custom_tasks import create_custom_task, deactivate_custom_task, update_custom_task

    org, organizations = _settings_target(request)
    if org is None or org.pk != request.tenant.pk:
        return HttpResponseForbidden()

    tasks = list(
        OrganizationTask.objects
        .filter(organization=request.tenant, definition__is_active=True)
        .select_related('definition__document')
        .prefetch_related('activations', 'definition__checklist_items')
    )
    bound = None
    custom_bound = None
    custom_bound_task_id = None
    add_custom_form = CustomOrganizationTaskForm(prefix='custom-add')
    if request.method == 'POST':
        action = (request.POST.get('action') or '').strip()
        if action == 'assign_catalog':
            created = assign_organization_tasks(request.tenant)
            if created:
                messages.success(
                    request,
                    f'Dodeljeno {created} zadataka iz kataloga. Uključi one koje objekat koristi.',
                )
            else:
                messages.info(request, 'Katalog je već dodeljen ovom objektu.')
            return redirect(_with_org(reverse('task_settings'), organizations, org))

        if action == 'add_custom':
            add_custom_form = CustomOrganizationTaskForm(request.POST, prefix='custom-add')
            if add_custom_form.is_valid():
                try:
                    create_custom_task(
                        request.tenant,
                        request.user,
                        title=add_custom_form.cleaned_data['title'],
                        cadence=add_custom_form.cleaned_data['cadence'],
                        weekday=add_custom_form.cleaned_data.get('weekday'),
                        monthday=add_custom_form.cleaned_data.get('monthday'),
                        due_time=add_custom_form.cleaned_data.get('due_time'),
                        appear_time=add_custom_form.cleaned_data.get('appear_time'),
                        enabled=bool(add_custom_form.cleaned_data.get('enabled')),
                        note_policy=add_custom_form.cleaned_data['note_policy'],
                        checklist_lines=add_custom_form.checklist_lines(),
                    )
                except ValidationError as exc:
                    _apply_form_validation_error(add_custom_form, exc)
                else:
                    messages.success(request, 'Prilagođeni zadatak je dodat.')
                    return redirect(_with_org(reverse('task_settings'), organizations, org))

        elif action == 'edit_custom':
            raw = request.POST.get('task', '')
            if not str(raw).isdigit():
                raise Http404
            org_task = get_object_or_404(
                OrganizationTask.objects.select_related('definition'),
                pk=int(raw),
                organization=request.tenant,
                definition__organization=request.tenant,
            )
            custom_bound = CustomOrganizationTaskForm(
                request.POST,
                prefix=f'custom-{org_task.pk}',
            )
            custom_bound_task_id = org_task.pk
            if custom_bound.is_valid():
                try:
                    update_custom_task(
                        request.tenant,
                        request.user,
                        org_task,
                        title=custom_bound.cleaned_data['title'],
                        cadence=custom_bound.cleaned_data['cadence'],
                        weekday=custom_bound.cleaned_data.get('weekday'),
                        monthday=custom_bound.cleaned_data.get('monthday'),
                        due_time=custom_bound.cleaned_data.get('due_time'),
                        appear_time=custom_bound.cleaned_data.get('appear_time'),
                        enabled=bool(custom_bound.cleaned_data.get('enabled')),
                        note_policy=custom_bound.cleaned_data['note_policy'],
                        checklist_lines=custom_bound.checklist_lines(),
                    )
                except ValidationError as exc:
                    _apply_form_validation_error(custom_bound, exc)
                else:
                    messages.success(request, 'Prilagođeni zadatak je sačuvan.')
                    return redirect(_with_org(reverse('task_settings'), organizations, org))

        elif action == 'remove_custom':
            raw = request.POST.get('task', '')
            if not str(raw).isdigit():
                raise Http404
            org_task = get_object_or_404(
                OrganizationTask.objects.select_related('definition'),
                pk=int(raw),
                organization=request.tenant,
                definition__organization=request.tenant,
            )
            try:
                deactivate_custom_task(request.tenant, request.user, org_task)
            except ValidationError as exc:
                messages.error(
                    request,
                    exc.messages[0] if getattr(exc, 'messages', None) else str(exc),
                )
            else:
                messages.success(request, 'Prilagođeni zadatak je uklonjen.')
            return redirect(_with_org(reverse('task_settings'), organizations, org))

        else:
            raw = request.POST.get('task', '')
            if not str(raw).isdigit():
                raise Http404
            org_task = get_object_or_404(
                OrganizationTask.objects.select_related('definition__document'),
                pk=int(raw),
                organization=request.tenant,
            )
            if org_task.definition.is_custom:
                raise Http404
            bound = OrganizationTaskSettingsForm(
                request.POST,
                instance=org_task,
                prefix=f't{org_task.pk}',
            )
            if bound.is_valid():
                bound.save()
                from ops.hygiene_periodic import (
                    is_hygiene_periodic_definition,
                    replace_org_periodic_checklist,
                )
                if is_hygiene_periodic_definition(org_task.definition):
                    replace_org_periodic_checklist(
                        request.tenant,
                        request.user,
                        org_task,
                        checklist_lines=bound.checklist_lines() or [],
                    )
                messages.success(request, 'Sačuvano.')
                return redirect(_with_org(reverse('task_settings'), organizations, org))
            tasks = [
                bound.instance if task.pk == bound.instance.pk else task
                for task in tasks
            ]

    rows = []
    catalog_count = 0
    for task in tasks:
        if task.definition.is_custom:
            if custom_bound is not None and custom_bound_task_id == task.pk:
                form = custom_bound
            else:
                checklist_text = '\n'.join(
                    item.label for item in task.definition.checklist_items.all()
                )
                form = CustomOrganizationTaskForm(
                    prefix=f'custom-{task.pk}',
                    initial={
                        'title': task.definition.title,
                        'enabled': task.enabled,
                        'cadence': task.definition.cadence,
                        'weekday': task.weekday if task.weekday is not None else task.definition.weekday,
                        'monthday': task.monthday if task.monthday is not None else task.definition.monthday,
                        'appear_time': (
                            task.appear_time
                            if task.appear_time is not None
                            else task.definition.appear_time
                        ),
                        'due_time': task.due_time if task.due_time is not None else task.definition.due_time,
                        'note_policy': task.definition.note_policy,
                        'checklist': checklist_text,
                    },
                )
            rows.append({
                'task': task,
                'form': form,
                'is_custom': True,
                'is_periodic_hygiene': False,
                'meta': _task_meta(task),
                'active_label': task.active_from.strftime('%d.%m.%Y.'),
                'current_label': _activation_label(task),
                'edit_modal_id': f'edit-custom-{task.pk}',
                'remove_modal_id': f'remove-custom-{task.pk}',
                'checklist_count': task.definition.checklist_items.filter(
                    organization__isnull=True,
                ).count(),
                'note_label': task.definition.get_note_policy_display(),
            })
            continue

        catalog_count += 1
        form = bound if bound is not None and bound.instance.pk == task.pk else OrganizationTaskSettingsForm(
            instance=task,
            prefix=f't{task.pk}',
        )
        from ops.hygiene_periodic import checklist_template_for, is_hygiene_periodic_definition
        periodic = is_hygiene_periodic_definition(task.definition)
        checklist_count = 0
        if periodic:
            checklist_count = len(checklist_template_for(task.definition, task.organization))
        rows.append({
            'task': task,
            'form': form,
            'is_custom': False,
            'is_periodic_hygiene': periodic,
            'meta': _task_meta(task),
            'active_label': task.active_from.strftime('%d.%m.%Y.'),
            'current_label': _activation_label(task),
            'edit_modal_id': f'edit-task-{task.pk}',
            'remove_modal_id': '',
            'checklist_count': checklist_count,
            'note_label': '',
        })

    rows.sort(key=lambda row: (
        0 if row['task'].enabled else 1,
        (row['task'].definition.title or '').casefold(),
        row['task'].pk,
    ))

    return render(request, 'organizations/task_settings.html', {
        'nav': 'settings',
        'organization': org,
        'rows': rows,
        'catalog_count': catalog_count,
        'add_custom_form': add_custom_form,
        'back_url': _with_org(reverse('settings_config'), organizations, org),
    })
