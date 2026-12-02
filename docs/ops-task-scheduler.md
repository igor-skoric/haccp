# HACCP Task Scheduler (B7)

Request-nezavisna sinhronizacija periodičnih zadataka i dnevnog t1 snimka.

## Komanda

```bash
python manage.py sync_haccp_tasks
python manage.py sync_haccp_tasks --as-of YYYY-MM-DD
python manage.py sync_haccp_tasks --org 12 --org 34
python manage.py sync_haccp_tasks --max-catchup-days 14
python manage.py sync_haccp_tasks --force   # samo ops intervencija
```

Koristi postojeće servise:

- `ops.scheduling.ensure_occurrences`
- `ops.temperature_duty.ensure_temperature_duty_obligations`
- `ops.temperature_duty.close_temperature_duty_if_complete`

UI (`load_task_board`) ostaje rezervni put — isti servisi.

Vremenska zona: **Europe/Belgrade** (nema per-org zone).

## Šta radi

1. Zaključava singleton lock (sprečava preklapanje cron-ova).
2. Za svaku lokaciju sa `tasks_started_on`:
   - incremental catch-up od `OrganizationTaskSyncState.last_success_date`;
   - prvi run obrađuje samo današnji dan (ne izmišlja istoriju pre uvođenja schedulera);
   - formira **današnji** t1 snapshot;
   - ne rekonstruiše prošle `TemperatureDutyObligation` iz trenutne konfiguracije;
   - beleži nepotpune snimke (MISSED bez obaveza) u `incomplete_snapshot_dates`.
3. Greška jedne org ne zaustavlja ostale; watermark neuspele org se ne pomera.
4. Piše `TaskSchedulerRun` + log `ops.task_scheduler`.

## Lookback 35 dana

`LOOKBACK_DAYS=35` i dalje važi za request-driven pozive.

Scheduler catch-up ide **dan-po-dan** od watermark-a, u chunk-ovima (`--max-catchup-days`, default 14), pa može da nadoknadi i >35 dana bez jednog ogromnog upita.

Prošli dan bez snimka **nije** dokaz nula pozicija i **ne** popunjava se iz današnjih ColdSpot-ova.

## Monitoring

- Admin: `TaskSchedulerRun`, `OrganizationTaskSyncState`, `TaskSchedulerLock`
- Logovi: logger `ops.task_scheduler` (bez lozinki / PII)

## Lokalni Windows

Ručno:

```bat
cd /d D:\projects\hasap
.\.venv\Scripts\activate
python manage.py sync_haccp_tasks
```

Task Scheduler (opciono):

- Program: `D:\projects\hasap\.venv\Scripts\python.exe`
- Arguments: `manage.py sync_haccp_tasks`
- Start in: `D:\projects\hasap`
- Trigger: svakih 5 minuta
- Koristi isti venv / env kao development

## Linux / VPS / cPanel (primer, placeholderi)

```cron
*/5 * * * * cd /path/to/hasap && /path/to/venv/bin/python manage.py sync_haccp_tasks >> /path/to/logs/sync_haccp_tasks.log 2>&1
```

Preporuke:

- `DJANGO_SETTINGS_MODULE=haccp.settings` (ili produkcioni modul)
- env fajl sa tajnama **nije** u logu komande
- flock / DB lock već sprečava preklapanje; cron i dalje može `*/5`
- Ne aktivirati produkcioni cron iz ovog dokumenta automatski

## ColdSpot deaktivacija

Koristiti `ops.temperatures.set_cold_spot_active` — pre deaktivacije formira današnji snapshot.
