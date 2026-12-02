"""B8B/B8B.1: arhiviranje i reaktivacija lokacija / firmi — bez trajnog brisanja HACCP istorije."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.permissions import is_platform_admin
from ops.models import (
    AlarmEpisode,
    CorrectiveAction,
    GoodsReceipt,
    HygieneCheck,
    OrganizationTask,
    TaskOccurrence,
)
from ops.scheduling import BELGRADE, ensure_occurrences
from organizations.access import can_add_location
from organizations.models import Company, Organization, OrganizationLifecycleEvent

ARCHIVE_OCCURRENCE_NOTE = 'archived_location'
REACTIVATION_NEXT_DAY_NOTE = (
    'Ponovna aktivacija istog dana: operativni rad nastavlja se narednog lokalnog dana.'
)


@dataclass
class ArchiveBlocker:
    code: str
    label: str
    count: int = 0
    url: str = ''
    item_ids: list = field(default_factory=list)


@dataclass
class ArchivePreflight:
    organization: Organization
    blockers: list[ArchiveBlocker] = field(default_factory=list)
    cancellable_open_ids: list[int] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.blockers


def _belgrade_today(now=None):
    now = now or timezone.now()
    return timezone.localtime(now, BELGRADE).date()


def _can_archive_location(user, organization) -> bool:
    if organization is None or not getattr(user, 'is_authenticated', False):
        return False
    if is_platform_admin(user) and user.organization_id is None:
        return True
    return can_add_location(user, organization.company)


def _can_reactivate_location(user, organization) -> bool:
    return _can_archive_location(user, organization)


def operations_effective_from(organization) -> date | None:
    """Datum od kog je dozvoljen redovan operativni rad.

    None = odmah (nema odložene reaktivacije) ili objekat nije u deferred stanju.
    Arhiviran objekat → None (operacije zabranjene posebno preko is_archived).
    """
    if organization is None or organization.is_archived:
        return None
    last = (
        OrganizationLifecycleEvent.objects.filter(
            organization=organization,
            event_type=OrganizationLifecycleEvent.EventType.REACTIVATED,
        )
        .order_by('-at', '-pk')
        .first()
    )
    if last is None:
        return None
    raw = (last.payload or {}).get('effective_from')
    if not raw:
        return None
    if isinstance(raw, date):
        return raw
    return date.fromisoformat(str(raw)[:10])


def is_organization_operational(organization, *, now=None) -> bool:
    if organization is None:
        return False
    if organization.is_archived:
        return False
    now = now or timezone.now()
    today = _belgrade_today(now)
    effective = operations_effective_from(organization)
    if effective is not None and today < effective:
        return False
    return True


def assert_organization_operational(organization, *, now=None):
    """Za operativne mutacije. Arhivirano ili pre effective_from → ValidationError."""
    if organization is None:
        return
    if organization.is_archived:
        raise ValidationError(
            'Objekat je arhiviran. Dozvoljen je samo pregled istorije.'
        )
    now = now or timezone.now()
    today = _belgrade_today(now)
    effective = operations_effective_from(organization)
    if effective is not None and today < effective:
        raise ValidationError(
            f'Objekat je ponovo aktivan od {effective.isoformat()}. '
            'Do tada je dozvoljen samo pregled istorije.'
        )


def archived_calendar_gaps(organization) -> list[tuple[date, date | None]]:
    """Intervali [start, end) bez novih obaveza (arhivirani period). end=None = još traje."""
    if organization is None:
        return []
    events = (
        OrganizationLifecycleEvent.objects.filter(
            organization=organization,
            event_type__in=(
                OrganizationLifecycleEvent.EventType.ARCHIVED,
                OrganizationLifecycleEvent.EventType.REACTIVATED,
            ),
        )
        .order_by('at', 'pk')
    )
    gaps: list[tuple[date, date | None]] = []
    open_start = None
    for ev in events:
        if ev.event_type == OrganizationLifecycleEvent.EventType.ARCHIVED:
            open_start = timezone.localtime(ev.at, BELGRADE).date()
        elif (
            ev.event_type == OrganizationLifecycleEvent.EventType.REACTIVATED
            and open_start is not None
        ):
            raw = (ev.payload or {}).get('effective_from')
            if raw:
                end = raw if isinstance(raw, date) else date.fromisoformat(str(raw)[:10])
            else:
                end = timezone.localtime(ev.at, BELGRADE).date()
            gaps.append((open_start, end))
            open_start = None
    if organization.is_archived and organization.archived_at:
        gaps.append((timezone.localtime(organization.archived_at, BELGRADE).date(), None))
    elif open_start is not None:
        gaps.append((open_start, None))
    return gaps


def day_in_archived_gap(organization, day: date) -> bool:
    for start, end in archived_calendar_gaps(organization):
        if end is None:
            if day >= start:
                return True
        elif start <= day < end:
            return True
    return False


def organization_archive_preflight(organization, *, now=None, user=None) -> ArchivePreflight:
    """Provera nerešenih slučajeva. Istekle OPEN periode prvo zatvara ensure_occurrences."""
    if organization is None:
        raise ValidationError('Lokacija nije pronađena.')
    now = now or timezone.now()
    today = _belgrade_today(now)
    result = ArchivePreflight(organization=organization)

    if organization.is_archived:
        result.blockers.append(ArchiveBlocker(
            code='already_archived',
            label='Objekat je već arhiviran.',
        ))
        return result

    ensure_occurrences(organization, today=today)

    active_alarms = list(
        AlarmEpisode.objects.filter(
            organization=organization,
            recovered_at__isnull=True,
            administratively_closed_at__isnull=True,
        ).order_by('-triggered_at', '-pk')[:50]
    )
    if active_alarms:
        result.blockers.append(ArchiveBlocker(
            code='active_alarms',
            label='Aktivni temperaturni incidenti (AlarmEpisode)',
            count=len(active_alarms),
            url=reverse('alerts'),
            item_ids=[row.pk for row in active_alarms],
        ))

    from django.db.models import Count
    recovered_no_reaction = list(
        AlarmEpisode.objects.filter(
            organization=organization,
            recovered_at__isnull=False,
        )
        .annotate(reaction_count=Count('reactions'))
        .filter(reaction_count=0)
        .order_by('-recovered_at', '-pk')[:50]
    )
    if recovered_no_reaction:
        result.blockers.append(ArchiveBlocker(
            code='recovered_without_reaction',
            label='Oporavljeni incidenti bez evidentirane reakcije',
            count=len(recovered_no_reaction),
            url=reverse('alerts'),
            item_ids=[row.pk for row in recovered_no_reaction],
        ))

    open_ca = list(
        CorrectiveAction.objects.filter(
            organization=organization,
            status__in=CorrectiveAction.ACTIVE_STATUSES,
        ).order_by('-detected_at', '-pk')[:50]
    )
    if open_ca:
        result.blockers.append(ArchiveBlocker(
            code='open_corrective',
            label='Otvorene OB-01 korektivne mere',
            count=len(open_ca),
            url=reverse('corrective_list'),
            item_ids=[row.pk for row in open_ca],
        ))

    open_receipts = list(
        GoodsReceipt.objects.filter(
            organization=organization,
            status=GoodsReceipt.Status.OPEN,
        ).order_by('-received_on', '-pk')[:50]
    )
    if open_receipts:
        result.blockers.append(ArchiveBlocker(
            code='open_receiving',
            label='Nezavršeni prijemi sirovina (OB-15)',
            count=len(open_receipts),
            url=reverse('receiving_list') + '?tab=open',
            item_ids=[row.pk for row in open_receipts],
        ))

    open_hygiene = list(
        HygieneCheck.objects.filter(
            organization=organization,
            status=HygieneCheck.Status.OPEN,
        ).order_by('-work_date', '-pk')[:50]
    )
    if open_hygiene:
        result.blockers.append(ArchiveBlocker(
            code='open_hygiene',
            label='Otvorene higijenske kontrole (OB-11)',
            count=len(open_hygiene),
            url=reverse('hygiene_list'),
            item_ids=[row.pk for row in open_hygiene],
        ))

    open_tasks = list(
        TaskOccurrence.objects.filter(
            organization=organization,
            status=TaskOccurrence.Status.OPEN,
        ).select_related('organization_task__definition')
        .order_by('period_start', 'pk')
    )
    due_open = []
    cancellable = []
    for occ in open_tasks:
        due = False
        if occ.period_end < today:
            due = True
        elif occ.due_at is not None and occ.due_at <= now:
            due = True
        if due:
            due_open.append(occ)
        else:
            cancellable.append(occ)

    if due_open:
        result.blockers.append(ArchiveBlocker(
            code='due_open_tasks',
            label='Dospeli neizvršeni zadaci (OPEN)',
            count=len(due_open),
            url=reverse('tasks'),
            item_ids=[row.pk for row in due_open],
        ))
    result.cancellable_open_ids = [row.pk for row in cancellable]
    return result


def _close_task_activations(organization, on_date):
    for org_task in OrganizationTask.objects.filter(organization=organization):
        window = (
            org_task.activations.filter(ended_on__isnull=True)
            .order_by('started_on')
            .first()
        )
        if window is None:
            continue
        window.ended_on = on_date
        window.save(update_fields=['ended_on'])


def _open_task_activations(organization, started_on):
    for org_task in OrganizationTask.objects.filter(
        organization=organization,
        enabled=True,
    ):
        if org_task.activations.filter(ended_on__isnull=True).exists():
            continue
        from ops.models import OrganizationTaskActivation
        OrganizationTaskActivation.objects.create(
            organization_task=org_task,
            started_on=started_on,
        )


def _cancel_not_due_open(organization, occurrence_ids, *, when, reason):
    if not occurrence_ids:
        return 0
    note = f'{ARCHIVE_OCCURRENCE_NOTE}: {reason}'.strip()[:500]
    return TaskOccurrence.objects.filter(
        organization=organization,
        pk__in=occurrence_ids,
        status=TaskOccurrence.Status.OPEN,
    ).update(
        status=TaskOccurrence.Status.CANCELLED,
        result=TaskOccurrence.Result.NOT_APPLICABLE,
        note=note,
        done_by=None,
        done_at=None,
    )


def _record_lifecycle(*, organization=None, company=None, event_type, actor, when, reason, payload=None):
    return OrganizationLifecycleEvent.objects.create(
        organization=organization,
        company=company,
        event_type=event_type,
        at=when,
        actor=actor,
        reason=(reason or '').strip(),
        payload=payload or {},
    )


@transaction.atomic
def archive_organization(organization, user, *, reason, now=None, force_preflight=None):
    """Arhiviraj jednu lokaciju. Ne briše HACCP istoriju."""
    if organization is None:
        raise ValidationError('Lokacija nije pronađena.')
    if not _can_archive_location(user, organization):
        raise PermissionDenied('Nemaš pravo arhiviranja ovog objekta.')
    reason = (reason or '').strip()
    if not reason:
        raise ValidationError({'archive_reason': 'Upiši razlog arhiviranja.'})

    now = now or timezone.now()
    today = _belgrade_today(now)

    qs = Organization.objects.filter(pk=organization.pk)
    if connection.features.has_select_for_update:
        qs = qs.select_for_update()
    locked = qs.first()
    if locked is None:
        raise ValidationError('Lokacija nije pronađena.')
    if locked.is_archived:
        return locked

    preflight = force_preflight or organization_archive_preflight(locked, now=now, user=user)
    if not preflight.ok:
        labels = '; '.join(f'{b.label} ({b.count})' for b in preflight.blockers if b.count)
        raise ValidationError(
            'Arhiviranje nije moguće dok postoje nerešeni slučajevi: '
            + (labels or 'pogledaj listu blokada.')
        )

    _cancel_not_due_open(
        locked,
        preflight.cancellable_open_ids,
        when=now,
        reason=reason,
    )
    _close_task_activations(locked, today)

    locked.archived_at = now
    locked.archived_by = user
    locked.archive_reason = reason
    locked.save(update_fields=['archived_at', 'archived_by', 'archive_reason'])

    _record_lifecycle(
        organization=locked,
        company=locked.company,
        event_type=OrganizationLifecycleEvent.EventType.ARCHIVED,
        actor=user,
        when=now,
        reason=reason,
        payload={'cancelled_open': preflight.cancellable_open_ids},
    )

    company = locked.company
    if company and not company.locations.filter(archived_at__isnull=True).exists():
        if not company.is_archived:
            company.archived_at = now
            company.archived_by = user
            company.archive_reason = reason
            company.save(update_fields=['archived_at', 'archived_by', 'archive_reason'])
            _record_lifecycle(
                company=company,
                event_type=OrganizationLifecycleEvent.EventType.COMPANY_ARCHIVED,
                actor=user,
                when=now,
                reason=reason,
            )

    return locked


@transaction.atomic
def archive_company(company, user, *, reason, now=None):
    """Arhiviraj sve lokacije firme atomski. Rollback ako bilo koja ne prolazi preflight."""
    if company is None:
        raise ValidationError('Firma nije pronađena.')
    if not can_add_location(user, company) and not (
        is_platform_admin(user) and user.organization_id is None
    ):
        raise PermissionDenied('Nemaš pravo arhiviranja ove firme.')
    reason = (reason or '').strip()
    if not reason:
        raise ValidationError({'archive_reason': 'Upiši razlog arhiviranja.'})

    now = now or timezone.now()
    qs = Company.objects.filter(pk=company.pk)
    if connection.features.has_select_for_update:
        qs = qs.select_for_update()
    locked_company = qs.first()
    if locked_company is None:
        raise ValidationError('Firma nije pronađena.')
    if locked_company.is_archived:
        return locked_company

    locations = list(
        Organization.objects.filter(company=locked_company)
        .order_by('pk')
    )
    if connection.features.has_select_for_update:
        list(
            Organization.objects.filter(company=locked_company)
            .select_for_update()
            .order_by('pk')
        )

    failures = []
    preflights = {}
    for loc in locations:
        if loc.is_archived:
            continue
        pf = organization_archive_preflight(loc, now=now, user=user)
        preflights[loc.pk] = pf
        if not pf.ok:
            failures.append(f'{loc.name}: ' + ', '.join(b.label for b in pf.blockers))
    if failures:
        raise ValidationError(
            'Arhiviranje firme nije moguće. Problemi po lokacijama: '
            + ' | '.join(failures)
        )

    for loc in locations:
        if loc.is_archived:
            continue
        archive_organization(
            loc,
            user,
            reason=reason,
            now=now,
            force_preflight=preflights[loc.pk],
        )

    locked_company.refresh_from_db()
    if not locked_company.is_archived:
        locked_company.archived_at = now
        locked_company.archived_by = user
        locked_company.archive_reason = reason
        locked_company.save(update_fields=['archived_at', 'archived_by', 'archive_reason'])
        _record_lifecycle(
            company=locked_company,
            event_type=OrganizationLifecycleEvent.EventType.COMPANY_ARCHIVED,
            actor=user,
            when=now,
            reason=reason,
        )
    return locked_company


@transaction.atomic
def reactivate_organization(organization, user, *, reason='', now=None):
    """Ponovo aktiviraj lokaciju. Isti ID; bez MISSED za arhivirani period."""
    if organization is None:
        raise ValidationError('Lokacija nije pronađena.')
    if not _can_reactivate_location(user, organization):
        raise PermissionDenied('Nemaš pravo ponovne aktivacije ovog objekta.')

    now = now or timezone.now()
    today = _belgrade_today(now)
    reason = (reason or '').strip() or 'Ponovna aktivacija'

    qs = Organization.objects.filter(pk=organization.pk)
    if connection.features.has_select_for_update:
        qs = qs.select_for_update()
    locked = qs.first()
    if locked is None:
        raise ValidationError('Lokacija nije pronađena.')
    if not locked.is_archived:
        return locked, today

    archived_day = timezone.localtime(locked.archived_at, BELGRADE).date()
    if archived_day == today:
        effective = today + timedelta(days=1)
        same_day = True
    else:
        effective = today
        same_day = False

    prev_archived_at = locked.archived_at
    prev_reason = locked.archive_reason
    locked.archived_at = None
    locked.archived_by = None
    locked.archive_reason = ''
    locked.save(update_fields=['archived_at', 'archived_by', 'archive_reason'])

    _open_task_activations(locked, effective)

    # B8B.1: ne pomeraj watermark na effective−1 (preskočio bi catch-up PRE arhive).
    # Scheduler preskače arhivirani interval preko lifecycle gap-ova.
    from ops.models import OrganizationTaskSyncState
    state, _ = OrganizationTaskSyncState.objects.get_or_create(organization=locked)
    state.last_error = ''
    state.save(update_fields=['last_error'])

    _record_lifecycle(
        organization=locked,
        company=locked.company,
        event_type=OrganizationLifecycleEvent.EventType.REACTIVATED,
        actor=user,
        when=now,
        reason=reason,
        payload={
            'previous_archived_at': prev_archived_at.isoformat() if prev_archived_at else None,
            'previous_archive_reason': prev_reason,
            'effective_from': effective.isoformat(),
            'same_day_deferred': same_day,
            'archive_gap_start': archived_day.isoformat(),
            'archive_gap_end': effective.isoformat(),
        },
    )

    company = locked.company
    if company and company.is_archived:
        company.archived_at = None
        company.archived_by = None
        company.archive_reason = ''
        company.save(update_fields=['archived_at', 'archived_by', 'archive_reason'])
        _record_lifecycle(
            company=company,
            event_type=OrganizationLifecycleEvent.EventType.COMPANY_REACTIVATED,
            actor=user,
            when=now,
            reason=reason,
        )

    return locked, effective
