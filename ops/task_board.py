"""Prikaz TaskOccurrence zapisa u obliku koji postojeći šabloni već crtaju."""

from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count
from django.urls import reverse
from django.utils import timezone

from ops.hygiene import required_progress_label
from ops.hygiene_daily import (
    assert_hygiene_period_open,
    assert_occurrence_not_missed,
    find_daily_hygiene_occurrence,
    hygiene_clock_today,
    is_daily_hygiene_occurrence,
    lock_hygiene_check,
    period_active_for_occurrence,
)
from ops.hygiene_periodic import (
    is_hygiene_periodic_definition,
    organization_task_active_on,
    organization_task_covers_period,
)
from ops.models import GoodsReceipt, HygieneCheck, TaskDefinition, TaskOccurrence
from ops.nav import with_from
from ops.receiving import RECEIVING_KEY, active_receiving_task
from ops.scheduling import (
    BELGRADE,
    begin_display_ensure_scope,
    display_ensure_scope_active,
    end_display_ensure_scope,
    ensure_occurrences_for_display,
    is_late,
)
from ops.task_appear import occurrence_has_appeared
from ops.temperature_duty import (
    begin_duty_ensure_scope,
    duty_ensure_scope_active,
    end_duty_ensure_scope,
)


BACKLOG_PREVIEW = 3
HISTORY_PAGE_SIZE = 20


def _occurrence_board_qs(organization):
    """Osnovni queryset pojavi za tablu (uključuje NP/MP; filtriranje u prezentaciji)."""
    return (
        TaskOccurrence.objects
        .filter(organization=organization)
        .select_related(
            'organization_task__definition__document',
            'organization_task__organization',
            'hygiene_check',
            'goods_receipt',
            'done_by',
        )
        .prefetch_related(
            'hygiene_check__lines',
            'organization_task__activations',
            'organization_task__definition__checklist_items',
            'check_items',
        )
    )


def _include_missed_row(row) -> bool:
    """Propušteni NP/MP samo ako je obaveza pokrivala ceo period pojave."""
    if row.get('cadence') == TaskDefinition.Cadence.EVENT:
        return False
    if not row.get('is_hygiene_periodic'):
        return True
    return bool(row.get('periodic_active_for_period'))


def load_task_board(
    organization,
    today=None,
    *,
    from_key='today',
    include_completed=False,
    include_missed=True,
    run_ensure=True,
    run_align=True,
):
    if today is None:
        today = timezone.localtime(timezone.now(), BELGRADE).date()
    empty = {
        'for_today': [],
        'hygiene_continue': None,
        'receiving': {
            'available': False,
            'open_count': 0,
            'open_url': '',
        },
        'open_receipts': [],
        'in_progress': [],
        'quick_actions': [],
        'backlog': [],
        'backlog_preview': [],
        'backlog_more': 0,
        'active': [],
        'completed': [],
        'missed': [],
        'current_open': [],
        'all': [],
        'receiving_available': False,
        'counts': {
            'todo': 0,
            'in_progress': 0,
            'open_receipts': 0,
            'missed': 0,
        },
    }
    if organization is None:
        return empty

    own_ensure_scope = not display_ensure_scope_active()
    own_duty_scope = not duty_ensure_scope_active()
    ensure_token = begin_display_ensure_scope() if own_ensure_scope else None
    duty_token = begin_duty_ensure_scope() if own_duty_scope else None
    try:
        return _load_task_board_inner(
            organization,
            today,
            from_key=from_key,
            include_completed=include_completed,
            include_missed=include_missed,
            run_ensure=run_ensure,
            run_align=run_align,
            empty=empty,
        )
    finally:
        if own_duty_scope:
            end_duty_ensure_scope(duty_token)
        if own_ensure_scope:
            end_display_ensure_scope(ensure_token)


def _load_task_board_inner(
    organization,
    today,
    *,
    from_key,
    include_completed,
    include_missed,
    run_ensure,
    run_align,
    empty,
):
    if not getattr(organization, 'is_archived', False):
        if run_ensure:
            ensure_occurrences_for_display(organization, today=today)
        if run_align:
            align_completed_hygiene(organization)
            align_temperature_duty(organization, today=today)
    status_filter = [TaskOccurrence.Status.OPEN]
    if include_missed:
        status_filter.append(TaskOccurrence.Status.MISSED)
    if include_completed:
        status_filter.append(TaskOccurrence.Status.DONE)
    # B6: današnji t1 CANCELLED N/A (nula pozicija / sve izuzeto) ostaje vidljiv.
    from ops.temperature_duty import T1_NOTE_ALL_EXEMPTED, T1_NOTE_NO_SPOTS
    from django.db.models import Q
    board_q = Q(status__in=status_filter) | Q(
        status=TaskOccurrence.Status.CANCELLED,
        organization_task__definition__code='t1',
        period_start__lte=today,
        period_end__gte=today,
        note__in=[T1_NOTE_NO_SPOTS, T1_NOTE_ALL_EXEMPTED],
    )
    occurrences = list(
        _occurrence_board_qs(organization)
        .filter(board_q)
        .order_by('organization_task__definition__sort_order', 'period_start', 'pk')
    )
    check_dates = {item.period_start for item in occurrences}
    check_dates.add(today)
    checks_by_date = {
        check.work_date: check
        for check in HygieneCheck.objects.filter(
            organization=organization,
            work_date__in=check_dates,
        ).prefetch_related('lines')
    }
    open_hygiene_today = (
        HygieneCheck.objects
        .filter(
            organization=organization,
            work_date=today,
            status=HygieneCheck.Status.OPEN,
        )
        .prefetch_related('lines')
        .first()
    )
    open_receipts = list(
        GoodsReceipt.objects
        .filter(organization=organization, status=GoodsReceipt.Status.OPEN)
        .annotate(line_count=Count('lines'))
        .select_related('task_occurrence')
        .order_by('-received_on', '-pk')
    )

    rows = []
    for item in occurrences:
        if _open_legacy_duplicate(item, occurrences):
            continue
        # Isključeni zadaci: istorija DONE/MISSED ostaje, OPEN se ne nudi.
        if (
            item.status == TaskOccurrence.Status.OPEN
            and not item.organization_task.enabled
        ):
            continue
        rows.append(_present(
            item,
            today,
            checks_by_date.get(item.period_start),
            from_key=from_key,
        ))

    receiving_task = active_receiving_task(organization, today)
    receiving_available = receiving_task is not None

    for_today = []
    completed = []
    missed = []
    for row in rows:
        record_key = row.get('record_key')
        if row['status'] == TaskOccurrence.Status.DONE:
            completed.append(row)
            continue
        if row['status'] == TaskOccurrence.Status.MISSED:
            if _include_missed_row(row):
                missed.append(row)
            continue
        if row['status'] == TaskOccurrence.Status.CANCELLED:
            # Samo t1 N/A markeri (filtrirani u query-ju) — prikaži danas.
            for_today.append(row)
            continue
        if row['status'] != TaskOccurrence.Status.OPEN:
            continue
        if record_key == RECEIVING_KEY:
            continue
        # Dnevni OB-11 se krije dok traje otvoren HygieneCheck; NP/MP ostaju vidljivi.
        if (
            record_key == 'hygiene'
            and not row.get('hygiene_line_code')
            and row['current']
            and open_hygiene_today is not None
        ):
            continue
        if row['current']:
            for_today.append(row)

    hygiene_continue = None
    if open_hygiene_today is not None:
        hygiene_continue = _hygiene_in_progress_row(open_hygiene_today, from_key=from_key)

    open_receipt_rows = [
        _receipt_in_progress_row(receipt, from_key='receiving_open')
        for receipt in open_receipts
    ]
    receiving = {
        'available': receiving_available,
        'open_count': len(open_receipts),
        'open_url': with_from(reverse('receiving_list') + '?tab=open', from_key),
        'from_key': from_key,
    }

    def _id_sort(row):
        value = row.get('receipt_pk') or row.get('evidence_pk') or row.get('id') or 0
        if isinstance(value, int):
            return value
        return 0

    for_today = sorted(for_today, key=lambda row: (row['sort'], _id_sort(row)))
    missed = sorted(missed, key=lambda row: row['period_start'], reverse=True)
    completed = sorted(
        completed,
        key=lambda row: (-row['period_start'].toordinal(), row['sort'], _id_sort(row)),
    )

    in_progress = [hygiene_continue] if hygiene_continue else []
    active = for_today + in_progress
    current_open = list(active)
    if receiving_available:
        current_open.append({'title': 'Novi prijem', 'section': 'quick_action'})

    return {
        'for_today': for_today,
        'hygiene_continue': hygiene_continue,
        'receiving': receiving,
        'open_receipts': open_receipt_rows,
        'in_progress': in_progress,
        'quick_actions': [],
        'backlog': missed,
        'backlog_preview': missed[:BACKLOG_PREVIEW],
        'backlog_more': max(0, len(missed) - BACKLOG_PREVIEW),
        'active': active,
        'completed': completed,
        'missed': missed,
        'current_open': current_open,
        'all': rows,
        'receiving_available': receiving_available,
        'counts': {
            'todo': len(for_today),
            'in_progress': len(in_progress),
            'open_receipts': len(open_receipts),
            'missed': len(missed),
        },
    }


def _history_base_qs(organization):
    return _occurrence_board_qs(organization)


def _missed_count_qs(organization):
    """Lakši QS za MISSED brojač/PK (activations prefetch, bez hygiene lines)."""
    return (
        TaskOccurrence.objects
        .filter(organization=organization, status=TaskOccurrence.Status.MISSED)
        .exclude(cadence=TaskDefinition.Cadence.EVENT)
        .select_related(
            'organization_task__definition',
            'organization_task__organization',
        )
        .prefetch_related('organization_task__activations')
        .order_by('period_start', 'pk')
    )


def count_done_occurrences(organization):
    if organization is None:
        return 0
    return (
        TaskOccurrence.objects
        .filter(organization=organization, status=TaskOccurrence.Status.DONE)
        .count()
    )


def count_missed_occurrences(organization):
    if organization is None:
        return 0
    total = 0
    for item in _missed_count_qs(organization):
        definition = item.organization_task.definition
        if is_hygiene_periodic_definition(definition):
            if not organization_task_covers_period(
                item.organization_task, item.period_start, item.period_end,
            ):
                continue
        total += 1
    return total


def _missed_occurrence_pks(organization):
    pks = []
    for item in _missed_count_qs(organization):
        definition = item.organization_task.definition
        if is_hygiene_periodic_definition(definition):
            if not organization_task_covers_period(
                item.organization_task, item.period_start, item.period_end,
            ):
                continue
        pks.append(item.pk)
    return pks


def _paginate_history(queryset, page, *, today, from_key):
    paginator = Paginator(queryset, HISTORY_PAGE_SIZE)
    page_obj = paginator.get_page(page)
    items = list(page_obj.object_list)
    checks_by_date = {}
    if items:
        dates = {item.period_start for item in items}
        checks_by_date = {
            check.work_date: check
            for check in HygieneCheck.objects.filter(
                organization_id=items[0].organization_id,
                work_date__in=dates,
            ).prefetch_related('lines')
        }
    rows = [
        _present(
            item,
            today,
            checks_by_date.get(item.period_start),
            from_key=from_key,
        )
        for item in items
    ]
    return rows, page_obj


def load_tasks_screen(organization, *, tab='active', page=1, today=None):
    """
    Ekran /zadaci/: aktivni pregled + paginirana istorija.
    Brojači: aktivni = tekuće otvorene periodične obaveze (+ higijena u toku);
    završeni = sve DONE pojave; propušteni = MISSED (bez event), uz filter da
    NP/MP ulaze samo ako je obaveza pokrivala ceo period pojave.
    Novi prijem i otvoreni prijemi nisu u brojačima periodičnih obaveza.

    Tab-scoped: ne formira kompletnu MISSED istoriju za active/done tabove.
    """
    ensure_token = begin_display_ensure_scope()
    duty_token = begin_duty_ensure_scope()
    try:
        return _load_tasks_screen_inner(
            organization, tab=tab, page=page, today=today,
        )
    finally:
        end_duty_ensure_scope(duty_token)
        end_display_ensure_scope(ensure_token)


def _load_tasks_screen_inner(organization, *, tab='active', page=1, today=None):
    if today is None:
        today = timezone.localtime(timezone.now(), BELGRADE).date()
    tab = (tab or 'active').strip().lower()
    if tab not in ('active', 'done', 'missed'):
        tab = 'active'
    try:
        page = max(1, int(page))
    except (TypeError, ValueError):
        page = 1

    from_key = {
        'active': 'tasks',
        'done': 'tasks_done',
        'missed': 'tasks_missed',
    }[tab]

    # Jedan stale-aware ensure za ceo screen (request-scope dedup).
    if organization is not None and not getattr(organization, 'is_archived', False):
        ensure_occurrences_for_display(organization, today=today)

    done_count = count_done_occurrences(organization)
    missed_count = count_missed_occurrences(organization)

    task_rows = []
    page_obj = None
    if tab == 'active':
        # Active board bez cele MISSED istorije.
        board = load_task_board(
            organization,
            today=today,
            from_key=from_key,
            include_completed=False,
            include_missed=False,
            run_ensure=False,
            run_align=True,
        )
        active_count = len(board['for_today']) + (1 if board['hygiene_continue'] else 0)
        task_rows = list(board['for_today'])
        if board['hygiene_continue']:
            task_rows.append(board['hygiene_continue'])
    elif tab == 'done':
        # Brojač aktivnih i receiving bez align + bez MISSED istorije.
        board = load_task_board(
            organization,
            today=today,
            from_key=from_key,
            include_completed=False,
            include_missed=False,
            run_ensure=False,
            run_align=False,
        )
        active_count = len(board['for_today']) + (1 if board['hygiene_continue'] else 0)
        qs = (
            _history_base_qs(organization)
            .filter(status=TaskOccurrence.Status.DONE)
            .order_by('-done_at', '-period_start', '-pk')
        )
        task_rows, page_obj = _paginate_history(qs, page, today=today, from_key=from_key)
        task_rows = sorted(
            task_rows,
            key=lambda row: (
                -(row.get('done_at_sort') or 0),
                -row['period_start'].toordinal(),
                row['sort'],
            ),
        )
    else:
        # Brojač aktivnih i receiving bez align + bez MISSED istorije u board-u.
        board = load_task_board(
            organization,
            today=today,
            from_key=from_key,
            include_completed=False,
            include_missed=False,
            run_ensure=False,
            run_align=False,
        )
        active_count = len(board['for_today']) + (1 if board['hygiene_continue'] else 0)
        missed_pks = _missed_occurrence_pks(organization)
        qs = (
            _history_base_qs(organization)
            .filter(pk__in=missed_pks)
            .order_by('-period_start', '-pk')
        )
        task_rows, page_obj = _paginate_history(qs, page, today=today, from_key=from_key)
        task_rows = _enrich_missed_rows(organization, task_rows)

    from ops.missed_tasks import count_missed_unexplained

    # Duty kartica ide odvojeno od liste aktivnih zadataka (ne deli isti okvir).
    duty_rows = []
    regular_task_rows = list(task_rows)
    if tab == 'active':
        duty_rows = [
            row for row in task_rows
            if row.get('is_temperature_duty') and row.get('temperature_duty')
        ]
        regular_task_rows = [
            row for row in task_rows
            if not (row.get('is_temperature_duty') and row.get('temperature_duty'))
        ]

    return {
        'tasks_tab': tab,
        'from_key': from_key,
        'for_today': board['for_today'],
        'hygiene_continue': board['hygiene_continue'],
        'receiving': board['receiving'],
        'receiving_available': board['receiving_available'],
        'task_rows': task_rows,
        'duty_rows': duty_rows,
        'regular_task_rows': regular_task_rows,
        'page_obj': page_obj,
        'counts': {
            'active': active_count,
            'done': done_count,
            'missed': missed_count,
        },
        'missed_unexplained': (
            count_missed_unexplained(organization) if tab == 'missed' else 0
        ),
        'counts_note': 'Brojači obuhvataju sve pojave zadataka za ovaj objekat.',
    }


def _enrich_missed_rows(organization, task_rows):
    from django.urls import reverse

    from ops.missed_tasks import handling_map_for, handling_status_label

    handling_by_id = handling_map_for(
        organization, [row['id'] for row in task_rows],
    )
    for row in task_rows:
        handling = handling_by_id.get(row['id'])
        if handling is None:
            status = 'unexplained'
            action_label = 'Evidentiraj razlog'
        elif handling.is_reviewed:
            status = 'reviewed'
            action_label = 'Pregled'
        else:
            status = 'explained'
            action_label = 'Čeka pregled'
        row['missed_handling_status'] = status
        row['missed_handling_label'] = handling_status_label(status)
        row['href'] = reverse('missed_task_detail', args=[row['id']])
        row['action_label'] = action_label
        row['actionable'] = True
    return task_rows


def align_temperature_duty(organization, today=None):
    """Ako su sve dnevne obaveze pokrivene dokazom, zatvori OPEN t1.

    Ne dira DONE/MISSED/CANCELLED ni AlarmEpisode.
    """
    from ops.temperature_duty import close_temperature_duty_if_complete

    if organization is None:
        return None
    if today is None:
        today = timezone.localtime(timezone.now(), BELGRADE).date()
    return close_temperature_duty_if_complete(
        organization,
        None,
        timezone.now(),
        day=today,
    )


def close_temperature_duty_if_complete(organization, user, when, *, day=None, source=None):
    """Proxy na centralni servis u ops.temperature_duty (B2)."""
    from ops.temperature_duty import close_temperature_duty_if_complete as _close

    return _close(organization, user, when, day=day, source=source)


@transaction.atomic
def close_hygiene_task(check, user, when, *, today=None):
    """Zatvori dnevnu t2 pojavu za OB-11. Ne dira već upisanog izvršioca.

    H2: MISSED ostaje MISSED; posle period_end nema redovnog DONE.
    """
    day = hygiene_clock_today(today)
    assert_hygiene_period_open(check, day)
    occurrence = find_daily_hygiene_occurrence(check, for_update=True)
    if occurrence is None:
        return None
    assert_occurrence_not_missed(occurrence)
    if not period_active_for_occurrence(occurrence, day):
        raise ValidationError(
            'Period dnevne higijenske kontrole je istekao. '
            'Naknadno završavanje redovne kontrole nije dozvoljeno.'
        )
    if occurrence.status == TaskOccurrence.Status.DONE and occurrence.done_at is not None:
        if occurrence.hygiene_check_id is None:
            occurrence.hygiene_check = check
            occurrence.save(update_fields=['hygiene_check'])
        return occurrence
    if occurrence.status != TaskOccurrence.Status.OPEN:
        raise ValidationError('Samo otvorena dnevna higijenska obaveza se može završiti.')
    occurrence.status = TaskOccurrence.Status.DONE
    occurrence.done_by = user
    occurrence.done_at = when
    occurrence.hygiene_check = check
    occurrence.save(update_fields=['status', 'done_by', 'done_at', 'hygiene_check'])
    return occurrence


def sync_hygiene_reopen(check, today=None):
    """Vrati pojavu na open samo dok njen period traje. Zatvoren period ostaje zapis."""
    day = hygiene_clock_today(today)
    occurrence = find_daily_hygiene_occurrence(check, for_update=True)
    if occurrence is None:
        return None
    if not period_active_for_occurrence(occurrence, day):
        return occurrence
    if occurrence.status == TaskOccurrence.Status.MISSED:
        return occurrence
    occurrence.status = TaskOccurrence.Status.OPEN
    occurrence.done_by = None
    occurrence.done_at = None
    occurrence.hygiene_check = check
    occurrence.save(update_fields=['status', 'done_by', 'done_at', 'hygiene_check'])
    return occurrence


@transaction.atomic
def reopen_daily_hygiene(check, *, today=None, user=None):
    """Ponovo otvori OB-11 samo u aktivnom periodu; uskladi occurrence u istoj transakciji.

    H2: completed_by/completed_at ostaju kao trag poslednjeg završetka (nema event audita).
    HygieneLine rezultati se ne brišu.
    """
    from organizations.archiving import assert_organization_operational

    day = hygiene_clock_today(today)
    locked = lock_hygiene_check(check)
    assert_organization_operational(locked.organization)
    if locked.status != HygieneCheck.Status.DONE:
        raise ValidationError('Samo završena kontrola se može ponovo otvoriti.')
    assert_hygiene_period_open(locked, day)
    occurrence = find_daily_hygiene_occurrence(locked, for_update=True)
    assert_occurrence_not_missed(occurrence)
    locked.status = HygieneCheck.Status.OPEN
    # Zadrži completed_by/completed_at kao dokument poslednjeg završetka.
    locked.save(update_fields=['status', 'updated_at'])
    sync_hygiene_reopen(locked, today=day)
    return locked


@transaction.atomic
def complete_daily_hygiene(check, user, when, *, today=None):
    """Završi OB-11 + t2 u jednoj transakciji sa H2 zaštitama."""
    from organizations.archiving import assert_organization_operational

    day = hygiene_clock_today(today)
    locked = lock_hygiene_check(check)
    assert_organization_operational(locked.organization)
    if locked.status == HygieneCheck.Status.DONE:
        return locked
    assert_hygiene_period_open(locked, day)
    occurrence = find_daily_hygiene_occurrence(locked, for_update=True)
    assert_occurrence_not_missed(occurrence)
    if not locked.required_done:
        raise ValidationError('Za završetak označi sve svakodnevne (SP) stavke.')
    locked.status = HygieneCheck.Status.DONE
    locked.completed_by = user
    locked.completed_at = when
    locked.save(update_fields=[
        'status', 'completed_by', 'completed_at', 'updated_at',
    ])
    close_hygiene_task(locked, user, when, today=day)
    return locked


def align_completed_hygiene(organization, *, today=None):
    """Ako OB-11 za taj period već ima završetak, OPEN pojava preuzima izvršioca.

    H2: nikad ne dira MISSED. Ne promovise istekle OPEN pojave čiji check
    nije završen unutar perioda.
    """
    day = hygiene_clock_today(today)
    rows = (
        TaskOccurrence.objects
        .filter(
            organization=organization,
            status=TaskOccurrence.Status.OPEN,
            organization_task__definition__record_key='hygiene',
            organization_task__definition__hygiene_line_code='',
        )
        .select_related('organization_task')
    )
    for occurrence in rows:
        check = (
            HygieneCheck.objects
            .filter(
                organization=organization,
                status=HygieneCheck.Status.DONE,
                completed_at__isnull=False,
                work_date__gte=occurrence.period_start,
                work_date__lte=occurrence.period_end,
            )
            .order_by('work_date')
            .first()
        )
        if check is None:
            continue
        completed_day = timezone.localtime(check.completed_at, BELGRADE).date()
        if completed_day > occurrence.period_end and day > occurrence.period_end:
            # Kasni complete posle perioda — ne usklađuj u DONE.
            continue
        occurrence.status = TaskOccurrence.Status.DONE
        occurrence.done_by = check.completed_by
        occurrence.done_at = check.completed_at
        occurrence.hygiene_check = check
        occurrence.save(update_fields=['status', 'done_by', 'done_at', 'hygiene_check'])


def _hygiene_occurrence(check):
    return find_daily_hygiene_occurrence(check)


def _open_legacy_duplicate(item, occurrences):
    if item.status != TaskOccurrence.Status.OPEN or not item.legacy_day_task_id:
        return False
    if item.period_start != item.period_end:
        return False
    day = item.period_start
    for other in occurrences:
        if other.pk == item.pk or other.organization_task_id != item.organization_task_id:
            continue
        if other.period_start <= day <= other.period_end and other.period_start != other.period_end:
            return True
    return False


def _present(occurrence, today, check, *, from_key='today'):
    definition = occurrence.organization_task.definition
    in_period = occurrence.period_start <= today <= occurrence.period_end
    now = timezone.now()
    appeared = occurrence_has_appeared(occurrence, when=now)
    # H4: operativno „current“ = u periodu i (ako postoji) posle appear_at.
    current = in_period and appeared
    late = is_late(occurrence)
    overdue_open = (
        occurrence.status == TaskOccurrence.Status.OPEN
        and occurrence.due_at is not None
        and occurrence.due_at < now
        and current
    )
    # Confirm bez checkliste/napomene: modal. Sa checklistom/napomenom: stranica kao higijena.
    can_complete_form = (
        definition.kind == TaskDefinition.Kind.CONFIRM
        and occurrence.status == TaskOccurrence.Status.OPEN
        and current
    )
    can_confirm = False
    needs_completion_extras = False
    if can_complete_form or definition.kind == TaskDefinition.Kind.CONFIRM:
        from ops.custom_tasks import definition_needs_completion_form
        needs_completion_extras = definition_needs_completion_form(definition)
    href = ''
    meta = _meta(definition, occurrence, check)
    periodic = is_hygiene_periodic_definition(definition)
    periodic_covers = False
    periodic_active_today = False
    if periodic:
        periodic_covers = organization_task_covers_period(
            occurrence.organization_task,
            occurrence.period_start,
            occurrence.period_end,
        )
        periodic_active_today = organization_task_active_on(
            occurrence.organization_task, today,
        )
    # H3: t2w/t2m više nemaju one-click; idu na checklist detail.
    can_complete_periodic = False
    if (
        definition.kind == TaskDefinition.Kind.RECORD
        and definition.record_key == 'hygiene'
        and not definition.hygiene_line_code
    ):
        href = _hygiene_href(occurrence, check, from_key=from_key)
    elif definition.kind == TaskDefinition.Kind.RECORD and definition.record_key == RECEIVING_KEY:
        href = _receiving_href(occurrence, from_key=from_key)
    if periodic:
        meta = _periodic_meta(occurrence)
        if occurrence.status == TaskOccurrence.Status.OPEN and current:
            # Progress ako je snapshot već nastao.
            draft_items = list(occurrence.check_items.all())
            if draft_items:
                done_n = sum(1 for item in draft_items if item.is_done)
                meta = f'{meta} · {done_n}/{len(draft_items)}'
            elif not periodic_active_today:
                can_complete_form = False

    action_label = 'Potvrdi izvršenje' if can_complete_form else ''
    confirm_note = _confirm_note(definition) if can_complete_form else ''
    temperature_duty = None
    if definition.code == 't1':
        temperature_duty = _temperature_duty_ui(
            occurrence,
            today,
            from_key=from_key,
            current=current,
        )
        if (
            occurrence.status == TaskOccurrence.Status.OPEN
            and current
        ):
            href = temperature_duty.get('href') or ''
            meta = temperature_duty.get('meta') or meta
            action_label = temperature_duty.get('action_label') or ''
            confirm_note = ''
            can_complete_form = False

    checklist = []
    if can_complete_form and needs_completion_extras:
        checklist = [
            {'id': item.pk, 'label': item.label}
            for item in definition.checklist_items.all()
        ]
    completion_note = ''
    completed_checklist = []
    if occurrence.status == TaskOccurrence.Status.DONE:
        completion_note = (occurrence.note or '').strip()
        completed_checklist = [
            {'id': item.pk, 'label': item.label, 'is_done': item.is_done}
            for item in occurrence.check_items.all()
        ]
    has_completion_detail = bool(
        occurrence.status == TaskOccurrence.Status.DONE
        and (
            completion_note
            or completed_checklist
            or definition.is_custom
            or periodic
        )
    )
    uses_detail_page = bool(
        definition.kind == TaskDefinition.Kind.CONFIRM
        and (
            (can_complete_form and needs_completion_extras)
            or has_completion_detail
        )
    )
    if uses_detail_page:
        href = with_from(reverse('task_detail', args=[occurrence.pk]), from_key)
        if can_complete_form:
            can_complete_form = False
            action_label = 'Otvori'
            draft_items = list(occurrence.check_items.all())
            if draft_items:
                done_n = sum(1 for item in draft_items if item.is_done)
                meta = f'Checklista · {done_n}/{len(draft_items)}'
            elif checklist:
                meta = f'Checklista · 0/{len(checklist)}'
            elif definition.note_policy != TaskDefinition.NotePolicy.NONE:
                meta = 'Potvrda · napomena'
            confirm_note = ''
        checklist = []
    actionable = bool(href) or can_confirm or can_complete_form or can_complete_periodic
    done_by = occurrence.done_by
    done_by_label = ''
    if done_by is not None:
        done_by_label = done_by.get_full_name() or done_by.get_username()
    result_label = _result_label(occurrence)
    receipt = _linked_receipt(occurrence) if definition.record_key == RECEIVING_KEY else None
    receipt_label = ''
    if receipt is not None:
        receipt_label = f'Prijem #{receipt.pk} · {receipt.received_on.strftime("%d.%m.%Y.")}'
    is_legacy = bool(occurrence.legacy_day_task_id)
    legacy_label = ''
    if is_legacy and receipt is None and occurrence.hygiene_check_id is None:
        legacy_label = 'Nasleđeni zapis'
    done_at_sort = 0
    if occurrence.done_at is not None:
        done_at_sort = int(occurrence.done_at.timestamp())

    title = definition.title
    if temperature_duty is not None:
        title = temperature_duty.get('title') or title
        # Actionable: continue CTA ili konfiguracija; 0 pozicija nije lažno actionable.
        actionable = bool(temperature_duty.get('actionable'))
        if occurrence.status == TaskOccurrence.Status.MISSED:
            actionable = False

    return {
        'id': occurrence.pk,
        'code': definition.code,
        'title': title,
        'meta': meta,
        'when': _when(occurrence, late),
        'action_label': action_label,
        'confirm_note': confirm_note,
        'done': occurrence.status == TaskOccurrence.Status.DONE,
        'status': occurrence.status,
        'current': current,
        # can_confirm ostaje True uz modal — isti tok za katalog i custom.
        'can_confirm': can_complete_form,
        'can_complete_form': can_complete_form,
        'complete_modal_id': f'complete-task-{occurrence.pk}' if can_complete_form else '',
        'checklist': checklist,
        'needs_completion_extras': needs_completion_extras,
        'completion_note': completion_note,
        'completed_checklist': completed_checklist,
        'has_completion_detail': has_completion_detail,
        # Detalji idu na stranicu (kao higijena); modal samo ako nema href.
        'detail_modal_id': (
            f'task-detail-{occurrence.pk}'
            if has_completion_detail and not uses_detail_page
            else ''
        ),
        'note_policy': definition.note_policy,
        'note_required': definition.note_policy == TaskDefinition.NotePolicy.REQUIRED,
        'is_custom': definition.is_custom,
        'can_create_receiving': False,
        'href': href,
        'priority': 'high' if occurrence.status == TaskOccurrence.Status.MISSED or late or overdue_open else 'normal',
        'mark': _mark(occurrence.status),
        'sort': definition.sort_order,
        'rank': _rank(occurrence.status),
        'period_start': occurrence.period_start,
        'period_end': occurrence.period_end,
        'kind': definition.kind,
        'record_key': definition.record_key,
        'hygiene_line_code': definition.hygiene_line_code,
        'cadence': occurrence.cadence or definition.cadence,
        'actionable': actionable,
        'section': 'task',
        'is_hygiene_periodic': periodic,
        'periodic_active_for_period': periodic_covers,
        'can_complete_periodic': can_complete_periodic,
        'done_by_label': done_by_label,
        'result_label': result_label,
        'receipt_label': receipt_label,
        'is_legacy': is_legacy,
        'legacy_label': legacy_label,
        'done_at_sort': done_at_sort,
        'status_label': occurrence.get_status_display(),
        'moment_label': (
            (
                (('Kasno · ' if late else '') + (_format_moment(occurrence.done_at) or '')).strip(' ·')
                or occurrence.period_end.strftime('%d.%m.')
            )
            if occurrence.status == TaskOccurrence.Status.DONE
            else (_format_moment(occurrence.due_at) or occurrence.period_end.strftime('%d.%m.%Y.'))
        ),
        'is_temperature_duty': temperature_duty is not None,
        'temperature_duty': temperature_duty,
    }


def _hygiene_in_progress_row(check, *, from_key='today'):
    href = with_from(reverse('hygiene_detail', args=[check.pk]), from_key)
    return {
        'id': f'hygiene-{check.pk}',
        'title': 'Higijena radnog prostora',
        'meta': required_progress_label(check),
        'when': 'U toku',
        'action_label': 'Nastavi kontrolu',
        'done': False,
        'status': TaskOccurrence.Status.OPEN,
        'current': True,
        'can_confirm': False,
        'can_create_receiving': False,
        'href': href,
        'priority': 'normal',
        'mark': '…',
        'sort': 20,
        'rank': 0,
        'period_start': check.work_date,
        'period_end': check.work_date,
        'kind': TaskDefinition.Kind.RECORD,
        'record_key': 'hygiene',
        'cadence': TaskDefinition.Cadence.DAILY,
        'actionable': True,
        'section': 'in_progress',
        'evidence_pk': check.pk,
    }


def _receipt_in_progress_row(receipt, *, from_key='receiving_open'):
    line_count = getattr(receipt, 'line_count', None)
    if line_count is None:
        line_count = receipt.lines.count()
    href = with_from(reverse('receiving_detail', args=[receipt.pk]), from_key)
    return {
        'id': f'receipt-{receipt.pk}',
        'title': f'Prijem #{receipt.pk}',
        'meta': f'{line_count} stavki',
        'when': receipt.received_on.strftime('%d.%m.%Y.'),
        'done': False,
        'status': TaskOccurrence.Status.OPEN,
        'current': True,
        'can_confirm': False,
        'can_create_receiving': False,
        'href': href,
        'priority': 'normal',
        'mark': '…',
        'sort': 30,
        'rank': 0,
        'period_start': receipt.received_on,
        'period_end': receipt.received_on,
        'kind': TaskDefinition.Kind.RECORD,
        'record_key': RECEIVING_KEY,
        'cadence': TaskDefinition.Cadence.EVENT,
        'actionable': True,
        'section': 'open_receipt',
        'receipt_pk': receipt.pk,
        'line_count': line_count,
    }


def _periodic_meta(occurrence):
    start = occurrence.period_start.strftime('%d.%m.')
    end = occurrence.period_end.strftime('%d.%m.')
    due = _format_moment(occurrence.due_at) or end
    return f'Period {start}–{end} · rok {due}'


def _result_label(occurrence):
    if occurrence.result == TaskOccurrence.Result.PASSED:
        return 'Ispravno'
    if occurrence.result == TaskOccurrence.Result.FAILED:
        return 'Neispravno'
    if occurrence.result == TaskOccurrence.Result.NOT_APPLICABLE:
        return 'Nije primenljivo'
    if occurrence.organization_task.definition.record_key == RECEIVING_KEY:
        receipt = _linked_receipt(occurrence)
        if receipt is not None and occurrence.status == TaskOccurrence.Status.DONE:
            result = receipt.control_result()
            if result == TaskOccurrence.Result.PASSED:
                return 'Ispravno'
            if result == TaskOccurrence.Result.FAILED:
                return 'Neispravno'
            if result == TaskOccurrence.Result.NOT_APPLICABLE:
                return 'Nije primenljivo'
    return ''


TEMPERATURE_DUTY_UI_TITLE = 'Dnevna kontrola temperatura'
TEMPERATURE_DUTY_PREVIEW_LIMIT = 3


def _spot_measure_href(spot_id, from_key, *, backup=False):
    url = (
        reverse('temperature_spot_history', args=[spot_id])
        + '?period=24h&parameter=temperature&unos=1'
    )
    if backup:
        url += '&rezerva=1'
    return with_from(url, from_key)


def _temperature_duty_continue(progress, from_key):
    """Primarna akcija: prva ručna rupa, ili rezervni unos ako je senzorski prozor istekao."""
    items = progress.get('items') or []
    missing = [item for item in items if not item.get('is_covered')]
    for item in missing:
        if item.get('action_key') == 'measure':
            return (
                _spot_measure_href(item['cold_spot_id'], from_key),
                'Nastavi merenje',
            )
    for item in missing:
        if item.get('action_key') == 'backup':
            return (
                _spot_measure_href(item['cold_spot_id'], from_key, backup=True),
                'Rezervno merenje',
            )
    if progress.get('total'):
        return with_from(reverse('temperatures'), from_key), 'Pregled temperatura'
    return '', ''


def _temperature_duty_groups(items):
    """Grupisanje po prostoriji; uncovered prvo unutar grupe."""
    groups = {}
    order = []
    for item in items:
        key = item.get('room_label') or 'Ostalo'
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(item)
    result = []
    for key in order:
        rows = groups[key]
        rows.sort(key=lambda row: (1 if row.get('is_covered') else 0, row.get('spot_label') or ''))
        result.append({'label': key, 'items': rows})
    return result


def _temperature_duty_progress_label(progress, *, occurrence=None):
    measured = progress.get('measured') or 0
    exempted = progress.get('exempted') or 0
    total = progress.get('total') or 0
    remaining = progress.get('remaining')
    if remaining is None:
        remaining = max(total - measured - exempted, 0)
    if total == 0:
        return 'Nema konfigurisanih mernih pozicija'
    if progress.get('all_exempted') or (
        occurrence is not None
        and occurrence.status == TaskOccurrence.Status.CANCELLED
        and (occurrence.note or '') == 't1:all_obligations_exempted'
    ):
        return f'Sve pozicije izuzete ({exempted}/{total}) — nije izvršeno merenje'
    if (
        occurrence is not None
        and occurrence.status == TaskOccurrence.Status.DONE
        and exempted
    ) or (
        progress.get('complete') and exempted and measured
    ):
        return (
            f'Kontrola završena uz izuzeće · '
            f'Izmereno {measured} · Izuzeto {exempted} · Preostalo 0'
        )
    if exempted:
        return f'Izmereno {measured} · Izuzeto {exempted} · Preostalo {remaining}'
    return f'{measured} od {total} pozicija izmereno'


def _temperature_duty_ui(occurrence, today, *, from_key, current):
    """UI paket za t1 karticu — brojači i statusi iz B2 progress-a."""
    from ops.temperature_duty import (
        T1_NOTE_ALL_EXEMPTED,
        T1_NOTE_NO_SPOTS,
        T1_NOTE_WITH_EXEMPTION,
        temperature_duty_progress,
    )

    # Istorijski DONE/MISSED/CANCELLED: čitaj snimak dana pojave, bez ensure.
    # OPEN (tekući): ensure jednom po (org, dan) u request scope-u.
    ensure_live = occurrence.status == TaskOccurrence.Status.OPEN
    duty_day = occurrence.period_start
    progress = temperature_duty_progress(
        occurrence.organization,
        duty_day,
        ensure=ensure_live,
        accept=ensure_live,
    )
    measured = progress['measured']
    exempted = progress.get('exempted') or 0
    remaining = progress.get('remaining')
    if remaining is None:
        remaining = max((progress['total'] or 0) - measured - exempted, 0)
    total = progress['total']
    late = is_late(occurrence)
    when_label = _when(occurrence, late)
    due_label = _format_moment(occurrence.due_at) or when_label
    items = list(progress.get('items') or [])
    missing_items = [item for item in items if not item.get('is_covered')]
    preview = missing_items[:TEMPERATURE_DUTY_PREVIEW_LIMIT]
    if len(preview) < TEMPERATURE_DUTY_PREVIEW_LIMIT:
        for item in items:
            if item.get('is_covered') and item not in preview:
                preview.append(item)
            if len(preview) >= TEMPERATURE_DUTY_PREVIEW_LIMIT:
                break

    progress_label = _temperature_duty_progress_label(progress, occurrence=occurrence)
    note = occurrence.note or ''

    if (
        total == 0
        or note == T1_NOTE_NO_SPOTS
        or (
            occurrence.status == TaskOccurrence.Status.CANCELLED
            and note == T1_NOTE_NO_SPOTS
        )
    ):
        progress_label = 'Nema konfigurisanih mernih pozicija'
        meta = f'{progress_label} · {when_label}'
        href = ''
        action_label = ''
        actionable = False
        state = 'empty'
    elif (
        progress.get('all_exempted')
        or note == T1_NOTE_ALL_EXEMPTED
        or (
            occurrence.status == TaskOccurrence.Status.CANCELLED
            and note == T1_NOTE_ALL_EXEMPTED
        )
    ):
        meta = f'{progress_label} · {when_label}'
        href = with_from(reverse('temperatures'), from_key)
        action_label = 'Pregled'
        actionable = True
        state = 'all_exempted'
    elif progress['complete'] or occurrence.status == TaskOccurrence.Status.DONE:
        meta = f'OB-10 · {measured}/{total} · {when_label}'
        if exempted or note == T1_NOTE_WITH_EXEMPTION:
            meta = f'OB-10 · uz izuzeće · {when_label}'
        href = with_from(reverse('temperatures'), from_key)
        action_label = 'Pregled'
        actionable = True
        state = 'complete'
    elif occurrence.status == TaskOccurrence.Status.MISSED:
        meta = f'OB-10 · propušteno · {when_label}'
        href = ''
        action_label = ''
        actionable = False
        state = 'missed'
    else:
        meta = f'OB-10 · {measured}/{total} · {when_label}'
        if exempted:
            meta = f'OB-10 · {measured}+{exempted}/{total} · {when_label}'
        href, action_label = _temperature_duty_continue(progress, from_key)
        if measured == 0 and exempted == 0 and action_label == 'Nastavi merenje':
            action_label = 'Započni merenje'
        actionable = bool(href)
        state = 'open'
        # Samo senzor čeka u prozoru — nema lažnog „meri ručno“.
        if actionable and action_label == 'Pregled temperatura':
            only_sensor_wait = missing_items and all(
                item.get('status_key') == 'wait_sensor'
                and item.get('sensor_phase') in {'before', 'open'}
                for item in missing_items
            )
            if only_sensor_wait:
                action_label = 'Status očitavanja'

    covered = measured + exempted
    pct = int(round((covered / total) * 100)) if total else 0
    done_at_label = ''
    if occurrence.status == TaskOccurrence.Status.DONE and occurrence.done_at:
        done_at_label = _format_moment(occurrence.done_at) or ''

    compact_action = action_label
    if action_label in {'Nastavi merenje', 'Započni merenje', 'Rezervno merenje'}:
        compact_action = 'Nastavi'
    elif action_label in {'Pregled', 'Pregled temperatura', 'Status očitavanja'}:
        compact_action = action_label.split()[0]

    if total and exempted:
        compact_label = f'Izmereno {measured} · Izuzeto {exempted} · Preostalo {remaining}'
    elif total:
        compact_label = f'{measured}/{total} pozicija izmereno'
    else:
        compact_label = progress_label

    return {
        'title': TEMPERATURE_DUTY_UI_TITLE,
        'document_code': 'OB-10',
        'meta': meta,
        'href': href,
        'action_label': action_label,
        'compact_action_label': compact_action,
        'actionable': actionable,
        'state': state,
        'measured': measured,
        'exempted': exempted,
        'remaining': remaining,
        'total': total,
        'pct': pct,
        'progress_label': progress_label,
        'compact_label': compact_label,
        'due_label': due_label,
        'when_label': when_label,
        'done_at_label': done_at_label,
        'items': items,
        'preview_items': preview,
        'missing_count': len(missing_items),
        'groups': _temperature_duty_groups(items),
        'show_expand': total > TEMPERATURE_DUTY_PREVIEW_LIMIT,
        'settings_url': reverse('settings_section', args=['temperatura']),
        'temps_url': with_from(reverse('temperatures'), from_key),
        'current': current,
        'can_exempt': False,
    }


def _temperature_duty_meta(progress):
    if progress['total'] == 0:
        return 'Nema konfigurisanih mernih pozicija'
    exempted = progress.get('exempted') or 0
    if exempted:
        return (
            f"OB-10 · Izmereno {progress['measured']} · "
            f"Izuzeto {exempted} · Preostalo {progress.get('remaining', 0)}"
        )
    return f"OB-10 · {progress['measured']}/{progress['total']} merenja"


def _temperature_duty_presentation(
    occurrence,
    today,
    *,
    href,
    meta,
    can_confirm,
    action_label,
    confirm_note,
    from_key,
):
    """Kompatibilni wrapper — B3 koristi `_temperature_duty_ui`."""
    ui = _temperature_duty_ui(occurrence, today, from_key=from_key, current=True)
    return (
        ui.get('href') or '',
        ui.get('meta') or meta,
        False,
        ui.get('action_label') or '',
        '',
    )


def _confirm_note(definition):
    """Šta tačno potvrđuje klik. Evidencija ostaje na svom obrascu."""
    document = definition.document
    if document is not None and document.code == 'OB-10':
        return (
            'Potvrđuješ dnevnu kontrolu temperature. '
            'Bez upisanih merenja potvrda nije dozvoljena u ručnom režimu.'
        )
    return 'Potvrđuješ da je obaveza izvršena. Ovaj klik je završava.'


def _meta(definition, occurrence, check):
    parts = []
    if is_hygiene_periodic_definition(definition):
        parts.append('Periodična kontrola')
    elif definition.kind == TaskDefinition.Kind.RECORD and definition.record_key == 'hygiene':
        if check is not None and occurrence.status == TaskOccurrence.Status.OPEN:
            parts.append(required_progress_label(check))
        else:
            parts.append('Dnevna kontrola')
    elif definition.kind == TaskDefinition.Kind.RECORD and definition.record_key == RECEIVING_KEY:
        receipt = _linked_receipt(occurrence)
        if receipt is not None and occurrence.status == TaskOccurrence.Status.DONE:
            label = _result_label(occurrence)
            parts.append(label or 'Završeno')
        else:
            parts.append('Prijem robe')
    elif definition.kind == TaskDefinition.Kind.CONFIRM:
        parts.append('Potvrda')
    if definition.kind == TaskDefinition.Kind.AUTO:
        parts.append('Automatski')
    elif (
        definition.kind == TaskDefinition.Kind.RECORD
        and definition.record_key not in {'hygiene', RECEIVING_KEY}
    ):
        parts.append('Unos još nije dostupan')
    return ' · '.join(parts)


def _hygiene_href(occurrence, check, *, from_key='today'):
    linked = occurrence.hygiene_check_id or (check.pk if check is not None else None)
    if linked:
        return with_from(reverse('hygiene_detail', args=[linked]), from_key)
    if occurrence.status == TaskOccurrence.Status.OPEN and occurrence.period_start == occurrence.period_end:
        return with_from(reverse('hygiene_today'), from_key)
    return ''


def _receiving_href(occurrence, *, from_key='today'):
    receipt = _linked_receipt(occurrence)
    if receipt is not None:
        return with_from(reverse('receiving_detail', args=[receipt.pk]), from_key)
    return with_from(reverse('receiving_list'), from_key)


def _linked_receipt(occurrence):
    try:
        return occurrence.goods_receipt
    except GoodsReceipt.DoesNotExist:
        return None


def _when(occurrence, late):
    due = _format_moment(occurrence.due_at) or occurrence.period_end.strftime('%d.%m.')
    if occurrence.status == TaskOccurrence.Status.MISSED:
        return f'Propušteno · {due}'
    if occurrence.status == TaskOccurrence.Status.DONE:
        done = _format_moment(occurrence.done_at) or due
        if late:
            return f'Kasno · {done}'
        return f'Završeno · {done}'
    if occurrence.due_at is not None and occurrence.due_at < timezone.now():
        return f'Kasni · {due}'
    return due


def _format_moment(value):
    if value is None:
        return ''
    local = timezone.localtime(value, BELGRADE)
    if local.hour == 23 and local.minute == 59:
        return local.strftime('%d.%m.')
    return local.strftime('%d.%m. %H:%M')


def _mark(status):
    if status == TaskOccurrence.Status.DONE:
        return '✓'
    if status == TaskOccurrence.Status.MISSED:
        return '!'
    return '○'


def _rank(status):
    if status == TaskOccurrence.Status.OPEN:
        return 0
    if status == TaskOccurrence.Status.MISSED:
        return 1
    return 2


def complete_task(occurrence, user, when):
    from ops.temperature_duty import TEMPERATURE_DUTY_CODE, reject_manual_t1_confirm
    from ops.task_appear import assert_occurrence_appeared
    from organizations.archiving import assert_organization_operational

    assert_organization_operational(occurrence.organization)
    definition = occurrence.organization_task.definition
    # H2: dnevni t2 se zatvara samo preko OB-11 (close/complete_daily_hygiene).
    if is_daily_hygiene_occurrence(occurrence):
        return False
    # H3: t2w/t2m samo preko checklist detail (complete_custom_confirm).
    if is_hygiene_periodic_definition(definition):
        return False
    if definition.kind != TaskDefinition.Kind.CONFIRM:
        return False
    if definition.code == TEMPERATURE_DUTY_CODE:
        reject_manual_t1_confirm()
    assert_occurrence_appeared(occurrence, when=when)
    return TaskOccurrence.objects.filter(
        pk=occurrence.pk,
        organization_id=occurrence.organization_id,
        status=TaskOccurrence.Status.OPEN,
    ).update(
        status=TaskOccurrence.Status.DONE,
        done_by=user,
        done_at=when,
    ) == 1
