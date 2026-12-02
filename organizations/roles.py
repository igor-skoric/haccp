"""Uloge članstva i njihove sposobnosti.

Dodavanje nove role:
1. Membership.Role + migracija
2. unos u ROLE_CAPS
3. label se pojavi u formama automatski
"""

from .models import Membership

CAP_OPERATE = 'operate'
CAP_CONFIGURE = 'configure'
CAP_MANAGE_USERS = 'manage_users'

ROLE_CAPS = {
    Membership.Role.OWNER: {CAP_OPERATE, CAP_CONFIGURE, CAP_MANAGE_USERS},
    Membership.Role.MANAGER: {CAP_OPERATE, CAP_CONFIGURE, CAP_MANAGE_USERS},
    Membership.Role.STAFF: {CAP_OPERATE},
}

# Uloge sa company-wide scope-om (sve lokacije firme).
COMPANY_WIDE_ROLES = (
    Membership.Role.OWNER,
    Membership.Role.MANAGER,
)


def role_has_cap(role, capability):
    return capability in ROLE_CAPS.get(role, set())


def roles_with_cap(capability):
    return tuple(role for role, caps in ROLE_CAPS.items() if capability in caps)


def user_role_for_membership_role(role):
    """Mapira Membership.role na User.role."""
    from accounts.models import User
    if role == Membership.Role.OWNER:
        return User.Role.OWNER
    if role == Membership.Role.MANAGER:
        return User.Role.MANAGER
    return User.Role.STAFF
