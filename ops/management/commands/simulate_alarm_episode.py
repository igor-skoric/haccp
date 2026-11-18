"""
Bezbedna simulacija jedne alarmne epizode bez fizičkog senzora.

Ne pokreće se automatski. Primer:

  python manage.py simulate_alarm_episode --org-id=1 --spot-id=1
  python manage.py simulate_alarm_episode --org-id=1 --spot-id=1 --apply

Podrazumevano dry-run koristi process_observations(..., dry_run=True)
unutar jedne atomic transakcije sa rollback-om — bez trajnog upisa.
"""

from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from ops.alarm_episodes import ObservationInput, process_observations
from ops.models import AlarmEpisode, AlarmObservation, ColdSpot, MeasurementParameter
from organizations.models import Organization


class Command(BaseCommand):
    help = 'Simulira kontrolisan temperaturni incident (dry-run podrazumevano).'

    def add_arguments(self, parser):
        parser.add_argument('--org-id', type=int, required=True)
        parser.add_argument('--spot-id', type=int, required=True)
        parser.add_argument(
            '--apply',
            action='store_true',
            help='Stvarno upiši očitavanja i epizodu. Bez ovoga samo dry-run (rollback).',
        )

    def handle(self, *args, **options):
        try:
            org = Organization.objects.get(pk=options['org_id'])
        except Organization.DoesNotExist as exc:
            raise CommandError('Objekat ne postoji.') from exc
        try:
            spot = ColdSpot.objects.get(pk=options['spot_id'], organization=org)
        except ColdSpot.DoesNotExist as exc:
            raise CommandError('Merna pozicija ne postoji na objektu.') from exc

        now = timezone.now()
        plan = [
            (Decimal('12.0'), now - timedelta(minutes=20)),
            (Decimal('13.0'), now - timedelta(minutes=10)),
            (Decimal('12.5'), now - timedelta(minutes=5)),
        ]
        observations = [
            ObservationInput(
                cold_spot=spot,
                value=value,
                measured_at=when,
                parameter=MeasurementParameter.TEMPERATURE,
                external_measurement_id=f'sim-{org.pk}-{spot.pk}-{int(when.timestamp())}',
            )
            for value, when in plan
        ]

        before_eps = AlarmEpisode.objects.filter(organization=org).count()
        before_obs = AlarmObservation.objects.filter(organization=org).count()

        self.stdout.write(
            f'Plan: {org} · {spot} · {len(plan)} odstupajuća očitavanja '
            f'(tolerancija {spot.alarm_tolerance_minutes} min).'
        )

        apply = bool(options['apply'])
        process_observations(org, observations, dry_run=not apply)

        after_eps = AlarmEpisode.objects.filter(organization=org).count()
        after_obs = AlarmObservation.objects.filter(organization=org).count()

        if not apply:
            if after_eps != before_eps or after_obs != before_obs:
                raise CommandError(
                    'Dry-run je ostavio trajne izmene — prekini i proveri transakcije.'
                )
            self.stdout.write(self.style.WARNING(
                'Dry-run OK: nema trajnog upisa. Dodaj --apply za stvarni upis.'
            ))
            return

        self.stdout.write(self.style.SUCCESS(
            f'Simulacija upisana. Epizode: {before_eps} → {after_eps}, '
            f'očitavanja: {before_obs} → {after_obs}.'
        ))
