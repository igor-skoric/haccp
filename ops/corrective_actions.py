"""Servis poslovnog toka OB-01 (korektivne mere) — etapa 2.

Statusi: Nacrt → Otvoreno → Sprovedeno → Zatvoreno.
Neuspešna verifikacija: Sprovedeno → Otvoreno (uz audit).

opened_by / opened_at se čuvaju u CorrectiveActionEvent (OPENED) payload-u —
model nema posebna polja (bez nove migracije).
"""

from __future__ import annotations

import re
from datetime import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.permissions import can_configure, can_operate, is_platform_admin
from ops.models import (
    AlarmEpisode,
    CorrectiveAction,
    CorrectiveActionEvent,
    GoodsReceipt,
    GoodsReceiptLine,
    HygieneCheck,
    TaskOccurrence,
    TemperatureReading,
)
from organizations.models import Organization

_NUMBER_RE = re.compile(r'^(\d{4})-(\d+)$')


def _require_operate(user, organization):
    if organization is None or not can_operate(user, organization):
        raise PermissionDenied('Nemaš pravo rada na ovom objektu.')
    if user.organization_id is None and is_platform_admin(user) and organization is None:
        raise PermissionDenied('Izaberi objekat pre rada sa korektivnim merama.')


def _require_configure(user, organization):
    if organization is None or not can_configure(user, organization):
        raise PermissionDenied('Nemaš pravo verifikacije na ovom objektu.')


def _pk(obj):
    return obj.pk if hasattr(obj, 'pk') else obj


def _lock_action(action_id, organization) -> CorrectiveAction:
    return (
        CorrectiveAction.objects.select_for_update()
        .get(pk=action_id, organization=organization)
    )


def _append_event(action, event_type, actor, payload):
    return CorrectiveActionEvent.objects.create(
        corrective_action=action,
        event_type=event_type,
        actor=actor,
        payload=payload or {},
    )


def _snapshot(action: CorrectiveAction) -> dict:
    return {
        'status': action.status,
        'number': action.number,
        'number_year': action.number_year,
        'source_type': action.source_type,
        'nonconformity_description': action.nonconformity_description,
        'food_impact_assessment': action.food_impact_assessment,
        'immediate_actions': action.immediate_actions,
        'planned_action': action.planned_action,
        'responsible_user_id': action.responsible_user_id,
        'due_at': action.due_at.isoformat() if action.due_at else None,
        'execution_note': action.execution_note,
        'executed_by_id': action.executed_by_id,
        'executed_at': action.executed_at.isoformat() if action.executed_at else None,
        'verification_result': action.verification_result,
        'verification_note': action.verification_note,
        'verified_by_id': action.verified_by_id,
        'verified_at': action.verified_at.isoformat() if action.verified_at else None,
        'closed_at': action.closed_at.isoformat() if action.closed_at else None,
    }


def _find_active(organization, *, source_type, **fk_filters):
    return (
        CorrectiveAction.objects.filter(
            organization=organization,
            source_type=source_type,
            status__in=CorrectiveAction.ACTIVE_STATUSES,
            **fk_filters,
        )
        .order_by('pk')
        .first()
    )


def _allocate_number(organization, when) -> tuple[str, int]:
    """Dodeljuje sledeći godišnji broj pod zaključanom organizacijom."""
    Organization.objects.select_for_update().get(pk=organization.pk)
    year = timezone.localtime(when).year
    numbers = (
        CorrectiveAction.objects.filter(
            organization=organization,
            number_year=year,
        )
        .exclude(number='')
        .values_list('number', flat=True)
    )
    max_seq = 0
    prefix = f'{year}-'
    for raw in numbers:
        match = _NUMBER_RE.match((raw or '').strip())
        if match and int(match.group(1)) == year:
            max_seq = max(max_seq, int(match.group(2)))
        elif (raw or '').startswith(prefix):
            tail = raw[len(prefix):]
            if tail.isdigit():
                max_seq = max(max_seq, int(tail))
    seq = max_seq + 1
    return f'{year}-{seq:03d}', year


def _create_draft(
    organization,
    user,
    *,
    source_type,
    nonconformity_description,
    detected_at=None,
    immediate_actions='',
    food_impact_assessment='',
    planned_action='',
    responsible_user=None,
    due_at=None,
    alarm_episode=None,
    temperature_reading=None,
    hygiene_check=None,
    goods_receipt=None,
):
    _require_operate(user, organization)
    description = (nonconformity_description or '').strip()
    if not description:
        raise ValidationError({'nonconformity_description': 'Upiši opis neusaglašenosti.'})
    moment = detected_at or timezone.now()
    if not isinstance(moment, datetime):
        raise ValidationError({'detected_at': 'Neispravno vreme uočavanja.'})

    action = CorrectiveAction(
        organization=organization,
        status=CorrectiveAction.Status.DRAFT,
        detected_at=moment,
        source_type=source_type,
        alarm_episode=alarm_episode,
        temperature_reading=temperature_reading,
        hygiene_check=hygiene_check,
        goods_receipt=goods_receipt,
        nonconformity_description=description,
        immediate_actions=(immediate_actions or '').strip(),
        food_impact_assessment=(food_impact_assessment or '').strip(),
        planned_action=(planned_action or '').strip(),
        responsible_user=responsible_user,
        due_at=due_at,
        created_by=user,
    )
    try:
        with transaction.atomic():
            action.save()
            _append_event(
                action,
                CorrectiveActionEvent.EventType.CREATED,
                user,
                {'before': None, 'after': _snapshot(action)},
            )
            return action
    except (IntegrityError, ValidationError):
        # Paralelno kreiranje istog izvora — vrati postojeći aktivni nalog.
        fk = {}
        if alarm_episode is not None:
            fk['alarm_episode'] = alarm_episode
        if temperature_reading is not None:
            fk['temperature_reading'] = temperature_reading
        if hygiene_check is not None:
            fk['hygiene_check'] = hygiene_check
        if goods_receipt is not None:
            fk['goods_receipt'] = goods_receipt
        if fk:
            existing = _find_active(organization, source_type=source_type, **fk)
            if existing is not None:
                return existing
        raise


def create_draft_manual(
    organization,
    user,
    *,
    nonconformity_description,
    detected_at=None,
    immediate_actions='',
    food_impact_assessment='',
    planned_action='',
    responsible_user=None,
    due_at=None,
):
    """Ručni nacrt OB-01 (bez izvornog zapisa)."""
    return _create_draft(
        organization,
        user,
        source_type=CorrectiveAction.SourceType.MANUAL,
        nonconformity_description=nonconformity_description,
        detected_at=detected_at,
        immediate_actions=immediate_actions,
        food_impact_assessment=food_impact_assessment,
        planned_action=planned_action,
        responsible_user=responsible_user,
        due_at=due_at,
    )


def alarm_episode_default_description(episode: AlarmEpisode) -> str:
    """Opis neusaglašenosti iz epizode — bez uzroka, mere ili odgovornog lica."""
    from ops.alarm_episodes import parameter_unit

    episode = (
        AlarmEpisode.objects.select_related('cold_spot__room')
        .filter(pk=_pk(episode))
        .first()
    )
    if episode is None:
        raise ValidationError({'alarm_episode': 'Alarmna epizoda nije pronađena.'})

    parts = [str(episode.cold_spot)]
    room = getattr(episode.cold_spot, 'room', None)
    if room is not None:
        parts.append(f'prostorija {room}')
    source_label = (
        'Ručno OB-10'
        if episode.source == AlarmEpisode.Source.MANUAL
        else 'Automatski senzor'
    )
    parts.append(source_label)
    parts.append(episode.get_type_display())
    when = episode.triggered_at or episode.started_at
    if when is not None:
        parts.append(
            f'uočeno {timezone.localtime(when).strftime("%d.%m.%Y. %H:%M")}'
        )
    unit = parameter_unit(episode.parameter)
    if episode.last_value_c is not None:
        parts.append(f'vrednost {episode.last_value_c} {unit}'.strip())
    parts.append(
        f'granice {episode.snapshot_min_c}–{episode.snapshot_max_c} {unit}'.strip()
    )
    return ' · '.join(parts)


def active_corrective_for_alarm_episode(organization, episode):
    """Aktivan OB-01 za epizodu, ili None."""
    return _find_active(
        organization,
        source_type=CorrectiveAction.SourceType.ALARM_EPISODE,
        alarm_episode=_pk(episode),
    )


def corrective_actions_for_alarm_episode(organization, episode):
    """Sve OB-01 mere vezane za epizodu (aktivne + zatvorene), novije prvo."""
    return list(
        CorrectiveAction.objects.filter(
            organization=organization,
            alarm_episode_id=_pk(episode),
        )
        .order_by('-detected_at', '-pk')
    )


def create_draft_from_alarm_episode(
    organization,
    user,
    episode,
    *,
    nonconformity_description='',
    detected_at=None,
    immediate_actions='',
    **extra,
):
    """Idempotentno: aktivan OB-01 za epizodu se vraća bez novog zapisa."""
    _require_operate(user, organization)
    episode = (
        AlarmEpisode.objects.select_related('cold_spot__room')
        .get(pk=_pk(episode))
    )
    if episode.organization_id != organization.pk:
        raise ValidationError({'alarm_episode': 'Alarmna epizoda mora pripadati objektu.'})

    existing = _find_active(
        organization,
        source_type=CorrectiveAction.SourceType.ALARM_EPISODE,
        alarm_episode=episode,
    )
    if existing is not None:
        return existing

    description = (nonconformity_description or '').strip() or (
        alarm_episode_default_description(episode)
    )
    return _create_draft(
        organization,
        user,
        source_type=CorrectiveAction.SourceType.ALARM_EPISODE,
        nonconformity_description=description,
        detected_at=detected_at or episode.triggered_at or episode.started_at,
        immediate_actions=immediate_actions,
        alarm_episode=episode,
        **extra,
    )


def create_draft_from_temperature_reading(
    organization,
    user,
    reading,
    *,
    nonconformity_description='',
    detected_at=None,
    immediate_actions='',
    **extra,
):
    _require_operate(user, organization)
    reading = TemperatureReading.objects.get(pk=_pk(reading))
    if reading.organization_id != organization.pk:
        raise ValidationError({'temperature_reading': 'Merenje mora pripadati objektu.'})

    existing = _find_active(
        organization,
        source_type=CorrectiveAction.SourceType.TEMPERATURE_READING,
        temperature_reading=reading,
    )
    if existing is not None:
        return existing

    description = (nonconformity_description or '').strip() or (
        f'OB-10 {reading.cold_spot} · {reading.value_c} °C van granica '
        f'({reading.min_c}–{reading.max_c})'
    )
    note = immediate_actions or (reading.corrective_action or '')
    return _create_draft(
        organization,
        user,
        source_type=CorrectiveAction.SourceType.TEMPERATURE_READING,
        nonconformity_description=description,
        detected_at=detected_at or reading.recorded_at,
        immediate_actions=note,
        temperature_reading=reading,
        **extra,
    )


def active_corrective_for_goods_receipt(organization, receipt):
    """Aktivan OB-01 za prijem, ili None."""
    return _find_active(
        organization,
        source_type=CorrectiveAction.SourceType.GOODS_RECEIPT,
        goods_receipt=_pk(receipt),
    )


def corrective_actions_for_goods_receipt(organization, receipt):
    """Sve OB-01 mere vezane za prijem (aktivne + zatvorene), novije prvo."""
    return list(
        CorrectiveAction.objects.filter(
            organization=organization,
            goods_receipt_id=_pk(receipt),
        )
        .order_by('-detected_at', '-pk')
    )


def goods_receipt_default_description(receipt: GoodsReceipt) -> str:
    """Opis nepravilnosti samo iz evidentiranih failed stavki / napomena."""
    failed_parts = []
    for line in receipt.lines.all():
        checks = []
        if line.visual_check == GoodsReceiptLine.Check.NOT_OK:
            checks.append('vizuelna kontrola neispravna')
        if line.product_safety == GoodsReceiptLine.Check.NOT_OK:
            checks.append('bezbednost proizvoda neispravna')
        if not checks:
            continue
        name = (line.raw_material or '').strip() or 'Stavka'
        lot = (line.lot_number or '').strip()
        label = f'{name} (LOT {lot})' if lot else name
        part = f'{label}: {", ".join(checks)}'
        note = (line.note or '').strip()
        if note:
            part = f'{part} — {note}'
        failed_parts.append(part)
    if failed_parts:
        return (
            f'OB-15 prijem {receipt.received_on} · '
            + '; '.join(failed_parts)
        )
    return f'OB-15 prijem {receipt.received_on} · kontrola nije uspela'


def create_draft_from_goods_receipt(
    organization,
    user,
    receipt,
    *,
    nonconformity_description='',
    detected_at=None,
    immediate_actions='',
    **extra,
):
    _require_operate(user, organization)
    receipt = (
        GoodsReceipt.objects
        .prefetch_related('lines')
        .get(pk=_pk(receipt))
    )
    if receipt.organization_id != organization.pk:
        raise ValidationError({'goods_receipt': 'Prijem mora pripadati objektu.'})
    if receipt.status != GoodsReceipt.Status.DONE:
        raise ValidationError(
            {'goods_receipt': 'OB-01 se kreira samo iz završenog prijema.'},
        )
    if receipt.control_result() != TaskOccurrence.Result.FAILED:
        raise ValidationError(
            {'goods_receipt': 'OB-01 iz prijema zahteva neispravan rezultat kontrole.'},
        )

    existing = _find_active(
        organization,
        source_type=CorrectiveAction.SourceType.GOODS_RECEIPT,
        goods_receipt=receipt,
    )
    if existing is not None:
        return existing

    description = (nonconformity_description or '').strip() or (
        goods_receipt_default_description(receipt)
    )
    return _create_draft(
        organization,
        user,
        source_type=CorrectiveAction.SourceType.GOODS_RECEIPT,
        nonconformity_description=description,
        detected_at=detected_at or receipt.completed_at or timezone.now(),
        immediate_actions=immediate_actions,
        goods_receipt=receipt,
        **extra,
    )


def create_draft_from_hygiene_check(
    organization,
    user,
    hygiene_check,
    *,
    nonconformity_description='',
    detected_at=None,
    immediate_actions='',
    **extra,
):
    _require_operate(user, organization)
    hygiene_check = HygieneCheck.objects.get(pk=_pk(hygiene_check))
    if hygiene_check.organization_id != organization.pk:
        raise ValidationError({'hygiene_check': 'Higijenska kontrola mora pripadati objektu.'})

    existing = _find_active(
        organization,
        source_type=CorrectiveAction.SourceType.HYGIENE_CHECK,
        hygiene_check=hygiene_check,
    )
    if existing is not None:
        return existing

    description = (nonconformity_description or '').strip() or (
        f'OB-11 higijena {hygiene_check.work_date}'
    )
    return _create_draft(
        organization,
        user,
        source_type=CorrectiveAction.SourceType.HYGIENE_CHECK,
        nonconformity_description=description,
        detected_at=detected_at or hygiene_check.completed_at or timezone.now(),
        immediate_actions=immediate_actions,
        hygiene_check=hygiene_check,
        **extra,
    )


def update_corrective_action_draft(
    organization,
    user,
    action,
    *,
    nonconformity_description=None,
    food_impact_assessment=None,
    immediate_actions=None,
    planned_action=None,
    responsible_user=None,
    due_at=None,
    clear_responsible=False,
    clear_due_at=False,
):
    """Izmena samo nacrta. Izvor i organizacija se ne menjaju."""
    _require_operate(user, organization)
    with transaction.atomic():
        locked = _lock_action(_pk(action), organization)
        before = _snapshot(locked)
        if locked.status != CorrectiveAction.Status.DRAFT:
            raise ValidationError({'status': 'Samo nacrt se može uređivati.'})

        if nonconformity_description is not None:
            text = (nonconformity_description or '').strip()
            if not text:
                raise ValidationError({
                    'nonconformity_description': 'Upiši opis neusaglašenosti.',
                })
            locked.nonconformity_description = text
        if food_impact_assessment is not None:
            locked.food_impact_assessment = (food_impact_assessment or '').strip()
        if immediate_actions is not None:
            locked.immediate_actions = (immediate_actions or '').strip()
        if planned_action is not None:
            locked.planned_action = (planned_action or '').strip()
        if clear_responsible:
            locked.responsible_user = None
        elif responsible_user is not None:
            locked.responsible_user = responsible_user
        if clear_due_at:
            locked.due_at = None
        elif due_at is not None:
            locked.due_at = due_at

        locked.save()
        after = _snapshot(locked)
        if after != before:
            _append_event(
                locked,
                CorrectiveActionEvent.EventType.UPDATED,
                user,
                {'before': before, 'after': after},
            )
        return locked


def open_corrective_action(
    organization,
    user,
    action,
    *,
    food_impact_assessment=None,
    planned_action=None,
    responsible_user=None,
    due_at=None,
    immediate_actions=None,
    when=None,
):
    """Nacrt → Otvoreno: obavezna polja + godišnji broj."""
    _require_operate(user, organization)
    moment = when or timezone.now()
    action_id = _pk(action)

    with transaction.atomic():
        locked = _lock_action(action_id, organization)
        before = _snapshot(locked)
        if locked.status != CorrectiveAction.Status.DRAFT:
            raise ValidationError({'status': 'Samo nacrt se može otvoriti.'})

        if food_impact_assessment is not None:
            locked.food_impact_assessment = (food_impact_assessment or '').strip()
        if planned_action is not None:
            locked.planned_action = (planned_action or '').strip()
        if responsible_user is not None:
            locked.responsible_user = responsible_user
        if due_at is not None:
            locked.due_at = due_at
        if immediate_actions is not None:
            locked.immediate_actions = (immediate_actions or '').strip()

        errors = {}
        if not (locked.food_impact_assessment or '').strip():
            errors['food_impact_assessment'] = 'Upiši procenu uticaja na bezbednost hrane.'
        if not (locked.planned_action or '').strip():
            errors['planned_action'] = 'Upiši planiranu korektivnu meru.'
        if locked.responsible_user_id is None:
            errors['responsible_user'] = 'Odredi odgovorno lice.'
        if locked.due_at is None:
            errors['due_at'] = 'Odredi rok.'
        if errors:
            raise ValidationError(errors)

        number, year = _allocate_number(organization, moment)
        locked.number = number
        locked.number_year = year
        locked.status = CorrectiveAction.Status.OPEN
        locked.save()

        after = _snapshot(locked)
        _append_event(
            locked,
            CorrectiveActionEvent.EventType.OPENED,
            user,
            {
                'before': before,
                'after': after,
                'opened_by_id': user.pk,
                'opened_at': moment.isoformat(),
            },
        )
        return locked


def execute_corrective_action(
    organization,
    user,
    action,
    *,
    execution_note,
    when=None,
):
    """Otvoreno → Sprovedeno."""
    _require_operate(user, organization)
    moment = when or timezone.now()
    note = (execution_note or '').strip()
    if not note:
        raise ValidationError({'execution_note': 'Upiši opis izvršenja.'})

    with transaction.atomic():
        locked = _lock_action(_pk(action), organization)
        before = _snapshot(locked)
        if locked.status != CorrectiveAction.Status.OPEN:
            raise ValidationError({'status': 'Izvršenje je moguće samo iz statusa Otvoreno.'})

        locked.execution_note = note
        locked.executed_by = user
        locked.executed_at = moment
        # Nova runda izvršenja briše prethodni rezultat verifikacije sa kartice
        # (istorija ostaje u CorrectiveActionEvent).
        locked.verification_result = ''
        locked.verification_note = ''
        locked.verified_by = None
        locked.verified_at = None
        locked.closed_at = None
        locked.status = CorrectiveAction.Status.EXECUTED
        locked.save()

        after = _snapshot(locked)
        _append_event(
            locked,
            CorrectiveActionEvent.EventType.EXECUTED,
            user,
            {'before': before, 'after': after},
        )
        return locked


def corrective_action_counts(organization) -> dict:
    """Tačni brojači za trenutni objekat."""
    base = CorrectiveAction.objects.filter(organization=organization)
    draft = base.filter(status=CorrectiveAction.Status.DRAFT).count()
    open_count = base.filter(status=CorrectiveAction.Status.OPEN).count()
    executed = base.filter(status=CorrectiveAction.Status.EXECUTED).count()
    closed = base.filter(status=CorrectiveAction.Status.CLOSED).count()
    return {
        'draft': draft,
        'open_only': open_count,
        'open': draft + open_count,
        'executed': executed,
        'closed': closed,
    }


def corrective_action_queryset(organization, tab: str):
    """Queryset za tab open|executed|closed."""
    qs = (
        CorrectiveAction.objects.filter(organization=organization)
        .select_related(
            'responsible_user',
            'executed_by',
            'verified_by',
            'created_by',
            'alarm_episode',
            'temperature_reading',
            'hygiene_check',
            'goods_receipt',
        )
    )
    if tab == 'executed':
        return qs.filter(status=CorrectiveAction.Status.EXECUTED).order_by(
            '-executed_at', '-id',
        )
    if tab == 'closed':
        return qs.filter(status=CorrectiveAction.Status.CLOSED).order_by(
            '-closed_at', '-id',
        )
    return qs.filter(
        status__in=(CorrectiveAction.Status.DRAFT, CorrectiveAction.Status.OPEN),
    ).order_by('status', 'due_at', '-detected_at', '-id')


def get_corrective_action(organization, pk):
    return (
        CorrectiveAction.objects.filter(organization=organization, pk=pk)
        .select_related(
            'responsible_user',
            'executed_by',
            'verified_by',
            'created_by',
            'alarm_episode__cold_spot',
            'temperature_reading__cold_spot',
            'hygiene_check',
            'goods_receipt',
        )
        .first()
    )


def verify_corrective_action(
    organization,
    user,
    action,
    *,
    passed,
    note,
    when=None,
):
    """Uspeh: Sprovedeno → Zatvoreno. Neuspeh: Sprovedeno → Otvoreno."""
    _require_configure(user, organization)
    moment = when or timezone.now()
    text = (note or '').strip()
    if not text:
        raise ValidationError({'verification_note': 'Upiši napomenu / razlog verifikacije.'})

    with transaction.atomic():
        locked = _lock_action(_pk(action), organization)
        before = _snapshot(locked)
        if locked.status != CorrectiveAction.Status.EXECUTED:
            raise ValidationError({'status': 'Verifikacija važi samo za status Sprovedeno.'})
        if locked.executed_by_id is None:
            raise ValidationError('Nalog nema izvršioca.')
        if locked.executed_by_id == user.pk:
            raise ValidationError({'verified_by': 'Izvršilac ne može verifikovati sopstvenu meru.'})

        if passed:
            locked.verification_result = CorrectiveAction.VerificationResult.PASSED
            locked.verification_note = text
            locked.verified_by = user
            locked.verified_at = moment
            locked.closed_at = moment
            locked.status = CorrectiveAction.Status.CLOSED
            locked.save()
            after = _snapshot(locked)
            _append_event(
                locked,
                CorrectiveActionEvent.EventType.VERIFIED_PASSED,
                user,
                {'before': before, 'after': after},
            )
            _append_event(
                locked,
                CorrectiveActionEvent.EventType.CLOSED,
                user,
                {'before': before, 'after': after},
            )
            return locked

        locked.verification_result = CorrectiveAction.VerificationResult.FAILED
        locked.verification_note = text
        locked.verified_by = user
        locked.verified_at = moment
        locked.closed_at = None
        locked.status = CorrectiveAction.Status.OPEN
        locked.save()
        after = _snapshot(locked)
        _append_event(
            locked,
            CorrectiveActionEvent.EventType.VERIFIED_FAILED,
            user,
            {
                'before': before,
                'after': after,
                'reason': text,
                'reopened': True,
            },
        )
        return locked
