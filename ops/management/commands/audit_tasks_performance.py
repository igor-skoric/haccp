"""Izolovani performance audit za /zadaci/ (samo merenje, bez izmene logike).

Pokretanje:
  python manage.py audit_tasks_performance
  python manage.py audit_tasks_performance --sizes 10,100,1000
"""

from __future__ import annotations

import json
import re
import statistics
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import connection, connections, reset_queries
from django.template.loader import render_to_string
from django.test.client import RequestFactory
from django.test.utils import CaptureQueriesContext, override_settings
from django.urls import reverse


class Command(BaseCommand):
    help = 'Profiliši /zadaci/ tabove sa N zadataka u izolovanoj SQLite bazi.'

    def add_arguments(self, parser):
        parser.add_argument('--sizes', default='10,100,1000')
        parser.add_argument('--repeats', type=int, default=3)
        parser.add_argument('--json', action='store_true')
        parser.add_argument(
            '--engine',
            choices=('sqlite', 'postgres', 'current'),
            default='sqlite',
            help='sqlite=privremena baza; postgres=HASAP_PG_TEST_*; current=aktivni settings.',
        )
        parser.add_argument(
            '--label',
            default='run',
            help='Oznaka za izlazni JSON (npr. pre / post).',
        )

    def handle(self, *args, **options):
        sizes = [int(p.strip()) for p in str(options['sizes']).split(',') if p.strip()]
        repeats = max(1, int(options['repeats']))
        engine = options['engine']
        label = (options.get('label') or 'run').strip() or 'run'
        db_path = Path(settings.BASE_DIR) / '.tmp_tasks_perf.sqlite3'

        db_conf = None
        if engine == 'sqlite':
            if db_path.exists():
                db_path.unlink()
            db_conf = {
                'ENGINE': 'django.db.backends.sqlite3',
                'NAME': str(db_path),
                'ATOMIC_REQUESTS': False,
                'AUTOCOMMIT': True,
                'CONN_MAX_AGE': 0,
                'CONN_HEALTH_CHECKS': False,
                'OPTIONS': {},
                'TIME_ZONE': settings.TIME_ZONE,
                'USER': '',
                'PASSWORD': '',
                'HOST': '',
                'PORT': '',
                'TEST': {'NAME': None},
            }
        elif engine == 'postgres':
            import os
            password = os.environ.get('HASAP_PG_TEST_PASSWORD', '').strip()
            if not password:
                raise SystemExit('HASAP_PG_TEST_PASSWORD nije postavljen.')
            pg_user = os.environ.get('HASAP_PG_TEST_USER', 'hasap_pg_test').strip() or 'hasap_pg_test'
            pg_host = os.environ.get('HASAP_PG_TEST_HOST', '127.0.0.1').strip() or '127.0.0.1'
            pg_port = os.environ.get('HASAP_PG_TEST_PORT', '5432').strip() or '5432'
            # Namenska baza — ne diraj hasap_pg_test / test_hasap_pg_concurrency.
            pg_name = (
                os.environ.get('HASAP_PG_PERF_NAME', 'hasap_pg_perf_audit').strip()
                or 'hasap_pg_perf_audit'
            )
            self._ensure_postgres_database(
                name=pg_name, user=pg_user, password=password, host=pg_host, port=pg_port,
            )
            db_conf = {
                'ENGINE': 'django.db.backends.postgresql',
                'NAME': pg_name,
                'USER': pg_user,
                'PASSWORD': password,
                'HOST': pg_host,
                'PORT': pg_port,
                'CONN_MAX_AGE': 0,
                'OPTIONS': {},
                'TIME_ZONE': settings.TIME_ZONE,
                'ATOMIC_REQUESTS': False,
                'AUTOCOMMIT': True,
                'CONN_HEALTH_CHECKS': False,
                'TEST': {'NAME': None},
            }

        results = {
            'engine': engine,
            'label': label,
            'measured_at': datetime.now().isoformat(timespec='seconds'),
            'sizes': {},
            'static_findings': self._static_findings(),
            'indexes': self._index_notes(),
            'sqlite_vs_postgres': self._sqlite_vs_pg(),
        }

        # Ne koristi override_settings(DATABASES) — Django upozorava i konekcije
        # ostaju na staroj bazi. Direktni rebind + DEBUG=True za CaptureQueries.
        with override_settings(DEBUG=True):
            if db_conf is not None:
                self._rebind_default_database(db_conf)
                # Sanity: odbij rad ako i dalje gledamo lokalni db.sqlite3.
                active_name = str(connections.databases['default'].get('NAME') or '')
                if engine == 'sqlite' and Path(active_name).resolve() != db_path.resolve():
                    raise SystemExit(
                        f'Audit SQLite nije izolovan (active={active_name}).'
                    )
                if engine == 'postgres' and Path(active_name).name != Path(db_conf['NAME']).name:
                    # NAME je string ime baze, ne path.
                    if active_name != db_conf['NAME']:
                        raise SystemExit(
                            f'Audit PostgreSQL nije izolovan (active={active_name}).'
                        )
                call_command('migrate', run_syncdb=True, verbosity=0)
                from django.db import connection as _conn
                self.stdout.write(
                    self.style.NOTICE(f'Audit DB: {_conn.settings_dict.get("NAME")}')
                )
            else:
                connections.close_all()

            for size in sizes:
                self.stdout.write(self.style.NOTICE(f'\n=== {engine} n={size} ==='))
                org, user, today = self._seed(size)
                size_result = {'n_history': size, 'tabs': {}}
                for tab in ('active', 'done', 'missed'):
                    samples = [
                        self._measure_tab(org, user, today, tab)
                        for _ in range(repeats)
                    ]
                    size_result['tabs'][tab] = self._aggregate(samples)
                    row = size_result['tabs'][tab]
                    self.stdout.write(
                        f"  {tab:7}  total={row['total_ms']:.1f}ms  "
                        f"sql={row['sql_count']} / {row['sql_ms']:.1f}ms  "
                        f"sched={row['scheduler_ms']:.1f}ms  "
                        f"tmpl={row['template_ms']:.1f}ms  "
                        f"dup_groups={row['duplicate_query_groups']}"
                    )
                size_result['inventory'] = self._inventory(org)
                size_result['bottlenecks'] = self._bottlenecks(size_result)
                results['sizes'][str(size)] = size_result

        dump = Path(settings.BASE_DIR) / 'docs' / f'_task_perf_{label}_{engine}.json'
        dump.parent.mkdir(parents=True, exist_ok=True)
        dump.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding='utf-8')
        self.stdout.write(self.style.SUCCESS(f'Raw metrics: {dump}'))
        if options['json']:
            self.stdout.write(json.dumps(results, indent=2, ensure_ascii=False))
        if engine == 'sqlite':
            connections.close_all()
            try:
                db_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _ensure_postgres_database(self, *, name, user, password, host, port):
        """Kreiraj izolovanu PG bazu za audit ako ne postoji (idempotentno)."""
        import psycopg
        with psycopg.connect(
            dbname='postgres',
            user=user,
            password=password,
            host=host,
            port=port,
            autocommit=True,
        ) as conn:
            with conn.cursor() as cur:
                cur.execute('SELECT 1 FROM pg_database WHERE datname = %s', (name,))
                if cur.fetchone() is None:
                    cur.execute(f'CREATE DATABASE "{name}" OWNER "{user}"')

    def _rebind_default_database(self, conf: dict):
        """Forsiraj default konekciju na izolovanu audit bazu."""
        from asgiref.local import Local

        connections.close_all()
        settings.DATABASES = {'default': conf}
        # cached_property + thread-local konekcije zadržavaju stari DSN.
        connections.__dict__.pop('settings', None)
        connections._settings = None
        connections._connections = Local(connections.thread_critical)
        active = connections['default'].settings_dict.get('NAME')
        expected = conf.get('NAME')
        if str(active) != str(expected):
            raise SystemExit(
                f'Neuspešan rebind baze: expected={expected!r} active={active!r}'
            )

    def _purge_perf_org(self, history_n: int):
        from accounts.models import User
        from ops.models import (
            ColdSpot,
            GoodsReceipt,
            HygieneCheck,
            OrganizationTask,
            OrganizationTaskSyncState,
            TaskOccurrence,
            TemperatureDutyObligation,
        )
        from organizations.models import Organization

        name = f'Perf Zadaci {history_n}'
        User.objects.filter(username=f'perf-tasks-{history_n}').delete()
        orgs = list(Organization.objects.filter(name=name))
        if not orgs:
            return
        ids = [o.pk for o in orgs]
        TemperatureDutyObligation.objects.filter(organization_id__in=ids).delete()
        TaskOccurrence.objects.filter(organization_id__in=ids).delete()
        HygieneCheck.objects.filter(organization_id__in=ids).delete()
        GoodsReceipt.objects.filter(organization_id__in=ids).delete()
        ColdSpot.objects.filter(organization_id__in=ids).delete()
        OrganizationTaskSyncState.objects.filter(organization_id__in=ids).delete()
        OrganizationTask.objects.filter(organization_id__in=ids).delete()
        Organization.objects.filter(pk__in=ids).delete()

    def _seed(self, history_n: int):
        from accounts.models import User
        from ops.models import OrganizationTask, TaskDefinition, TaskOccurrence
        from ops.scheduling import BELGRADE, assign_organization_tasks, ensure_occurrences
        from organizations.models import Industry, Organization

        today = datetime(2026, 10, 16, 10, 0, tzinfo=BELGRADE).date()
        industry = Industry.objects.filter(code='kafic').first()
        if industry is None:
            industry = Industry.objects.create(code='kafic-perf', name='Kafić perf')

        # User.organization i TaskOccurrence→OrganizationTask su PROTECT —
        # briši u redosledu koji ne lomi FK.
        self._purge_perf_org(history_n)
        org = Organization.objects.create(
            name=f'Perf Zadaci {history_n}',
            industry=industry,
            tasks_started_on=today - timedelta(days=max(40, history_n + 5)),
        )
        user = User.objects.create_user(
            username=f'perf-tasks-{history_n}',
            password='test-pass',
            organization=org,
            role=User.Role.OWNER,
        )
        assign_organization_tasks(org, on_date=org.tasks_started_on)
        from ops.temperatures import seed_default_cold_spots
        seed_default_cold_spots(org)
        ensure_occurrences(org, today=today)

        daily_tasks = list(
            OrganizationTask.objects
            .filter(
                organization=org,
                enabled=True,
                definition__is_active=True,
                definition__cadence=TaskDefinition.Cadence.DAILY,
            )
            .select_related('definition')
            .order_by('definition__sort_order', 'pk')
        )
        if not daily_tasks:
            raise RuntimeError('Nema dnevnih OrganizationTask za seed.')

        base_day = today - timedelta(days=40 + history_n)
        rows = []
        for i in range(history_n):
            org_task = daily_tasks[i % len(daily_tasks)]
            day = base_day + timedelta(days=i)
            status = (
                TaskOccurrence.Status.DONE if i % 2 == 0 else TaskOccurrence.Status.MISSED
            )
            rows.append(TaskOccurrence(
                organization=org,
                organization_task=org_task,
                cadence=TaskDefinition.Cadence.DAILY,
                period_start=day,
                period_end=day,
                due_at=datetime(
                    day.year, day.month, day.day, 23, 59, tzinfo=BELGRADE,
                ),
                status=status,
                done_by=user if status == TaskOccurrence.Status.DONE else None,
                done_at=(
                    datetime(day.year, day.month, day.day, 18, 0, tzinfo=BELGRADE)
                    if status == TaskOccurrence.Status.DONE else None
                ),
                checklist_snapshotted=True,
            ))
        TaskOccurrence.objects.bulk_create(rows, ignore_conflicts=True)
        return org, user, today

    def _inventory(self, org):
        from ops.models import OrganizationTask, TaskOccurrence

        counts = {
            status: TaskOccurrence.objects.filter(organization=org, status=status).count()
            for status, _label in TaskOccurrence.Status.choices
        }
        return {
            'organization_tasks': OrganizationTask.objects.filter(organization=org).count(),
            'occurrences_by_status': counts,
            'occurrences_total': TaskOccurrence.objects.filter(organization=org).count(),
        }

    def _measure_tab(self, org, user, today, tab: str) -> dict:
        from ops import scheduling, task_board
        from ops.task_board import load_tasks_screen
        from ops.views import tasks_page

        scheduler_ms = 0.0
        align_hygiene_ms = 0.0
        align_temp_ms = 0.0
        real_ensure = scheduling.ensure_occurrences
        real_ensure_display = scheduling.ensure_occurrences_for_display
        real_align_h = task_board.align_completed_hygiene
        real_align_t = task_board.align_temperature_duty

        def timed_ensure(*args, **kwargs):
            nonlocal scheduler_ms
            t0 = time.perf_counter()
            try:
                return real_ensure(*args, **kwargs)
            finally:
                scheduler_ms += (time.perf_counter() - t0) * 1000

        def timed_ensure_display(*args, **kwargs):
            nonlocal scheduler_ms
            # Meri stvarni ensure rad (display wrapper može da skip-uje watermark).
            t0 = time.perf_counter()
            try:
                return real_ensure_display(*args, **kwargs)
            finally:
                # Ako je wrapper pozvao ensure, timed_ensure već sabira; ovde ne dupliraj.
                # Ostavi 0 dodatka — scheduler_ms dolazi iz timed_ensure.
                _ = t0

        def timed_align_h(*a, **k):
            nonlocal align_hygiene_ms
            t0 = time.perf_counter()
            try:
                return real_align_h(*a, **k)
            finally:
                align_hygiene_ms += (time.perf_counter() - t0) * 1000

        def timed_align_t(*a, **k):
            nonlocal align_temp_ms
            t0 = time.perf_counter()
            try:
                return real_align_t(*a, **k)
            finally:
                align_temp_ms += (time.perf_counter() - t0) * 1000

        factory = RequestFactory()
        path = reverse('tasks') if tab == 'active' else f"{reverse('tasks')}?tab={tab}"
        request = factory.get(path)
        request.user = user
        request.tenant = org
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.contrib.sessions.backends.db import SessionStore

        request.session = SessionStore()
        request._messages = FallbackStorage(request)

        reset_queries()
        now_fixed = datetime(2026, 10, 16, 10, 0, tzinfo=scheduling.BELGRADE)
        with (
            patch('ops.task_board.timezone.now', return_value=now_fixed),
            patch('ops.scheduling.ensure_occurrences', side_effect=timed_ensure),
            patch('ops.scheduling.ensure_occurrences_for_display', side_effect=timed_ensure_display),
            patch('ops.task_board.ensure_occurrences_for_display', side_effect=timed_ensure_display),
            patch('ops.task_board.align_completed_hygiene', side_effect=timed_align_h),
            patch('ops.task_board.align_temperature_duty', side_effect=timed_align_t),
            CaptureQueriesContext(connection) as ctx,
        ):
            t0 = time.perf_counter()
            screen = load_tasks_screen(org, tab=tab, page=1, today=today)
            screen_ms = (time.perf_counter() - t0) * 1000
            queries_after_screen = list(ctx.captured_queries)

            context = {
                'nav': 'tasks',
                'tasks_tab': screen['tasks_tab'],
                'for_today': screen['for_today'],
                'hygiene_continue': screen['hygiene_continue'],
                'receiving': screen['receiving'],
                'receiving_available': screen['receiving_available'],
                'task_rows': screen['task_rows'],
                'page_obj': screen['page_obj'],
                'task_counts': screen['counts'],
                'missed_unexplained': screen.get('missed_unexplained', 0),
                'counts_note': screen['counts_note'],
                'from_key': screen['from_key'],
                'can_operate': True,
                'can_configure': True,
                'request': request,
                'user': user,
                'can_pick_org': False,
                'can_switch_location': False,
                'accessible_locations': [],
                'is_impersonating': False,
                'in_location_work': False,
                'tenant_is_archived': False,
                'archive_history_mode': False,
                'operations_resume_on': None,
                'receiving_session': None,
            }
            t1 = time.perf_counter()
            render_to_string('ops/tasks.html', context, request=request)
            template_ms = (time.perf_counter() - t1) * 1000
            all_queries = list(ctx.captured_queries)

        # Full view once more outside the primary CaptureQueriesContext (sanity check).
        with patch('ops.task_board.timezone.now', return_value=now_fixed):
            t2 = time.perf_counter()
            response = tasks_page(request)
            view_ms = (time.perf_counter() - t2) * 1000
            assert response.status_code == 200

        sql_ms = sum(float(q.get('time') or 0) * 1000 for q in queries_after_screen)
        dup_groups, top_dups = self._duplicate_queries(queries_after_screen)
        return {
            'tab': tab,
            'total_ms': screen_ms + template_ms,
            'screen_ms': screen_ms,
            'view_ms': view_ms,
            'template_ms': template_ms,
            'scheduler_ms': scheduler_ms,
            'align_hygiene_ms': align_hygiene_ms,
            'align_temp_ms': align_temp_ms,
            'sql_count': len(queries_after_screen),
            'sql_count_with_template': len(all_queries),
            'sql_ms': sql_ms,
            'duplicate_query_groups': dup_groups,
            'top_duplicate_queries': top_dups[:8],
            'row_count': len(screen['task_rows']),
            'counts': screen['counts'],
        }

    def _aggregate(self, samples):
        def med(key):
            return statistics.median([s[key] for s in samples])

        best = min(samples, key=lambda s: s['total_ms'])
        return {
            'total_ms': med('total_ms'),
            'screen_ms': med('screen_ms'),
            'view_ms': med('view_ms'),
            'template_ms': med('template_ms'),
            'scheduler_ms': med('scheduler_ms'),
            'align_hygiene_ms': med('align_hygiene_ms'),
            'align_temp_ms': med('align_temp_ms'),
            'sql_count': int(med('sql_count')),
            'sql_count_with_template': int(med('sql_count_with_template')),
            'sql_ms': med('sql_ms'),
            'duplicate_query_groups': int(med('duplicate_query_groups')),
            'top_duplicate_queries': best['top_duplicate_queries'],
            'row_count': best['row_count'],
            'counts': best['counts'],
            'samples': len(samples),
        }

    def _duplicate_queries(self, queries):
        norm = []
        for q in queries:
            sql = q.get('sql') or ''
            sql = re.sub(r'\d+', 'N', sql)
            sql = re.sub(r'\s+', ' ', sql).strip()
            norm.append(sql)
        counter = Counter(norm)
        dups = [(sql, n) for sql, n in counter.items() if n > 1]
        dups.sort(key=lambda item: (-item[1], len(item[0])))
        return len(dups), [{'count': n, 'sql': sql[:220]} for sql, n in dups]

    def _bottlenecks(self, size_result):
        notes = []
        for tab, row in size_result['tabs'].items():
            if row['scheduler_ms'] > 20:
                notes.append(
                    f"{tab}: ensure_occurrences ~{row['scheduler_ms']:.0f}ms na GET"
                )
            if row['sql_count'] > 80:
                notes.append(f"{tab}: visok broj SQL upita ({row['sql_count']})")
            if row['duplicate_query_groups'] > 5:
                notes.append(
                    f"{tab}: {row['duplicate_query_groups']} grupa ponovljenih upita"
                )
            if row['align_temp_ms'] > 15:
                notes.append(
                    f"{tab}: align_temperature_duty ~{row['align_temp_ms']:.0f}ms"
                )
        notes.append(
            'Svaki tab zove load_task_board (scheduler + OPEN/MISSED) iako je aktivan samo jedan tab.'
        )
        notes.append(
            'count_missed_occurrences / _missed_occurrence_pks učitavaju sve MISSED u Python.'
        )
        return notes

    def _static_findings(self):
        return [
            'load_tasks_screen uvek zove load_task_board — ensure_occurrences + align_* na svakom GET.',
            'ensure_occurrences: _find_occurrence SELECT po periodu → O(enabled_tasks × lookback=35).',
            '_occurrence_board_qs: select_related + 4 prefetch-a; board učitava sve OPEN+MISSED.',
            'HygieneCheck filter(organization=...) učitava sve checkove objekta.',
            't1: _temperature_duty_ui → temperature_duty_progress(ensure=True) po pojavi.',
            'done: paginacija HISTORY_PAGE_SIZE=20; count_done je .count().',
            'missed: paginacija liste, ali PK filter gradi se od svih MISSED.',
            'Context processor access: accessible_locations(user) po requestu.',
            'Middleware: Tenant, Impersonation, ViewAsReadOnly, ArchiveReadOnly.',
        ]

    def _index_notes(self):
        return {
            'taskoccurrence': [
                'Index (organization, status, period_start) — pokriva tab filtere.',
                'UniqueConstraint periodic (organization, organization_task, period_start).',
                'Nedostaje index (organization, status, done_at) za done sort.',
            ],
            'explain_note': (
                'Lokalno SQLite. Na PostgreSQL: EXPLAIN (ANALYZE) za board OPEN/MISSED, '
                'DONE ORDER BY done_at, MISSED exclude event, _find_occurrence equality.'
            ),
        }

    def _sqlite_vs_pg(self):
        return [
            'SQLite brojevi su donja granica; PG ima veći cost po round-tripu.',
            'N+1 (_find_occurrence) boli više na PG — uklapa se u document latency ~2.7s.',
            'Chrome LCP/document latency ukazuju na TTFB (server), ne na font/CLS.',
        ]
