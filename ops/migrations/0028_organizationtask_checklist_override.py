from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ops', '0027_h3_periodic_hygiene_checklist'),
    ]

    operations = [
        migrations.AddField(
            model_name='organizationtask',
            name='checklist_override',
            field=models.BooleanField(
                default=False,
                help_text=(
                    'Za katalog (npr. t2w/t2m): objekat koristi sopstvene stavke umesto '
                    'podrazumevanih. Prazna lista ostaje prazna i ne vraća se na katalog.'
                ),
                verbose_name='sopstvena checklista',
            ),
        ),
    ]
