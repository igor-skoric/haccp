"""
Etapa 3B — dry-run / kontrolisani apply legacy OB-10 → AlarmEpisode.

  python manage.py plan_manual_episode_backfill
  python manage.py plan_manual_episode_backfill --org-id=4
  python manage.py plan_manual_episode_backfill --apply --confirm-local-dev

Apply zahteva oba flaga, lokalni SQLite + DEBUG, 0 konflikata i poklapanje
sa Etapa 3A baseline-om (osim uz --skip-baseline-check).
"""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from ops.manual_episode_backfill import (
    STAGE_3A_BASELINE,
    apply_manual_episode_backfill,
    format_backfill_plan,
    plan_manual_episode_backfill,
    plan_matches_baseline,
)
from ops.models import AlarmEpisode, AlarmEpisodeReaction, AlarmObservation
from organizations.models import Organization


class Command(BaseCommand):
    help = 'Dry-run / apply: legacy ručna OOR merenja → AlarmEpisode.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--org-id',
            type=int,
            default=None,
            help='Samo jedna organizacija (inače sve, odvojeno po tenant-u).',
        )
        parser.add_argument(
            '--apply',
            action='store_true',
            help='Stvarni upis (zahteva i --confirm-local-dev).',
        )
        parser.add_argument(
            '--confirm-local-dev',
            action='store_true',
            help='Potvrda da je cilj lokalna razvojna baza (ne produkcija).',
        )
        parser.add_argument(
            '--skip-baseline-check',
            action='store_true',
            help='Preskoči poređenje sa Etapa 3A baseline brojevima (samo lokalni testovi).',
        )

    def _assert_local_dev_target(self):
        db = settings.DATABASES['default']
        engine = db.get('ENGINE', '')
        name = str(db.get('NAME') or '')
        if 'sqlite3' not in engine:
            raise CommandError(
                f'Apply dozvoljen samo na lokalnom SQLite-u. ENGINE={engine}'
            )
        if not settings.DEBUG:
            raise CommandError('Apply zabranjen dok DEBUG=False.')
        resolved = Path(name).resolve()
        if resolved.name != 'db.sqlite3':
            raise CommandError(
                f'Neočekivano ime baze za lokalni apply: {resolved}'
            )
        # Mora biti unutar project tree (spreči slučajni drugi sqlite put).
        project = Path(settings.BASE_DIR).resolve()
        try:
            resolved.relative_to(project)
        except ValueError as exc:
            raise CommandError(
                f'Baza nije u projektnom direktorijumu: {resolved}'
            ) from exc
        return resolved

    def handle(self, *args, **options):
        apply = bool(options['apply'])
        if apply and not options['confirm_local_dev']:
            raise CommandError(
                'Za apply dodaj --confirm-local-dev (zaštita od slučajnog pokretanja).'
            )

        db_path = None
        if apply:
            db_path = self._assert_local_dev_target()
            self.stdout.write(f'Ciljna baza: sqlite3 · {db_path}')

        org = None
        if options['org_id'] is not None:
            try:
                org = Organization.objects.get(pk=options['org_id'])
            except Organization.DoesNotExist as exc:
                raise CommandError('Organizacija ne postoji.') from exc

        before = (
            AlarmEpisode.objects.count(),
            AlarmObservation.objects.count(),
            AlarmEpisodeReaction.objects.count(),
            AlarmEpisode.objects.filter(source=AlarmEpisode.Source.SENSOR).count(),
        )

        plan = plan_manual_episode_backfill(organization=org)
        self.stdout.write(format_backfill_plan(plan))

        if plan.conflicts:
            raise CommandError(
                f'Nerešeni konflikti ({len(plan.conflicts)}) — apply / nastavak zabranjen.'
            )

        if apply and not options['skip_baseline_check'] and org is None:
            diffs = plan_matches_baseline(plan)
            if diffs:
                raise CommandError(
                    'Dry-run odstupa od Etapa 3A baseline — apply zaustavljen:\n  - '
                    + '\n  - '.join(diffs)
                )
            self.stdout.write(
                self.style.SUCCESS(
                    'Baseline OK: '
                    + ', '.join(f'{k}={v}' for k, v in STAGE_3A_BASELINE.items())
                )
            )

        if not apply:
            after = (
                AlarmEpisode.objects.count(),
                AlarmObservation.objects.count(),
                AlarmEpisodeReaction.objects.count(),
                AlarmEpisode.objects.filter(source=AlarmEpisode.Source.SENSOR).count(),
            )
            if after != before:
                raise CommandError('Dry-run je izmenio bazu — prekini.')
            self.stdout.write(self.style.SUCCESS('Dry-run OK — baza neizmenjena.'))
            return

        result = apply_manual_episode_backfill(plan, dry_run=False)
        self.stdout.write(
            f'APPLY: episodes={result.created_episodes} '
            f'observations={result.created_observations} '
            f'reactions={result.created_reactions} '
            f'skipped={result.skipped_incidents} '
            f'ids={result.episode_ids}'
        )

        after_sensor = AlarmEpisode.objects.filter(
            source=AlarmEpisode.Source.SENSOR,
        ).count()
        if after_sensor != before[3]:
            raise CommandError(
                'Sensor epizode su se promenile tokom manual backfill — proveri rollback.'
            )

        self.stdout.write(self.style.SUCCESS('Apply završen.'))
