"""Platform hub: pregled klijenata, kreiranje i reaktivacija firmi."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from accounts.models import User
from accounts.permissions import is_platform_admin

from .access import can_add_location
from .locations import create_location
from .members import create_company_user
from .models import Company, Membership, Organization, OrganizationLifecycleEvent
from .archiving import reactivate_organization


def platform_overview_stats():
    """Agregati za platform hub — bez platform_admin naloga u user brojačima."""
    active_companies = Company.objects.filter(archived_at__isnull=True).count()
    archived_companies = Company.objects.filter(archived_at__isnull=False).count()
    locations_active = Organization.objects.filter(archived_at__isnull=True).count()
    locations_archived = Organization.objects.filter(archived_at__isnull=False).count()

    client_memberships = Membership.objects.exclude(user__role=User.Role.PLATFORM_ADMIN)
    users_total = client_memberships.values('user_id').distinct().count()
    users_owner = (
        client_memberships
        .filter(role=Membership.Role.OWNER, location__isnull=True)
        .values('user_id')
        .distinct()
        .count()
    )
    users_manager = (
        client_memberships
        .filter(role=Membership.Role.MANAGER)
        .values('user_id')
        .distinct()
        .count()
    )
    users_staff = (
        client_memberships
        .filter(role=Membership.Role.STAFF)
        .values('user_id')
        .distinct()
        .count()
    )
    return {
        'active_companies': active_companies,
        'archived_companies': archived_companies,
        'locations_active': locations_active,
        'locations_archived': locations_archived,
        'users_total': users_total,
        'users_owner': users_owner,
        'users_manager': users_manager,
        'users_staff': users_staff,
    }


def _assert_platform_actor(actor):
    if (
        not getattr(actor, 'is_authenticated', False)
        or not is_platform_admin(actor)
        or actor.organization_id is not None
    ):
        raise PermissionDenied('Samo administrator platforme sme da kreira klijente.')


@transaction.atomic
def create_platform_client(
    actor,
    *,
    company_name,
    location_name,
    address,
    industry,
    owner_username,
    owner_password,
    owner_first_name='',
    owner_last_name='',
    owner_email='',
    owner_phone='',
):
    """Nova firma + prva lokacija + vlasnik. Atomicno."""
    _assert_platform_actor(actor)
    company_name = ' '.join((company_name or '').split())
    location_name = ' '.join((location_name or '').split())
    address = ' '.join((address or '').split())
    if not company_name:
        raise ValidationError({'company_name': 'Upiši naziv firme.'})
    if not location_name:
        raise ValidationError({'location_name': 'Upiši naziv lokacije.'})
    if not address:
        raise ValidationError({'address': 'Upiši adresu lokacije.'})
    if industry is None:
        raise ValidationError({'industry': 'Izaberi delatnost.'})

    company = Company(name=company_name)
    company.full_clean()
    company.save()

    location = create_location(company, location_name, industry, address)
    membership = create_company_user(
        company,
        actor,
        username=owner_username,
        password=owner_password,
        first_name=owner_first_name,
        last_name=owner_last_name,
        email=owner_email,
        phone=owner_phone,
        role=Membership.Role.OWNER,
        all_locations=True,
    )
    return company, location, membership


def _can_reactivate_company(user, company) -> bool:
    if company is None or not getattr(user, 'is_authenticated', False):
        return False
    if is_platform_admin(user) and user.organization_id is None:
        return True
    return can_add_location(user, company)


@transaction.atomic
def reactivate_company(company, user, *, reason=''):
    """Reaktiviraj sve arhivirane lokacije; po potrebi i samu firmu."""
    if company is None:
        raise ValidationError('Firma nije pronađena.')
    if not _can_reactivate_company(user, company):
        raise PermissionDenied('Nemaš pravo ponovne aktivacije ove firme.')

    now = timezone.now()
    reason = (reason or '').strip() or 'Ponovna aktivacija'

    archived_locations = list(
        Organization.objects.filter(company=company, archived_at__isnull=False).order_by('pk')
    )
    for loc in archived_locations:
        reactivate_organization(loc, user, reason=reason, now=now)

    company.refresh_from_db()
    if company.is_archived:
        company.archived_at = None
        company.archived_by = None
        company.archive_reason = ''
        company.save(update_fields=['archived_at', 'archived_by', 'archive_reason'])
        OrganizationLifecycleEvent.objects.create(
            organization=None,
            company=company,
            event_type=OrganizationLifecycleEvent.EventType.COMPANY_REACTIVATED,
            at=now,
            actor=user,
            reason=reason,
            payload={},
        )
    return company


def companies_with_location_counts(*, archived=False):
    """Lista firmi sa brojem lokacija (aktivnih / ukupno za prikaz)."""
    qs = Company.objects.annotate(
        locations_total=Count('locations', distinct=True),
        locations_active_count=Count(
            'locations',
            filter=Q(locations__archived_at__isnull=True),
            distinct=True,
        ),
        locations_archived_count=Count(
            'locations',
            filter=Q(locations__archived_at__isnull=False),
            distinct=True,
        ),
        owners_count=Count(
            'memberships__user_id',
            filter=Q(
                memberships__role=Membership.Role.OWNER,
                memberships__location__isnull=True,
            ),
            distinct=True,
        ),
    ).order_by('name')
    if archived:
        return qs.filter(archived_at__isnull=False)
    return qs.filter(archived_at__isnull=True)


def platform_recent_activities(*, limit=8):
    """Stvarni audit događaji za hub — prazno ako nema zapisa."""
    from .models import PlatformSupportEvent

    rows = []
    for event in (
        PlatformSupportEvent.objects
        .select_related('actor', 'organization', 'company')
        .order_by('-at', '-pk')[:limit]
    ):
        actor = (
            (event.actor.get_full_name() or event.actor.username)
            if event.actor_id
            else 'Sistem'
        )
        company_name = (
            event.company.name
            if event.company_id
            else (event.organization.company.name if event.organization_id else '')
        )
        location_name = event.organization.name if event.organization_id else ''
        if event.event_type == PlatformSupportEvent.EventType.ENTER_WORK:
            title = 'Ulazak u podršku'
            detail = f'{actor} · {company_name}' + (f' · {location_name}' if location_name else '')
        else:
            title = 'Izlazak iz podrške'
            detail = f'{actor} · {company_name}' + (f' · {location_name}' if location_name else '')
        rows.append({
            'at': event.at,
            'title': title,
            'detail': detail,
            'kind': 'support',
        })

    for event in (
        OrganizationLifecycleEvent.objects
        .select_related('actor', 'organization', 'company')
        .order_by('-at', '-pk')[:limit]
    ):
        actor = (
            (event.actor.get_full_name() or event.actor.username)
            if event.actor_id
            else 'Sistem'
        )
        company_name = event.company.name if event.company_id else ''
        location_name = event.organization.name if event.organization_id else ''
        target = company_name or location_name or '—'
        rows.append({
            'at': event.at,
            'title': event.get_event_type_display(),
            'detail': f'{actor} · {target}',
            'kind': 'lifecycle',
        })

    rows.sort(key=lambda row: (row['at'], row['title']), reverse=True)
    return rows[:limit]
