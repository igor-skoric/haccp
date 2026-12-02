"""Prilagođeni zadaci objekta — van globalnog kataloga."""

from __future__ import annotations

from uuid import uuid4

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.permissions import can_configure, can_operate
from ops.models import (
    OrganizationTask,
    TaskDefinition,
    TaskDefinitionChecklistItem,
    TaskOccurrence,
    TaskOccurrenceCheckItem,
    task_clock_date,
)


def _parse_checklist(raw_lines):
    labels = []
    seen = set()
    for raw in raw_lines or []:
        label = ' '.join(str(raw).split()).strip()
        if not label:
            continue
        key = label.casefold()
        if key in seen:
            continue
        seen.add(key)
        labels.append(label[:200])
    return labels


def _schedule_fields(*, cadence, weekday, monthday, due_time, appear_time=None):
    if cadence not in {
        TaskDefinition.Cadence.DAILY,
        TaskDefinition.Cadence.WEEKLY,
        TaskDefinition.Cadence.MONTHLY,
    }:
        raise ValidationError({'cadence': 'Izaberi dnevni, nedeljni ili mesečni ritam.'})
    week = None
    month = None
    if cadence == TaskDefinition.Cadence.WEEKLY:
        if weekday is None:
            raise ValidationError({'weekday': 'Izaberi dan u nedelji.'})
        week = int(weekday)
        if week < 0 or week > 6:
            raise ValidationError({'weekday': 'Dan u nedelji mora biti od ponedeljka do nedelje.'})
    elif cadence == TaskDefinition.Cadence.MONTHLY:
        if monthday is None:
            raise ValidationError({'monthday': 'Upiši dan u mesecu.'})
        month = int(monthday)
        if month < 1 or month > 28:
            raise ValidationError({'monthday': 'Dan u mesecu mora biti od 1 do 28.'})
    appear = appear_time or None
    due = due_time or None
    if appear is not None and due is not None and appear > due:
        raise ValidationError({
            'appear_time': 'Vreme pojavljivanja ne sme biti posle roka izvršavanja.',
        })
    return {
        'cadence': cadence,
        'weekday': week,
        'monthday': month,
        'due_time': due,
        'appear_time': appear,
    }


def _replace_checklist(definition, labels):
    # Custom definicije čuvaju stavke bez organization FK.
    definition.checklist_items.filter(organization__isnull=True).delete()
    TaskDefinitionChecklistItem.objects.bulk_create([
        TaskDefinitionChecklistItem(
            definition=definition,
            organization=None,
            label=label,
            sort_order=index,
        )
        for index, label in enumerate(labels)
    ])


@transaction.atomic
def create_custom_task(
    organization,
    actor,
    *,
    title,
    cadence,
    weekday=None,
    monthday=None,
    due_time=None,
    appear_time=None,
    enabled=True,
    note_policy=TaskDefinition.NotePolicy.NONE,
    checklist_lines=None,
):
    if not can_configure(actor, organization):
        raise PermissionDenied
    title = ' '.join((title or '').split()).strip()
    if not title:
        raise ValidationError({'title': 'Unesi naziv zadatka.'})
    if note_policy not in TaskDefinition.NotePolicy.values:
        raise ValidationError({'note_policy': 'Nepoznato pravilo napomene.'})
    schedule = _schedule_fields(
        cadence=cadence,
        weekday=weekday,
        monthday=monthday,
        due_time=due_time,
        appear_time=appear_time,
    )
    labels = _parse_checklist(checklist_lines)
    code = f'custom-{organization.pk}-{uuid4().hex[:10]}'
    definition = TaskDefinition(
        code=code,
        title=title[:200],
        kind=TaskDefinition.Kind.CONFIRM,
        cadence=schedule['cadence'],
        weekday=schedule['weekday'],
        monthday=schedule['monthday'],
        due_time=schedule['due_time'],
        appear_time=schedule['appear_time'],
        organization=organization,
        note_policy=note_policy,
        sort_order=9000,
        is_active=True,
    )
    definition.save()
    _replace_checklist(definition, labels)
    today = task_clock_date()
    org_task = OrganizationTask(
        organization=organization,
        definition=definition,
        enabled=bool(enabled),
        active_from=today,
        weekday=schedule['weekday'],
        monthday=schedule['monthday'],
        due_time=schedule['due_time'],
        appear_time=schedule['appear_time'],
    )
    org_task.save()
    return org_task


@transaction.atomic
def update_custom_task(
    organization,
    actor,
    org_task,
    *,
    title,
    cadence,
    weekday=None,
    monthday=None,
    due_time=None,
    appear_time=None,
    enabled=True,
    note_policy=TaskDefinition.NotePolicy.NONE,
    checklist_lines=None,
):
    if not can_configure(actor, organization):
        raise PermissionDenied
    if org_task.organization_id != organization.pk:
        raise PermissionDenied
    definition = org_task.definition
    if not definition.is_custom or definition.organization_id != organization.pk:
        raise ValidationError('Samo prilagođeni zadaci mogu da se ovako menjaju.')
    title = ' '.join((title or '').split()).strip()
    if not title:
        raise ValidationError({'title': 'Unesi naziv zadatka.'})
    if note_policy not in TaskDefinition.NotePolicy.values:
        raise ValidationError({'note_policy': 'Nepoznato pravilo napomene.'})
    schedule = _schedule_fields(
        cadence=cadence,
        weekday=weekday,
        monthday=monthday,
        due_time=due_time,
        appear_time=appear_time,
    )
    labels = _parse_checklist(checklist_lines)
    definition.title = title[:200]
    definition.cadence = schedule['cadence']
    definition.weekday = schedule['weekday']
    definition.monthday = schedule['monthday']
    definition.due_time = schedule['due_time']
    definition.appear_time = schedule['appear_time']
    definition.note_policy = note_policy
    definition.save()
    _replace_checklist(definition, labels)
    org_task.enabled = bool(enabled)
    org_task.weekday = schedule['weekday']
    org_task.monthday = schedule['monthday']
    org_task.due_time = schedule['due_time']
    org_task.appear_time = schedule['appear_time']
    org_task.save()
    return org_task


@transaction.atomic
def deactivate_custom_task(organization, actor, org_task):
    if not can_configure(actor, organization):
        raise PermissionDenied
    if org_task.organization_id != organization.pk:
        raise PermissionDenied
    definition = org_task.definition
    if not definition.is_custom or definition.organization_id != organization.pk:
        raise ValidationError('Samo prilagođeni zadaci mogu da se uklone.')
    org_task.enabled = False
    org_task.save(update_fields=['enabled'])
    if definition.is_active:
        definition.is_active = False
        definition.save(update_fields=['is_active'])
    return org_task


def definition_needs_completion_form(definition):
    from ops.hygiene_periodic import is_hygiene_periodic_definition

    # t2w/t2m uvek idu na detail (čak i ako je lista prazna — vidi se konfiguracioni problem).
    if is_hygiene_periodic_definition(definition):
        return True
    if definition.note_policy != TaskDefinition.NotePolicy.NONE:
        return True
    if definition.organization_id is not None:
        return definition.checklist_items.filter(organization__isnull=True).exists()
    return definition.checklist_items.filter(organization__isnull=True).exists()


def _checklist_rows(occurrence):
    return list(
        TaskOccurrenceCheckItem.objects.filter(occurrence=occurrence).order_by(
            'sort_order', 'pk',
        )
    )


def _mark_checklist_snapshotted(occurrence):
    if occurrence.checklist_snapshotted:
        return
    TaskOccurrence.objects.filter(pk=occurrence.pk).update(checklist_snapshotted=True)
    occurrence.checklist_snapshotted = True


def snapshot_occurrence_checklist_at_create(occurrence):
    """Snimi checklist šablon u trenutku kreiranja OPEN pojave (i namerno prazan).

    Poziva se iz schedulera u istoj transakciji kao create. Ne koristi se za
    MISSED/DONE (istorijske liste se ne rekonstruišu iz trenutnog šablona).
    """
    if occurrence is None:
        return []
    if occurrence.checklist_snapshotted:
        return _checklist_rows(occurrence)
    if occurrence.status != TaskOccurrence.Status.OPEN:
        return _checklist_rows(occurrence)
    definition = occurrence.organization_task.definition
    if definition.kind != TaskDefinition.Kind.CONFIRM:
        _mark_checklist_snapshotted(occurrence)
        return []
    from ops.hygiene_periodic import checklist_template_for

    source = checklist_template_for(definition, occurrence.organization)
    if source:
        TaskOccurrenceCheckItem.objects.bulk_create([
            TaskOccurrenceCheckItem(
                occurrence=occurrence,
                label=item.label,
                sort_order=item.sort_order,
                is_done=False,
            )
            for item in source
        ])
    _mark_checklist_snapshotted(occurrence)
    return _checklist_rows(occurrence)


def ensure_custom_checklist(occurrence):
    """Vrati snapshot stavki pojave.

    Ako je snapshot već formiran (uključujući namerno prazan), šablon se ne čita.
    Legacy OPEN bez flaga: jednokratni backfill iz trenutnog šablona (original
    se ne može pouzdano rekonstruisati) — zatim se flag postavlja.
    """
    existing = _checklist_rows(occurrence)
    if occurrence.checklist_snapshotted:
        return existing
    if existing:
        # Stavke nastale pre uvođenja flaga — tretiraj kao snimljeno.
        _mark_checklist_snapshotted(occurrence)
        return existing
    # Legacy OPEN: kompatibilnost, uz rizik da je šablon već promenjen.
    return snapshot_occurrence_checklist_at_create(occurrence)


def _checked_id_set(raw_ids):
    return {int(x) for x in (raw_ids or []) if str(x).isdigit()}


def _resolve_checked_occurrence_ids(occurrence, items, checked_item_ids):
    """Prihvata id stavke pojave ili (stari) id stavke definicije."""
    checked = _checked_id_set(checked_item_ids)
    if not checked or not items:
        return checked
    occ_ids = {item.pk for item in items}
    if checked <= occ_ids:
        return checked
    definition_items = list(occurrence.organization_task.definition.checklist_items.all())
    def_ids = {item.pk for item in definition_items}
    if checked <= def_ids and len(definition_items) == len(items):
        return {
            occ.pk
            for occ, defn in zip(items, definition_items)
            if defn.pk in checked
        }
    return checked & occ_ids


def _apply_checklist_and_note(occurrence, *, note='', checked_item_ids=None):
    definition = occurrence.organization_task.definition
    items = ensure_custom_checklist(occurrence)
    checked = _resolve_checked_occurrence_ids(occurrence, items, checked_item_ids)
    for item in items:
        wanted = item.pk in checked
        if item.is_done != wanted:
            item.is_done = wanted
            item.save(update_fields=['is_done'])

    text = (note or '').strip()
    if definition.note_policy == TaskDefinition.NotePolicy.NONE:
        text = ''
    if occurrence.note != text:
        occurrence.note = text
        occurrence.save(update_fields=['note'])
    return items, text


@transaction.atomic
def save_custom_confirm_progress(occurrence, user, *, note='', checked_item_ids=None):
    from ops.task_appear import assert_occurrence_appeared

    if not can_operate(user, occurrence.organization):
        raise PermissionDenied
    definition = occurrence.organization_task.definition
    if definition.kind != TaskDefinition.Kind.CONFIRM:
        raise ValidationError('Ovaj zadatak se ne potvrđuje ovako.')
    if occurrence.status != TaskOccurrence.Status.OPEN:
        raise ValidationError('Završen zadatak se ne može ovako menjati.')
    assert_occurrence_appeared(occurrence)
    _apply_checklist_and_note(
        occurrence,
        note=note,
        checked_item_ids=checked_item_ids,
    )
    return True


@transaction.atomic
def complete_custom_confirm(occurrence, user, when, *, note='', checked_item_ids=None):
    from ops.task_appear import assert_occurrence_appeared

    if not can_operate(user, occurrence.organization):
        raise PermissionDenied
    definition = occurrence.organization_task.definition
    if definition.kind != TaskDefinition.Kind.CONFIRM:
        raise ValidationError('Ovaj zadatak se ne potvrđuje ovako.')
    if occurrence.status != TaskOccurrence.Status.OPEN:
        return False
    assert_occurrence_appeared(occurrence, when=when)

    items, text = _apply_checklist_and_note(
        occurrence,
        note=note,
        checked_item_ids=checked_item_ids,
    )
    if definition.note_policy == TaskDefinition.NotePolicy.REQUIRED and not text:
        raise ValidationError({'note': 'Napomena je obavezna.'})

    from ops.hygiene_periodic import is_hygiene_periodic_definition
    from organizations.archiving import assert_organization_operational

    assert_organization_operational(occurrence.organization)
    if is_hygiene_periodic_definition(definition) and not items:
        raise ValidationError(
            'Kontrolna lista nije konfigurisana. '
            'Vlasnik mora dodati stavke u Podešavanja → Zadaci.'
        )
    if items and any(not item.is_done for item in items):
        raise ValidationError({'checklist': 'Označi sve stavke checkliste.'})

    updated = TaskOccurrence.objects.filter(
        pk=occurrence.pk,
        organization_id=occurrence.organization_id,
        status=TaskOccurrence.Status.OPEN,
    ).update(
        status=TaskOccurrence.Status.DONE,
        done_by=user,
        done_at=when,
        note=text,
    )
    return updated == 1


@transaction.atomic
def reopen_custom_confirm(occurrence, user, *, today=None):
    """Vrati pojavu na open samo dok njen period traje — isto pravilo kao OB-11."""
    from ops.task_appear import assert_occurrence_appeared

    if not can_operate(user, occurrence.organization):
        raise PermissionDenied
    definition = occurrence.organization_task.definition
    if definition.kind != TaskDefinition.Kind.CONFIRM:
        raise ValidationError('Ovaj zadatak se ne otvara ovako.')
    if occurrence.status != TaskOccurrence.Status.DONE:
        return False
    if today is None:
        from django.utils import timezone
        today = timezone.localdate()
    if not (occurrence.period_start <= today <= occurrence.period_end):
        return False
    assert_occurrence_appeared(occurrence)
    updated = TaskOccurrence.objects.filter(
        pk=occurrence.pk,
        organization_id=occurrence.organization_id,
        status=TaskOccurrence.Status.DONE,
    ).update(
        status=TaskOccurrence.Status.OPEN,
        done_by=None,
        done_at=None,
    )
    if updated:
        occurrence.refresh_from_db()
    return updated == 1
