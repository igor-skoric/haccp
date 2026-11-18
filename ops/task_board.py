"""Prikaz TaskOccurrence zapisa u obliku koji postojeći šabloni već crtaju."""

from django.core.paginator import Paginator
from django.db.models import Count
from django.urls import reverse
from django.utils import timezone

from ops.hygiene import required_progress_label
from ops.hygiene_periodic import (
    is_hygiene_periodic_definition,
    organization_task_active_on,
    organization_task_covers_period,
)
from ops.models import GoodsReceipt, HygieneCheck, TaskDefinition, TaskOccurrence
from ops.nav import with_from
from ops.receiving import RECEIVING_KEY, active_receiving_task
from ops.scheduling import BELGRADE, ensure_occurrences, is_late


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
        )
    )


def _include_missed_row(row) -> bool:
    """Propušteni NP/MP samo ako je obaveza pokrivala ceo period pojave."""
    if row.get('cadence') == TaskDefinition.Cadence.EVENT:
        return False
    if not row.get('is_hygiene_periodic'):
        return True
    return bool(row.get('periodic_active_for_period'))


def load_task_board(organization, today=None, *, from_key='today', include_completed=False):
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

    ensure_occurrences(organization, today=today)
    align_completed_hygiene(organization)
    align_temperature_duty(organization, today=today)
    status_filter = [TaskOccurrence.Status.OPEN, TaskOccurrence.Status.MISSED]
    if include_completed:
        status_filter.append(TaskOccurrence.Status.DONE)
    occurrences = list(
        _occurrence_board_qs(organization)
        .filter(status__in=status_filter)
        .order_by('organization_task__definition__sort_order', 'period_start', 'pk')
    )
    checks_by_date = {
        check.work_date: check
        for check in HygieneCheck.objects.filter(organization=organization).prefetch_related('lines')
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
        'open_url': with_from(reverse('receiving_open'), from_key),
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


def count_done_occurrences(organization):
    if organization is None:
        return 0
    return _history_base_qs(organization).filter(status=TaskOccurrence.Status.DONE).count()


def count_missed_occurrences(organization):
    if organization is None:
        return 0
    qs = (
        _history_base_qs(organization)
        .filter(status=TaskOccurrence.Status.MISSED)
        .exclude(cadence=TaskDefinition.Cadence.EVENT)
    )
    total = 0
    for item in qs:
        definition = item.organization_task.definition
        if is_hygiene_periodic_definition(definition):
            if not organization_task_covers_period(
                item.organization_task, item.period_start, item.period_end,
            ):
                continue
        total += 1
    return total


def _missed_occurrence_pks(organization):
    qs = (
        _history_base_qs(organization)
        .filter(status=TaskOccurrence.Status.MISSED)
        .exclude(cadence=TaskDefinition.Cadence.EVENT)
    )
    pks = []
    for item in qs:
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
    """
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

    board = load_task_board(
        organization,
        today=today,
        from_key=from_key,
        include_completed=False,
    )
    active_count = len(board['for_today']) + (1 if board['hygiene_continue'] else 0)
    done_count = count_done_occurrences(organization)
    missed_count = count_missed_occurrences(organization)

    task_rows = []
    page_obj = None
    if tab == 'active':
        task_rows = list(board['for_today'])
        if board['hygiene_continue']:
            task_rows.append(board['hygiene_continue'])
    elif tab == 'done':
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
        missed_pks = _missed_occurrence_pks(organization)
        qs = (
            _history_base_qs(organization)
            .filter(pk__in=missed_pks)
            .order_by('-period_start', '-pk')
        )
        task_rows, page_obj = _paginate_history(qs, page, today=today, from_key=from_key)
        task_rows = _enrich_missed_rows(organization, task_rows)

    from ops.missed_tasks import count_missed_unexplained

    return {
        'tasks_tab': tab,
        'from_key': from_key,
        'for_today': board['for_today'],
        'hygiene_continue': board['hygiene_continue'],
        'receiving': board['receiving'],
        'receiving_available': board['receiving_available'],
        'task_rows': task_rows,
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
    """Ako su sve aktivne pozicije danas izmerene, zatvori otvoreni t1 (ručni režim).

    Ne dira DONE/MISSED istoriju ni AlarmEpisode. Senzorski režim se preskače.
    """
    from ops.temperatures import (
        TEMPERATURE_DUTY_CODE,
        TemperatureReading,
        organization_uses_manual_temperature_duty,
        temperature_duty_progress,
    )

    if organization is None or not organization_uses_manual_temperature_duty(organization):
        return None
    if today is None:
        today = timezone.localtime(timezone.now(), BELGRADE).date()
    progress = temperature_duty_progress(organization, today)
    if not progress['complete']:
        return None
    last = (
        TemperatureReading.objects
        .filter(
            organization=organization,
            work_date=today,
            source=TemperatureReading.Source.MANUAL,
        )
        .select_related('recorded_by')
        .order_by('-recorded_at', '-pk')
        .first()
    )
    if last is None or last.recorded_by_id is None:
        return None
    return close_temperature_duty_if_complete(
        organization,
        last.recorded_by,
        last.recorded_at,
        day=today,
        source=TemperatureReading.Source.MANUAL,
    )


def close_temperature_duty_if_complete(organization, user, when, *, day=None, source=None):
    """Zatvori dnevni t1 kad OB-10 pokrije sve aktivne pozicije.

    Samo ručni režim i ručni unos. Ne menja već upisanog izvršioca.
    Ne zatvara i ne dira AlarmEpisode.
    """
    from ops.temperatures import (
        TEMPERATURE_DUTY_CODE,
        TemperatureReading,
        organization_uses_manual_temperature_duty,
        temperature_duty_progress,
    )

    if organization is None or user is None:
        return None
    if source == TemperatureReading.Source.SENSOR:
        return None
    if not organization_uses_manual_temperature_duty(organization):
        return None
    if day is None:
        day = timezone.localtime(when, BELGRADE).date()
    progress = temperature_duty_progress(organization, day)
    if not progress['complete']:
        return None

    occurrence = (
        TaskOccurrence.objects
        .select_related('organization_task__definition')
        .filter(
            organization=organization,
            organization_task__definition__code=TEMPERATURE_DUTY_CODE,
            period_start__lte=day,
            period_end__gte=day,
        )
        .order_by('period_start', 'pk')
        .first()
    )
    if occurrence is None:
        return None
    if occurrence.status == TaskOccurrence.Status.DONE and occurrence.done_at is not None:
        return occurrence
    if occurrence.status != TaskOccurrence.Status.OPEN:
        return occurrence
    if occurrence.organization_task.definition.kind != TaskDefinition.Kind.CONFIRM:
        return occurrence

    updated = TaskOccurrence.objects.filter(
        pk=occurrence.pk,
        organization_id=organization.pk,
        status=TaskOccurrence.Status.OPEN,
    ).update(
        status=TaskOccurrence.Status.DONE,
        done_by=user,
        done_at=when,
    )
    if updated:
        occurrence.refresh_from_db()
    return occurrence


def close_hygiene_task(check, user, when):
    """Zatvori pojavu koja pokriva ovaj OB-11. Ne dira već upisanog izvršioca."""
    occurrence = _hygiene_occurrence(check)
    if occurrence is None:
        return None
    if occurrence.status == TaskOccurrence.Status.DONE and occurrence.done_at is not None:
        if occurrence.hygiene_check_id is None:
            occurrence.hygiene_check = check
            occurrence.save(update_fields=['hygiene_check'])
        return occurrence
    occurrence.status = TaskOccurrence.Status.DONE
    occurrence.done_by = user
    occurrence.done_at = when
    occurrence.hygiene_check = check
    occurrence.save(update_fields=['status', 'done_by', 'done_at', 'hygiene_check'])
    return occurrence


def sync_hygiene_reopen(check, today=None):
    """Vrati pojavu na open samo dok njen period traje. Zatvoren period ostaje zapis."""
    if today is None:
        today = timezone.localtime(timezone.now(), BELGRADE).date()
    occurrence = _hygiene_occurrence(check)
    if occurrence is None:
        return None
    if not (occurrence.period_start <= today <= occurrence.period_end):
        return occurrence
    occurrence.status = TaskOccurrence.Status.OPEN
    occurrence.done_by = None
    occurrence.done_at = None
    occurrence.hygiene_check = check
    occurrence.save(update_fields=['status', 'done_by', 'done_at', 'hygiene_check'])
    return occurrence


def align_completed_hygiene(organization):
    """Ako OB-11 za taj period već ima završetak, pojava preuzima tog izvršioca."""
    rows = (
        TaskOccurrence.objects
        .filter(
            organization=organization,
            status__in=(TaskOccurrence.Status.OPEN, TaskOccurrence.Status.MISSED),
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
        occurrence.status = TaskOccurrence.Status.DONE
        occurrence.done_by = check.completed_by
        occurrence.done_at = check.completed_at
        occurrence.hygiene_check = check
        occurrence.save(update_fields=['status', 'done_by', 'done_at', 'hygiene_check'])


def _hygiene_occurrence(check):
    linked = (
        TaskOccurrence.objects
        .filter(organization=check.organization, hygiene_check=check)
        .order_by('period_start', 'pk')
        .first()
    )
    if linked is not None:
        return linked
    return (
        TaskOccurrence.objects
        .filter(
            organization=check.organization,
            organization_task__definition__record_key='hygiene',
            organization_task__definition__hygiene_line_code='',
            period_start__lte=check.work_date,
            period_end__gte=check.work_date,
        )
        .order_by('period_start', 'pk')
        .first()
    )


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
    current = occurrence.period_start <= today <= occurrence.period_end
    late = is_late(occurrence)
    overdue_open = (
        occurrence.status == TaskOccurrence.Status.OPEN
        and occurrence.due_at is not None
        and occurrence.due_at < timezone.now()
        and current
    )
    can_confirm = (
        definition.kind == TaskDefinition.Kind.CONFIRM
        and occurrence.status == TaskOccurrence.Status.OPEN
        and current
    )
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
    can_complete_periodic = (
        periodic
        and occurrence.status == TaskOccurrence.Status.OPEN
        and current
        and periodic_active_today
    )
    if (
        definition.kind == TaskDefinition.Kind.RECORD
        and definition.record_key == 'hygiene'
        and not definition.hygiene_line_code
    ):
        href = _hygiene_href(occurrence, check, from_key=from_key)
    elif definition.kind == TaskDefinition.Kind.RECORD and definition.record_key == RECEIVING_KEY:
        href = _receiving_href(occurrence, from_key=from_key)
    if definition.kind != TaskDefinition.Kind.CONFIRM:
        can_confirm = False
    if periodic and occurrence.status == TaskOccurrence.Status.OPEN and current:
        # NP/MP se završavaju POST akcijom, ne linkom na dnevni OB-11.
        href = ''
        meta = _periodic_meta(occurrence)

    action_label = 'Potvrdi izvršenje' if can_confirm else ''
    confirm_note = _confirm_note(definition) if can_confirm else ''
    if (
        can_confirm
        and definition.code == 't1'
        and occurrence.status == TaskOccurrence.Status.OPEN
        and current
    ):
        href, meta, can_confirm, action_label, confirm_note = _temperature_duty_presentation(
            occurrence,
            today,
            href=href,
            meta=meta,
            can_confirm=can_confirm,
            action_label=action_label,
            confirm_note=confirm_note,
            from_key=from_key,
        )

    actionable = bool(href) or can_confirm or can_complete_periodic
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

    return {
        'id': occurrence.pk,
        'title': definition.title,
        'meta': meta,
        'when': _when(occurrence, late),
        'action_label': action_label,
        'confirm_note': confirm_note,
        'done': occurrence.status == TaskOccurrence.Status.DONE,
        'status': occurrence.status,
        'current': current,
        'can_confirm': can_confirm,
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
    """Ručni t1 vodi na OB-10; potvrda tek kad su sve pozicije izmerene.

    IoT režim zadržava običnu potvrdu — senzori ne zatvaraju t1.
    Poseban zadatak fizičkog pregleda opreme ovde se ne pravi.
    """
    from ops.temperatures import (
        organization_uses_manual_temperature_duty,
        temperature_duty_progress,
    )

    organization = occurrence.organization
    if not organization_uses_manual_temperature_duty(organization):
        return (
            href,
            meta,
            can_confirm,
            action_label,
            (
                'Potvrđuješ dnevnu kontrolu uz automatski monitoring. '
                'Senzorska merenja ne zatvaraju ovaj zadatak.'
            ),
        )

    progress = temperature_duty_progress(organization, today)
    when_label = _when(occurrence, is_late(occurrence))
    meta = f'{_temperature_duty_meta(progress)} · {when_label}'
    if progress['complete']:
        return (
            '',
            meta,
            True,
            'Potvrdi izvršenje',
            'Sva merenja za danas su upisana. Potvrda zatvara dnevnu obavezu.',
        )
    return (
        with_from(reverse('temperatures'), from_key),
        meta,
        False,
        'Unesi temperature',
        '',
    )


def _temperature_duty_meta(progress):
    if progress['total'] == 0:
        return 'Nema aktivnih mernih pozicija'
    return f"OB-10 · {progress['measured']}/{progress['total']} merenja"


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
    if definition.kind == TaskDefinition.Kind.RECORD and definition.record_key == 'hygiene':
        if definition.hygiene_line_code:
            parts.append('Periodična kontrola')
        elif check is not None and occurrence.status == TaskOccurrence.Status.OPEN:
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
    from django.core.exceptions import ValidationError

    from ops.temperatures import (
        organization_uses_manual_temperature_duty,
        temperature_duty_progress,
    )

    definition = occurrence.organization_task.definition
    if definition.kind != TaskDefinition.Kind.CONFIRM:
        return False
    if definition.code == 't1' and organization_uses_manual_temperature_duty(occurrence.organization):
        day = occurrence.period_start
        progress = temperature_duty_progress(occurrence.organization, day)
        if not progress['complete']:
            raise ValidationError(
                'Unesi današnje temperature za sve aktivne merne pozicije pre potvrde.'
            )
    return TaskOccurrence.objects.filter(
        pk=occurrence.pk,
        organization_id=occurrence.organization_id,
        status=TaskOccurrence.Status.OPEN,
    ).update(
        status=TaskOccurrence.Status.DONE,
        done_by=user,
        done_at=when,
    ) == 1
