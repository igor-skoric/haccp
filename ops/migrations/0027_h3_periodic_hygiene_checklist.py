"""H3: t2w/t2m → CONFIRM + checklist; per-org override na checklist stavkama."""

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


PERIODIC = {
    't2w': (
        'Detaljno čišćenje rashladnih uređaja',
    ),
    't2m': (
        'Ceo prostor — generalno čišćenje',
    ),
}


def forwards(apps, schema_editor):
    TaskDefinition = apps.get_model('ops', 'TaskDefinition')
    ChecklistItem = apps.get_model('ops', 'TaskDefinitionChecklistItem')
    for code, labels in PERIODIC.items():
        definition = TaskDefinition.objects.filter(
            code=code,
            organization__isnull=True,
        ).first()
        if definition is None:
            continue
        definition.kind = 'confirm'
        definition.record_key = ''
        definition.hygiene_line_code = ''
        definition.document_id = None
        definition.note_policy = 'none'
        definition.save(
            update_fields=[
                'kind',
                'record_key',
                'hygiene_line_code',
                'document_id',
                'note_policy',
            ],
        )
        if ChecklistItem.objects.filter(
            definition=definition,
            organization__isnull=True,
        ).exists():
            continue
        ChecklistItem.objects.bulk_create([
            ChecklistItem(
                definition=definition,
                organization=None,
                label=label,
                sort_order=index * 10,
            )
            for index, label in enumerate(labels)
        ])


def backwards(apps, schema_editor):
    TaskDefinition = apps.get_model('ops', 'TaskDefinition')
    ChecklistItem = apps.get_model('ops', 'TaskDefinitionChecklistItem')
    DocumentTemplate = apps.get_model('documents', 'DocumentTemplate')
    document = DocumentTemplate.objects.filter(code='OB-11').first()
    restore = {
        't2w': {'hygiene_line_code': 'hladnjaci', 'weekday': 4, 'monthday': None},
        't2m': {'hygiene_line_code': 'prostor', 'weekday': None, 'monthday': 1},
    }
    for code, meta in restore.items():
        definition = TaskDefinition.objects.filter(
            code=code,
            organization__isnull=True,
        ).first()
        if definition is None:
            continue
        definition.kind = 'record'
        definition.record_key = 'hygiene'
        definition.hygiene_line_code = meta['hygiene_line_code']
        definition.document_id = document.pk if document is not None else None
        definition.save(
            update_fields=[
                'kind',
                'record_key',
                'hygiene_line_code',
                'document_id',
            ],
        )
        ChecklistItem.objects.filter(
            definition=definition,
            organization__isnull=True,
        ).delete()


class Migration(migrations.Migration):

    # PG: AddField + RunPython u istoj atomic transakciji ostavlja pending triggers.
    atomic = False

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('organizations', '0009_b8b_organization_archive'),
        ('ops', '0026_coldspot_configuration_baseline_b8c'),
    ]

    operations = [
        migrations.AddField(
            model_name='taskdefinitionchecklistitem',
            name='organization',
            field=models.ForeignKey(
                blank=True,
                help_text=(
                    'Prazno = podrazumevana stavka kataloga. '
                    'Popunjeno = izmene objekta nad katalogom (npr. t2w/t2m).'
                ),
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name='task_definition_checklist_items',
                to='organizations.organization',
            ),
        ),
        migrations.RunPython(forwards, backwards),
    ]
