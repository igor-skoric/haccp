from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('organizations', '0009_b8b_organization_archive'),
    ]

    operations = [
        migrations.AlterField(
            model_name='membership',
            name='role',
            field=models.CharField(
                choices=[
                    ('owner', 'Vlasnik'),
                    ('manager', 'Menadžer'),
                    ('staff', 'Zaposleni'),
                ],
                max_length=32,
                verbose_name='uloga',
            ),
        ),
    ]
