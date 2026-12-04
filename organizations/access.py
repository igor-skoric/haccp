"""Pristup lokacijama firme.

Članstvo sa praznom lokacijom pokriva sve objekte firme.
Članstvo sa lokacijom pokriva samo taj objekat.
Ako korisnik još nema članstvo, važi stari par User.organization + User.role.
"""

from django.db.models import Q

from accounts.models import User
from organizations.models import Membership, Organization
from organizations.roles import (
    CAP_CONFIGURE,
    CAP_MANAGE_USERS,
    CAP_OPERATE,
    roles_with_cap,
)

ACTIVE_LOCATION_SESSION_KEY = 'active_location_id'
WORK_MODE_SESSION_KEY = 'platform_work_mode'


def ensure_default_membership(user):
    """Napravi početno članstvo ako ga firma još nema. Ne prepisuje kasniju dodelu."""
    if not user.pk or not user.organization_id:
        return
    if user.role not in (User.Role.OWNER, User.Role.MANAGER, User.Role.STAFF):
        return
    company_id = (
        Organization.objects.filter(pk=user.organization_id)
        .values_list('company_id', flat=True)
        .first()
    )
    if not company_id:
        return
    if Membership.objects.filter(user_id=user.pk, company_id=company_id).exists():
        return
    if user.role == User.Role.OWNER:
        Membership.objects.create(
            user_id=user.pk,
            company_id=company_id,
            location=None,
            role=Membership.Role.OWNER,
        )
        return
    if user.role == User.Role.MANAGER:
        Membership.objects.create(
            user_id=user.pk,
            company_id=company_id,
            location=None,
            role=Membership.Role.MANAGER,
        )
        return
    Membership.objects.create(
        user_id=user.pk,
        company_id=company_id,
        location_id=user.organization_id,
        role=Membership.Role.STAFF,
    )


def accessible_locations(user):
    if not getattr(user, 'is_authenticated', False):
        return Organization.objects.none()
    wide_companies = Membership.objects.filter(
        user=user,
        location__isnull=True,
    ).values('company_id')
    scoped_locations = Membership.objects.filter(
        user=user,
        location__isnull=False,
    ).values('location_id')
    locations = (
        Organization.objects.filter(Q(company_id__in=wide_companies) | Q(pk__in=scoped_locations))
        .select_related('company', 'industry')
        .order_by('name', 'pk')
    )
    if locations.exists():
        return locations
    if user.organization_id:
        return (
            Organization.objects.filter(pk=user.organization_id)
            .select_related('company', 'industry')
        )
    return Organization.objects.none()


def membership_grants(user, organization, *, configure):
    if organization is None or not organization.company_id:
        return False
    capability = CAP_CONFIGURE if configure else CAP_OPERATE
    roles = roles_with_cap(capability)
    if not roles:
        return False
    return (
        Membership.objects.filter(
            user=user,
            company_id=organization.company_id,
            role__in=roles,
        )
        .filter(Q(location__isnull=True) | Q(location_id=organization.pk))
        .exists()
    )


def has_membership(user):
    return Membership.objects.filter(user_id=user.pk).exists()


def can_add_location(user, company):
    """Dodavanje lokacije / upravljanje firmom — manage_users capability + company-wide scope."""
    if company is None or not getattr(user, 'is_authenticated', False):
        return False
    if user.organization_id is None and (
        user.is_superuser or user.role == User.Role.PLATFORM_ADMIN
    ):
        return True
    manage_roles = roles_with_cap(CAP_MANAGE_USERS)
    if manage_roles and Membership.objects.filter(
        user=user,
        company=company,
        location__isnull=True,
        role__in=manage_roles,
    ).exists():
        return True
    return (
        user.role in (User.Role.OWNER, User.Role.MANAGER)
        and user.organization_id
        and user.organization.company_id == company.pk
        and not has_membership(user)
    )


def can_edit_company_details(user, company):
    """
    PIB / MB / sedište firme: platform admin ili vlasnik firme.
    Menadžer i ostale role — ne (postojeća pravila za lokacije ostaju odvojena).
    """
    if company is None or not getattr(user, 'is_authenticated', False):
        return False
    if user.organization_id is None and (
        user.is_superuser or user.role == User.Role.PLATFORM_ADMIN
    ):
        return True
    if Membership.objects.filter(
        user=user,
        company=company,
        location__isnull=True,
        role=Membership.Role.OWNER,
    ).exists():
        return True
    return (
        user.role == User.Role.OWNER
        and user.organization_id
        and user.organization.company_id == company.pk
        and not has_membership(user)
    )


def user_belongs_to_location(user, organization):
    """Korisnik sme da bude odgovorno lice na lokaciji."""
    if user is None or organization is None:
        return False
    if user.organization_id is None:
        return True
    if has_membership(user):
        return membership_grants(user, organization, configure=False)
    return user.organization_id == organization.pk
