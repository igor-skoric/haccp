"""Obrada propuštenih zadataka — bez menjanja TaskOccurrence.status."""

from __future__ import annotations

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.permissions import can_configure, can_operate
from ops.models import TaskMissedEvent, TaskMissedHandling, TaskOccurrence


def _require_operate(user, organization):
    if organization is None or not can_operate(user, organization):
        raise PermissionDenied('Nemaš pravo rada na ovom objektu.')


def _require_configure(user, organization):
    if organization is None or not can_configure(user, organization):
        raise PermissionDenied('Nemaš pravo pregleda propusta na ovom objektu.')


def _lock_occurrence(occurrence_id, organization) -> TaskOccurrence:
    return (
        TaskOccurrence.objects.select_for_update()
        .select_related('organization_task__definition')
        .get(pk=occurrence_id, organization=organization)
    )


def _append_event(handling, event_type, actor, payload):
    return TaskMissedEvent.objects.create(
        handling=handling,
        occurrence_id=handling.occurrence_id,
        organization_id=handling.organization_id,
        event_type=event_type,
        actor=actor,
        payload=payload or {},
    )


def _snapshot(handling: TaskMissedHandling) -> dict:
    return {
        'reason': handling.reason,
        'follow_up': handling.follow_up,
        'explained_by_id': handling.explained_by_id,
        'explained_at': handling.explained_at.isoformat() if handling.explained_at else None,
        'reviewed_by_id': handling.reviewed_by_id,
        'reviewed_at': handling.reviewed_at.isoformat() if handling.reviewed_at else None,
        'review_note': handling.review_note,
        'handling_status': handling.handling_status,
    }


def get_missed_handling(organization, occurrence_id):
    return (
        TaskMissedHandling.objects.filter(
            organization=organization,
            occurrence_id=occurrence_id,
        )
        .select_related('explained_by', 'reviewed_by', 'occurrence')
        .first()
    )


def handling_map_for(organization, occurrence_ids):
    if not occurrence_ids:
        return {}
    rows = TaskMissedHandling.objects.filter(
        organization=organization,
        occurrence_id__in=occurrence_ids,
    ).select_related('explained_by', 'reviewed_by')
    return {row.occurrence_id: row for row in rows}


def count_missed_unexplained(organization) -> int:
    """Broj MISSED bez objašnjenja — ne menja brojač „Propušteni“."""
    from ops.task_board import _missed_occurrence_pks

    missed_pks = _missed_occurrence_pks(organization)
    if not missed_pks:
        return 0
    explained = TaskMissedHandling.objects.filter(
        organization=organization,
        occurrence_id__in=missed_pks,
    ).count()
    return max(0, len(missed_pks) - explained)


def explain_missed_task(
    organization,
    user,
    occurrence,
    *,
    reason,
    follow_up='',
    when=None,
):
    """Evidentiraj / ažuriraj razlog propusta. Status pojave ostaje MISSED."""
    _require_operate(user, organization)
    moment = when or timezone.now()
    text = (reason or '').strip()
    if not text:
        raise ValidationError({'reason': 'Upiši razlog propuštanja.'})
    follow = (follow_up or '').strip()
    occurrence_id = occurrence.pk if hasattr(occurrence, 'pk') else occurrence

    with transaction.atomic():
        locked = _lock_occurrence(occurrence_id, organization)
        if locked.status != TaskOccurrence.Status.MISSED:
            raise ValidationError({'status': 'Samo propušten zadatak se može objasniti.'})

        handling = (
            TaskMissedHandling.objects.select_for_update()
            .filter(occurrence=locked)
            .first()
        )
        if handling is not None and handling.is_reviewed:
            raise ValidationError(
                {'status': 'Pregledani propust se ne menja bez novog poslovnog toka.'},
            )

        created = handling is None
        if handling is None:
            handling = TaskMissedHandling(
                occurrence=locked,
                organization=organization,
                reason=text,
                follow_up=follow,
                explained_by=user,
                explained_at=moment,
            )
            before = None
        else:
            before = _snapshot(handling)
            handling.reason = text
            handling.follow_up = follow
            handling.explained_by = user
            handling.explained_at = moment
        handling.save()
        after = _snapshot(handling)
        _append_event(
            handling,
            (
                TaskMissedEvent.EventType.EXPLAINED
                if created
                else TaskMissedEvent.EventType.UPDATED
            ),
            user,
            {'before': before, 'after': after},
        )
        locked.refresh_from_db()
        if locked.status != TaskOccurrence.Status.MISSED:
            raise ValidationError('Status pojave mora ostati Propušteno.')
        return handling


def review_missed_task(
    organization,
    user,
    occurrence,
    *,
    note,
    when=None,
):
    """Potvrda pregleda (can_configure). Ne menja MISSED. Zabranjuje self-verify."""
    _require_configure(user, organization)
    moment = when or timezone.now()
    text = (note or '').strip()
    if not text:
        raise ValidationError({'review_note': 'Upiši napomenu pregleda.'})
    occurrence_id = occurrence.pk if hasattr(occurrence, 'pk') else occurrence

    with transaction.atomic():
        locked = _lock_occurrence(occurrence_id, organization)
        if locked.status != TaskOccurrence.Status.MISSED:
            raise ValidationError({'status': 'Pregled važi samo za propuštenu pojavu.'})
        handling = (
            TaskMissedHandling.objects.select_for_update()
            .filter(occurrence=locked)
            .first()
        )
        if handling is None:
            raise ValidationError({'reason': 'Prvo evidentiraj razlog propusta.'})
        if handling.is_reviewed:
            raise ValidationError({'status': 'Propust je već pregledan.'})
        if handling.explained_by_id == user.pk:
            raise ValidationError({
                'reviewed_by': 'Ne možeš pregledati sopstveno objašnjenje.',
            })

        before = _snapshot(handling)
        handling.reviewed_by = user
        handling.reviewed_at = moment
        handling.review_note = text
        handling.save()
        after = _snapshot(handling)
        _append_event(
            handling,
            TaskMissedEvent.EventType.REVIEWED,
            user,
            {'before': before, 'after': after, 'review_note': text},
        )
        locked.refresh_from_db()
        if locked.status != TaskOccurrence.Status.MISSED:
            raise ValidationError('Status pojave mora ostati Propušteno.')
        return handling


def handling_status_label(status: str) -> str:
    return {
        'unexplained': 'Bez objašnjenja',
        'explained': 'Čeka pregled',
        'reviewed': 'Razmotreno',
    }.get(status, status)
