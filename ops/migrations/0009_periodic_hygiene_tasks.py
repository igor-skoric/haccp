from django.db import migrations
from django.utils import timezone


def forwards(apps, schema_editor):
    """Seed t2w/t2m preko historical modela — živi TaskDefinition ima novije kolone."""
    TaskDefinition = apps.get_model('ops', 'TaskDefinition')
    DocumentTemplate = apps.get_model('documents', 'DocumentTemplate')
    Organization = apps.get_model('organizations', 'Organization')
    OrganizationTask = apps.get_model('ops', 'OrganizationTask')
    OrganizationTaskActivation = apps.get_model('ops', 'OrganizationTaskActivation')

    from ops.task_catalog import CATALOG

    periodic = {item['code']: item for item in CATALOG if item['code'] in ('t2w', 't2m')}
    for code in ('t2w', 't2m'):
        item = periodic[code]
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
                'document_id': document.pk if document else None,
                'record_key': item['record_key'] or '',
                'hygiene_line_code': item['hygiene_line_code'] or '',
                'auto_key': item['auto_key'] or '',
                'sort_order': item['sort_order'],
                'is_active': True,
            },
        )

    on_date = timezone.localdate()
    defs = {
        code: TaskDefinition.objects.get(code=code)
        for code in ('t2w', 't2m')
    }
    for organization in Organization.objects.order_by('pk'):
        for code, definition in defs.items():
            org_task, created = OrganizationTask.objects.get_or_create(
                organization_id=organization.pk,
                definition_id=definition.pk,
                defaults={
                    'enabled': True,
                    'active_from': on_date,
                    'weekday': definition.weekday,
                    'monthday': definition.monthday,
                    'due_time': definition.due_time,
                },
            )
            if created or not OrganizationTaskActivation.objects.filter(
                organization_task_id=org_task.pk,
                ended_on__isnull=True,
            ).exists():
                if not org_task.enabled:
                    org_task.enabled = True
                    org_task.save(update_fields=['enabled'])
                OrganizationTaskActivation.objects.get_or_create(
                    organization_task_id=org_task.pk,
                    started_on=on_date,
                    ended_on=None,
                    defaults={},
                )
        t4 = (
            OrganizationTask.objects
            .filter(organization_id=organization.pk, definition__code='t4')
            .first()
        )
        if t4 is not None and t4.enabled:
            open_act = (
                OrganizationTaskActivation.objects
                .filter(organization_task_id=t4.pk, ended_on__isnull=True)
                .order_by('-started_on', '-pk')
                .first()
            )
            if open_act is not None:
                open_act.ended_on = on_date
                open_act.save(update_fields=['ended_on'])
            t4.enabled = False
            t4.save(update_fields=['enabled'])


def backwards(apps, schema_editor):
    TaskDefinition = apps.get_model('ops', 'TaskDefinition')
    OrganizationTask = apps.get_model('ops', 'OrganizationTask')
    OrganizationTaskActivation = apps.get_model('ops', 'OrganizationTaskActivation')

    OrganizationTaskActivation.objects.filter(
        organization_task__definition__code__in=('t2w', 't2m'),
    ).delete()
    OrganizationTask.objects.filter(definition__code__in=('t2w', 't2m')).delete()
    TaskDefinition.objects.filter(code__in=('t2w', 't2m')).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('ops', '0008_goods_receipt_cancel'),
        ('organizations', '0004_tasks_started_on'),
        ('documents', '0002_seed_catalog'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
