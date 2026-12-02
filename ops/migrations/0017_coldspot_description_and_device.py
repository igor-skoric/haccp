from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ops', '0016_alarm_episode_source_and_measured_at'),
    ]

    operations = [
        migrations.AddField(
            model_name='coldspot',
            name='description',
            field=models.TextField(blank=True, default='', verbose_name='opis'),
        ),
        migrations.AddField(
            model_name='coldspot',
            name='device_id',
            field=models.CharField(
                blank=True,
                default='',
                help_text='Prazno: pozicija se meri samo ručno. Popunjeno: isti ručni unos ostaje, a kasniji prijem sa uređaja ide na ovaj ID.',
                max_length=64,
                verbose_name='ID uređaja',
            ),
        ),
        migrations.AlterField(
            model_name='coldspot',
            name='group_name',
            field=models.CharField(blank=True, default='', max_length=80, verbose_name='grupa'),
        ),
        migrations.AddConstraint(
            model_name='coldspot',
            constraint=models.UniqueConstraint(
                condition=~models.Q(device_id=''),
                fields=('organization', 'device_id'),
                name='uniq_cold_spot_device',
            ),
        ),
    ]
