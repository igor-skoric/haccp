# A2f: administrativno zatvaranje AlarmEpisode (odvojeno od recovered_at).

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ops', '0030_taskoccurrence_checklist_snapshotted'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='alarmepisode',
            name='administratively_closed_at',
            field=models.DateTimeField(
                blank=True,
                help_text='Zatvaranje bez temperaturne normalizacije (npr. uklonjena oprema).',
                null=True,
                verbose_name='administrativno zatvaranje',
            ),
        ),
        migrations.AddField(
            model_name='alarmepisode',
            name='administratively_closed_by',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name='alarm_episodes_admin_closed',
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name='alarmepisode',
            name='administrative_closure_reason',
            field=models.TextField(
                blank=True,
                verbose_name='razlog administrativnog zatvaranja',
            ),
        ),
        migrations.AddField(
            model_name='alarmepisode',
            name='administrative_food_disposition',
            field=models.TextField(
                blank=True,
                help_text='Uključujući obrazloženje ako hrane nije bilo.',
                verbose_name='postupanje sa hranom',
            ),
        ),
        migrations.AddField(
            model_name='alarmepisode',
            name='administrative_actions_taken',
            field=models.TextField(
                blank=True,
                verbose_name='preduzete aktivnosti',
            ),
        ),
        migrations.AddIndex(
            model_name='alarmepisode',
            index=models.Index(
                fields=['organization', 'administratively_closed_at'],
                name='alarmeep_org_admin_close',
            ),
        ),
        migrations.RemoveConstraint(
            model_name='alarmepisode',
            name='uniq_open_alarm_episode_source',
        ),
        migrations.AddConstraint(
            model_name='alarmepisode',
            constraint=models.UniqueConstraint(
                condition=models.Q(
                    ('administratively_closed_at__isnull', True),
                    ('recovered_at__isnull', True),
                ),
                fields=('organization', 'cold_spot', 'parameter', 'source'),
                name='uniq_open_alarm_episode_source',
            ),
        ),
    ]
