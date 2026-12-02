"""Sinhronizacija HACCP zadataka (B7) — cron / Task Scheduler ulaz.

Primeri:
  python manage.py sync_haccp_tasks
  python manage.py sync_haccp_tasks --as-of 2026-11-20 --org 12
  python manage.py sync_haccp_tasks --max-catchup-days 14
"""

from datetime import date

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from ops.task_scheduler import (
    DEFAULT_LOCK_MINUTES,
    DEFAULT_MAX_CATCHUP_DAYS,
    sync_all_haccp_tasks,
)


class Command(BaseCommand):
    help = (
        'Sinhronizuje TaskOccurrence i današnji t1 snapshot za aktivne lokacije. '
        'Idempotentno; bezbedno za periodični cron (npr. svakih 5 minuta).'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--as-of',
            dest='as_of',
            default=None,
            help='Lokalni datum Europe/Belgrade (YYYY-MM-DD). Podrazumevano: danas.',
        )
        parser.add_argument(
            '--org',
            dest='org_ids',
            action='append',
            type=int,
            default=None,
            help='Ograniči na organization id (može više puta).',
        )
        parser.add_argument(
            '--max-catchup-days',
            type=int,
            default=DEFAULT_MAX_CATCHUP_DAYS,
            help=f'Maks. dana catch-up po objektu u jednom run-u (default {DEFAULT_MAX_CATCHUP_DAYS}).',
        )
        parser.add_argument(
            '--lock-ttl-minutes',
            type=int,
            default=DEFAULT_LOCK_MINUTES,
            help=f'TTL zaključavanja preklapanja (default {DEFAULT_LOCK_MINUTES}).',
        )
        parser.add_argument(
            '--force',
            action='store_true',
            help='Ignoriši postojeći lock (oprezno; samo ops intervencija).',
        )

    def handle(self, *args, **options):
        as_of = self._parse_as_of(options.get('as_of'))
        now = timezone.now()
        if options.get('force'):
            from ops.models import TaskSchedulerLock
            from ops.task_scheduler import LOCK_SINGLETON
            TaskSchedulerLock.objects.filter(singleton=LOCK_SINGLETON).update(
                holder='',
                locked_at=None,
                expires_at=None,
            )

        run = sync_all_haccp_tasks(
            as_of=as_of,
            now=now,
            organization_ids=options.get('org_ids'),
            max_catchup_days=options['max_catchup_days'],
            lock_ttl_minutes=options['lock_ttl_minutes'],
        )
        self.stdout.write(
            self.style.SUCCESS(
                f'run={run.pk} status={run.status} as_of={run.as_of_date} '
                f'org_ok={run.organizations_ok}/{run.organizations_total} '
                f'failed={run.organizations_failed} '
                f'occ+={run.occurrences_created} obl+={run.obligations_created} '
                f'incomplete_days={run.incomplete_snapshot_days}'
            )
        )
        if run.status in {'failed', 'skipped_locked'}:
            raise CommandError(f'sync_haccp_tasks završen sa statusom {run.status}')

    def _parse_as_of(self, value):
        if not value:
            return None
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise CommandError('--as-of mora biti YYYY-MM-DD') from exc
