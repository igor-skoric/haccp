"""H2: integritet dnevnog t2 / OB-11 (HygieneCheck + TaskOccurrence).

Period se meri po occurrence.period_end (ne due_at).
MISSED se ne pretvara u DONE. Istorijski period je read-only.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.utils import timezone

from ops.models import HygieneCheck, TaskOccurrence
from ops.scheduling import BELGRADE


def hygiene_clock_today(today=None):
    if today is not None:
        return today
    return timezone.localtime(timezone.now(), BELGRADE).date()


def is_daily_hygiene_occurrence(occurrence) -> bool:
    if occurrence is None:
        return False
    definition = occurrence.organization_task.definition
    return (
        definition.record_key == 'hygiene'
        and (definition.hygiene_line_code or '') == ''
    )


def find_daily_hygiene_occurrence(check, *, for_update=False):
    """Nađi t2 pojavu za OB-11 (FK ili period koji pokriva work_date)."""
    qs = TaskOccurrence.objects.filter(organization=check.organization)
    if for_update and connection.features.has_select_for_update:
        lock_kwargs = {}
        if connection.features.has_select_for_update_of:
            lock_kwargs['of'] = ('self',)
        qs = qs.select_for_update(**lock_kwargs)

    linked = (
        qs.filter(hygiene_check=check)
        .select_related('organization_task__definition')
        .order_by('period_start', 'pk')
        .first()
    )
    if linked is not None:
        return linked

    return (
        qs.filter(
            organization_task__definition__record_key='hygiene',
            organization_task__definition__hygiene_line_code='',
            period_start__lte=check.work_date,
            period_end__gte=check.work_date,
        )
        .select_related('organization_task__definition')
        .order_by('period_start', 'pk')
        .first()
    )


def lock_hygiene_check(check):
    qs = HygieneCheck.objects.filter(pk=check.pk)
    if connection.features.has_select_for_update:
        lock_kwargs = {}
        if connection.features.has_select_for_update_of:
            lock_kwargs['of'] = ('self',)
        qs = qs.select_for_update(**lock_kwargs)
    locked = qs.first()
    if locked is None:
        raise ValidationError('OB-11 zapis nije pronađen.')
    return locked


def period_active_for_occurrence(occurrence, today=None) -> bool:
    if occurrence is None:
        return False
    day = hygiene_clock_today(today)
    return occurrence.period_start <= day <= occurrence.period_end


def period_active_for_check(check, today=None) -> bool:
    """Aktivan period: today ∈ [period_start, period_end].

    Ako occurrence još ne postoji, dozvoli samo isti work_date kao today
    (tek kreiran dnevni check pre ensure_occurrences).
    """
    day = hygiene_clock_today(today)
    occurrence = find_daily_hygiene_occurrence(check)
    if occurrence is not None:
        return period_active_for_occurrence(occurrence, day)
    return check.work_date == day


def is_historical_hygiene_check(check, today=None) -> bool:
    return not period_active_for_check(check, today)


def assert_hygiene_period_open(check, today=None):
    if is_historical_hygiene_check(check, today):
        raise ValidationError(
            'Period dnevne higijenske kontrole je istekao. '
            'Naknadno završavanje ili izmena redovne kontrole nije dozvoljena.'
        )


def assert_occurrence_not_missed(occurrence):
    if occurrence is not None and occurrence.status == TaskOccurrence.Status.MISSED:
        raise ValidationError(
            'Obaveza je propuštena (MISSED) i ostaje MISSED. '
            'Razlog dokumentuj kroz postojeći pregled propuštenih obaveza.'
        )


def hygiene_detail_flags(check, today=None):
    """UI/backend zastavice za hygiene_detail."""
    day = hygiene_clock_today(today)
    occurrence = find_daily_hygiene_occurrence(check)
    active = period_active_for_check(check, day)
    missed = (
        occurrence is not None
        and occurrence.status == TaskOccurrence.Status.MISSED
    )
    done = check.status == HygieneCheck.Status.DONE
    readonly = done or (not active) or missed
    return {
        'today': day,
        'occurrence': occurrence,
        'period_active': active,
        'is_missed': missed,
        'readonly': readonly,
        'can_reopen': done and active and not missed,
        'can_complete': (not done) and active and not missed,
        'can_edit_lines': (not done) and active and not missed,
    }
