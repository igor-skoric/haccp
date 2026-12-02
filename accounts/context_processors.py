from django.utils import timezone

from accounts.permissions import (
    can_configure,
    can_manage_members,
    can_operate,
    is_platform_admin,
)
from organizations.access import WORK_MODE_SESSION_KEY, accessible_locations
from organizations.archiving import (
    is_organization_operational,
    operations_effective_from,
)
from ops.scheduling import BELGRADE


def access(request):
    user = getattr(request, 'user', None)
    tenant = getattr(request, 'tenant', None)
    impersonator = getattr(request, 'impersonator', None)
    is_impersonating = impersonator is not None
    if user is None or not user.is_authenticated:
        return {
            'can_operate': False,
            'can_configure': False,
            'can_manage_members': False,
            'can_pick_org': False,
            'can_switch_location': False,
            'accessible_locations': [],
            'impersonator': None,
            'is_impersonating': False,
            'in_location_work': False,
            'support_company_name': '',
            'support_location_name': '',
            'tenant_is_archived': False,
            'archive_history_mode': False,
            'operations_resume_on': None,
        }
    locations = list(accessible_locations(user)) if user.organization_id else []
    work_id = request.session.get(WORK_MODE_SESSION_KEY) if hasattr(request, 'session') else None
    in_location_work = bool(
        not is_impersonating
        and is_platform_admin(user)
        and tenant is not None
        and work_id == tenant.pk
    )
    support_company_name = ''
    support_location_name = ''
    if in_location_work and tenant is not None:
        support_location_name = tenant.name or ''
        company = getattr(tenant, 'company', None)
        if company is not None:
            support_company_name = company.name or ''
    archived = bool(tenant is not None and getattr(tenant, 'is_archived', False))
    operational = is_organization_operational(tenant) if tenant is not None else False
    today = timezone.localtime(timezone.now(), BELGRADE).date()
    resume_on = operations_effective_from(tenant) if tenant is not None else None
    if resume_on is not None and today >= resume_on:
        resume_on = None
    operate = can_operate(user, tenant)
    configure = can_configure(user, tenant)
    return {
        'can_operate': operate and operational,
        'can_configure': configure and operational,
        'can_manage_members': can_manage_members(user, tenant) and operational,
        'can_pick_org': (
            not is_impersonating
            and user.organization_id is None
            and is_platform_admin(user)
        ),
        'can_switch_location': len(locations) > 1,
        'accessible_locations': locations,
        'impersonator': impersonator,
        'is_impersonating': is_impersonating,
        'in_location_work': in_location_work,
        'support_company_name': support_company_name,
        'support_location_name': support_location_name,
        'tenant_is_archived': archived,
        'archive_history_mode': archived or (resume_on is not None),
        'operations_resume_on': resume_on,
    }
