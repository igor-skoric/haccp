# H3 — Periodična higijena kao checklist zadatak (revidirano)

Datum: 2026-11-28  
Referenca: `docs/task-hygiene-as-checklist-analysis.md`  
**Status: IMPLEMENTIRANO**

## Poslovno pravilo

Zadaci ≠ dokumentacija.

- **t2w / t2m** = CONFIRM + `TaskOccurrenceCheckItem` (čišćenje)
- **t2 / OB-11** = `HygieneCheck` / `HygieneLine` (dokumentacija) — **netaknuto** (H2)

## Izmenjeni fajlovi

| Fajl | Promena |
|---|---|
| `ops/migrations/0027_h3_periodic_hygiene_checklist.py` | t2w/t2m → CONFIRM; seed platform checklist; `organization` na checklist item |
| `ops/migrations/0028_organizationtask_checklist_override.py` | `checklist_override` na OrganizationTask |
| `ops/models.py` | org FK na `TaskDefinitionChecklistItem`; `checklist_override` |
| `ops/task_catalog.py` | t2w/t2m kind=confirm, bez record_key/OB-11 |
| `ops/hygiene_periodic.py` | aktivacija + checklist template/override; one-click odbijen |
| `ops/custom_tasks.py` | org-aware snapshot; prazna t2w/t2m lista → ValidationError |
| `ops/task_board.py` | board → task_detail; bez `can_complete_periodic` |
| `ops/views.py` | periodic POST → detail; prazna lista UI |
| `organizations/forms.py` / `views.py` / templates | uređivanje checklist za t2w/t2m |
| `templates/ops/task_detail.html` | poruka „Kontrolna lista nije konfigurisana“ |
| testovi H3 / periodic / audit / activation boundary | |

## Migracija

1. `TaskDefinitionChecklistItem.organization` (null = platform default; set = org override)
2. t2w/t2m: `kind=confirm`, prazan `record_key` / `hygiene_line_code`, bez document
3. Seed jedne početne stavke po definiciji (postojeće NP/MP labele)
4. `OrganizationTask.checklist_override` — prazan org save ne pada nazad na katalog

Istorijski DONE/MISSED **bez** check_items ostaju netaknuti. OPEN dobija snapshot pri prvom otvaranju.

## Evidence gate

- `complete_hygiene_periodic` / `hygiene_periodic_done` **ne** zatvaraju zadatak
- `complete_task` odbija t2w/t2m
- `complete_custom_confirm`: t2w/t2m zahtevaju nepraznu listu + sve stavke
- Običan custom bez stavki i dalje može one-click

## Predlog etape: vreme pojavljivanja vs rok (posle H3)

Danas `weekday` / `monthday` / `due_time` grade samo **`due_at`**. Period (ceo pon–ned / ceo mesec) određuje **kad je zadatak na tabli** (`current`).

Želja: npr. nedeljna higijena — pojavi se petak 08:00, rok 16:00.

### Minimalne izmene (predlog H3.1 / H9)

| Sloj | Predlog |
|---|---|
| Model | `appear_time` (TimeField, null) na `TaskDefinition` + override na `OrganizationTask` (isto kao `due_time`) |
| Scheduler | `_weekly_period` / `_monthly_period` / `_daily_period`: pored `due_at` izračunati `appear_at` (DateTime); **period_start/end ne menjati** bez posebne odluke |
| Board | `current` za akciju: `appear_at <= now` (ili `today` + time) unutar perioda; pre `appear_at` sakriti ili prikazati kao „uskoro“ |
| MISSED | i dalje po `period_end` (ne po due) — usklađeno sa H2 |
| Settings | polja „Pojavljuje se“ + „Rok“ za custom i t2w/t2m |
| Migracija | null `appear_time` = današnje ponašanje (vidljivo od početka perioda) |

**Ne dirati** u toj etapi: globalnu MISSED semantiku, OB-11, t1.

## Test rezultati (2026-11-28)

| Suite | Rezultat |
|---|---|
| `manage.py check` | OK |
| `migrate --check` / `makemigrations --check --dry-run` | OK / No changes |
| SQLite full | Found/Ran **688** — **3 FAIL**, 0 ERROR, 25 skip |
| PG concurrency (H2+H3+B9+alarm) | **20/20 OK** |
| PG full | Found/Ran **688** — **3 FAIL + 1 ERROR** |

### Razdvajanje neuspeha

| Stavka | Tip | Napomena |
|---|---|---|
| `test_periodic_completion_should_require_linked_evidence` | **PASS** | checklist evidence gate |
| 3× manual alert UI | poznato pre H3 | van higijene |
| wipe path na PG | poznato | SQLite-only guard |

Baseline pre H3: 679 testova, 4 FAIL (uključujući periodic). H3 dodaje testove; periodic FAIL uklonjen stvarnom zaštitom.
