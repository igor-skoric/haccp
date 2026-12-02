"""Administracija korisnika unutar firme (owner / manager / platform admin)."""

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.models import User
from accounts.permissions import is_platform_admin

from .access import can_add_location
from .models import Membership
from .roles import COMPANY_WIDE_ROLES, user_role_for_membership_role


def can_manage_company_users(user, company):
    """Company-wide manage_users (owner/manager) ili platform admin."""
    if company is None or not getattr(user, 'is_authenticated', False):
        return False
    if user.organization_id is None and is_platform_admin(user):
        return True
    return can_add_location(user, company)


def is_formal_company_owner(user, company):
    """Formalni vlasnik = company-wide Membership.Role.OWNER."""
    if user is None or company is None:
        return False
    return Membership.objects.filter(
        user=user,
        company=company,
        role=Membership.Role.OWNER,
        location__isnull=True,
    ).exists()


def can_assign_owner_role(actor, company):
    """Samo formalni vlasnik ili platform admin sme dodeliti/menjati owner ulogu."""
    if company is None or not getattr(actor, 'is_authenticated', False):
        return False
    if actor.organization_id is None and is_platform_admin(actor):
        return True
    return is_formal_company_owner(actor, company)


def membership_role_choices_for_actor(actor, company, *, current_role=None):
    """UI choices: manager ne vidi owner osim ako uređuje postojećeg vlasnika (zaključano)."""
    choices = list(Membership.Role.choices)
    if can_assign_owner_role(actor, company):
        return choices
    if current_role == Membership.Role.OWNER:
        return [
            (value, label)
            for value, label in choices
            if value == Membership.Role.OWNER
        ]
    return [
        (value, label)
        for value, label in choices
        if value != Membership.Role.OWNER
    ]


def list_company_members(company):
    """Jedan red po korisniku, sa listom membership-a / lokacija."""
    if company is None:
        return []
    rows = list(
        Membership.objects
        .filter(company=company)
        .select_related('user', 'location')
        .order_by('user__first_name', 'user__last_name', 'user__username', 'pk')
    )
    by_user = {}
    order = []
    for item in rows:
        uid = item.user_id
        if uid not in by_user:
            by_user[uid] = {
                'user': item.user,
                'memberships': [],
                'role': item.role,
                'primary': item,
            }
            order.append(uid)
        by_user[uid]['memberships'].append(item)
        if item.location_id is None or item.role in COMPANY_WIDE_ROLES:
            by_user[uid]['role'] = item.role
            by_user[uid]['primary'] = item
        if item.role == Membership.Role.OWNER and item.location_id is None:
            by_user[uid]['role'] = Membership.Role.OWNER
            by_user[uid]['primary'] = item

    result = []
    for uid in order:
        group = by_user[uid]
        memberships = group['memberships']
        if any(m.location_id is None for m in memberships):
            locations = []
            all_locations = True
            scope_label = 'Sve lokacije'
        else:
            locations = [m.location for m in memberships if m.location_id]
            locations.sort(key=lambda loc: (loc.name, loc.pk))
            all_locations = False
            scope_label = ', '.join(loc.name for loc in locations) or 'Bez lokacije'
        role = group['role']
        result.append({
            'user': group['user'],
            'memberships': memberships,
            'primary': group['primary'],
            'role': role,
            'role_label': dict(Membership.Role.choices).get(role, role),
            'locations': locations,
            'all_locations': all_locations,
            'scope_label': scope_label,
        })
    role_rank = {
        Membership.Role.OWNER: 0,
        Membership.Role.MANAGER: 1,
        Membership.Role.STAFF: 2,
    }
    result.sort(key=lambda row: (
        role_rank.get(row['role'], 9),
        (row['user'].first_name or '').casefold(),
        (row['user'].last_name or '').casefold(),
        row['user'].username.casefold(),
    ))
    return result


def list_company_memberships(company):
    """Kompatibilnost: ravna lista membership redova."""
    if company is None:
        return []
    return list(
        Membership.objects
        .filter(company=company)
        .select_related('user', 'location')
        .order_by('role', 'user__first_name', 'user__last_name', 'user__username', 'pk')
    )


def _company_owner_count(company, *, exclude_user_id=None):
    qs = Membership.objects.filter(
        company=company,
        role=Membership.Role.OWNER,
        location__isnull=True,
        user__is_active=True,
    )
    if exclude_user_id:
        qs = qs.exclude(user_id=exclude_user_id)
    return qs.values('user_id').distinct().count()


def _memberships_are_formal_owner(memberships):
    return any(
        m.role == Membership.Role.OWNER and m.location_id is None
        for m in memberships
    )


def _assert_may_set_owner_role(actor, company, *, new_role, was_owner):
    if new_role == Membership.Role.OWNER and not was_owner:
        if not can_assign_owner_role(actor, company):
            raise ValidationError(
                {'role': 'Samo vlasnik ili administrator platforme sme dodeliti ulogu vlasnika.'},
            )
    if was_owner and new_role != Membership.Role.OWNER:
        if not can_assign_owner_role(actor, company):
            raise ValidationError(
                {'role': 'Menadžer ne sme menjati ulogu formalnog vlasnika.'},
            )


def _resolve_locations(company, locations, *, all_locations, role):
    """Vrati listu Organization ili [None] za company-wide."""
    if role in COMPANY_WIDE_ROLES or all_locations:
        return [None]
    resolved = []
    seen = set()
    for loc in locations or []:
        if loc is None:
            continue
        if getattr(loc, 'company_id', None) != company.pk:
            raise ValidationError({'locations': 'Lokacija ne pripada ovoj firmi.'})
        if loc.pk in seen:
            continue
        seen.add(loc.pk)
        resolved.append(loc)
    if not resolved:
        raise ValidationError({'locations': 'Izaberi bar jednu lokaciju ili uključi sve lokacije.'})
    return resolved


def _home_location(company, location_objs):
    for loc in location_objs:
        if loc is not None:
            return loc
    home = company.locations.order_by('pk').first()
    if home is None:
        raise ValidationError('Firma nema lokaciju. Prvo dodaj lokaciju.')
    return home


def _sync_memberships(user, company, role, location_objs):
    Membership.objects.filter(user=user, company=company).delete()
    created = []
    for loc in location_objs:
        membership = Membership(
            user=user,
            company=company,
            location=loc,
            role=role,
        )
        membership.full_clean()
        membership.save()
        created.append(membership)
    return created


def create_company_user(
    company,
    actor,
    *,
    username,
    password,
    first_name='',
    last_name='',
    email='',
    phone='',
    role=Membership.Role.STAFF,
    locations=None,
    all_locations=False,
    # legacy single location
    location=None,
):
    if not can_manage_company_users(actor, company):
        raise PermissionDenied('Nemaš pravo upravljanja korisnicima ove firme.')

    username = (username or '').strip()
    first_name = ' '.join((first_name or '').split())
    last_name = ' '.join((last_name or '').split())
    email = (email or '').strip()
    phone = ' '.join((phone or '').split())
    role = role or Membership.Role.STAFF

    if role not in dict(Membership.Role.choices):
        raise ValidationError({'role': 'Nepoznata uloga.'})
    if role == User.Role.PLATFORM_ADMIN or role == 'platform_admin':
        raise ValidationError({'role': 'Uloga administratora platforme se ne dodeljuje ovde.'})
    _assert_may_set_owner_role(actor, company, new_role=role, was_owner=False)
    if not username:
        raise ValidationError({'username': 'Upiši korisničko ime.'})
    if User.objects.filter(username__iexact=username).exists():
        raise ValidationError({'username': 'Korisničko ime je zauzeto.'})
    if not password:
        raise ValidationError({'password': 'Upiši lozinku.'})
    validate_password(password)

    if locations is None and location is not None:
        locations = [location]
    location_objs = _resolve_locations(
        company,
        locations,
        all_locations=all_locations,
        role=role,
    )
    home = _home_location(company, location_objs)
    user_role = user_role_for_membership_role(role)

    with transaction.atomic():
        user = User(
            username=username,
            email=email,
            phone=phone,
            first_name=first_name,
            last_name=last_name,
            role=user_role,
            organization=home,
        )
        user.set_password(password)
        user.full_clean()
        user.save()
        created = _sync_memberships(user, company, role, location_objs)
    return created[0]


def update_company_user(
    company,
    actor,
    user,
    *,
    first_name=None,
    last_name=None,
    email=None,
    phone=None,
    role=None,
    locations=None,
    all_locations=False,
    password=None,
    # legacy
    location=None,
    membership=None,
):
    if not can_manage_company_users(actor, company):
        raise PermissionDenied('Nemaš pravo upravljanja korisnicima ove firme.')

    if membership is not None and user is None:
        user = membership.user
    user_id = user.pk if hasattr(user, 'pk') else user
    locked_user = User.objects.filter(pk=user_id).first()
    if locked_user is None:
        raise ValidationError('Korisnik nije dostupan.')
    if not Membership.objects.filter(user=locked_user, company=company).exists():
        raise ValidationError('Članstvo nije dostupno.')
    if locked_user.role == User.Role.PLATFORM_ADMIN:
        raise ValidationError('Administrator platforme se ne menja ovde.')

    existing = list(Membership.objects.filter(user=locked_user, company=company))
    current_role = existing[0].role
    for item in existing:
        if item.role == Membership.Role.OWNER and item.location_id is None:
            current_role = Membership.Role.OWNER
            break
        if item.role == Membership.Role.MANAGER and item.location_id is None:
            current_role = Membership.Role.MANAGER

    new_role = role if role is not None else current_role
    if new_role not in dict(Membership.Role.choices):
        raise ValidationError({'role': 'Nepoznata uloga.'})
    if new_role == 'platform_admin':
        raise ValidationError({'role': 'Uloga administratora platforme se ne dodeljuje ovde.'})

    was_owner = _memberships_are_formal_owner(existing)
    _assert_may_set_owner_role(
        actor,
        company,
        new_role=new_role,
        was_owner=was_owner,
    )
    if was_owner and new_role == Membership.Role.OWNER and not can_assign_owner_role(actor, company):
        # Manager sme da ažurira profil vlasnika, ali ne sme da dira ulogu/scope.
        if role is not None and role != Membership.Role.OWNER:
            raise ValidationError({'role': 'Menadžer ne sme menjati ulogu formalnog vlasnika.'})
        new_role = Membership.Role.OWNER
        location_objs = [None]
    else:
        if locations is None and location is not None:
            locations = [location]
        if locations is None and not all_locations and role is None:
            if any(m.location_id is None for m in existing):
                location_objs = [None]
            else:
                location_objs = [m.location for m in existing if m.location_id]
        else:
            location_objs = _resolve_locations(
                company,
                locations,
                all_locations=all_locations,
                role=new_role,
            )

    will_be_owner = new_role == Membership.Role.OWNER and location_objs == [None]
    if was_owner and not will_be_owner and _company_owner_count(company, exclude_user_id=locked_user.pk) < 1:
        raise ValidationError('Firma mora imati bar jednog vlasnika.')

    with transaction.atomic():
        if first_name is not None:
            locked_user.first_name = ' '.join(first_name.split())
        if last_name is not None:
            locked_user.last_name = ' '.join(last_name.split())
        if email is not None:
            locked_user.email = email.strip()
        if phone is not None:
            locked_user.phone = ' '.join(phone.split())
        locked_user.role = user_role_for_membership_role(new_role)
        home = _home_location(company, location_objs)
        if locked_user.organization_id is None or (
            getattr(locked_user.organization, 'company_id', None) == company.pk
        ):
            locked_user.organization = home
        if password:
            validate_password(password, user=locked_user)
            locked_user.set_password(password)
        locked_user.full_clean()
        locked_user.save()
        created = _sync_memberships(locked_user, company, new_role, location_objs)
    return created[0]


def update_company_membership(company, actor, membership, **kwargs):
    """Kompatibilni wrapper — ažurira celog korisnika u firmi."""
    return update_company_user(
        company,
        actor,
        membership.user if hasattr(membership, 'user') else None,
        membership=membership,
        **kwargs,
    )


def deactivate_company_member(company, actor, membership=None, *, user=None):
    if not can_manage_company_users(actor, company):
        raise PermissionDenied('Nemaš pravo upravljanja korisnicima ove firme.')

    if user is None and membership is not None:
        user = membership.user if hasattr(membership, 'user') else None
    user_id = user.pk if hasattr(user, 'pk') else user
    locked_user = User.objects.filter(pk=user_id).first()
    if locked_user is None:
        raise ValidationError('Korisnik nije dostupan.')
    memberships = list(Membership.objects.filter(user=locked_user, company=company))
    if not memberships:
        raise ValidationError('Članstvo nije dostupno.')
    if locked_user.pk == actor.pk:
        raise ValidationError('Ne možeš ukloniti sopstveni nalog.')
    if locked_user.role == User.Role.PLATFORM_ADMIN:
        raise ValidationError('Administrator platforme se ne uklanja ovde.')
    if _memberships_are_formal_owner(memberships):
        if not can_assign_owner_role(actor, company):
            raise ValidationError('Menadžer ne sme ukloniti formalnog vlasnika.')
        if _company_owner_count(company, exclude_user_id=locked_user.pk) < 1:
            raise ValidationError('Firma mora imati bar jednog vlasnika.')

    with transaction.atomic():
        Membership.objects.filter(user=locked_user, company=company).delete()
        other = Membership.objects.filter(user=locked_user).exists()
        if not other:
            locked_user.is_active = False
            if locked_user.organization_id and getattr(
                locked_user.organization, 'company_id', None,
            ) == company.pk:
                locked_user.organization = None
            locked_user.save(update_fields=['is_active', 'organization'])
    return locked_user
