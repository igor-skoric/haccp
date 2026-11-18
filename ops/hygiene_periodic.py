"""Katalog, aktivacija i izvršenje periodičnih OB-11 obaveza (NP/MP).

t2w nasledjuje stari t4 confirm. complete_hygiene_periodic završava tekuću
t2w/t2m pojavu bez diranja dnevnog HygieneCheck / HygieneLine.
"""

from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.permissions import can_operate
from ops.models import OrganizationTask, TaskDefinition, TaskOccurrence, task_clock_date
from ops.scheduling import BELGRADE
from ops.task_catalog import CATALOG

WEEKLY_HYGIENE_CODE = 't2w'
MONTHLY_HYGIENE_CODE = 't2m'
T4_CODE = 't4'
T4_SUCCESSOR_CODE = WEEKLY_HYGIENE_CODE
PERIODIC_HYGIENE_CODES = (WEEKLY_HYGIENE_CODE, MONTHLY_HYGIENE_CODE)
PERIODIC_LINE_CODES = frozenset({'hladnjaci', 'prostor'})


def catalog_item(code):
    for item in CATALOG:
        if item['code'] == code:
            return item
    raise KeyError(code)


def ensure_periodic_hygiene_definitions():
    """Idempotentno upiše t2w/t2m u katalog (živi modeli)."""
    from documents.models import DocumentTemplate

    for code in PERIODIC_HYGIENE_CODES:
        item = catalog_item(code)
        document = None
        if item['document_code']:
            document = DocumentTemplate.objects.filter(code=item['document_code']).first()
        TaskDefinition.objects.update_or_create(
            code=item['code'],
            defaults={
                'title': item['title'],
                'kind': item['kind'],
                'cadence': item['cadence'],
                'weekday': item['weekday'],
                'monthday': item['monthday'],
                'due_time': item['due_time'],
                'document': document,
                'record_key': item['record_key'],
                'hygiene_line_code': item['hygiene_line_code'],
                'auto_key': item['auto_key'],
                'sort_order': item['sort_order'],
                'is_active': True,
            },
        )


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
    definition = TaskDefinition.objects.get(code=code)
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
    if definition.code in PERIODIC_HYGIENE_CODES:
        return True
    return (
        definition.record_key == 'hygiene'
        and bool(definition.hygiene_line_code)
        and definition.hygiene_line_code in PERIODIC_LINE_CODES
    )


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


def _require_operate(user, organization):
    if organization is None or not can_operate(user, organization):
        raise PermissionDenied('Nemaš pravo rada na ovom objektu.')


def complete_hygiene_periodic(organization, user, occurrence, *, when=None, today=None):
    """Završi tekuću otvorenu NP/MP pojavu. Idempotentno čuva prvog izvršioca.

    Ne dira HygieneCheck, HygieneLine, t4 ni druge pojave.
    """
    _require_operate(user, organization)
    moment = when or timezone.now()
    if today is None:
        today = timezone.localtime(moment, BELGRADE).date()
    occurrence_id = occurrence.pk if hasattr(occurrence, 'pk') else int(occurrence)

    with transaction.atomic():
        locked = (
            TaskOccurrence.objects
            .select_for_update()
            .select_related('organization_task__definition', 'organization')
            .filter(pk=occurrence_id, organization=organization)
            .first()
        )
        if locked is None:
            raise ValidationError('Pojava nije pronađena na ovom objektu.')

        definition = locked.organization_task.definition
        if not is_hygiene_periodic_definition(definition):
            raise ValidationError('Ova pojava nije nedeljna/mesečna higijenska kontrola.')

        if locked.status == TaskOccurrence.Status.DONE:
            return locked

        if locked.status != TaskOccurrence.Status.OPEN:
            raise ValidationError('Samo otvorena pojava se može završiti.')

        if not (locked.period_start <= today <= locked.period_end):
            raise ValidationError('Samo tekuća pojava se može završiti.')

        org_task = locked.organization_task
        if not organization_task_active_on(org_task, today):
            raise ValidationError('Obaveza nije aktivna.')

        locked.status = TaskOccurrence.Status.DONE
        locked.done_by = user
        locked.done_at = moment
        locked.save(update_fields=['status', 'done_by', 'done_at'])
        return locked
