import json
from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count
from django.http import Http404, HttpResponseForbidden, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.permissions import can_configure, can_operate, require_tenant
from organizations.models import OrganizationSettings

from .alarm_episodes import (
    acknowledge_alarm,
    administratively_close_alarm_episode,
    alarm_episode_board,
    episode_detail,
    get_alarm_episode,
    record_alarm_reaction,
)
from .corrective_actions import (
    active_corrective_for_alarm_episode,
    active_corrective_for_goods_receipt,
    corrective_action_counts,
    corrective_action_queryset,
    corrective_actions_for_goods_receipt,
    create_draft_from_alarm_episode,
    create_draft_from_goods_receipt,
    create_draft_manual,
    execute_corrective_action,
    get_corrective_action,
    open_corrective_action,
    update_corrective_action_draft,
    verify_corrective_action,
)
from .measurement_series import chart_payload_for_spot
from .forms import (
    AlarmAdministrativeClosureForm,
    AlarmReactionForm,
    CorrectiveActionForm,
    CorrectiveDraftForm,
    CorrectiveExecuteForm,
    CorrectiveOpenForm,
    CorrectiveVerifyForm,
    GoodsReceiptLineForm,
    MissedExplainForm,
    MissedReviewForm,
    ReceivingCancelForm,
    ReceivingVerifyForm,
    SpotTemperatureReadingForm,
    TemperatureDutyExemptionForm,
)
from .missed_tasks import (
    count_missed_unexplained,
    explain_missed_task,
    get_missed_handling,
    handling_status_label,
    review_missed_task,
)
from .hygiene import seed_lines, split_lines
from .models import (
    AlarmObservation,
    ColdSpot,
    CorrectiveAction,
    CorrectiveActionEvent,
    GoodsReceipt,
    GoodsReceiptLine,
    HygieneCheck,
    HygieneLine,
    MeasurementParameter,
    TaskDefinition,
    TaskOccurrence,
    TemperatureReading,
)
from .receiving import (
    active_receiving_task,
    add_goods_receipt_line,
    cancel_goods_receipt,
    complete_goods_receipt,
    discard_open_goods_receipt,
    create_goods_receipt,
    delete_goods_receipt_line,
    update_goods_receipt_line,
    verify_goods_receipt,
)
from .nav import back_url, parse_back, with_from
from .hygiene_daily import hygiene_detail_flags
from .hygiene_periodic import complete_hygiene_periodic
from .task_board import (
    complete_daily_hygiene,
    complete_task,
    load_task_board,
    load_tasks_screen,
    reopen_daily_hygiene,
)
from .temperature_board import room_filter_options, temperature_board
from .temperatures import (
    add_corrective_action,
    ensure_cold_spots,
    measured_today_count,
    open_alerts,
    recent_history,
    record_temperature,
    sensor_cards,
    unified_alerts_board,
)


def _org(request):
    return getattr(request, 'tenant', None)


def _alarm_kwargs(org):
    if org is None:
        return {}
    try:
        cfg = org.settings
    except OrganizationSettings.DoesNotExist:
        return {}
    return {
        'min_c': float(cfg.temp_min_c),
        'max_c': float(cfg.temp_max_c),
        'stale_minutes': cfg.sensor_stale_minutes,
        'alarms_enabled': cfg.alarms_enabled,
    }


def _hygiene_for_today(org):
    if not org:
        return None
    return HygieneCheck.objects.filter(
        organization=org,
        work_date=timezone.localdate(),
    ).prefetch_related('lines').first()


_TEMP_EPISODE_TYPES = frozenset({'temp_high', 'temp_low'})


def _pozicije(count):
    """Gramatički oblik za sažetak prikaza, bez uticaja na brojanje."""
    if count % 10 == 1 and count % 100 != 11:
        return f'{count} pozicija'
    if count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
        return f'{count} pozicije'
    return f'{count} pozicija'


def _alarms_word(count):
    if count % 10 == 1 and count % 100 != 11:
        return f'{count} aktivan alarm'
    if count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14):
        return f'{count} aktivna alarma'
    return f'{count} aktivnih alarma'


def _format_reading_stamp(moment):
    if moment is None:
        return ''
    return timezone.localtime(moment).strftime('%d.%m. %H:%M')


def _today_attention(org, open_alerts_list, sensors, *, episode_board=None):
    """Sažetak za sekciju „Potrebna pažnja“.

    Prioritet: aktivne epizode (bilo koji datum) → legacy OOR bez epizode →
    potrebna reakcija. Nedostajuće merenje nije alarm.
    """
    episodes = episode_board if episode_board is not None else alarm_episode_board(org)
    ep_counts = episodes['counts']
    critical = [a for a in open_alerts_list if a.get('level') == 'critical']
    alert_sensors = [s for s in sensors if s.get('status') == 'alert']

    items = []
    if ep_counts.get('active'):
        first = episodes['active'][0] if episodes['active'] else None
        if first:
            title = first.get('type_label') or first.get('tech_status') or 'Aktivan alarm'
            if first.get('has_reaction') and first.get('type') in _TEMP_EPISODE_TYPES:
                title = f'{title} · reakcija evidentirana'
            parts = []
            spot = (first.get('spot_name') or '').strip()
            if spot:
                parts.append(spot)
            if first.get('show_values') and first.get('last_value') is not None:
                unit = (first.get('unit') or '').strip()
                value = f'{first["last_value"]} {unit}'.strip()
                if value:
                    parts.append(value)
                ep = first.get('episode')
                last_at = getattr(ep, 'last_reading_at', None) if ep is not None else None
                if last_at is not None:
                    parts.append(f'poslednje {_format_reading_stamp(last_at)}')
            detail = ' · '.join(parts)
            episode_type = first.get('type') or ''
        else:
            title = 'Aktivan alarm'
            detail = ''
            episode_type = ''
        items.append({
            'tone': 'bad',
            'title': title,
            'detail': detail,
            'count': ep_counts['active'],
            'kind': 'episode',
            'episode_type': episode_type,
        })
    # Legacy open_alerts / sensor_cards samo ako nema aktivnih epizoda
    # (inače bi se isto odstupanje brojalo dvaput).
    if not ep_counts.get('active'):
        if critical:
            primary_alert = critical[0]
            attention_title = primary_alert['title']
            if primary_alert.get('phase') == 'awaiting_verification':
                attention_title = 'Aktivan alarm · reakcija evidentirana'
            items.append({
                'tone': 'bad',
                'title': attention_title,
                'detail': primary_alert['detail'],
                'count': len(critical),
                'kind': 'reading',
                'episode_type': '',
            })
        elif alert_sensors:
            s = alert_sensors[0]
            items.append({
                'tone': 'bad',
                'title': 'Temperatura van granice',
                'detail': f'{s["vitrine"]} · {s["label"]} — {s["temp"]}{s["unit"]}',
                'count': len(alert_sensors),
                'kind': 'sensor',
                'episode_type': '',
            })
    if ep_counts.get('needs_handling'):
        n = ep_counts['needs_handling']
        items.append({
            'tone': 'warn',
            'title': 'Potrebna reakcija',
            'detail': (
                f'{n} normalizovan{"a epizoda" if n == 1 else "ih epizoda"} '
                f'bez evidentirane reakcije'
            ),
            'count': n,
            'kind': 'needs',
            'episode_type': '',
        })

    if not items:
        return None
    primary = items[0]
    extra = sum(i['count'] for i in items[1:]) + max(0, primary['count'] - 1)
    kind = primary.get('kind')
    if kind in {'reading', 'sensor', 'episode'}:
        href = reverse('alerts') + '?tab=active'
    elif kind == 'needs':
        href = reverse('alerts') + '?tab=needs'
    else:
        href = reverse('alerts')
    return {
        'primary': primary,
        'extra': extra,
        'items': items,
        'total': sum(i['count'] for i in items),
        'href': href,
    }


def _active_episode_spot_ids(active_cards):
    ids = set()
    for card in active_cards:
        ep = card.get('episode')
        if ep is not None and getattr(ep, 'cold_spot_id', None):
            ids.add(ep.cold_spot_id)
    return ids


def _today_temp_status(sensors, measured, total, *, episode_board=None, legacy_open=None):
    """Status temperaturnih kontrola za sažeti prikaz (A2d).

    Prioritet: aktivne AlarmEpisode (nezavisno od datuma) → legacy OOR bez
    epizode → nedostajuća današnja merenja → U redu.

    „Potrebna reakcija“ (normalizovana epizoda bez reakcije) ide samo u
    sekciju pažnje / alerti — ne u karticu Temperature (link ka /temperature/).
    """
    episode_board = episode_board or {
        'active': [], 'needs_handling': [], 'counts': {},
    }
    active = list(episode_board.get('active') or [])
    legacy_open = legacy_open or []
    legacy_critical = [
        a for a in legacy_open
        if a.get('level') == 'critical' and a.get('phase') != 'missing'
    ]

    if total == 0 and not active and not legacy_critical:
        return {
            'tone': '',
            'label': 'Nema pozicija',
            'value': '—',
            'summary': 'Nema mernih tačaka za ovaj objekat.',
            'problem': None,
            'show_measured': False,
            'episode_count': 0,
            'spot_count': 0,
            'last_reading_at': None,
        }

    if active:
        episode_count = len(active)
        spot_ids = _active_episode_spot_ids(active)
        spot_count = len(spot_ids) or episode_count
        first = active[0]
        ep = first.get('episode')
        last_at = getattr(ep, 'last_reading_at', None) if ep is not None else None
        today = timezone.localdate()
        last_is_today = (
            last_at is not None
            and timezone.localtime(last_at).date() == today
        )
        parts = []
        if first.get('type_label'):
            parts.append(first['type_label'])
        spot = (first.get('spot_name') or '').strip()
        if spot and episode_count == 1:
            parts.append(spot)
        if first.get('show_values') and first.get('last_value') is not None:
            unit = (first.get('unit') or '').strip()
            reading = f'{first["last_value"]} {unit}'.strip()
            if last_at is not None and not last_is_today:
                parts.append(
                    f'{reading} · poslednje {_format_reading_stamp(last_at)}'
                )
            elif reading:
                parts.append(reading)
                if last_at is not None:
                    parts.append(f'poslednje {_format_reading_stamp(last_at)}')
        if episode_count > 1:
            if episode_count == spot_count:
                parts = [_alarms_word(episode_count)]
            else:
                parts = [
                    f'{_alarms_word(episode_count)} · {_pozicije(spot_count)}',
                ]
        summary = ' · '.join(p for p in parts if p) or 'Aktivan alarm.'
        return {
            'tone': 'bad',
            'label': 'Aktivan alarm',
            'value': str(spot_count),
            'summary': summary,
            'problem': first,
            'show_measured': True,
            'episode_count': episode_count,
            'spot_count': spot_count,
            'last_reading_at': last_at,
        }

    if legacy_critical:
        primary = legacy_critical[0]
        spot_ids = {
            a.get('cold_spot_id')
            for a in legacy_critical
            if a.get('cold_spot_id')
        }
        spot_count = len(spot_ids) or len(legacy_critical)
        return {
            'tone': 'bad',
            'label': 'Aktivan alarm',
            'value': str(spot_count),
            'summary': primary.get('detail') or primary.get('title') or 'Aktivan alarm',
            'problem': primary,
            'show_measured': True,
            'episode_count': 0,
            'spot_count': spot_count,
            'last_reading_at': primary.get('since'),
        }

    missing = [s for s in sensors if s.get('status') == 'missing']
    if missing:
        if len(missing) == 1:
            missing_text = 'Nedostaje merenje na 1 poziciji.'
        else:
            missing_text = f'Nedostaje merenje na {len(missing)} pozicija.'
        return {
            'tone': 'warn',
            'label': 'Nije potvrđeno',
            'value': f'{measured}/{total}',
            'summary': f'Status nije potvrđen. {missing_text}',
            'problem': missing[0],
            'show_measured': False,
            'episode_count': 0,
            'spot_count': 0,
            'last_reading_at': None,
        }

    if total == 0:
        return {
            'tone': '',
            'label': 'Nema pozicija',
            'value': '—',
            'summary': 'Nema mernih tačaka za ovaj objekat.',
            'problem': None,
            'show_measured': False,
            'episode_count': 0,
            'spot_count': 0,
            'last_reading_at': None,
        }

    return {
        'tone': 'ok',
        'label': 'U redu',
        'value': f'{measured}/{total}',
        'summary': 'Sve merne pozicije su danas u granicama. Nema aktivnih alarma.',
        'problem': None,
        'show_measured': False,
        'episode_count': 0,
        'spot_count': 0,
        'last_reading_at': None,
    }


def _compact_temp_summary(temp_status, attention):
    """Kad pažnja već imenuje temperaturni problem, kartica ostaje kratak sažetak."""
    if temp_status.get('tone') != 'bad' or not attention:
        return temp_status
    primary = attention.get('primary') or {}
    covers = primary.get('kind') in {'reading', 'sensor'} or (
        primary.get('kind') == 'episode'
    )
    if not covers:
        return temp_status
    spot_count = temp_status.get('spot_count')
    episode_count = temp_status.get('episode_count') or 0
    try:
        count = int(spot_count if spot_count is not None else temp_status['value'])
    except (TypeError, ValueError):
        return temp_status
    if episode_count > count > 0:
        summary = f'{_alarms_word(episode_count)} · {_pozicije(count)}.'
    else:
        summary = f'{_pozicije(count)} · aktivan alarm.'
    return {
        **temp_status,
        'summary': summary,
        'show_measured': True,
    }


@require_tenant
def today(request):
    org = _org(request)
    ensure_cold_spots(org)
    sensors = sensor_cards(org)
    alerts = [a for a in open_alerts(org) if a['open']]
    episode_board = alarm_episode_board(org)
    board = load_task_board(org, from_key='today')
    measured, total = measured_today_count(org)
    counts = board['counts']
    duties_count = counts['todo'] + counts['in_progress']
    next_task = board['hygiene_continue'] or (
        board['for_today'][0] if board['for_today'] else None
    )
    more_duties = max(0, duties_count - (1 if next_task else 0))
    attention = _today_attention(
        org, alerts, sensors, episode_board=episode_board,
    )
    temp_status = _compact_temp_summary(
        _today_temp_status(
            sensors,
            measured,
            total,
            episode_board=episode_board,
            legacy_open=alerts,
        ),
        attention,
    )
    return render(request, 'ops/today.html', {
        'nav': 'today',
        'sensors': sensors,
        'alerts': alerts,
        'for_today': board['for_today'],
        'hygiene_continue': board['hygiene_continue'],
        'receiving': board['receiving'],
        'backlog_preview': board['backlog_preview'],
        'backlog_more': board['backlog_more'],
        'todo_count': counts['todo'],
        'in_progress_count': counts['in_progress'],
        'open_receipts_count': counts['open_receipts'],
        # Danas: samo propusti bez razloga (obrađeni ostaju u Zadaci → Propušteni).
        'missed_count': count_missed_unexplained(org),
        'alert_count': (
            episode_board['counts'].get('active', 0)
            + sum(1 for a in alerts if a.get('phase') != 'missing')
        ),
        'ok_count': sum(1 for s in sensors if s['status'] == 'ok'),
        'measured_today': measured,
        'spots_total': total,
        'hygiene_today': _hygiene_for_today(org),
        'from_key': 'today',
        'attention': attention,
        'temp_status': temp_status,
        'duties_count': duties_count,
        'next_task': next_task,
        'more_duties': more_duties,
        'today_date': timezone.localdate(),
        'org_name': org.name if org else '',
        'can_configure': can_configure(request.user, org),
    })


@require_tenant
def temperatures(request):
    org = _org(request)
    ensure_cold_spots(org)
    param = (request.GET.get('parameter') or 'temperature').strip().lower()
    room = (request.GET.get('prostorija') or '').strip()
    known_keys = {str(pk) for pk in org.rooms.values_list('pk', flat=True)}
    board = temperature_board(
        org,
        parameter=param,
        group=room,
        known_group_keys=known_keys,
    )
    if room and board['active_group'] != room:
        # Nevažeći / tuđi ključ — očisti query (tenant izolacija).
        target = reverse('temperatures') + f'?parameter={board["parameter"]}'
        return redirect(target)

    filter_options = room_filter_options(org, board)
    active = board['active_group']
    if active:
        filtered_count = sum(len(section['cards']) for section in board['sections'])
        active_label = next(
            (opt['label'] for opt in filter_options if opt['key'] == active),
            active,
        )
    else:
        filtered_count = board['counts']['total']
        active_label = 'Sve prostorije'

    from ops.temperature_duty import temperature_duty_progress

    duty_progress = temperature_duty_progress(org)

    return render(request, 'ops/temperatures.html', {
        'nav': 'temps',
        'board': board,
        'temp_cards': board['cards'],
        'temp_groups': board['groups'],
        'temp_sections': board['sections'],
        'active_group': active,
        'temp_summary': board['summary'],
        'temp_counts': board['counts'],
        'show_humidity_tab': board['show_humidity_tab'],
        'temp_parameter': board['parameter'],
        'out_of_range_count': board['out_of_range_count'],
        'room_filter_options': filter_options,
        'show_room_filter': len([opt for opt in filter_options if opt['key']]) > 1,
        'filtered_spot_count': filtered_count,
        'active_room_label': active_label,
        'duty_progress': duty_progress,
        'can_configure': can_configure(request.user, org),
    })


@require_tenant
@require_POST
def temperature_duty_exempt(request, pk):
    """POST + CSRF: odobri dokumentovano izuzeće dnevne temperaturne obaveze."""
    org = _org(request)
    if not can_configure(request.user, org):
        return render(request, '403.html', status=403)
    from ops.models import TemperatureDutyObligation
    from ops.temperature_duty import exempt_obligation

    obligation = get_object_or_404(
        TemperatureDutyObligation.objects.select_related('cold_spot', 'occurrence'),
        pk=pk,
        organization=org,
    )
    form = TemperatureDutyExemptionForm(request.POST)
    next_url = (
        request.POST.get('next')
        or request.GET.get('next')
        or reverse('tasks')
    )
    if not form.is_valid():
        for err in form.errors.values():
            for msg in err:
                messages.error(request, msg)
        return redirect(next_url)
    try:
        exempt_obligation(
            obligation,
            request.user,
            reason=form.cleaned_data['reason'],
            detail=form.cleaned_data.get('detail') or '',
        )
        messages.success(request, 'Izuzeće je dokumentovano.')
    except PermissionDenied:
        return render(request, '403.html', status=403)
    except ValidationError as exc:
        if hasattr(exc, 'message_dict'):
            for msgs in exc.message_dict.values():
                for msg in msgs:
                    messages.error(request, msg)
        else:
            for msg in exc.messages:
                messages.error(request, msg)
    return redirect(next_url)


@require_tenant
@require_POST
def temperature_corrective(request, pk):
    org = _org(request)
    reading = get_object_or_404(
        TemperatureReading.objects.select_related('cold_spot'),
        pk=pk,
        organization=org,
    )
    form = CorrectiveActionForm(request.POST)
    if form.is_valid():
        try:
            add_corrective_action(
                org,
                request.user,
                reading,
                form.cleaned_data['corrective_action'],
            )
            messages.success(
                request,
                'Reakcija je evidentirana. Alarm se zatvara kad temperatura '
                'dođe u granice.',
            )
        except PermissionDenied:
            return HttpResponseForbidden()
        except ValidationError as exc:
            for text in _validation_messages(exc):
                messages.error(request, text)
    else:
        messages.error(request, 'Upiši reakciju.')
    next_name = request.POST.get('next')
    if next_name == 'temperatures':
        return redirect('temperatures')
    # Bez reakcije + van granica → aktivni; sa reakcijom i dalje aktivni dok se ne oporavi.
    return redirect(reverse('alerts') + '?tab=active')


@require_tenant
def tasks_page(request):
    org = _org(request)
    tab = (request.GET.get('tab') or 'active').strip().lower()
    page = request.GET.get('page') or 1
    screen = load_tasks_screen(org, tab=tab, page=page)
    context = {
        'nav': 'tasks',
        'tasks_tab': screen['tasks_tab'],
        'for_today': screen['for_today'],
        'hygiene_continue': screen['hygiene_continue'],
        'receiving': screen['receiving'],
        'receiving_available': screen['receiving_available'],
        'task_rows': screen['task_rows'],
        'duty_rows': screen.get('duty_rows') or [],
        'regular_task_rows': screen.get('regular_task_rows', screen['task_rows']),
        'page_obj': screen['page_obj'],
        'task_counts': screen['counts'],
        'missed_unexplained': screen.get('missed_unexplained', 0),
        'counts_note': screen['counts_note'],
        'from_key': screen['from_key'],
        'can_operate': can_operate(request.user, org),
        'can_configure': can_configure(request.user, org),
    }
    context.update(_receiving_session_context(org, request))
    return render(request, 'ops/tasks.html', context)


@require_tenant
def missed_task_detail(request, pk):
    org = _org(request)
    occurrence = get_object_or_404(
        TaskOccurrence.objects.select_related(
            'organization_task__definition',
            'done_by',
        ),
        pk=pk,
        organization=org,
        status=TaskOccurrence.Status.MISSED,
    )
    handling = get_missed_handling(org, occurrence.pk)
    events = []
    if handling is not None:
        events = list(
            handling.events.select_related('actor').order_by('at', 'pk')
        )
    status = (
        handling.handling_status if handling is not None else 'unexplained'
    )
    can_op = can_operate(request.user, org)
    can_cfg = can_configure(request.user, org)
    show_explain = can_op and (
        handling is None or not handling.is_reviewed
    )
    show_review = (
        can_cfg
        and handling is not None
        and not handling.is_reviewed
        and handling.explained_by_id != request.user.pk
    )
    review_blocked_reason = ''
    if (
        handling is not None
        and not handling.is_reviewed
        and not show_review
    ):
        if can_cfg and handling.explained_by_id == request.user.pk:
            review_blocked_reason = (
                'Ne možeš pregledati sopstveno objašnjenje. '
                'Potrebno je drugo odgovorno lice (vlasnik/admin).'
            )
        elif not can_cfg:
            review_blocked_reason = (
                'Pregled potvrđuje vlasnik ili odgovorno lice objekta.'
            )
    return render(request, 'ops/missed_task_detail.html', {
        'nav': 'tasks',
        'occurrence': occurrence,
        'definition': occurrence.organization_task.definition,
        'handling': handling,
        'events': events,
        'handling_status': status,
        'handling_status_label': handling_status_label(status),
        'explain_form': MissedExplainForm(initial={
            'reason': handling.reason if handling else '',
            'follow_up': handling.follow_up if handling else '',
        }) if show_explain else None,
        'review_form': MissedReviewForm() if show_review else None,
        'show_explain': show_explain,
        'show_review': show_review,
        'review_blocked_reason': review_blocked_reason,
        'back_url': reverse('tasks') + '?tab=missed',
    })


@require_tenant
@require_POST
def missed_task_explain(request, pk):
    org = _org(request)
    occurrence = get_object_or_404(
        TaskOccurrence,
        pk=pk,
        organization=org,
        status=TaskOccurrence.Status.MISSED,
    )
    form = MissedExplainForm(request.POST)
    if form.is_valid():
        try:
            explain_missed_task(
                org,
                request.user,
                occurrence,
                reason=form.cleaned_data['reason'],
                follow_up=form.cleaned_data.get('follow_up') or '',
            )
            messages.success(request, 'Razlog propusta je sačuvan.')
            return redirect('missed_task_detail', pk=pk)
        except PermissionDenied:
            return render(request, '403.html', status=403)
        except ValidationError as exc:
            for text in _validation_messages(exc):
                messages.error(request, text)
    else:
        for errs in form.errors.values():
            for err in errs:
                messages.error(request, err)
    return redirect('missed_task_detail', pk=pk)


@require_tenant
@require_POST
def missed_task_review(request, pk):
    org = _org(request)
    occurrence = get_object_or_404(
        TaskOccurrence,
        pk=pk,
        organization=org,
        status=TaskOccurrence.Status.MISSED,
    )
    form = MissedReviewForm(request.POST)
    if form.is_valid():
        try:
            review_missed_task(
                org,
                request.user,
                occurrence,
                note=form.cleaned_data['review_note'],
            )
            messages.success(request, 'Propust je označen kao razmotren.')
            return redirect(reverse('tasks') + '?tab=missed')
        except PermissionDenied:
            return render(request, '403.html', status=403)
        except ValidationError as exc:
            for text in _validation_messages(exc):
                messages.error(request, text)
    else:
        for errs in form.errors.values():
            for err in errs:
                messages.error(request, err)
    return redirect('missed_task_detail', pk=pk)


@require_tenant
@require_POST
def task_done(request, pk):
    from ops.custom_tasks import complete_custom_confirm, definition_needs_completion_form
    from ops.task_appear import assert_occurrence_appeared

    org = _org(request)
    occurrence = get_object_or_404(
        TaskOccurrence.objects
        .select_related('organization_task__definition')
        .prefetch_related('organization_task__definition__checklist_items'),
        pk=pk,
        organization=org,
    )
    next_name = request.POST.get('next')
    if next_name not in {'today', 'tasks'}:
        next_name = 'today'
    definition = occurrence.organization_task.definition
    if definition.kind != TaskDefinition.Kind.CONFIRM:
        return HttpResponseForbidden()
    if occurrence.status == TaskOccurrence.Status.OPEN:
        try:
            assert_occurrence_appeared(occurrence)
            if definition_needs_completion_form(definition):
                complete_custom_confirm(
                    occurrence,
                    request.user,
                    timezone.now(),
                    note=request.POST.get('note') or '',
                    checked_item_ids=request.POST.getlist('checklist_item'),
                )
            else:
                complete_task(occurrence, request.user, timezone.now())
        except ValidationError as exc:
            for text in _validation_messages(exc):
                messages.error(request, text)
    if next_name == 'tasks':
        return redirect(reverse('tasks') + '?tab=active')
    return redirect(next_name)


@require_tenant
def task_detail(request, pk):
    """Stranica za confirm zadatke sa checklistom/napomenom — isti obrazac kao higijena."""
    from ops.custom_tasks import (
        complete_custom_confirm,
        definition_needs_completion_form,
        ensure_custom_checklist,
        reopen_custom_confirm,
        save_custom_confirm_progress,
    )

    org = _org(request)
    from_key = parse_back(request, default='tasks')
    occurrence = get_object_or_404(
        TaskOccurrence.objects
        .select_related('organization_task__definition', 'done_by')
        .prefetch_related(
            'organization_task__definition__checklist_items',
            'check_items',
        ),
        pk=pk,
        organization=org,
    )
    definition = occurrence.organization_task.definition
    if definition.kind != TaskDefinition.Kind.CONFIRM:
        raise Http404
    if not (
        definition_needs_completion_form(definition)
        or occurrence.status == TaskOccurrence.Status.DONE
    ):
        raise Http404

    from ops.task_appear import assert_occurrence_appeared, occurrence_has_appeared

    today = timezone.localdate()
    appeared = occurrence_has_appeared(occurrence)
    # H4: pre appear_at OPEN nije operativno dostupan (GET i POST).
    if occurrence.status == TaskOccurrence.Status.OPEN and not appeared:
        try:
            assert_occurrence_appeared(occurrence)
        except ValidationError as exc:
            for text in _validation_messages(exc):
                messages.error(request, text)
            return redirect(back_url(from_key, default='tasks'))

    can_reopen = (
        occurrence.status == TaskOccurrence.Status.DONE
        and occurrence.period_start <= today <= occurrence.period_end
        and appeared
    )
    readonly = occurrence.status == TaskOccurrence.Status.DONE
    history_url = reverse('tasks') + '?tab=done'

    if request.method == 'POST':
        from_key = parse_back(request, default=from_key)
        action = request.POST.get('action', 'save')
        try:
            if readonly and action != 'reopen':
                messages.info(request, 'Zadatak je završen. Možeš ga samo pregledati ili ponovo otvoriti.')
                return _redirect_detail('task_detail', occurrence.pk, from_key)

            if action == 'reopen' and readonly:
                if reopen_custom_confirm(occurrence, request.user, today=today):
                    messages.success(request, 'Zadatak je ponovo otvoren.')
                else:
                    messages.info(
                        request,
                        'Završen period se ne otvara ponovo. Ostaje kao zapis.',
                    )
                return _redirect_detail('task_detail', occurrence.pk, from_key)

            note = request.POST.get('note') or ''
            checked = request.POST.getlist('checklist_item')
            if action == 'complete':
                complete_custom_confirm(
                    occurrence,
                    request.user,
                    timezone.now(),
                    note=note,
                    checked_item_ids=checked,
                )
                messages.success(request, 'Zadatak je sačuvan i završen.')
                return redirect(back_url(from_key, default='tasks'))

            save_custom_confirm_progress(
                occurrence,
                request.user,
                note=note,
                checked_item_ids=checked,
            )
            messages.success(request, 'Izmene su sačuvane.')
            return _redirect_detail('task_detail', occurrence.pk, from_key)
        except ValidationError as exc:
            for text in _validation_messages(exc):
                messages.error(request, text)
            return _redirect_detail('task_detail', occurrence.pk, from_key)
        except PermissionDenied:
            return render(request, '403.html', status=403)

    if occurrence.status == TaskOccurrence.Status.OPEN:
        check_rows = ensure_custom_checklist(occurrence)
    else:
        check_rows = list(occurrence.check_items.all())
    checklist_items = [
        {'id': item.pk, 'label': item.label, 'is_done': item.is_done}
        for item in check_rows
    ]
    note = (occurrence.note or '').strip()
    checklist_total = len(checklist_items)
    checklist_done = sum(1 for item in checklist_items if item['is_done'])
    show_note = (
        definition.note_policy != TaskDefinition.NotePolicy.NONE
        or bool(note)
    )
    from ops.hygiene_periodic import is_hygiene_periodic_definition

    checklist_missing = (
        is_hygiene_periodic_definition(definition)
        and occurrence.status == TaskOccurrence.Status.OPEN
        and checklist_total == 0
    )
    return render(request, 'ops/task_detail.html', {
        'nav': 'tasks',
        'occurrence': occurrence,
        'definition': definition,
        'checklist_items': checklist_items,
        'checklist_total': checklist_total,
        'checklist_done': checklist_done,
        'checklist_missing': checklist_missing,
        'note': note,
        'show_note': show_note,
        'note_required': definition.note_policy == TaskDefinition.NotePolicy.REQUIRED,
        'readonly': readonly or checklist_missing,
        'can_complete': (
            not readonly
            and not checklist_missing
            and occurrence.status == TaskOccurrence.Status.OPEN
        ),
        'can_reopen': can_reopen,
        'history_url': history_url,
        'back_url': back_url(from_key, default='tasks'),
        'from_key': from_key,
        'settings_tasks_url': reverse('task_settings'),
    })


@require_tenant
@require_POST
def hygiene_periodic_done(request, pk):
    """H3: one-click uklonjen — preusmeri na checklist detail."""
    org = _org(request)
    occurrence = get_object_or_404(
        TaskOccurrence.objects.select_related('organization_task__definition'),
        pk=pk,
        organization=org,
    )
    try:
        complete_hygiene_periodic(org, request.user, occurrence)
        messages.success(request, 'Periodična higijenska kontrola je označena kao urađena.')
    except PermissionDenied:
        return render(request, '403.html', status=403)
    except ValidationError as exc:
        messages.error(
            request,
            '; '.join(exc.messages) if hasattr(exc, 'messages') else str(exc),
        )
        if occurrence.organization_task.definition.kind == TaskDefinition.Kind.CONFIRM:
            return _redirect_detail('task_detail', occurrence.pk, parse_back(request, default='tasks'))
    next_name = request.POST.get('next')
    if next_name not in {'today', 'tasks'}:
        next_name = 'tasks'
    if next_name == 'today':
        return redirect('today')
    return redirect(reverse('tasks') + '?tab=active')


@require_tenant
def alerts(request):
    org = _org(request)
    ensure_cold_spots(org)
    board = unified_alerts_board(org)
    tab = (request.GET.get('tab') or 'active').strip().lower()
    # Stari ?tab=manual → Aktivni (ručna odstupanja su u tri glavna taba).
    if tab == 'manual':
        return redirect(reverse('alerts') + '?tab=active')
    if tab not in ('active', 'needs', 'history'):
        tab = 'active'
    if tab == 'active':
        items = board['active']
    elif tab == 'needs':
        items = board['needs_handling']
    else:
        items = board['history']
    return render(request, 'ops/alerts.html', {
        'nav': 'alerts',
        'alerts_tab': tab,
        'alert_items': items,
        'manual_alerts': board['manual_alerts'],
        'manual_open_count': board['manual_open_count'],
        'episode_active': [c for c in board['active'] if c.get('kind') == 'episode'],
        'episode_needs_handling': [
            c for c in board['needs_handling'] if c.get('kind') == 'episode'
        ],
        'episode_history': [c for c in board['history'] if c.get('kind') == 'episode'],
        'episode_counts': board['counts'],
        'corrective_form': CorrectiveActionForm(),
    })


@require_tenant
def alarm_episode_detail(request, pk):
    org = _org(request)
    episode = get_alarm_episode(org, pk)
    # Kandidati i tuđe epizode → 404
    if episode is None or episode.triggered_at is None:
        raise Http404
    return render(
        request,
        'ops/alarm_episode_detail.html',
        _alarm_detail_context(request, org, episode),
    )


def episode_shows_chart(episode):
    return episode.type not in (
        episode.Type.OFFLINE,
        episode.Type.SENSOR_FAULT,
    )


def _alarm_detail_context(
    request,
    org,
    episode,
    reaction_form=None,
    admin_closure_form=None,
):
    chart = None
    if episode_shows_chart(episode):
        start = episode.started_at - timedelta(hours=1)
        end = (
            episode.administratively_closed_at
            or episode.recovered_at
            or timezone.now()
        ) + timedelta(hours=1)
        from ops.models import AlarmEpisode as _AE
        chart_sources = (
            ('manual',)
            if episode.source == _AE.Source.MANUAL
            else ('observation',)
        )
        chart = chart_payload_for_spot(
            org,
            episode.cold_spot,
            episode.parameter,
            period='24h',
            start=start,
            end=end,
            sources=chart_sources,
            episode=episode,
        )
    has_points = bool(chart and chart.get('has_points'))
    can_op = can_operate(request.user, org)
    can_cfg = can_configure(request.user, org)
    # OB-01 ostaje dostupan servisno / na /korektivne/, ali nije deo operaterskog
    # toka na detalju alarma (jedina ljudska akcija = jedna reakcija).
    detail = episode_detail(episode)
    return {
        'nav': 'alerts',
        'detail': detail,
        'episode': episode,
        'reaction_form': reaction_form or AlarmReactionForm(),
        'admin_closure_form': admin_closure_form or AlarmAdministrativeClosureForm(),
        'back_url': reverse('alerts'),
        'chart_json': json.dumps(chart) if has_points else '',
        'chart_empty': bool(chart) and not has_points,
        'chart_sources': (chart or {}).get('source_counts') or {},
        'history_url': reverse('temperature_spot_history', args=[episode.cold_spot_id]),
        'is_manual_episode': episode.source == episode.Source.MANUAL,
        'can_operate': can_op,
        'can_configure': can_cfg,
        'can_admin_close': (
            can_cfg
            and detail.get('is_administratively_closed') is False
            and episode.is_active_alarm
        ),
        'active_corrective': None,
        'linked_correctives': [],
        'can_create_corrective': False,
    }


@require_tenant
@require_POST
def alarm_episode_acknowledge(request, pk):
    org = _org(request)
    episode = get_alarm_episode(org, pk)
    if episode is None or episode.triggered_at is None:
        raise Http404
    try:
        acknowledge_alarm(org, request.user, episode)
        messages.success(request, 'Alarm je potvrđen.')
    except PermissionDenied:
        return render(request, '403.html', status=403)
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('alarm_episode_detail', pk=pk)


@require_tenant
@require_POST
def alarm_episode_create_corrective(request, pk):
    """POST-only: nacrt OB-01 iz alarmne epizode (idempotentno po aktivnoj meri)."""
    org = _org(request)
    if not can_operate(request.user, org):
        return render(request, '403.html', status=403)
    episode = get_alarm_episode(org, pk)
    if episode is None or episode.triggered_at is None:
        raise Http404
    from organizations.archiving import assert_organization_operational
    try:
        assert_organization_operational(org)
    except ValidationError as exc:
        for text in _validation_messages(exc):
            messages.error(request, text)
        return redirect('alarm_episode_detail', pk=pk)

    prior_ids = set(
        CorrectiveAction.objects.filter(
            organization=org,
            alarm_episode=episode,
        ).values_list('pk', flat=True)
    )
    existing = active_corrective_for_alarm_episode(org, episode)
    if existing is not None:
        messages.info(
            request,
            'Već postoji aktivna korektivna mera za ovaj alarm.',
        )
        return redirect('corrective_detail', pk=existing.pk)

    try:
        action = create_draft_from_alarm_episode(org, request.user, episode)
        if action.pk in prior_ids:
            messages.info(
                request,
                'Već postoji aktivna korektivna mera za ovaj alarm.',
            )
        else:
            messages.success(
                request,
                'Nacrt OB-01 je kreiran i povezan sa alarmom. '
                'Alarm ostaje nezavisan — OB-01 ga ne zatvara.',
            )
        return redirect('corrective_detail', pk=action.pk)
    except PermissionDenied:
        return render(request, '403.html', status=403)
    except ValidationError as exc:
        for text in _validation_messages(exc):
            messages.error(request, text)
        return redirect('alarm_episode_detail', pk=pk)


@require_tenant
@require_POST
def alarm_episode_react(request, pk):
    org = _org(request)
    episode = get_alarm_episode(org, pk)
    if episode is None or episode.triggered_at is None:
        raise Http404
    form = AlarmReactionForm(request.POST)
    if form.is_valid():
        try:
            record_alarm_reaction(org, request.user, episode, form.cleaned_data['note'])
            episode.refresh_from_db()
            if episode.recovered_at is not None:
                messages.success(
                    request,
                    'Reakcija je evidentirana. Alarm je rešen.',
                )
            else:
                messages.success(
                    request,
                    'Reakcija je evidentirana. Alarm se zatvara kad temperatura '
                    'dođe u granice.',
                )
            return redirect('alarm_episode_detail', pk=pk)
        except PermissionDenied:
            return render(request, '403.html', status=403)
        except ValidationError as exc:
            # Forma se ne prikazuje kad reakcija već postoji — grešku šaljemo flash-om.
            for text in _validation_messages(exc):
                messages.error(request, text)
            return redirect('alarm_episode_detail', pk=pk)
    return render(
        request,
        'ops/alarm_episode_detail.html',
        _alarm_detail_context(request, org, episode, reaction_form=form),
    )


@require_tenant
@require_POST
def alarm_episode_admin_close(request, pk):
    """POST + CSRF: administrativno zatvaranje (samo can_configure)."""
    org = _org(request)
    if not can_configure(request.user, org):
        return render(request, '403.html', status=403)
    episode = get_alarm_episode(org, pk)
    if episode is None or episode.triggered_at is None:
        raise Http404
    form = AlarmAdministrativeClosureForm(request.POST)
    if not form.is_valid():
        return render(
            request,
            'ops/alarm_episode_detail.html',
            _alarm_detail_context(request, org, episode, admin_closure_form=form),
        )
    try:
        administratively_close_alarm_episode(
            org,
            request.user,
            episode,
            reason=form.cleaned_data['reason'],
            food_disposition=form.cleaned_data['food_disposition'],
            actions_taken=form.cleaned_data['actions_taken'],
            deactivate_spot=form.cleaned_data.get('deactivate_spot') or False,
        )
        if form.cleaned_data.get('deactivate_spot'):
            messages.success(
                request,
                'Alarm je administrativno zatvoren i merna pozicija je deaktivirana. '
                'Ovo nije temperaturna normalizacija.',
            )
        else:
            messages.success(
                request,
                'Alarm je administrativno zatvoren. '
                'Ovo nije temperaturna normalizacija.',
            )
        return redirect('alarm_episode_detail', pk=pk)
    except PermissionDenied:
        return render(request, '403.html', status=403)
    except ValidationError as exc:
        if hasattr(exc, 'message_dict'):
            for field, msgs in exc.message_dict.items():
                form_field = {
                    'reason': 'reason',
                    'food_disposition': 'food_disposition',
                    'actions_taken': 'actions_taken',
                    'administrative_closure_reason': 'reason',
                    'administrative_food_disposition': 'food_disposition',
                    'administrative_actions_taken': 'actions_taken',
                }.get(field)
                if form_field and form_field in form.fields:
                    for msg in msgs:
                        form.add_error(form_field, msg)
                else:
                    for msg in msgs:
                        messages.error(request, msg)
        else:
            for text in _validation_messages(exc):
                messages.error(request, text)
        return render(
            request,
            'ops/alarm_episode_detail.html',
            _alarm_detail_context(request, org, episode, admin_closure_form=form),
        )


def _spot_history_url(pk, *, period='24h', parameter=MeasurementParameter.TEMPERATURE, open_form=False):
    url = (
        reverse('temperature_spot_history', args=[pk])
        + f'?period={period}&parameter={parameter}'
    )
    if open_form:
        url += '&unos=1'
    return url


@require_tenant
def temperature_spot_history(request, pk):
    org = _org(request)
    spot = get_object_or_404(ColdSpot, pk=pk, organization=org)
    period = request.GET.get('period') or '24h'
    if period not in ('24h', '7d', '30d'):
        period = '24h'
    parameter = request.GET.get('parameter') or MeasurementParameter.TEMPERATURE
    if parameter not in MeasurementParameter.values:
        parameter = MeasurementParameter.TEMPERATURE
    raw_from = (request.POST.get('from') or request.GET.get('from') or '').strip()
    from_key = parse_back(request, default='temperatures') if raw_from else None
    can_add_reading = (
        parameter == MeasurementParameter.TEMPERATURE
        and spot.is_active
    )
    form = None
    manual_form_open = False
    prefer_backup = (request.GET.get('rezerva') or '').strip() == '1'

    if request.method == 'POST':
        if not can_add_reading:
            return HttpResponseForbidden()
        form = SpotTemperatureReadingForm(request.POST)
        if form.is_valid():
            try:
                record_temperature(
                    org,
                    request.user,
                    spot,
                    form.cleaned_data['value_c'],
                    corrective_action=form.cleaned_data.get('corrective_action') or '',
                    manual_context=form.cleaned_data.get('manual_context') or '',
                )
                messages.success(request, 'Merenje je sačuvano.')
                # Povratak na dnevnu kontrolu / zadatke kad je korisnik došao odatle.
                if from_key in {'tasks', 'today'}:
                    return redirect(back_url(from_key))
                return redirect(_spot_history_url(spot.pk, period=period, parameter=parameter))
            except PermissionDenied:
                return HttpResponseForbidden()
            except ValidationError as exc:
                for text in _validation_messages(exc):
                    messages.error(request, text)
                manual_form_open = True
        else:
            manual_form_open = True
    elif can_add_reading:
        initial = {}
        if prefer_backup:
            initial['manual_context'] = TemperatureReading.ManualContext.SENSOR_OUTAGE
        form = (
            SpotTemperatureReadingForm(initial=initial)
            if initial
            else SpotTemperatureReadingForm()
        )
        manual_form_open = (request.GET.get('unos') or '').strip() == '1'

    # Ručni OB-10 samo za temperaturu; observation za IoT/sim
    sources = ('observation', 'manual') if parameter == MeasurementParameter.TEMPERATURE else ('observation',)
    try:
        chart = chart_payload_for_spot(
            org,
            spot,
            parameter,
            period=period,
            sources=sources,
        )
    except ValidationError as exc:
        messages.error(request, '; '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
        chart = None
    has_points = bool(chart and chart.get('has_points'))
    chart_point_count = (chart or {}).get('point_count', 0) if chart else 0
    board = temperature_board(org, parameter=parameter)
    # Board može vratiti temperaturu kad objekat nema vlažnost — ne mešaj °C u humidity view.
    spot_card = None
    if board.get('parameter') == parameter:
        spot_card = next((card for card in board['cards'] if card['id'] == spot.pk), None)
    has_any_readings = (
        TemperatureReading.objects.filter(organization=org, cold_spot=spot).exists()
        or AlarmObservation.objects.filter(
            organization=org,
            cold_spot=spot,
            parameter=parameter,
        ).exists()
    )
    return render(request, 'ops/temperature_spot_history.html', {
        'nav': 'temps',
        'spot': spot,
        'spot_card': spot_card,
        'period': period,
        'parameter': parameter,
        'parameter_label': (
            'Temperatura' if parameter == MeasurementParameter.TEMPERATURE else 'Relativna vlažnost'
        ),
        'unit': '°C' if parameter == MeasurementParameter.TEMPERATURE else '%RH',
        'chart_json': json.dumps(chart) if has_points else '',
        'chart_empty': chart is not None and not has_points,
        'chart_sources': (chart or {}).get('source_counts') or {},
        'chart_point_count': chart_point_count,
        'has_any_readings': has_any_readings,
        'back_url': back_url(from_key, default='temperatures') if from_key else reverse('temperatures'),
        'from_key': from_key or '',
        'form': form,
        'manual_form_open': manual_form_open,
        'can_add_reading': can_add_reading,
        'prefer_backup': prefer_backup,
        'show_humidity_tab': board.get('show_humidity_tab', False),
    })


def _redirect_detail(view_name, pk, from_key):
    return redirect(with_from(reverse(view_name, args=[pk]), from_key))


@require_tenant
def hygiene_list(request):
    org = _org(request)
    checks = []
    if org:
        checks = (
            HygieneCheck.objects
            .filter(organization=org)
            .prefetch_related('lines')[:40]
        )
    return render(request, 'ops/hygiene_list.html', {
        'nav': 'tasks',
        'checks': checks,
        'hygiene_today': _hygiene_for_today(org),
        'back_url': reverse('tasks'),
        'from_key': 'hygiene_list',
    })


@require_tenant
def hygiene_open_today(request):
    org = _org(request)
    from_key = parse_back(request, default='today')
    if not org:
        messages.error(request, 'Nalog nije vezan za objekat.')
        return redirect(back_url(from_key))

    work_date = timezone.localdate()
    check = HygieneCheck.objects.filter(
        organization=org,
        work_date=work_date,
    ).first()
    if not check:
        check = HygieneCheck.objects.create(
            organization=org,
            work_date=work_date,
            created_by=request.user,
        )
        seed_lines(check)
        messages.success(request, 'Kreirana je današnja ček lista higijene (OB-11).')
    return _redirect_detail('hygiene_detail', check.pk, from_key)


@require_tenant
def hygiene_detail(request, pk):
    org = _org(request)
    from_key = parse_back(request, default='hygiene_list')
    check = get_object_or_404(
        HygieneCheck.objects.prefetch_related('lines'),
        pk=pk,
        organization=org,
    )

    if request.method == 'POST':
        from_key = parse_back(request, default=from_key)
        action = request.POST.get('action', 'save')
        flags = hygiene_detail_flags(check)
        try:
            from organizations.archiving import assert_organization_operational

            with transaction.atomic():
                if action == 'reopen':
                    if not flags['can_reopen']:
                        raise ValidationError(
                            'Istorijska ili propuštena kontrola se ne može ponovo otvoriti.'
                        )
                    reopen_daily_hygiene(check)
                    messages.success(request, 'Ček lista je ponovo otvorena.')
                    return _redirect_detail('hygiene_detail', check.pk, from_key)

                if not flags['can_edit_lines']:
                    raise ValidationError(
                        'Zapis je zaključan za izmene (završen, propušten ili van perioda).'
                    )
                assert_organization_operational(org)

                check.note = (request.POST.get('note') or '').strip()
                now = timezone.now()
                for line in check.lines.all():
                    marked = request.POST.get(f'line_{line.pk}') == 'on'
                    if marked != line.is_done:
                        line.is_done = marked
                        line.done_at = now if marked else None
                        line.done_by = request.user if marked else None
                        line.save(update_fields=['is_done', 'done_at', 'done_by'])

                check.save(update_fields=['note', 'updated_at'])

                if action == 'complete':
                    if not flags['can_complete']:
                        raise ValidationError(
                            'Završavanje nije dozvoljeno van aktivnog perioda ili za MISSED.'
                        )
                    complete_daily_hygiene(check, request.user, now)
                    messages.success(request, 'Higijena za danas je sačuvana i završena.')
                    return redirect(back_url(from_key))

                messages.success(request, 'Izmene su sačuvane.')
                return _redirect_detail('hygiene_detail', check.pk, from_key)
        except ValidationError as exc:
            for msg in _validation_messages(exc):
                messages.error(request, msg)
            return _redirect_detail('hygiene_detail', check.pk, from_key)

    flags = hygiene_detail_flags(check)
    daily_lines, periodic_lines = split_lines(check)
    missed_url = None
    if flags['is_missed'] and flags['occurrence'] is not None:
        missed_url = reverse('missed_task_explain', args=[flags['occurrence'].pk])
    return render(request, 'ops/hygiene_detail.html', {
        'nav': 'tasks',
        'check': check,
        'daily_lines': daily_lines,
        'periodic_lines': periodic_lines,
        'readonly': flags['readonly'],
        'can_reopen': flags['can_reopen'],
        'can_complete': flags['can_complete'],
        'is_missed': flags['is_missed'],
        'period_active': flags['period_active'],
        'missed_url': missed_url,
        'back_url': back_url(from_key, default='hygiene_list'),
        'from_key': from_key,
        'history_url': reverse('hygiene_list'),
    })


@require_tenant
@require_POST
def hygiene_toggle(request, pk, line_id):
    """Brzi toggle jedne stavke (opciono za kasnije AJAX)."""
    org = _org(request)
    check = get_object_or_404(HygieneCheck, pk=pk, organization=org)
    flags = hygiene_detail_flags(check)
    if not flags['can_edit_lines']:
        return redirect('hygiene_detail', pk=check.pk)
    line = get_object_or_404(HygieneLine, pk=line_id, record=check)
    line.is_done = not line.is_done
    line.done_at = timezone.now() if line.is_done else None
    line.done_by = request.user if line.is_done else None
    line.save(update_fields=['is_done', 'done_at', 'done_by'])
    return redirect('hygiene_detail', pk=check.pk)


def _validation_messages(exc):
    if hasattr(exc, 'messages'):
        return [str(item) for item in exc.messages]
    return [str(exc)]


def _line_form(data=None, *, line=None, prefix=None):
    initial = None
    if line is not None:
        initial = {
            'raw_material': line.raw_material,
            'manufacturer': line.manufacturer,
            'lot_number': line.lot_number,
            'quantity': line.quantity,
            'visual_check': line.visual_check,
            'product_safety': line.product_safety,
            'note': line.note,
        }
    return GoodsReceiptLineForm(data, initial=initial, prefix=prefix)


def _receiving_session_url(receipt_pk, *, next_name='tasks', from_key=None):
    if next_name == 'list':
        url = reverse('receiving_list') + f'?tab=open&receiving={receipt_pk}'
    else:
        url = reverse('tasks') + f'?tab=active&receiving={receipt_pk}'
    if from_key:
        return with_from(url, from_key)
    return url


def _receiving_session_done_url(next_name='tasks'):
    if next_name == 'list':
        return reverse('receiving_list') + '?tab=history'
    return reverse('tasks') + '?tab=active'


def _receiving_session_dismiss_url(next_name='tasks'):
    if next_name == 'list':
        return reverse('receiving_list') + '?tab=open'
    return reverse('tasks') + '?tab=active'


def _receiving_session_context(org, request, *, line_form=None):
    raw = (request.GET.get('receiving') or request.POST.get('receipt_id') or '').strip()
    next_name = request.POST.get('next') or request.GET.get('next') or 'tasks'
    if next_name not in {'tasks', 'list', 'today'}:
        next_name = 'tasks'
    session_next = 'list' if next_name == 'list' else 'tasks'
    if not raw or org is None:
        return {
            'receiving_session': None,
            'receiving_session_lines': [],
            'receiving_session_form': line_form or _line_form(),
            'receiving_session_cancel_form': ReceivingCancelForm(require_reason=False),
            'receiving_session_open': bool(line_form and line_form.errors),
            'receiving_session_next': session_next,
            'receiving_session_dismiss_url': _receiving_session_dismiss_url(session_next),
        }
    try:
        receipt_pk = int(raw)
    except (TypeError, ValueError):
        receipt_pk = None
    receipt = None
    if receipt_pk:
        receipt = (
            GoodsReceipt.objects
            .filter(pk=receipt_pk, organization=org, status=GoodsReceipt.Status.OPEN)
            .prefetch_related('lines')
            .first()
        )
    session_lines = list(receipt.lines.all()) if receipt else []
    return {
        'receiving_session': receipt,
        'receiving_session_lines': session_lines,
        'receiving_session_form': line_form or _line_form(),
        'receiving_session_cancel_form': ReceivingCancelForm(
            require_reason=bool(session_lines),
        ),
        'receiving_session_open': receipt is not None or bool(line_form and line_form.errors),
        'receiving_session_next': session_next,
        'receiving_session_dismiss_url': _receiving_session_dismiss_url(session_next),
    }


@require_tenant
@require_POST
def receiving_create(request):
    org = _org(request)
    from_key = parse_back(request, default='today')
    next_name = request.POST.get('next') or 'tasks'
    try:
        receipt = create_goods_receipt(org, request.user)
    except PermissionDenied:
        return HttpResponseForbidden()
    except ValidationError as exc:
        for text in _validation_messages(exc):
            messages.error(request, text)
        if next_name == 'list':
            return redirect(reverse('receiving_list') + '?tab=open')
        if next_name == 'tasks':
            return redirect(reverse('tasks') + '?tab=active')
        return redirect(back_url(from_key))
    messages.success(request, 'Dodaj namirnice u prijem.')
    return redirect(_receiving_session_url(receipt.pk, next_name=next_name, from_key=from_key))


@require_tenant
def receiving_list(request):
    org = _org(request)
    tab = request.GET.get('tab', 'open')
    if tab not in {'open', 'history'}:
        tab = 'open'
    receipts = []
    open_count = 0
    history_count = 0
    if org:
        base = (
            GoodsReceipt.objects
            .filter(organization=org)
            .select_related('created_by', 'completed_by', 'cancelled_by')
            .annotate(line_count=Count('lines'))
        )
        open_count = base.filter(status=GoodsReceipt.Status.OPEN).count()
        history_count = base.exclude(status=GoodsReceipt.Status.OPEN).count()
        if tab == 'open':
            rows = base.filter(status=GoodsReceipt.Status.OPEN).order_by('-received_on', '-id')[:40]
        else:
            rows = base.exclude(status=GoodsReceipt.Status.OPEN).order_by('-received_on', '-id')[:40]
        for item in rows:
            item.result = item.control_result() if item.status == GoodsReceipt.Status.DONE else None
            receipts.append(item)
    from_key = 'receiving_open' if tab == 'open' else 'receiving_list'
    context = {
        'nav': 'tasks',
        'receipts': receipts,
        'receiving_tab': tab,
        'receiving_counts': {
            'open': open_count,
            'history': history_count,
        },
        'receiving_available': active_receiving_task(org) is not None if org else False,
        'back_url': reverse('tasks'),
        'from_key': from_key,
    }
    context.update(_receiving_session_context(org, request))
    return render(request, 'ops/receiving_list.html', context)


@require_tenant
def receiving_open(request):
    url = reverse('receiving_list') + '?tab=open'
    return_key = parse_back(request, default='today')
    if return_key and return_key != 'receiving_open':
        url = with_from(url, return_key)
    return redirect(url)


@require_tenant
def receiving_detail(request, pk):
    org = _org(request)
    from_key = parse_back(request, default='receiving_list')
    receipt = get_object_or_404(
        GoodsReceipt.objects.select_related(
            'organization',
            'created_by',
            'completed_by',
            'cancelled_by',
            'verified_by',
            'task_occurrence',
        ).prefetch_related('lines'),
        pk=pk,
        organization=org,
    )
    readonly = receipt.status != GoodsReceipt.Status.OPEN
    line_form = _line_form()
    line_forms = {}
    verify_form = ReceivingVerifyForm()
    has_lines = receipt.lines.exists()
    cancel_form = ReceivingCancelForm(require_reason=has_lines)

    if request.method == 'POST':
        from_key = parse_back(request, default=from_key)
        action = request.POST.get('action')
        if receipt.status == GoodsReceipt.Status.CANCELLED:
            messages.info(request, 'Prijem je otkazan. Možeš ga samo pregledati.')
            return _redirect_detail('receiving_detail', receipt.pk, from_key)
        if (
            receipt.status == GoodsReceipt.Status.DONE
            and action not in {'complete', 'verify'}
        ):
            messages.info(request, 'Prijem je završen. Možeš ga samo pregledati.')
            return _redirect_detail('receiving_detail', receipt.pk, from_key)

        try:
            if action == 'add_line':
                line_form = _line_form(request.POST)
                session_mode = request.POST.get('session') == '1'
                next_name = request.POST.get('next') or 'tasks'
                if line_form.is_valid():
                    add_goods_receipt_line(org, request.user, receipt, **line_form.cleaned_data)
                    messages.success(request, 'Namirnica je dodata.')
                    if session_mode:
                        return redirect(_receiving_session_url(
                            receipt.pk,
                            next_name=next_name,
                            from_key=from_key,
                        ))
                    return _redirect_detail('receiving_detail', receipt.pk, from_key)
                if session_mode:
                    for messages_list in line_form.errors.values():
                        for text in messages_list:
                            messages.error(request, text)
                    return redirect(_receiving_session_url(
                        receipt.pk,
                        next_name=next_name,
                        from_key=from_key,
                    ))
            elif action == 'update_line':
                line = get_object_or_404(
                    GoodsReceiptLine,
                    pk=request.POST.get('line_id'),
                    goods_receipt=receipt,
                )
                prefix = f'l{line.pk}'
                form = _line_form(request.POST, line=line, prefix=prefix)
                if form.is_valid():
                    update_goods_receipt_line(org, request.user, line, **form.cleaned_data)
                    messages.success(request, 'Stavka je sačuvana.')
                    return _redirect_detail('receiving_detail', receipt.pk, from_key)
                line_forms[line.pk] = form
            elif action == 'delete_line':
                line = get_object_or_404(
                    GoodsReceiptLine,
                    pk=request.POST.get('line_id'),
                    goods_receipt=receipt,
                )
                delete_goods_receipt_line(org, request.user, line)
                messages.success(request, 'Stavka je obrisana.')
                return _redirect_detail('receiving_detail', receipt.pk, from_key)
            elif action == 'complete':
                session_mode = request.POST.get('session') == '1'
                next_name = request.POST.get('next') or 'tasks'
                completed = complete_goods_receipt(org, request.user, receipt)
                result = completed.control_result()
                if result == TaskOccurrence.Result.FAILED:
                    messages.success(
                        request,
                        'Prijem je završen. Rezultat kontrole: neispravno '
                        '(zadatak je izvršen).',
                    )
                else:
                    messages.success(request, 'Prijem je završen.')
                if session_mode:
                    return redirect(_receiving_session_done_url(next_name))
                return _redirect_detail('receiving_detail', completed.pk, from_key)
            elif action == 'cancel':
                session_mode = request.POST.get('session') == '1'
                next_name = request.POST.get('next') or 'tasks'
                cancel_form = ReceivingCancelForm(
                    request.POST,
                    require_reason=receipt.lines.exists(),
                )
                if cancel_form.is_valid():
                    outcome, _receipt = discard_open_goods_receipt(
                        org,
                        request.user,
                        receipt,
                        reason=cancel_form.cleaned_data.get('cancellation_reason') or '',
                    )
                    if outcome == 'deleted':
                        messages.success(request, 'Prazan prijem je obrisan.')
                    else:
                        messages.success(request, 'Prijem je otkazan.')
                    if session_mode:
                        return redirect(_receiving_session_dismiss_url(next_name))
                    return redirect(back_url(from_key))
                if session_mode:
                    for messages_list in cancel_form.errors.values():
                        for text in messages_list:
                            messages.error(request, text)
                    return redirect(_receiving_session_url(
                        receipt.pk,
                        next_name=next_name,
                        from_key=from_key,
                    ))
            elif action == 'verify':
                verify_form = ReceivingVerifyForm(request.POST)
                if verify_form.is_valid():
                    verify_goods_receipt(
                        org,
                        request.user,
                        receipt,
                        verifier_role=verify_form.cleaned_data['verifier_role'],
                    )
                    messages.success(request, 'Prijem je verifikovan.')
                    return redirect(back_url(from_key, default='receiving_list'))
            else:
                return HttpResponseNotAllowed(['POST'])
        except PermissionDenied:
            return HttpResponseForbidden()
        except ValidationError as exc:
            for text in _validation_messages(exc):
                messages.error(request, text)
            if request.POST.get('session') == '1':
                next_name = request.POST.get('next') or 'tasks'
                return redirect(_receiving_session_url(
                    receipt.pk,
                    next_name=next_name,
                    from_key=from_key,
                ))
            return _redirect_detail('receiving_detail', receipt.pk, from_key)

    lines = []
    for item in receipt.lines.all():
        form = line_forms.get(item.pk) or _line_form(line=item, prefix=f'l{item.pk}')
        item.form = form
        item.edit_modal_id = f'edit-line-{item.pk}'
        lines.append(item)

    receipt.refresh_from_db()
    control_result = (
        receipt.control_result() if receipt.status == GoodsReceipt.Status.DONE else None
    )
    can_verify = (
        receipt.status == GoodsReceipt.Status.DONE
        and not receipt._verification_complete()
        and can_configure(request.user, org)
        and receipt.completed_by_id != request.user.pk
    )
    can_op = can_operate(request.user, org)
    active_ob01 = None
    linked_ob01 = []
    if receipt.status == GoodsReceipt.Status.DONE:
        active_ob01 = active_corrective_for_goods_receipt(org, receipt)
        linked_ob01 = corrective_actions_for_goods_receipt(org, receipt)
    can_create_corrective = (
        can_op
        and control_result == TaskOccurrence.Result.FAILED
        and active_ob01 is None
    )
    return render(request, 'ops/receiving_detail.html', {
        'nav': 'tasks',
        'receipt': receipt,
        'lines': lines,
        'line_form': line_form,
        'readonly': receipt.status != GoodsReceipt.Status.OPEN,
        'control_result': control_result,
        'can_verify': can_verify,
        'verify_form': verify_form,
        'cancel_form': cancel_form,
        'active_corrective': active_ob01,
        'linked_correctives': linked_ob01,
        'can_create_corrective': can_create_corrective,
        'can_operate': can_op,
        'back_url': back_url(from_key, default='receiving_list'),
        'from_key': from_key,
        'history_url': reverse('receiving_list') + '?tab=history',
    })


@require_tenant
@require_POST
def receiving_create_corrective(request, pk):
    """POST-only: nacrt OB-01 iz neispravnog OB-15 prijema."""
    org = _org(request)
    if not can_operate(request.user, org):
        return render(request, '403.html', status=403)
    receipt = get_object_or_404(
        GoodsReceipt.objects.prefetch_related('lines'),
        pk=pk,
        organization=org,
    )
    from_key = parse_back(request, default='receiving_list')
    from organizations.archiving import assert_organization_operational
    try:
        assert_organization_operational(org)
    except ValidationError as exc:
        for text in _validation_messages(exc):
            messages.error(request, text)
        return _redirect_detail('receiving_detail', receipt.pk, from_key)

    prior_ids = set(
        CorrectiveAction.objects.filter(
            organization=org,
            goods_receipt=receipt,
        ).values_list('pk', flat=True)
    )
    existing = active_corrective_for_goods_receipt(org, receipt)
    if existing is not None:
        messages.info(
            request,
            'Već postoji aktivna korektivna mera za ovaj prijem.',
        )
        return redirect('corrective_detail', pk=existing.pk)

    try:
        action = create_draft_from_goods_receipt(org, request.user, receipt)
        if action.pk in prior_ids:
            messages.info(
                request,
                'Već postoji aktivna korektivna mera za ovaj prijem.',
            )
        else:
            messages.success(
                request,
                'Nacrt OB-01 je kreiran i povezan sa prijemom. '
                'Rezultat prijema ostaje nezavisan.',
            )
        return redirect('corrective_detail', pk=action.pk)
    except PermissionDenied:
        return render(request, '403.html', status=403)
    except ValidationError as exc:
        for text in _validation_messages(exc):
            messages.error(request, text)
        return _redirect_detail('receiving_detail', receipt.pk, from_key)


HISTORY_PAGE_SIZE = 20


def _corrective_list_url(tab='open', page=None):
    url = reverse('corrective_list') + f'?tab={tab}'
    if page and int(page) > 1:
        url += f'&page={page}'
    return url


def _draft_initial(action):
    initial = {
        'nonconformity_description': action.nonconformity_description,
        'food_impact_assessment': action.food_impact_assessment,
        'immediate_actions': action.immediate_actions,
        'planned_action': action.planned_action,
        'responsible_user': action.responsible_user_id,
    }
    if action.due_at:
        initial['due_at'] = timezone.localtime(action.due_at)
    return initial


def _open_initial(action):
    initial = {
        'food_impact_assessment': action.food_impact_assessment,
        'planned_action': action.planned_action,
        'immediate_actions': action.immediate_actions,
        'responsible_user': action.responsible_user_id,
    }
    if action.due_at:
        initial['due_at'] = timezone.localtime(action.due_at)
    return initial


def _source_label(action):
    return action.get_source_type_display()


@require_tenant
def corrective_list(request):
    org = _org(request)
    tab = (request.GET.get('tab') or 'open').strip().lower()
    if tab not in ('open', 'executed', 'closed'):
        tab = 'open'
    counts = corrective_action_counts(org)
    qs = corrective_action_queryset(org, tab)
    page_obj = None
    if tab == 'closed':
        page_obj = Paginator(qs, HISTORY_PAGE_SIZE).get_page(request.GET.get('page') or 1)
        rows = page_obj.object_list
    else:
        rows = list(qs)
    return render(request, 'ops/corrective_list.html', {
        'nav': 'today',
        'corrective_tab': tab,
        'corrective_counts': counts,
        'corrective_rows': rows,
        'page_obj': page_obj,
        'can_operate': can_operate(request.user, org),
        'back_url': reverse('today'),
    })


@require_tenant
def corrective_create(request):
    org = _org(request)
    if not can_operate(request.user, org):
        return render(request, '403.html', status=403)
    form = CorrectiveDraftForm(organization=org)
    if request.method == 'POST':
        form = CorrectiveDraftForm(request.POST, organization=org)
        if form.is_valid():
            try:
                action = create_draft_manual(
                    org,
                    request.user,
                    nonconformity_description=form.cleaned_data['nonconformity_description'],
                    food_impact_assessment=form.cleaned_data.get('food_impact_assessment') or '',
                    immediate_actions=form.cleaned_data.get('immediate_actions') or '',
                    planned_action=form.cleaned_data.get('planned_action') or '',
                    responsible_user=form.cleaned_data.get('responsible_user'),
                    due_at=form.cleaned_data.get('due_at'),
                )
                messages.success(request, 'Nacrt korektivne mere je sačuvan.')
                return redirect('corrective_detail', pk=action.pk)
            except PermissionDenied:
                return render(request, '403.html', status=403)
            except ValidationError as exc:
                if hasattr(exc, 'message_dict'):
                    for field, errs in exc.message_dict.items():
                        if field in form.fields:
                            form.add_error(field, errs)
                        else:
                            for err in errs:
                                messages.error(request, err)
                else:
                    for text in _validation_messages(exc):
                        messages.error(request, text)
    return render(request, 'ops/corrective_create.html', {
        'nav': 'today',
        'form': form,
        'back_url': reverse('corrective_list'),
    })


def _corrective_detail_context(request, org, action, *, draft_form=None, open_form=None,
                               execute_form=None, verify_form=None):
    user = request.user
    can_op = can_operate(user, org)
    can_cfg = can_configure(user, org)
    show_edit = can_op and action.status == CorrectiveAction.Status.DRAFT
    show_open = can_op and action.status == CorrectiveAction.Status.DRAFT
    show_execute = can_op and action.status == CorrectiveAction.Status.OPEN
    show_verify = (
        can_cfg
        and action.status == CorrectiveAction.Status.EXECUTED
        and action.executed_by_id != user.pk
    )
    if draft_form is None and show_edit:
        draft_form = CorrectiveDraftForm(
            organization=org, initial=_draft_initial(action),
        )
    if open_form is None and show_open:
        open_form = CorrectiveOpenForm(
            organization=org, initial=_open_initial(action),
        )
    if execute_form is None and show_execute:
        execute_form = CorrectiveExecuteForm()
    if verify_form is None and show_verify:
        verify_form = CorrectiveVerifyForm()
    events = list(
        CorrectiveActionEvent.objects.filter(corrective_action=action)
        .select_related('actor')
        .order_by('at', 'pk')
    )
    source_episode = None
    if (
        action.source_type == CorrectiveAction.SourceType.ALARM_EPISODE
        and action.alarm_episode_id
        and action.alarm_episode is not None
        and action.alarm_episode.triggered_at is not None
    ):
        source_episode = action.alarm_episode
    source_receipt = None
    if (
        action.source_type == CorrectiveAction.SourceType.GOODS_RECEIPT
        and action.goods_receipt_id
        and action.goods_receipt is not None
    ):
        source_receipt = action.goods_receipt
    return {
        'nav': 'today',
        'action': action,
        'events': events,
        'source_label': _source_label(action),
        'source_episode': source_episode,
        'source_receipt': source_receipt,
        'draft_form': draft_form,
        'open_form': open_form,
        'execute_form': execute_form,
        'verify_form': verify_form,
        'show_edit': show_edit,
        'show_open': show_open,
        'show_execute': show_execute,
        'show_verify': show_verify,
        'back_url': reverse('corrective_list'),
    }


@require_tenant
def corrective_detail(request, pk):
    org = _org(request)
    action = get_corrective_action(org, pk)
    if action is None:
        raise Http404
    return render(
        request,
        'ops/corrective_detail.html',
        _corrective_detail_context(request, org, action),
    )


@require_tenant
@require_POST
def corrective_update_draft(request, pk):
    org = _org(request)
    action = get_corrective_action(org, pk)
    if action is None:
        raise Http404
    form = CorrectiveDraftForm(request.POST, organization=org)
    if form.is_valid():
        try:
            update_corrective_action_draft(
                org,
                request.user,
                action,
                nonconformity_description=form.cleaned_data['nonconformity_description'],
                food_impact_assessment=form.cleaned_data.get('food_impact_assessment') or '',
                immediate_actions=form.cleaned_data.get('immediate_actions') or '',
                planned_action=form.cleaned_data.get('planned_action') or '',
                responsible_user=form.cleaned_data.get('responsible_user'),
                due_at=form.cleaned_data.get('due_at'),
                clear_responsible=form.cleaned_data.get('responsible_user') is None,
                clear_due_at=form.cleaned_data.get('due_at') is None,
            )
            messages.success(request, 'Nacrt je ažuriran.')
            return redirect('corrective_detail', pk=pk)
        except PermissionDenied:
            return render(request, '403.html', status=403)
        except ValidationError as exc:
            if hasattr(exc, 'message_dict'):
                for field, errs in exc.message_dict.items():
                    if field in form.fields:
                        form.add_error(field, errs)
                    else:
                        for err in errs:
                            messages.error(request, err)
            else:
                for text in _validation_messages(exc):
                    messages.error(request, text)
    action = get_corrective_action(org, pk)
    return render(
        request,
        'ops/corrective_detail.html',
        _corrective_detail_context(request, org, action, draft_form=form),
    )


@require_tenant
@require_POST
def corrective_open(request, pk):
    org = _org(request)
    action = get_corrective_action(org, pk)
    if action is None:
        raise Http404
    form = CorrectiveOpenForm(request.POST, organization=org)
    if form.is_valid():
        try:
            open_corrective_action(
                org,
                request.user,
                action,
                food_impact_assessment=form.cleaned_data['food_impact_assessment'],
                planned_action=form.cleaned_data['planned_action'],
                responsible_user=form.cleaned_data['responsible_user'],
                due_at=form.cleaned_data['due_at'],
                immediate_actions=form.cleaned_data.get('immediate_actions') or '',
            )
            messages.success(request, 'Korektivna mera je otvorena.')
            return redirect('corrective_detail', pk=pk)
        except PermissionDenied:
            return render(request, '403.html', status=403)
        except ValidationError as exc:
            if hasattr(exc, 'message_dict'):
                for field, errs in exc.message_dict.items():
                    if field in form.fields:
                        form.add_error(field, errs)
                    else:
                        for err in errs:
                            messages.error(request, err)
            else:
                for text in _validation_messages(exc):
                    messages.error(request, text)
    action = get_corrective_action(org, pk)
    return render(
        request,
        'ops/corrective_detail.html',
        _corrective_detail_context(request, org, action, open_form=form),
    )


@require_tenant
@require_POST
def corrective_execute(request, pk):
    org = _org(request)
    action = get_corrective_action(org, pk)
    if action is None:
        raise Http404
    form = CorrectiveExecuteForm(request.POST)
    if form.is_valid():
        try:
            execute_corrective_action(
                org,
                request.user,
                action,
                execution_note=form.cleaned_data['execution_note'],
            )
            messages.success(request, 'Izvršenje je evidentirano.')
            return redirect('corrective_detail', pk=pk)
        except PermissionDenied:
            return render(request, '403.html', status=403)
        except ValidationError as exc:
            if hasattr(exc, 'message_dict') and 'execution_note' in exc.message_dict:
                form.add_error('execution_note', exc.message_dict['execution_note'])
            else:
                for text in _validation_messages(exc):
                    messages.error(request, text)
    action = get_corrective_action(org, pk)
    return render(
        request,
        'ops/corrective_detail.html',
        _corrective_detail_context(request, org, action, execute_form=form),
    )


@require_tenant
@require_POST
def corrective_verify(request, pk):
    org = _org(request)
    action = get_corrective_action(org, pk)
    if action is None:
        raise Http404
    outcome = (request.POST.get('outcome') or '').strip().lower()
    form = CorrectiveVerifyForm(request.POST)
    if outcome not in ('passed', 'failed'):
        messages.error(request, 'Izaberi ishod verifikacije.')
        return redirect('corrective_detail', pk=pk)
    if form.is_valid():
        try:
            verify_corrective_action(
                org,
                request.user,
                action,
                passed=(outcome == 'passed'),
                note=form.cleaned_data['note'],
            )
            if outcome == 'passed':
                messages.success(request, 'Verifikacija je uspešna. Nalog je zatvoren.')
                return redirect(_corrective_list_url('closed'))
            messages.warning(request, 'Verifikacija nije uspela. Nalog je ponovo otvoren.')
            return redirect('corrective_detail', pk=pk)
        except PermissionDenied:
            return render(request, '403.html', status=403)
        except ValidationError as exc:
            if hasattr(exc, 'message_dict') and 'verification_note' in exc.message_dict:
                form.add_error('note', exc.message_dict['verification_note'])
            elif hasattr(exc, 'message_dict') and 'note' in exc.message_dict:
                form.add_error('note', exc.message_dict['note'])
            else:
                for text in _validation_messages(exc):
                    messages.error(request, text)
    action = get_corrective_action(org, pk)
    return render(
        request,
        'ops/corrective_detail.html',
        _corrective_detail_context(request, org, action, verify_form=form),
    )
