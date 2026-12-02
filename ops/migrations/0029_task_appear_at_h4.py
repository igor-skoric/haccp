from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ops', '0028_organizationtask_checklist_override'),
    ]

    operations = [
        migrations.AddField(
            model_name='taskdefinition',
            name='appear_time',
            field=models.TimeField(
                blank=True,
                help_text=(
                    'Kad se zadatak prvi put nudi zaposlenima (isti dan kao rok). '
                    'Prazno = dostupan od početka perioda (dosadašnje ponašanje).'
                ),
                null=True,
                verbose_name='vreme pojavljivanja',
            ),
        ),
        migrations.AddField(
            model_name='organizationtask',
            name='appear_time',
            field=models.TimeField(
                blank=True,
                help_text='Override nad definicijom. Prazno = vrednost sa definicije.',
                null=True,
                verbose_name='vreme pojavljivanja',
            ),
        ),
        migrations.AddField(
            model_name='taskoccurrence',
            name='appear_at',
            field=models.DateTimeField(
                blank=True,
                help_text=(
                    'Snimak vremena dostupnosti za ovu pojavu. '
                    'Prazno = dostupno od period_start (nasleđeno ponašanje).'
                ),
                null=True,
                verbose_name='pojavljuje se',
            ),
        ),
    ]
