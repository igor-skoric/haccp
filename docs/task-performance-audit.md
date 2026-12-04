# Performance audit: `/zadaci/`

**Datum merenja:** 2026-12-03 (Europe/Belgrade)  
**Obim:** samo analiza i merenje — bez izmene Task Engine poslovne logike, istorije, snapshot-a, dozvola ili tenant izolacije.  
**Alat:** `python manage.py audit_tasks_performance` (izolovana privremena SQLite baza, `DEBUG=True` samo lokalno).  
**Produkcijski signal (Chrome):** LCP 4.12 s · INP 25 ms · CLS 0 · Document request latency ušteda ~2.76 s → **TTFB / server**, ne layout/font.

## Rezime

`/zadaci/` na svakom GET-u (sva tri taba) radi **mutate-on-read scheduler** (`ensure_occurrences`) + **puni OPEN/MISSED board** + **teške temperature-duty ensure petlje**. Lokalno SQLite: **~660–966 SQL upita** po tabu, template ~7 ms. Na PostgreSQL isti N+1 round-tripovi lako objasne **~2–3 s document latency**.

Glavna uska grla (redom uticaja):

1. Stotine ponovljenih `TemperatureDutyObligation` / cold-spot upita iz `temperature_duty_progress(ensure=True)` dok se prezentuje board (uključujući istorijske MISSED `t1`).
2. `ensure_occurrences` na svakom GET-u: `_find_occurrence` = SELECT po periodu → O(enabled_tasks × lookback_days≈35).
3. Svaki tab zove `load_task_board` i brojače svih statusa, iako je UI jedan tab.
4. `count_missed_occurrences` / `_missed_occurrence_pks` učitavaju **sve** MISSED u Python (bez SQL paginacije brojača).
5. Board queryset učitava **sve** OPEN+MISSED pojave objekta (ne samo „danas“ / page).

---

## Arhitektura requesta

```
tasks_page (ops/views.py)
  └─ load_tasks_screen (ops/task_board.py)
       ├─ load_task_board          # UVEK, za svaki tab
       │    ├─ ensure_occurrences # scheduler, lookback 35 dana
       │    ├─ align_completed_hygiene
       │    ├─ align_temperature_duty → close_temperature_duty_if_complete
       │    │                         → ensure_temperature_duty_obligations
       │    ├─ QS: sve OPEN + MISSED (+ t1 CANCELLED N/A)
       │    │    select_related(...) + prefetch_related(4 relacije)
       │    ├─ HygieneCheck.filter(organization=...)  # svi checkovi objekta
       │    └─ za svaku pojavu: _present
       │         └─ ako code==t1: _temperature_duty_ui
       │              └─ temperature_duty_progress(..., ensure=True)  # opet ensure
       ├─ count_done_occurrences()      # .count() DONE
       ├─ count_missed_occurrences()    # load ALL MISSED → Python filter
       └─ tab:
            active → board.for_today (+ hygiene_continue)
            done   → paginate DONE (20)
            missed → _missed_occurrence_pks (ALL) → paginate (20)
```

**Odgovori na checklist (7–8):**

| Pitanje | Nalaz |
|--------|--------|
| Učitavaju li se zadaci iz svih tabova? | **Da (delimično):** board uvek gradi active+missed liste i brojače za sva tri; done lista se dodatno učitava samo na `tab=done` (paginirano). |
| Kompletna istorija bez paginacije? | **Liste** done/missed: paginacija `HISTORY_PAGE_SIZE=20`. **Brojači i board MISSED:** bez paginacije — svi MISSED u memoriji/query-ju. |

---

## Metodologija merenja

- Seed: `assign_organization_tasks` + `ensure_occurrences`, zatim `bulk_create` N istorijskih DONE/MISSED (datumi stariji od lookback prozora).
- Po tabu: 3 ponavljanja → **medijana**.
- Mereno: `load_tasks_screen` (screen) + `render_to_string('ops/tasks.html')` (template); SQL preko `CaptureQueriesContext`.
- `scheduler_ms` = zbir vremena u `ensure_occurrences` tokom screen-a.
- Middleware/context processors nisu u screen vremenu (RequestFactory); navedeni kvalitativno ispod.
- **Nije** uključen DEBUG na produkciji.

Reprodukcija:

```bash
python manage.py audit_tasks_performance --sizes 10,100,1000 --repeats 3
```

---

## Tabele po skali i tabu (SQLite, lokalno)

Vremena u **ms**. `sql_ms` je zbir Django `queries[].time` (SQLite; na PG wall-clock ≫ ovo zbog latency).

### n = 10 istorijskih zapisa (+ scheduler catch-up)

Inventar posle seed-a: ~89 pojave (open 3 · done 5 · missed 80 · cancelled 1) · 7 organization tasks.

| Tab | Ukupno (screen+tmpl) | SQL # | SQL vreme | Scheduler | Template | Uska grla |
|-----|---------------------:|------:|----------:|----------:|---------:|-----------|
| Aktivni | **462** | **660** | 62 | 49 | 6.7 | ensure + ~256× TemperatureDutyObligation; ~80× TaskOccurrence lookup |
| Završeni | **553** | **741** | 46 | 53 | 5.9 | isto + done page present; +~291× duty obligation |
| Propušteni | **622** | **826** | 78 | 51 | 7.8 | board ALL missed + `_missed_occurrence_pks` + page; +~326× duty obligation |

### n = 100

Inventar: ~180 pojave (open 3 · done 50 · missed 126 · cancelled 1).

| Tab | Ukupno | SQL # | SQL vreme | Scheduler | Template | Uska grla |
|-----|-------:|------:|----------:|----------:|---------:|-----------|
| Aktivni | **515** | **660** | 31 | 50 | 5.9 | SQL # stabilan (dominira lookback/ensure/duty), CPU blago raste |
| Završeni | **676** | **966** | 63 | 51 | 6.3 | više present na done page + duty; SQL # ↑ |
| Propušteni | **649** | **826** | 16 | 52 | 6.8 | Python prolaz kroz više MISSED za brojač/PK listu |

### n = 1000

Inventar: ~1080 pojave (open 3 · done 500 · missed 576 · cancelled 1).

| Tab | Ukupno | SQL # | SQL vreme | Scheduler | Template | Uska grla |
|-----|-------:|------:|----------:|----------:|---------:|-----------|
| Aktivni | **609** | **660** | 46 | 51 | 6.6 | SQL # isti; **CPU**↑ jer board materializuje sve MISSED |
| Završeni | **845** | **966** | 46 | 51 | 6.7 | screen ~0.84 s; paginacija 20 redova ne smanjuje board/count cost |
| Propušteni | **899** | **826** | 62 | 54 | 7.1 | najsporiji tab lokalno; pun MISSED prolaz + board |

**Zapažanja**

- Template render je **zanemarljiv** (~6–8 ms).
- Broj SQL za `active` je **skoro konstantan (~660)** sa rastom istorije → usko grlo su petlje po lookback/ensure/duty, ne samo „N redova u HTML“.
- Wall time **raste sa N** (Python `_present` / missed filter nad svim MISSED).
- Na PostgreSQL očekivati **mnogo veći** wall time pri istom SQL # (vidi § SQLite vs PostgreSQL).

---

## Detalji nalaza (checklist 1–12)

### 1–3. View vreme, SQL, N+1

- Screen view (bez middleware): **~0.45–0.90 s** SQLite već na skromnom seed-u.
- **660–966** upita / request.
- Najčešći ponovljeni obrasci (normirani):
  - `TemperatureDutyObligation` SELECT — **256–396×** / tab
  - `TaskOccurrence` equality / period lookup — **~74–114×** (`_find_occurrence` i slični)
  - `ColdSpot` COUNT/SELECT — **~37–47×**
  - `TaskDefinitionChecklistItem` EXISTS/LIMIT — **~36–46×** (snapshot put pri create/ensure)
  - Mnogo `BEGIN`/`COMMIT` (pojedinačne atomic sekcije u ensure/create)

### 4. `select_related` / `prefetch_related`

`_occurrence_board_qs` već ima solidan prefetch:

- `select_related`: `organization_task__definition__document`, `organization_task__organization`, `hygiene_check`, `goods_receipt`, `done_by`
- `prefetch_related`: `hygiene_check__lines`, `organization_task__activations`, `definition__checklist_items`, `check_items`

To **ne pokriva** N+1 izvan ORM petlje: `_find_occurrence`, `temperature_duty_progress(ensure=True)`, `ensure_temperature_duty_obligations`, cold-spot ensure.

### 5. Scheduler na GET

`load_task_board` **uvek** (ako objekat nije arhiviran):

```python
ensure_occurrences(organization, today=today)
align_completed_hygiene(organization)
align_temperature_duty(organization, today=today)
```

`LOOKBACK_DAYS = 35`. `_find_occurrence` radi **jedan SELECT po periodu** po enabled tasku.

### 6. Checklist / temperature / brojači

- Checklist progress: čitanje `occurrence.check_items` (prefetch OK) u `_present`.
- Temperature: po svakom `t1` u boardu → `temperature_duty_progress(..., ensure=True)` (+ `align_temperature_duty` globalno).
- Brojači na svakom tabu: `active` iz board-a; `done` = `COUNT(*)`; `missed` = pun prolaz MISSED + `organization_task_covers_period`.

### 9. Indeksi i EXPLAIN

Postojeće (`TaskOccurrence.Meta`):

- Index `taskocc_org_status_period` (`organization`, `status`, `period_start`)
- Partial unique `(organization, organization_task, period_start)` za periodic cadence

Praznine / predlozi za kasniji EXPLAIN na PG kopiji:

```sql
-- Board / brojači
EXPLAIN (ANALYZE, BUFFERS)
SELECT * FROM ops_taskoccurrence
WHERE organization_id = $1 AND status IN ('open','missed')
ORDER BY period_start;

-- Done tab
EXPLAIN (ANALYZE, BUFFERS)
SELECT * FROM ops_taskoccurrence
WHERE organization_id = $1 AND status = 'done'
ORDER BY done_at DESC NULLS LAST, period_start DESC;

-- _find_occurrence
EXPLAIN (ANALYZE, BUFFERS)
SELECT id FROM ops_taskoccurrence
WHERE organization_id = $1
  AND organization_task_id = $2
  AND period_start = $3
  AND cadence IN ('daily','weekly','monthly')
LIMIT 1;
```

Predloženi index (tek predlog, nije uveden): `(organization_id, status, done_at DESC)` za done sort.

Lokalni SQLite nema uporediv `EXPLAIN (ANALYZE)` sa produkcijom — **PG plan obavezno na staging/prod kopiji**.

### 10. Template

`ops/tasks.html` + `_task_row` / `_task_history_row`: **~6–8 ms**. Nije LCP usko grlo.

### 11. Middleware i context processors

Svaki authenticated request:

| Sloj | Uloga | Perf rizik |
|------|--------|------------|
| WhiteNoise | static | nizak za HTML TTFB |
| Session / Auth | standard | nizak |
| `ImpersonationMiddleware` | view-as | nizak |
| `ViewAsReadOnlyMiddleware` | blokira mutacije | nizak |
| `TenantMiddleware` | tenant | umeren (org resolve) |
| `ArchiveReadOnlyMiddleware` | arhiva | nizak |
| CP `accounts.context_processors.access` | `accessible_locations(user)` lista | umeren na hub korisnicima |

Ovi slojevi **ne objašnjavaju** stotine SQL-ova u `load_tasks_screen`; document latency je u view/board/scheduler.

### 12. SQLite vs PostgreSQL

| | SQLite (ovo merenje) | PostgreSQL (produkcija) |
|--|----------------------|-------------------------|
| Round-trip | skoro 0 | često 0.5–5 ms+ / upit |
| 660 upita | ~0.5–0.9 s wall | često **1.5–3.5 s+** samo SQL wait |
| Write u ensure | jeftin | skuplji + lock/contention |
| Zaključak | donja granica | Chrome ~2.76 s document latency **usklađen** sa N+1 na PG |

Font/LCP: Inter je lokalni + `font-display: optional`; CLS=0. Font nije uzrok document latency.

---

## Predložene optimizacije (po očekivanom uticaju)

> Samo predlozi — **nije implementirano**. Bez nasumičnog caching-a; bez izmene semantike Task Engine-a.

### P0 — očekivani najveći pad TTFB

1. **Ne zvati `temperature_duty_progress(ensure=True)` po svakoj istorijskoj MISSED/DONE `t1` pojavi na listi.**  
   Ensure jednom po requestu/danu; za listu koristiti read-only progress ili keširani progress za `today`.  
   *Očekivano: uklanjanje stotina obligation/cold-spot upita.*

2. **Skloniti ili strogo ograničiti `ensure_occurrences` sa GET `/zadaci/`.**  
   Pomeriti na cron/`sync_haccp_tasks`, login, ili „ensure if stale“ (npr. jednom dnevno po org).  
   Batched existence check umesto `_find_occurrence` po periodu.  
   *Očekivano: −50–200+ ms SQLite; −0.5–2 s PG.*

3. **Tab-scoped učitavanje:**  
   `active` ne mora da materializuje celu MISSED istoriju za listu; `done`/`missed` ne moraju da grade `for_today` board. Brojače računati jeftinim agregatima.  
   *Očekivano: brži tab switch (glavni UX complaint).*

### P1

4. **`count_missed_occurrences` / `_missed_occurrence_pks`:** SQL-side filter ili denormalizovani flag „counts_as_missed“, umesto load-all + Python `organization_task_covers_period`.

5. **Board QS:** ne vući sve MISSED za objekat — npr. samo `period_end >= today - D` za active dashboard, a full missed ostaje na missed tabu sa paginacijom **pre** present-a.

6. **`align_temperature_duty` / `align_completed_hygiene`:** ne na svakom GET-u list view-a; vezati za write path (merenje/complete) ili isti „stale“ gate kao scheduler.

### P2

7. Index `(organization_id, status, done_at DESC)` + `EXPLAIN (ANALYZE)` na PG.

8. Smanjiti `HygieneCheck.objects.filter(organization=...)` na `work_date__in=relevant_dates`.

9. Context processor: ne učitavati `accessible_locations` gde nije potrebno (ili keš u requestu — tek nakon merenja).

10. HTTP: paginacija/filter kao query i **bez** punog board rebuild-a; eventualno fragment/partial za tab (nakon P0).

---

## Mapiranje na Chrome metrike

| Metrika | Interpretacija |
|---------|----------------|
| Document latency ~2.76 s | Server TTFB ≈ view+SQL (+middleware) |
| LCP 4.12 s | Čeka document; zatim paint — backend prvi prioritet |
| INP 25 ms | Interakcije OK |
| CLS 0 | Nema layout shift problema |

---

## Fajlovi za reprodukciju

- Harness: `ops/management/commands/audit_tasks_performance.py`
- View: `ops/views.py` → `tasks_page`
- Board: `ops/task_board.py` → `load_tasks_screen`, `load_task_board`
- Scheduler: `ops/scheduling.py` → `ensure_occurrences`, `_find_occurrence`
- Template: `templates/ops/tasks.html`

---

## Šta nije rađeno (namerno)

- Nema izmene poslovne logike / scheduler semantike / dozvola / tenanta.
- Nema keširanja „na slepo“.
- Nema `DEBUG=True` na produkciji.
- Nema direktnog PG `EXPLAIN` na produkciji (potrebna staging kopija).
