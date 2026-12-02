"""Pomoćnici za prikaz naloga / avatara."""

from django.db.models import Q

from organizations.models import Membership


def user_initials(user):
    first = (getattr(user, 'first_name', '') or '').strip()
    last = (getattr(user, 'last_name', '') or '').strip()
    if first and last:
        return (first[0] + last[0]).upper()
    if first:
        return first[:2].upper()
    username = (getattr(user, 'username', '') or '?').strip()
    return username[:2].upper()


def membership_for(user, tenant):
    if tenant is None or not getattr(tenant, 'company_id', None):
        return None
    return (
        Membership.objects.filter(
            user=user,
            company_id=tenant.company_id,
        )
        .filter(Q(location__isnull=True) | Q(location_id=tenant.pk))
        .select_related('company', 'location')
        .order_by('location_id')
        .first()
    )
