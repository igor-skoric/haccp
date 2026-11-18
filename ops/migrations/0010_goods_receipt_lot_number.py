from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ops', '0009_periodic_hygiene_tasks'),
    ]

    operations = [
        migrations.AddField(
            model_name='goodsreceiptline',
            name='lot_number',
            field=models.CharField(blank=True, max_length=120, verbose_name='LOT broj'),
        ),
    ]
