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
    alarm_episode_board,
    episode_detail,
    get_alarm_episode,
    record_alarm_reaction,
)
from .corrective_actions import (
    corrective_action_counts,
    corrective_action_queryset,
    create_draft_manual,
    execute_corrective_action,
    get_corrective_action,
    open_corrective_action,
    update_corrective_action_draft,
    verify_corrective_action,
)
from .measurement_series import chart_payload_for_spot
from .forms import (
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
    TemperatureReadingForm,
)
from .missed_tasks import (
    explain_missed_task,
    get_missed_handling,
    handling_status_label,
    review_missed_task,
)
from .hygiene import seed_lines, split_lines
from .models import (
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
    create_goods_receipt,
    delete_goods_receipt_line,
    update_goods_receipt_line,
    verify_goods_receipt,
)
from .nav import back_url, parse_back, with_from
from .hygiene_periodic import complete_hygiene_periodic
from .task_board import (
    close_hygiene_task,
    complete_task,
    load_task_board,
    load_tasks_screen,
    sync_hygiene_reopen,
)
from .temperature_board import temperature_board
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


def _today_attention(org, open_alerts_list, sensors):
    """Sažetak za sekciju „Potrebna pažnja“.

    Nedostajuće merenje nije alarm: ostaje u statusu temperatura kao
    nepotvrđeno stanje. Tip epizode (prekoračenje, kvar, nedostajuće
    očitavanje) dolazi iz postojećeg modela.
    """
    episodes = alarm_episode_board(org)
    ep_counts = episodes['counts']
    critical = [a for a in open_alerts_list if a.get('level') == 'critical']
    alert_sensors = [s for s in sensors if s.get('status') == 'alert']

    items = []
    if ep_counts.get('active'):
        first = episodes['active'][0] if episodes['active'] else None
        if first:
            title = first.get('type_label') or first.get('tech_status') or 'Aktivni alarm'
            parts = []
            spot = (first.get('spot_name') or '').strip()
            if spot:
                parts.append(spot)
            if first.get('show_values') and first.get('last_value') is not None:
                unit = (first.get('unit') or '').strip()
                value = f'{first["last_value"]} {unit}'.strip()
                if value:
                    parts.append(value)
            detail = ' · '.join(parts)
            episode_type = first.get('type') or ''
        else:
            title = 'Aktivni alarm'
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
                attention_title = 'Reakcija evidentirana · čeka proveru'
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
        items.append({
            'tone': 'warn',
            'title': 'Čeka obradu',
            'detail': f'{ep_counts["needs_handling"]} oporavljenih epizoda bez reakcije',
            'count': ep_counts['needs_handling'],
            'kind': 'needs',
            'episode_type': '',
        })

    if not items:
        return None
    primary = items[0]
    extra = sum(i['count'] for i in items[1:]) + max(0, primary['count'] - 1)
    kind = primary.get('kind')
    if kind in {'reading', 'sensor'}:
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


def _today_temp_status(sensors, measured, total):
    """Status temperaturnih kontrola za sažeti prikaz.

    „U redu“ samo kada su sve pozicije danas izmerene i u granicama.
    Nedostajuće merenje ostaje nepotvrđen status, ne lažno pozitivno.
    """
    if total == 0:
        return {
            'tone': '',
            'label': 'Nema pozicija',
            'value': '—',
            'summary': 'Nema mernih tačaka za ovaj objekat.',
            'problem': None,
            'show_measured': False,
        }
    alerts = [s for s in sensors if s.get('status') == 'alert']
    missing = [s for s in sensors if s.get('status') == 'missing']
    if alerts:
        s = alerts[0]
        return {
            'tone': 'bad',
            'label': 'Van granice',
            'value': str(len(alerts)),
            'summary': (
                f'{s["vitrine"]} · {s["label"]}: {s["temp"]}{s["unit"]} '
                f'(granica {s["min_c"]}–{s["max_c"]} °C)'
            ),
            'problem': s,
            'show_measured': True,
        }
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
        }
    return {
        'tone': 'ok',
        'label': 'U redu',
        'value': f'{measured}/{total}',
        'summary': 'Sve merne pozicije su danas u granicama.',
        'problem': None,
        'show_measured': False,
    }


def _compact_temp_summary(temp_status, attention):
    """Kad pažnja već imenuje temperaturni problem, kartica ostaje kratak sažetak."""
    if temp_status.get('tone') != 'bad' or not attention:
        return temp_status
    primary = attention.get('primary') or {}
    covers = primary.get('kind') in {'reading', 'sensor'} or (
        primary.get('kind') == 'episode'
        and primary.get('episode_type') in _TEMP_EPISODE_TYPES
    )
    if not covers:
        return temp_status
    try:
        count = int(temp_status['value'])
    except (TypeError, ValueError):
        return temp_status
    return {
        **temp_status,
        'summary': f'{_pozicije(count)} van granice.',
        'show_measured': True,
    }


@require_tenant
def today(request):
    org = _org(request)
    ensure_cold_spots(org)
    sensors = sensor_cards(org)
    alerts = [a for a in open_alerts(org) if a['open']]
    board = load_task_board(org, from_key='today')
    measured, total = measured_today_count(org)
    counts = board['counts']
    duties_count = counts['todo'] + counts['in_progress']
    next_task = board['hygiene_continue'] or (
        board['for_today'][0] if board['for_today'] else None
    )
    more_duties = max(0, duties_count - (1 if next_task else 0))
    attention = _today_attention(org, alerts, sensors)
    temp_status = _compact_temp_summary(
        _today_temp_status(sensors, measured, total),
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
        'missed_count': counts['missed'],
        'alert_count': len(alerts),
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
    })


@require_tenant
def temperatures(request):
    org = _org(request)
    ensure_cold_spots(org)
    limits = _alarm_kwargs(org)
    max_c = limits.get('max_c', 8.0)
    min_c = limits.get('min_c', 2.0)
    manual_form_open = False
    spot_raw = (request.GET.get('spot') or '').strip()

    if request.method == 'POST':
        form = TemperatureReadingForm(request.POST, organization=org)
        if form.is_valid():
            try:
                record_temperature(
                    org,
                    request.user,
                    form.cleaned_data['cold_spot'],
                    form.cleaned_data['value_c'],
                    corrective_action=form.cleaned_data.get('corrective_action') or '',
                    manual_context=form.cleaned_data.get('manual_context') or '',
                )
                messages.success(request, 'Merenje je sačuvano.')
                return redirect('temperatures')
            except PermissionDenied:
                return HttpResponseForbidden()
            except ValidationError as exc:
                for text in _validation_messages(exc):
                    messages.error(request, text)
                manual_form_open = True
        else:
            manual_form_open = True
    else:
        initial = {}
        if spot_raw.isdigit():
            spot = ColdSpot.objects.filter(
                pk=int(spot_raw),
                organization=org,
                is_active=True,
            ).first()
            if spot is not None:
                initial['cold_spot'] = spot.pk
                manual_form_open = True
        form = TemperatureReadingForm(organization=org, initial=initial)

    param = (request.GET.get('parameter') or 'temperature').strip().lower()
    board = temperature_board(org, parameter=param)
    measured, total = measured_today_count(org)
    return render(request, 'ops/temperatures.html', {
        'nav': 'temps',
        'board': board,
        'temp_cards': board['cards'],
        'temp_summary': board['summary'],
        'temp_counts': board['counts'],
        'show_humidity_tab': board['show_humidity_tab'],
        'temp_parameter': board['parameter'],
        'out_of_range_count': board['out_of_range_count'],
        'max_c': max_c,
        'min_c': min_c,
        'form': form,
        'measured_today': measured,
        'spots_total': total,
        'manual_form_open': manual_form_open,
    })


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
                'Reakcija je sačuvana. Unesi novo merenje da potvrdiš da je temperatura ponovo u granicama.',
            )
        except PermissionDenied:
            return HttpResponseForbidden()
        except ValidationError as exc:
            for text in _validation_messages(exc):
                messages.error(request, text)
    else:
        messages.error(request, 'Upiši korektivnu meru.')
    next_name = request.POST.get('next')
    if next_name == 'temperatures':
        return redirect('temperatures')
    # Reakcija ne zatvara temperaturni alert — ostaje u Aktivni do novog merenja.
    return redirect(reverse('alerts') + '?tab=active')


@require_tenant
def tasks_page(request):
    org = _org(request)
    tab = (request.GET.get('tab') or 'active').strip().lower()
    page = request.GET.get('page') or 1
    screen = load_tasks_screen(org, tab=tab, page=page)
    return render(request, 'ops/tasks.html', {
        'nav': 'tasks',
        'tasks_tab': screen['tasks_tab'],
        'for_today': screen['for_today'],
        'hygiene_continue': screen['hygiene_continue'],
        'receiving': screen['receiving'],
        'receiving_available': screen['receiving_available'],
        'task_rows': screen['task_rows'],
        'page_obj': screen['page_obj'],
        'task_counts': screen['counts'],
        'missed_unexplained': screen.get('missed_unexplained', 0),
        'counts_note': screen['counts_note'],
        'from_key': screen['from_key'],
        'can_operate': can_operate(request.user, org),
        'can_configure': can_configure(request.user, org),
    })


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
def task_done(request, pk):
    org = _org(request)
    occurrence = get_object_or_404(
        TaskOccurrence.objects.select_related('organization_task__definition'),
        pk=pk,
        organization=org,
    )
    next_name = request.POST.get('next')
    if next_name not in {'today', 'tasks'}:
        next_name = 'today'
    if occurrence.organization_task.definition.kind != TaskDefinition.Kind.CONFIRM:
        return HttpResponseForbidden()
    if occurrence.status == TaskOccurrence.Status.OPEN:
        try:
            complete_task(occurrence, request.user, timezone.now())
        except ValidationError as exc:
            for text in _validation_messages(exc):
                messages.error(request, text)
    if next_name == 'tasks':
        return redirect(reverse('tasks') + '?tab=active')
    return redirect(next_name)


@require_tenant
@require_POST
def hygiene_periodic_done(request, pk):
    org = _org(request)
    occurrence = get_object_or_404(
        TaskOccurrence.objects.select_related('organization_task__definition'),
        pk=pk,
        organization=org,
    )
    next_name = request.POST.get('next')
    if next_name not in {'today', 'tasks'}:
        next_name = 'tasks'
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
    return render(request, 'ops/alarm_episode_detail.html', _alarm_detail_context(
        org, episode, AlarmReactionForm(),
    ))


def episode_shows_chart(episode):
    return episode.type not in (
        episode.Type.OFFLINE,
        episode.Type.SENSOR_FAULT,
    )


def _alarm_detail_context(org, episode, reaction_form):
    chart = None
    if episode_shows_chart(episode):
        start = episode.started_at - timedelta(hours=1)
        end = (episode.recovered_at or timezone.now()) + timedelta(hours=1)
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
    return {
        'nav': 'alerts',
        'detail': episode_detail(episode),
        'episode': episode,
        'reaction_form': reaction_form,
        'back_url': reverse('alerts'),
        'chart_json': json.dumps(chart) if has_points else '',
        'chart_empty': bool(chart) and not has_points,
        'chart_sources': (chart or {}).get('source_counts') or {},
        'history_url': reverse('temperature_spot_history', args=[episode.cold_spot_id]),
        'is_manual_episode': episode.source == episode.Source.MANUAL,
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
def alarm_episode_react(request, pk):
    org = _org(request)
    episode = get_alarm_episode(org, pk)
    if episode is None or episode.triggered_at is None:
        raise Http404
    form = AlarmReactionForm(request.POST)
    if form.is_valid():
        try:
            record_alarm_reaction(org, request.user, episode, form.cleaned_data['note'])
            messages.success(request, 'Reakcija je sačuvana.')
            return redirect('alarm_episode_detail', pk=pk)
        except PermissionDenied:
            return render(request, '403.html', status=403)
        except ValidationError as exc:
            if hasattr(exc, 'message_dict') and 'note' in exc.message_dict:
                form.add_error('note', exc.message_dict['note'])
            else:
                messages.error(
                    request,
                    '; '.join(exc.messages) if hasattr(exc, 'messages') else str(exc),
                )
    return render(request, 'ops/alarm_episode_detail.html', _alarm_detail_context(
        org, episode, form,
    ))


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
    can_add_reading = (
        parameter == MeasurementParameter.TEMPERATURE
        and spot.is_active
    )
    form = None
    manual_form_open = False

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
        form = SpotTemperatureReadingForm()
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
    board = temperature_board(org, parameter=parameter)
    # Board može vratiti temperaturu kad objekat nema vlažnost — ne mešaj °C u humidity view.
    spot_card = None
    if board.get('parameter') == parameter:
        spot_card = next((card for card in board['cards'] if card['id'] == spot.pk), None)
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
        'back_url': reverse('temperatures'),
        'form': form,
        'manual_form_open': manual_form_open,
        'can_add_reading': can_add_reading,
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
        with transaction.atomic():
            action = request.POST.get('action', 'save')
            if check.status == HygieneCheck.Status.DONE and action != 'reopen':
                messages.info(request, 'Zapis je završen. Možeš ga samo pregledati ili ponovo otvoriti.')
                return _redirect_detail('hygiene_detail', check.pk, from_key)

            if action == 'reopen' and check.status == HygieneCheck.Status.DONE:
                check.status = HygieneCheck.Status.OPEN
                check.completed_by = None
                check.completed_at = None
                check.save(update_fields=['status', 'completed_by', 'completed_at', 'updated_at'])
                sync_hygiene_reopen(check)
                messages.success(request, 'Ček lista je ponovo otvorena.')
                return _redirect_detail('hygiene_detail', check.pk, from_key)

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
                if not check.required_done:
                    messages.error(
                        request,
                        'Za završetak označi sve svakodnevne (SP) stavke.',
                    )
                    return _redirect_detail('hygiene_detail', check.pk, from_key)
                check.status = HygieneCheck.Status.DONE
                check.completed_by = request.user
                check.completed_at = now
                check.save(update_fields=[
                    'status', 'completed_by', 'completed_at', 'updated_at',
                ])
                close_hygiene_task(check, request.user, now)
                messages.success(request, 'Higijena za danas je sačuvana i završena.')
                return _redirect_detail('hygiene_detail', check.pk, from_key)

            messages.success(request, 'Izmene su sačuvane.')
            return _redirect_detail('hygiene_detail', check.pk, from_key)

    daily_lines, periodic_lines = split_lines(check)
    return render(request, 'ops/hygiene_detail.html', {
        'nav': 'tasks',
        'check': check,
        'daily_lines': daily_lines,
        'periodic_lines': periodic_lines,
        'readonly': check.status == HygieneCheck.Status.DONE,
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
    if check.status == HygieneCheck.Status.DONE:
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


@require_tenant
@require_POST
def receiving_create(request):
    org = _org(request)
    from_key = parse_back(request, default='today')
    try:
        receipt = create_goods_receipt(org, request.user)
    except PermissionDenied:
        return HttpResponseForbidden()
    except ValidationError as exc:
        for text in _validation_messages(exc):
            messages.error(request, text)
        next_name = request.POST.get('next')
        if next_name == 'list':
            return redirect('receiving_list')
        if next_name == 'tasks':
            return redirect('tasks')
        return redirect(back_url(from_key))
    messages.success(request, 'Otvoren je novi prijem sirovina (OB-15).')
    return _redirect_detail('receiving_detail', receipt.pk, from_key)


@require_tenant
def receiving_list(request):
    org = _org(request)
    receipts = []
    if org:
        rows = (
            GoodsReceipt.objects
            .filter(organization=org)
            .select_related('created_by', 'completed_by', 'cancelled_by')
            .annotate(line_count=Count('lines'))
            .order_by('-received_on', '-id')[:40]
        )
        for item in rows:
            item.result = item.control_result() if item.status == GoodsReceipt.Status.DONE else None
            receipts.append(item)
    return render(request, 'ops/receiving_list.html', {
        'nav': 'tasks',
        'receipts': receipts,
        'receiving_available': active_receiving_task(org) is not None if org else False,
        'back_url': reverse('tasks'),
        'from_key': 'receiving_list',
    })


@require_tenant
def receiving_open(request):
    org = _org(request)
    return_key = parse_back(request, default='today')
    board = load_task_board(org, from_key='receiving_open')
    return render(request, 'ops/receiving_open.html', {
        'nav': 'tasks' if return_key == 'tasks' else 'today',
        'open_receipts': board['open_receipts'],
        'receiving_available': board['receiving_available'],
        'back_url': back_url(return_key, default='today'),
        'from_key': 'receiving_open',
        'return_key': return_key,
    })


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
    cancel_form = ReceivingCancelForm()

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
                if line_form.is_valid():
                    add_goods_receipt_line(org, request.user, receipt, **line_form.cleaned_data)
                    messages.success(request, 'Stavka je dodata.')
                    return _redirect_detail('receiving_detail', receipt.pk, from_key)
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
                complete_goods_receipt(org, request.user, receipt)
                messages.success(request, 'Prijem je završen.')
                return _redirect_detail('receiving_detail', receipt.pk, from_key)
            elif action == 'cancel':
                cancel_form = ReceivingCancelForm(request.POST)
                if cancel_form.is_valid():
                    cancel_goods_receipt(
                        org,
                        request.user,
                        receipt,
                        reason=cancel_form.cleaned_data.get('cancellation_reason') or '',
                    )
                    messages.success(request, 'Prijem je otkazan.')
                    return _redirect_detail('receiving_detail', receipt.pk, from_key)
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
                    return _redirect_detail('receiving_detail', receipt.pk, from_key)
            else:
                return HttpResponseNotAllowed(['POST'])
        except PermissionDenied:
            return HttpResponseForbidden()
        except ValidationError as exc:
            for text in _validation_messages(exc):
                messages.error(request, text)
            return _redirect_detail('receiving_detail', receipt.pk, from_key)

    lines = []
    for item in receipt.lines.all():
        form = line_forms.get(item.pk) or _line_form(line=item, prefix=f'l{item.pk}')
        item.form = form
        lines.append(item)

    receipt.refresh_from_db()
    can_verify = (
        receipt.status == GoodsReceipt.Status.DONE
        and not receipt._verification_complete()
        and can_configure(request.user, org)
        and receipt.completed_by_id != request.user.pk
    )
    return render(request, 'ops/receiving_detail.html', {
        'nav': 'tasks',
        'receipt': receipt,
        'lines': lines,
        'line_form': line_form,
        'readonly': receipt.status != GoodsReceipt.Status.OPEN,
        'control_result': receipt.control_result() if receipt.status == GoodsReceipt.Status.DONE else None,
        'can_verify': can_verify,
        'verify_form': verify_form,
        'cancel_form': cancel_form,
        'can_cancel': receipt.status == GoodsReceipt.Status.OPEN,
        'back_url': back_url(from_key, default='receiving_list'),
        'from_key': from_key,
        'history_url': reverse('receiving_list'),
    })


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
    return {
        'nav': 'today',
        'action': action,
        'events': events,
        'source_label': _source_label(action),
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
            else:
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
