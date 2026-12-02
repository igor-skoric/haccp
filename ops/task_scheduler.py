"""B7: request-nezavisna sinhronizacija HACCP zadataka.

Koristi postojeće ensure_occurrences / ensure_temperature_duty_obligations /
close_temperature_duty_if_complete. Ne pravi paralelni Task Engine.

UI i dalje može da pozove iste servise kao rezervu.
"""

from __future__ import annotations

import logging
import os
import socket
from datetime import date, timedelta

from django.db import connection, transaction
from django.utils import timezone

from ops.models import (
    OrganizationTaskSyncState,
    TaskOccurrence,
    TaskSchedulerLock,
    TaskSchedulerRun,
    TemperatureDutyObligation,
)
from ops.scheduling import BELGRADE, LOOKBACK_DAYS, ensure_occurrences
from ops.temperature_duty import (
    TEMPERATURE_DUTY_CODE,
    close_temperature_duty_if_complete,
    ensure_temperature_duty_obligations,
)
from organizations.models import Organization

logger = logging.getLogger('ops.task_scheduler')

# Koliko lokalnih dana najviše hvata jedan org u jednom run-u (incremental catch-up).
DEFAULT_MAX_CATCHUP_DAYS = 14
# Zaključavanje cron preklapanja.
DEFAULT_LOCK_MINUTES = 15
LOCK_SINGLETON = 1


def belgrade_today(now=None) -> date:
    now = now or timezone.now()
    return timezone.localtime(now, BELGRADE).date()


def _holder_label() -> str:
    return f'{socket.gethostname()}:{os.getpid()}'


def _daterange(start: date, end: date):
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)


def _ensure_lock_row():
    TaskSchedulerLock.objects.get_or_create(singleton=LOCK_SINGLETON)


@transaction.atomic
def try_acquire_scheduler_lock(*, now=None, ttl_minutes=DEFAULT_LOCK_MINUTES):
    """Pokušaj ekskluzivnog zaključavanja. Vraća (ok, holder_or_reason)."""
    now = now or timezone.now()
    _ensure_lock_row()
    qs = TaskSchedulerLock.objects.filter(singleton=LOCK_SINGLETON)
    if connection.features.has_select_for_update:
        qs = qs.select_for_update()
    lock = qs.first()
    if lock is None:
        return False, 'missing-lock-row'
    if (
        lock.holder
        and lock.expires_at is not None
        and lock.expires_at > now
    ):
        return False, lock.holder
    holder = _holder_label()
    lock.holder = holder
    lock.locked_at = now
    lock.expires_at = now + timedelta(minutes=ttl_minutes)
    lock.save(update_fields=['holder', 'locked_at', 'expires_at'])
    return True, holder


@transaction.atomic
def release_scheduler_lock(holder: str):
    updated = TaskSchedulerLock.objects.filter(
        singleton=LOCK_SINGLETON,
        holder=holder,
    ).update(holder='', locked_at=None, expires_at=None)
    return updated > 0


def _get_sync_state(organization) -> OrganizationTaskSyncState:
    state, _ = OrganizationTaskSyncState.objects.get_or_create(
        organization=organization,
    )
    return state


def _append_incomplete_date(state: OrganizationTaskSyncState, day: date):
    iso = day.isoformat()
    current = list(state.incomplete_snapshot_dates or [])
    if iso not in current:
        current.append(iso)
        # Zadrži razuman trag (npr. poslednjih 120 dana).
        state.incomplete_snapshot_dates = current[-120:]


def _t1_missed_without_snapshot(organization, day: date) -> bool:
    occ = (
        TaskOccurrence.objects
        .filter(
            organization=organization,
            organization_task__definition__code=TEMPERATURE_DUTY_CODE,
            period_start=day,
            period_end=day,
            status=TaskOccurrence.Status.MISSED,
        )
        .first()
    )
    if occ is None:
        return False
    return not TemperatureDutyObligation.objects.filter(
        organization=organization,
        work_date=day,
    ).exists()


def _eligible_organizations():
    """Lokacije koje imaju sistem zadataka (tasks_started_on), nisu arhivirane."""
    return (
        Organization.objects
        .filter(tasks_started_on__isnull=False, archived_at__isnull=True)
        .order_by('pk')
    )


def sync_organization_tasks(
    organization,
    *,
    as_of=None,
    now=None,
    max_catchup_days=DEFAULT_MAX_CATCHUP_DAYS,
):
    """Sinhronizuj jednu organizaciju. Idempotentno.

    - Incremental catch-up od watermark-a (bez rekonstrukcije starih t1 snimaka).
    - Današnji t1 snapshot samo za as_of.
    - Ne pomeraj watermark ako obrada padne.
    """
    if organization is None:
        return {
            'ok': False,
            'error': 'missing-organization',
            'occurrences_created': 0,
            'obligations_created': 0,
            'incomplete_snapshot_days': 0,
            'days_processed': [],
        }
    # Osveži archived flag (race sa arhiviranjem).
    if organization.pk:
        organization.refresh_from_db(fields=['archived_at'])
    if organization.is_archived:
        return {
            'ok': True,
            'error': '',
            'occurrences_created': 0,
            'obligations_created': 0,
            'incomplete_snapshot_days': 0,
            'days_processed': [],
            'skipped_archived': True,
        }
    now = now or timezone.now()
    as_of = as_of or belgrade_today(now)
    max_catchup_days = max(1, int(max_catchup_days))

    state = _get_sync_state(organization)
    floor = organization.tasks_started_on or as_of

    if state.last_success_date is None:
        # Prvi run: samo današnji dan (ne izmišljaj istoriju pre uvođenja schedulera).
        days = [as_of] if as_of >= floor else []
    else:
        start = max(floor, state.last_success_date + timedelta(days=1))
        if start > as_of:
            days = [as_of]
        else:
            chunk_end = min(as_of, start + timedelta(days=max_catchup_days - 1))
            days = list(_daterange(start, chunk_end))

    occurrences_created = 0
    obligations_created = 0
    incomplete = 0
    processed = []

    from organizations.archiving import day_in_archived_gap

    try:
        with transaction.atomic():
            for day in days:
                # Arhivirani interval: pomeri watermark bez ensure/MISSED.
                if day_in_archived_gap(organization, day):
                    processed.append(day)
                    continue

                before_occ = TaskOccurrence.objects.filter(organization=organization).count()
                ensure_occurrences(organization, today=day, lookback_days=0)
                after_occ = TaskOccurrence.objects.filter(organization=organization).count()
                occurrences_created += max(after_occ - before_occ, 0)

                if day == as_of:
                    before_obl = TemperatureDutyObligation.objects.filter(
                        organization=organization, work_date=day,
                    ).count()
                    ensure_temperature_duty_obligations(
                        organization,
                        day,
                        today=as_of,
                        now=now,
                    )
                    after_obl = TemperatureDutyObligation.objects.filter(
                        organization=organization, work_date=day,
                    ).count()
                    obligations_created += max(after_obl - before_obl, 0)
                    close_temperature_duty_if_complete(
                        organization,
                        user=None,
                        when=now,
                        day=as_of,
                    )

                processed.append(day)

            # Ako chunk još nije stigao do as_of, zatvori OPEN na kraju chunk-a
            # (period_end < close_day) bez pomeranja watermark-a na taj +1 dan.
            if processed and processed[-1] < as_of:
                ensure_occurrences(
                    organization,
                    today=processed[-1] + timedelta(days=1),
                    lookback_days=0,
                )

            # Posle zatvaranja OPEN→MISSED: evidentiraj nepotpune snimke
            # (bez rekonstrukcije ColdSpot istorije).
            for day in processed:
                if day < as_of and _t1_missed_without_snapshot(organization, day):
                    _append_incomplete_date(state, day)
                    incomplete += 1

            if processed:
                # Watermark = poslednji uspešno obrađen dan u ovom chunk-u.
                # Ako chunk još nije stigao do as_of, sledeći run nastavlja.
                state.last_success_date = processed[-1]
            state.last_success_at = now
            state.last_error = ''
            state.last_error_at = None
            state.save()
    except Exception as exc:
        OrganizationTaskSyncState.objects.filter(pk=state.pk).update(
            last_error=str(exc)[:2000],
            last_error_at=now,
        )
        logger.exception(
            'task_scheduler org_failed org_id=%s as_of=%s',
            organization.pk,
            as_of,
        )
        return {
            'ok': False,
            'error': str(exc)[:500],
            'occurrences_created': 0,
            'obligations_created': 0,
            'incomplete_snapshot_days': 0,
            'days_processed': [],
        }

    return {
        'ok': True,
        'error': '',
        'occurrences_created': occurrences_created,
        'obligations_created': obligations_created,
        'incomplete_snapshot_days': incomplete,
        'days_processed': processed,
    }


def sync_all_haccp_tasks(
    *,
    as_of=None,
    now=None,
    organization_ids=None,
    max_catchup_days=DEFAULT_MAX_CATCHUP_DAYS,
    lock_ttl_minutes=DEFAULT_LOCK_MINUTES,
    skip_if_locked=True,
):
    """Glavni ulaz za management komandu i testove."""
    now = now or timezone.now()
    as_of = as_of or belgrade_today(now)

    acquired, holder = try_acquire_scheduler_lock(now=now, ttl_minutes=lock_ttl_minutes)
    if not acquired:
        run = TaskSchedulerRun.objects.create(
            started_at=now,
            finished_at=now,
            status=TaskSchedulerRun.Status.SKIPPED_LOCKED,
            as_of_date=as_of,
            holder=str(holder),
            error_summary=f'Zaključano od: {holder}',
        )
        logger.warning('task_scheduler skipped_locked holder=%s as_of=%s', holder, as_of)
        return run

    run = TaskSchedulerRun.objects.create(
        started_at=now,
        status=TaskSchedulerRun.Status.RUNNING,
        as_of_date=as_of,
        holder=holder,
    )
    logger.info(
        'task_scheduler start run_id=%s as_of=%s holder=%s',
        run.pk,
        as_of,
        holder,
    )

    qs = _eligible_organizations()
    if organization_ids is not None:
        qs = qs.filter(pk__in=list(organization_ids))

    orgs = list(qs)
    run.organizations_total = len(orgs)
    run.save(update_fields=['organizations_total'])

    errors = []
    try:
        for org in orgs:
            result = sync_organization_tasks(
                org,
                as_of=as_of,
                now=now,
                max_catchup_days=max_catchup_days,
            )
            if result['ok']:
                run.organizations_ok += 1
                run.occurrences_created += result['occurrences_created']
                run.obligations_created += result['obligations_created']
                run.incomplete_snapshot_days += result['incomplete_snapshot_days']
            else:
                run.organizations_failed += 1
                errors.append(f'org:{org.pk}:{result.get("error") or "error"}')
            run.save(
                update_fields=[
                    'organizations_ok',
                    'organizations_failed',
                    'occurrences_created',
                    'obligations_created',
                    'incomplete_snapshot_days',
                ]
            )

        finished = timezone.now()
        if run.organizations_failed and run.organizations_ok:
            status = TaskSchedulerRun.Status.PARTIAL
        elif run.organizations_failed and not run.organizations_ok and orgs:
            status = TaskSchedulerRun.Status.FAILED
        else:
            status = TaskSchedulerRun.Status.OK
        run.finished_at = finished
        run.status = status
        run.error_summary = '\n'.join(errors)[:4000]
        run.save(
            update_fields=['finished_at', 'status', 'error_summary']
        )
        logger.info(
            'task_scheduler finish run_id=%s status=%s ok=%s failed=%s occ+=%s obl+=%s incomplete=%s',
            run.pk,
            status,
            run.organizations_ok,
            run.organizations_failed,
            run.occurrences_created,
            run.obligations_created,
            run.incomplete_snapshot_days,
        )
    except Exception as exc:
        run.finished_at = timezone.now()
        run.status = TaskSchedulerRun.Status.FAILED
        run.error_summary = str(exc)[:4000]
        run.save(update_fields=['finished_at', 'status', 'error_summary'])
        logger.exception('task_scheduler aborted run_id=%s', run.pk)
        raise
    finally:
        release_scheduler_lock(holder)

    return run


# Re-export lookback constant for docs/tests.
SCHEDULER_LOOKBACK_DAYS = LOOKBACK_DAYS
