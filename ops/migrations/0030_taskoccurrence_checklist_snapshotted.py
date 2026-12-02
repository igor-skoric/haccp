from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ops', '0029_task_appear_at_h4'),
    ]

    operations = [
        migrations.AddField(
            model_name='taskoccurrence',
            name='checklist_snapshotted',
            field=models.BooleanField(
                default=False,
                help_text=(
                    'True = snapshot formiran pri create (ili legacy backfill). '
                    'Namerno prazna lista ostaje prazna; šablon se više ne čita. '
                    'False + bez stavki = stari OPEN pre snapshot-at-create.'
                ),
                verbose_name='checklist snimljen',
            ),
        ),
    ]
