"""Periodični higijenski zadaci t2w/t2m (H3: CONFIRM + checklist).

Aktivacija i katalog ostaju ovde. Završavanje ide kroz ops.custom_tasks
(isti tok kao custom checklist). One-click bez stavki nije dozvoljen.
OB-11 / HygieneCheck se ne dira.
"""

from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.permissions import can_configure, can_operate
from ops.models import (
    OrganizationTask,
    TaskDefinition,
    TaskDefinitionChecklistItem,
    TaskOccurrence,
    task_clock_date,
)
from ops.task_catalog import CATALOG

WEEKLY_HYGIENE_CODE = 't2w'
MONTHLY_HYGIENE_CODE = 't2m'
T4_CODE = 't4'
T4_SUCCESSOR_CODE = WEEKLY_HYGIENE_CODE
PERIODIC_HYGIENE_CODES = (WEEKLY_HYGIENE_CODE, MONTHLY_HYGIENE_CODE)

# Početni predlog stavki (vlasnik ih menja u podešavanjima). Iz postojećih NP/MP labela.
DEFAULT_PERIODIC_CHECKLIST = {
    WEEKLY_HYGIENE_CODE: (
        'Detaljno čišćenje rashladnih uređaja',
    ),
    MONTHLY_HYGIENE_CODE: (
        'Ceo prostor — generalno čišćenje',
    ),
}


def catalog_item(code):
    for item in CATALOG:
        if item['code'] == code:
            return item
    raise KeyError(code)


def ensure_periodic_hygiene_definitions():
    """Idempotentno upiše t2w/t2m kao CONFIRM + podrazumevanu checklistu."""
    for code in PERIODIC_HYGIENE_CODES:
        item = catalog_item(code)
        definition, _created = TaskDefinition.objects.update_or_create(
            code=item['code'],
            organization=None,
            defaults={
                'title': item['title'],
                'kind': item['kind'],
                'cadence': item['cadence'],
                'weekday': item['weekday'],
                'monthday': item['monthday'],
                'due_time': item['due_time'],
                'document': None,
                'record_key': item['record_key'],
                'hygiene_line_code': item['hygiene_line_code'],
                'auto_key': item['auto_key'],
                'sort_order': item['sort_order'],
                'is_active': True,
                'note_policy': TaskDefinition.NotePolicy.NONE,
            },
        )
        _ensure_platform_checklist(definition, code)
    return None


def _ensure_platform_checklist(definition, code):
    if TaskDefinitionChecklistItem.objects.filter(
        definition=definition,
        organization__isnull=True,
    ).exists():
        return
    labels = DEFAULT_PERIODIC_CHECKLIST.get(code) or ()
    TaskDefinitionChecklistItem.objects.bulk_create([
        TaskDefinitionChecklistItem(
            definition=definition,
            organization=None,
            label=label,
            sort_order=index * 10,
        )
        for index, label in enumerate(labels)
    ])


def default_enabled_for_definition(definition):
    """t4 je naslednikovan t2w-om — nove dodele ne dobijaju aktivan t4."""
    if definition.code == T4_CODE:
        return False
    return True


def activate_periodic_hygiene_for_organization(organization, *, on_date=None):
    """Uključi NP/MP od on_date i povuci t4 bez preklapanja aktivacija.

    Ne dira DONE/MISSED pojave. OPEN pojave t4 ostaju u bazi; tabla ih
    ne prikazuje dok je t4 isključen.
    """
    if on_date is None:
        on_date = task_clock_date()
    ensure_periodic_hygiene_definitions()
    with transaction.atomic():
        _retire_t4(organization, on_date)
        _activate_periodic(organization, WEEKLY_HYGIENE_CODE, on_date)
        _activate_periodic(organization, MONTHLY_HYGIENE_CODE, on_date)


def _retire_t4(organization, on_date):
    org_task = (
        OrganizationTask.objects
        .filter(organization=organization, definition__code=T4_CODE)
        .select_related('definition')
        .first()
    )
    if org_task is None:
        return
    window = (
        org_task.activations
        .filter(ended_on__isnull=True)
        .order_by('started_on')
        .first()
    )
    if window is not None:
        end = on_date - timedelta(days=1)
        if end < window.started_on:
            end = window.started_on
        window.ended_on = end
        window.save(update_fields=['ended_on'])
    if org_task.enabled:
        org_task.enabled = False
        org_task.save()


def _activate_periodic(organization, code, on_date):
    """Uključi NP/MP od on_date; active_from i otvoreni prozor počinju tog dana."""
    definition = TaskDefinition.objects.get(code=code, organization=None)
    org_task, created = OrganizationTask.objects.get_or_create(
        organization=organization,
        definition=definition,
        defaults={
            'enabled': True,
            'active_from': on_date,
        },
    )
    if not created:
        fields = []
        if org_task.active_from != on_date:
            org_task.active_from = on_date
            fields.append('active_from')
        if not org_task.enabled:
            if fields:
                org_task.save(update_fields=fields)
                fields = []
            org_task.enabled = True
            org_task.save()
        elif fields:
            org_task.save(update_fields=fields)

    window = (
        org_task.activations
        .filter(ended_on__isnull=True)
        .order_by('-started_on')
        .first()
    )
    if window is not None and window.started_on != on_date:
        window.started_on = on_date
        window.save(update_fields=['started_on'])
    return org_task


def activation_windows(organization, code):
    org_task = OrganizationTask.objects.filter(
        organization=organization,
        definition__code=code,
    ).first()
    if org_task is None:
        return []
    return list(org_task.activations.order_by('started_on', 'pk'))


def is_hygiene_periodic_definition(definition) -> bool:
    if definition is None:
        return False
    return definition.code in PERIODIC_HYGIENE_CODES


def organization_task_active_on(org_task, day) -> bool:
    """True ako je obaveza aktivna na dati dan (aktivacija + active_from + start objekta)."""
    if org_task is None or day is None:
        return False
    if not org_task.enabled:
        return False
    organization = org_task.organization
    if organization.tasks_started_on and day < organization.tasks_started_on:
        return False
    if org_task.active_from and day < org_task.active_from:
        return False
    for window in org_task.activations.all():
        if window.started_on <= day and (window.ended_on is None or day <= window.ended_on):
            return True
    return False


def organization_task_covers_period(org_task, period_start, period_end) -> bool:
    """True ako je obaveza bila aktivna ceo [period_start, period_end].

    Koristi OrganizationTaskActivation + active_from + Organization.tasks_started_on.
    Ne „popravlja“ scheduler zapise — samo čita pokrivenost.
    """
    if org_task is None or period_start is None or period_end is None:
        return False
    if period_end < period_start:
        return False
    organization = org_task.organization
    if organization.tasks_started_on and period_start < organization.tasks_started_on:
        return False
    if org_task.active_from and period_start < org_task.active_from:
        return False
    for window in org_task.activations.all():
        if window.started_on <= period_start and (
            window.ended_on is None or window.ended_on >= period_end
        ):
            return True
    return False


def checklist_template_for(definition, organization):
    """Šablon stavki za snapshot: org override ako je uključen, inače platform default."""
    if definition is None:
        return []
    base = TaskDefinitionChecklistItem.objects.filter(definition=definition)
    if definition.organization_id is not None:
        return list(base.filter(organization__isnull=True).order_by('sort_order', 'pk'))
    if organization is not None:
        org_task = OrganizationTask.objects.filter(
            organization=organization,
            definition=definition,
        ).first()
        if org_task is not None and org_task.checklist_override:
            return list(
                base.filter(organization=organization).order_by('sort_order', 'pk')
            )
        org_rows = list(
            base.filter(organization=organization).order_by('sort_order', 'pk')
        )
        if org_rows:
            return org_rows
    return list(base.filter(organization__isnull=True).order_by('sort_order', 'pk'))


def replace_org_periodic_checklist(organization, actor, org_task, *, checklist_lines):
    """Sačuvaj per-org checklistu za t2w/t2m (ne dira platform default)."""
    if not can_configure(actor, organization):
        raise PermissionDenied
    if org_task.organization_id != organization.pk:
        raise PermissionDenied
    definition = org_task.definition
    if not is_hygiene_periodic_definition(definition):
        raise ValidationError('Samo t2w/t2m checklista se ovako uređuje.')
    if definition.organization_id is not None:
        raise ValidationError('Očekuje se katalog definicija.')

    from ops.custom_tasks import _parse_checklist

    labels = _parse_checklist(checklist_lines)
    with transaction.atomic():
        TaskDefinitionChecklistItem.objects.filter(
            definition=definition,
            organization=organization,
        ).delete()
        TaskDefinitionChecklistItem.objects.bulk_create([
            TaskDefinitionChecklistItem(
                definition=definition,
                organization=organization,
                label=label,
                sort_order=index * 10,
            )
            for index, label in enumerate(labels)
        ])
        if not org_task.checklist_override:
            org_task.checklist_override = True
            org_task.save(update_fields=['checklist_override'])
    return labels


def complete_hygiene_periodic(organization, user, occurrence, *, when=None, today=None):
    """H3: one-click zatvaranje nije dozvoljeno — potreban checklist tok."""
    _ = when, today
    if organization is None or not can_operate(user, organization):
        raise PermissionDenied('Nemaš pravo rada na ovom objektu.')
    from organizations.archiving import assert_organization_operational
    assert_organization_operational(organization)

    occurrence_id = occurrence.pk if hasattr(occurrence, 'pk') else int(occurrence)
    locked = (
        TaskOccurrence.objects
        .select_related('organization_task__definition')
        .filter(pk=occurrence_id, organization=organization)
        .first()
    )
    if locked is None:
        raise ValidationError('Pojava nije pronađena na ovom objektu.')
    if not is_hygiene_periodic_definition(locked.organization_task.definition):
        raise ValidationError('Ova pojava nije nedeljna/mesečna higijenska kontrola.')
    if locked.status == TaskOccurrence.Status.DONE:
        return locked
    raise ValidationError(
        'Periodična higijena se završava preko checkliste zadatka. '
        'Označi sve stavke, zatim završi kontrolu.'
    )
