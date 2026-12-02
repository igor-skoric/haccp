from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0003_user_phone'),
    ]

    operations = [
        migrations.AlterField(
            model_name='user',
            name='role',
            field=models.CharField(
                choices=[
                    ('platform_admin', 'Administrator platforme'),
                    ('owner', 'Vlasnik'),
                    ('manager', 'Menadžer'),
                    ('staff', 'Zaposleni'),
                ],
                default='staff',
                max_length=32,
            ),
        ),
    ]
