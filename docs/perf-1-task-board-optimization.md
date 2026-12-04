# PERF-1: `/zadaci/` backend optimization

**Datum:** 2026-12-03 (Europe/Belgrade)  
**Obim:** backend putanja `tasks_page` → `load_tasks_screen` / `load_task_board` / `ensure_occurrences` / temperature duty.  
**Ograničenja poštovana:** bez UI redesign-a, bez izmene Task Engine semantike, bez nasumičnog caching-a, bez brisanja istorije, bez slabljenja tenant izolacije, bez izmene produkcionih podataka, bez deployment-a.

Izvor baseline-a: `docs/task-performance-audit.md`.  
Harness: `python manage.py audit_tasks_performance --engine {sqlite|postgres} --label post`.

---

## Rezime

| Metrika (n=10, medijana) | Pre (SQLite) | Posle (SQLite) | Posle (PostgreSQL) |
|--------------------------|-------------:|---------------:|-------------------:|
| Aktivni SQL # | 660 | **100** (−85%) | **101** |
| Završeni SQL # | 741 | **88** (−88%) | **88** |
| Propušteni SQL # | 826 | **114** (−86%) | **114** |
| Aktivni total ms | 462 | **65** (−86%) | **116** |
| Završeni total ms | 553 | **69** (−87%) | **121** |
| Propušteni total ms | 622 | **99** (−84%) | **158** |

`client.get` (middleware + CP) lokalno posle PERF-1: active≈188 · done≈168 · missed≈134 (ranije ~660–966).

---

## 1. Baseline (pre)

Iz `docs/task-performance-audit.md` (SQLite, 3× medijana, `load_tasks_screen` + template).

### n = 10

| Tab | Total ms | SQL # | SQL ms | Scheduler | Template |
|-----|--------:|------:|-------:|----------:|---------:|
| Aktivni | 462 | 660 | 62 | 49 | 6.7 |
| Završeni | 553 | 741 | 46 | 53 | 5.9 |
| Propušteni | 622 | 826 | 78 | 51 | 7.8 |

### n = 100

| Tab | Total ms | SQL # | SQL ms | Scheduler | Template |
|-----|--------:|------:|-------:|----------:|---------:|
| Aktivni | 515 | 660 | 31 | 50 | 5.9 |
| Završeni | 676 | 966 | 63 | 51 | 6.3 |
| Propušteni | 649 | 826 | 16 | 52 | 6.8 |

### n = 1000

| Tab | Total ms | SQL # | SQL ms | Scheduler | Template |
|-----|--------:|------:|-------:|----------:|---------:|
| Aktivni | 609 | 660 | 46 | 51 | 6.6 |
| Završeni | 845 | 966 | 46 | 51 | 6.7 |
| Propušteni | 899 | 826 | 62 | 54 | 7.1 |

**PostgreSQL pre:** isti N+1 obrasci (isti SQL #). Wall-clock na PG nije meren pre izmene koda; očekivano je bilo znatno sporije zbog round-trip latency (audit § SQLite vs PostgreSQL). Posle-merenje na PG je obavezno i urađeno ispod.

---

## 2. Batch scheduler (`ensure_occurrences`)

**Fajl:** `ops/scheduling.py`

- `_existing_occurrence_map`: jedan SELECT za prozor lookback-a → mapa `(organization_task_id, period_start) → pk`.
- Petlja perioda koristi mapu umesto `_find_occurrence` SELECT-a po periodu.
- `_find_occurrence` ostaje za IntegrityError / race put.
- Sačuvano: activation period pravila, snapshot-at-create, `appear_at`, MISSED semantika, idempotentnost, `transaction.atomic`, PG concurrency put (IntegrityError → find).

---

## 3. Temperaturne obaveze

**Fajlovi:** `ops/temperature_duty.py`, `ops/task_board.py`

- Istorijski DONE/MISSED/CANCELLED: `temperature_duty_progress(..., ensure=False, accept=False)` i čitanje snimka za **`occurrence.period_start`** (ne board `today`).
- OPEN: `ensure=True` uz request-scope dedup (`begin_duty_ensure_scope` / `_duty_ensure_keys`).
- Manual / sensor / mixed režim ne dira se.

---

## 4. Tab-scoped loading

**Fajl:** `ops/task_board.py` → `_load_tasks_screen_inner`

| Tab | Šta se učitava |
|-----|----------------|
| `active` | board OPEN (+ align hygiene/temp); bez cele MISSED istorije |
| `done` | paginirani DONE (20); board bez align (samo brojač aktivnih + receiving) |
| `missed` | paginirani MISSED (20) posle `_missed_occurrence_pks`; board bez align |

Brojači: `done` = `COUNT(*)`; `missed` = postojeća semantika (`organization_task_covers_period`); `active` iz board-a.  
Paginacija istorije zadržana (`HISTORY_PAGE_SIZE=20`) i primenjena pre `_present`.

---

## 5. Scheduler na GET (stale-check)

**Fajl:** `ops/scheduling.py` → `ensure_occurrences_for_display`

Minimalan mehanizam (bez Redis/Celery):

1. **Request dedup:** isti `(org, today)` se ne obrađuje dvaput u istom requestu.
2. **Cron watermark:** ako `OrganizationTaskSyncState.last_success_date >= today`, GET **ne** zove `ensure_occurrences` (cron je pokrio dan).
3. Ako watermark fali / kasni → GET i dalje radi ensure (oporavak).
4. GET fallback **nije uklonjen** dok produkcioni cron ne bude potvrđen.

### Cron / watermark status

| Stavka | Status |
|--------|--------|
| Komanda `sync_haccp_tasks` | Postoji; B7 testovi pokrivaju watermark, lock, catch-up |
| Model `OrganizationTaskSyncState.last_success_date` | Pouzdan watermark po org |
| Produkcijski cron `*/5` | **Nije potvrđen iz ovog run-a** (nema deploy/SSH); ostaje ops checklist (`docs/ops-task-scheduler.md`, `docs/deployment-readiness.md`) |
| GET fallback | Zadržan + stale-check |

---

## 6. Merenja posle (identičan harness)

Metodologija: 3 ponavljanja → medijana; `screen` = `load_tasks_screen`; `template` = `render_to_string('ops/tasks.html')`; `scheduler_ms` = vreme u `ensure_occurrences`; izolovane baze `.tmp_tasks_perf.sqlite3` / `hasap_pg_perf_audit`.

Raw JSON: `docs/_task_perf_post_sqlite.json`, `docs/_task_perf_post_postgres.json`.

### SQLite — posle

#### n = 10

| Tab | Total ms | SQL # | SQL ms | Scheduler | Template | View ms | Δ SQL vs pre | Δ total vs pre |
|-----|--------:|------:|-------:|----------:|---------:|--------:|-------------:|---------------:|
| Aktivni | 64.6 | 100 | 0 | 6.6 | 6.7 | 63.7 | **−85%** | **−86%** |
| Završeni | 69.4 | 88 | 15 | 7.2 | 6.2 | 65.7 | **−88%** | **−87%** |
| Propušteni | 98.5 | 114 | 15 | 5.6 | 6.7 | 133.7 | **−86%** | **−84%** |

#### n = 100

| Tab | Total ms | SQL # | SQL ms | Scheduler | Template | View ms | Δ SQL | Δ total |
|-----|--------:|------:|-------:|----------:|---------:|--------:|------:|--------:|
| Aktivni | 67.4 | 100 | 0 | 5.3 | 6.2 | 65.9 | −85% | −87% |
| Završeni | 111.1 | 148 | 0 | 5.0 | 6.1 | 111.3 | −85% | −84% |
| Propušteni | 121.3 | 114 | 16 | 7.1 | 8.8 | 169.8 | −86% | −81% |

#### n = 1000

| Tab | Total ms | SQL # | SQL ms | Scheduler | Template | View ms | Δ SQL | Δ total |
|-----|--------:|------:|-------:|----------:|---------:|--------:|------:|--------:|
| Aktivni | 85.8 | 100 | 0 | 5.0 | 6.7 | 126.6 | −85% | −86% |
| Završeni | 141.1 | 148 | 16 | 6.9 | 6.4 | 155.0 | −85% | −83% |
| Propušteni | 220.6 | 114 | 15 | 6.1 | 8.4 | 249.9 | −86% | −75% |

### PostgreSQL — posle (obavezno)

#### n = 10

| Tab | Total ms | SQL # | SQL ms | Scheduler | Template | View ms |
|-----|--------:|------:|-------:|----------:|---------:|--------:|
| Aktivni | 115.7 | 101 | 47 | 7.6 | 10.0 | 111.5 |
| Završeni | 120.6 | 88 | 47 | 8.2 | 10.9 | 114.4 |
| Propušteni | 157.7 | 114 | 108 | 7.8 | 11.3 | 173.4 |

#### n = 100

| Tab | Total ms | SQL # | SQL ms | Scheduler | Template | View ms |
|-----|--------:|------:|-------:|----------:|---------:|--------:|
| Aktivni | 118.1 | 101 | 32 | 8.8 | 10.1 | 122.1 |
| Završeni | 209.4 | 148 | 95 | 9.0 | 10.9 | 211.9 |
| Propušteni | 159.6 | 114 | 79 | 10.1 | 10.6 | 177.2 |

#### n = 1000

| Tab | Total ms | SQL # | SQL ms | Scheduler | Template | View ms |
|-----|--------:|------:|-------:|----------:|---------:|--------:|
| Aktivni | 178.0 | 101 | 63 | 8.9 | 9.1 | 152.0 |
| Završeni | 256.3 | 148 | 79 | 9.5 | 10.8 | 264.1 |
| Propušteni | 244.7 | 114 | 78 | 9.6 | 10.1 | 291.5 |

**Napomena:** SQL # na PG ≈ SQLite posle (isti ORM put). Wall time na PG i dalje veći zbog latency, ali red veličine je ~0.1–0.3 s umesto očekivanih 1.5–3.5 s+ pri starom N+1.

---

## 7. Regresioni testovi

**Fajl:** `ops/tests/test_tasks_perf_regression.py`

- Query budget (client.get + middleware): active ≤ 220 · done ≤ 220 · missed ≤ 180  
- Brojači konzistentni across tabova  
- Batch ensure idempotent ≤ 40 SQL  
- Watermark: skip ensure kad `last_success_date >= today`; radi ensure kad je stale  

Ciljani suite (screen / scheduler / duty / perf): **OK** pre full suite.

Full SQLite / PostgreSQL / PG concurrency inventar — rezultati u §8 (popunjava se po završetku run-ova).

---

## 8. Suite rezultati

Pokrenuto sa `DJANGO_DEBUG=1` i `DJANGO_SECURE_SSL_REDIRECT=0` (lokalni `.env` inače forsira SSL redirect).

| Suite | Rezultat |
|-------|----------|
| SQLite full | **851 / 0 FAIL / 36 skip · EXIT=0** (~646 s) |
| PostgreSQL full (`haccp.settings_postgres_test`) | **851 / 0 FAIL / 1 skip · EXIT=0** (~1177 s) |
| PG concurrency inventar | **37/37 · EXIT=0** (~78 s) |

Concurrency inventar: B9 (10), alarm concurrency (7), t1 duty/evidence (2), manual alarm (1), OB-01 number (1), late rebuild (1), A2c (1), A2e (3), A2f (2), P1a (2), checklist snapshot (1), H2 (2), H3 (1), H4 (1), **B8CConcurrentConfigTests (2)** = **37**.

Prethodni PERF-1 run je greškom izostavio `ops.tests.test_b8c_coldspot_configuration.B8CConcurrentConfigTests` (2 testa) — sada pokrenuti i OK.

---

## 11. Pre-deploy provere (2026-12-03)

### `ensure_cold_spots` vs seed

- Runtime `ensure_cold_spots`: **samo čita** aktivne pozicije + zove `ensure_temperature_duty_obligations` — **ne** kreira podrazumevane pozicije (objekat kreće od nule; B8C).
- Testovi/demo koriste eksplicitni `seed_default_cold_spots`.
- Prva merena pozicija: `create_measurement_position` → `sync_temperature_duty_obligation_for_spot` (write path) — obaveza nastaje odmah, bez oslanjanja na GET watermark.
- 0 pozicija → t1 CANCELLED N/A; nova pozicija dok je OPEN → dodaje obligation (postojeći duty testovi OK).

### Watermark + ista-dan izmena zadatka

- Cron watermark (`last_success_date >= today`) i dalje može da skip-uje GET ensure.
- **Fix:** `invalidate_task_sync_watermark` na `OrganizationTask.save` kad se menja enabled/raspored/aktivacija (watermark −1 dan).
- Regresija: `test_enable_task_after_watermark_invalidates_and_creates`.

### `/danas/` i zajednički board

- `today` → `ensure_cold_spots` + `load_task_board` (isti ensure_for_display + align).
- `ops.tests.test_today_ux` + `test_task_screens` + B8C: **OK**.

### Istorijski GET

- DONE/MISSED: `temperature_duty_progress(..., ensure=False)`; status/done_at/done_by nepromenjeni.
- Regresija: `test_history_done_tab_does_not_call_duty_ensure`.

---

## 9. Izmenjeni fajlovi

| Fajl | Uloga |
|------|--------|
| `ops/scheduling.py` | batch mapa; `ensure_occurrences_for_display` + watermark + request dedup |
| `ops/temperature_duty.py` | request-scope duty ensure dedup |
| `ops/task_board.py` | tab-scoped load; history `ensure=False`; duty day = period_start |
| `ops/management/commands/audit_tasks_performance.py` | `--engine` / `--label`; izolovan rebind DB |
| `ops/tests/test_tasks_perf_regression.py` | query budgets + watermark testovi |
| `ops/tests/test_task_screens.py` | sitne prilagodbe (seed / copy) iz ranijeg rada |

---

## 10. Šta nije urađeno (namerno / follow-up)

- Uklanjanje GET fallback-a (čeka potvrdu produkcionog cron-a).
- Redis / Celery / novi scheduler.
- Denormalizovani `counts_as_missed` flag (P1 iz audita).
- Novi index `(organization_id, status, done_at DESC)` — predlog ostaje.
- Deploy / migracija produkcije.
