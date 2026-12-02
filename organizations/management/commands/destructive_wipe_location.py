"""Namenski development/test wipe — van redovnog UI toka.

Zahteva:
  HASAP_ALLOW_DESTRUCTIVE_WIPE=1
  DEBUG ili test runtime
  SQLite baza (nije production HASAP_ENV)
  --confirm-slug=<organization.slug>
  --i-understand-this-deletes-haccp-history
  --confirm-db-name=<basename lokalne baze>

Ne pokreće se iz HTTP view-ova.
"""

from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from organizations.clients import (
    _wipe_environment_ok,
    destructive_wipe_location_for_tests,
)
from organizations.models import Organization


class Command(BaseCommand):
    help = 'DESTRUKTIVNO: obriši HACCP podatke lokacije (samo test/dev SQLite).'

    def add_arguments(self, parser):
        parser.add_argument('--org-id', type=int, required=True)
        parser.add_argument('--confirm-slug', required=True)
        parser.add_argument(
            '--confirm-db-name',
            required=True,
            help='Basename lokalne SQLite datoteke (npr. db.sqlite3).',
        )
        parser.add_argument(
            '--i-understand-this-deletes-haccp-history',
            action='store_true',
            required=True,
        )

    def handle(self, *args, **options):
        if not getattr(settings, 'HASAP_ALLOW_DESTRUCTIVE_WIPE', False):
            raise CommandError(
                'HASAP_ALLOW_DESTRUCTIVE_WIPE nije uključen. '
                'DEBUG=True nije dovoljno.'
            )
        if not _wipe_environment_ok():
            raise CommandError(
                'Wipe nije dozvoljen: treba DEBUG ili test, SQLite, '
                'i HASAP_ENV ne sme biti production.'
            )
        db_name = Path(str(settings.DATABASES['default'].get('NAME', '')))
        expected = (options['confirm_db_name'] or '').strip()
        if not expected or db_name.name != expected:
            raise CommandError(
                f'Potvrda baze nije tačna (očekivano basename={db_name.name!r}).'
            )
        org = Organization.objects.filter(pk=options['org_id']).first()
        if org is None:
            raise CommandError('Lokacija nije pronađena.')
        try:
            destructive_wipe_location_for_tests(
                org,
                confirm_slug=options['confirm_slug'],
            )
        except Exception as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.WARNING(
            f'Obrisani operativni podaci lokacije {org.slug} (pk={org.pk}).'
        ))
