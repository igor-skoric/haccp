# H2 — Zaštita integriteta dnevne higijene (t2 / OB-11)

Datum: 2026-11-27  
Obim: samo dnevni t2 workflow. **Bez H3 (t2w/t2m evidence).**  
Referenca: `docs/h1-hygiene-analysis.md`

**Status: ZAVRŠENO** — dnevni audit rizici zatvoreni; H3 (t2w/t2m evidence) ostaje.

---

## Rezultati testova

| Suite | Rezultat |
|---|---|
| `manage.py check` | OK |
| `migrate --check` | OK |
| `makemigrations --check --dry-run` | No changes detected |
| SQLite full | Found/Ran **679** — **4 FAIL**, 0 ERROR, 24 skip |
| PG concurrency (24) | **OK** (22 B9 + 2 H2) |
| PG full | Found/Ran **679** — **4 FAIL + 1 ERROR** (wipe SQLite-only) |

### Razdvajanje neuspeha

| Stavka | Tip | Napomena |
|---|---|---|
| HygieneAccessTests | **popravljeno** | bilo ERROR, sada OK |
| historical reopen / MISSED→DONE | **popravljeno** | H2 audit PASS |
| `test_periodic_completion_should_require_linked_evidence` | poznato H3 | t2w bez dokaza |
| 3× manual alert UI tone/legacy | poznato pre H2 | van higijene |
| wipe path na PG | poznato | SQLite-only guard |

---

## Izmenjeni fajlovi

| Fajl | Promena |
|---|---|
| `ops/hygiene_daily.py` | **novo** — period/MISSED helperi, flags, lock |
| `ops/task_board.py` | `close_hygiene_task`, `align`, `reopen_daily_hygiene`, `complete_daily_hygiene`, `complete_task` bypass guard |
| `ops/views.py` | `hygiene_detail` / `hygiene_toggle` H2 gate |
| `templates/ops/hygiene_detail.html` | sakriveni Završi/Reopen/Sačuvaj; MISSED label |
| `ops/tests/test_hygiene_access.py` | `get_or_create` Industry pekara |
| `ops/tests/test_h2_hygiene_integrity.py` | **novo** — H2 regresije (+ PG concurrency) |
| `ops/tests/test_task_engine_audit_regressions.py` | docstring (H2 zatvoreno; H3 ostaje) |
| `ops/tests/test_task_screens.py` | eksplicitni istorijski DONE (bez MISSED→DONE align) |
| `ops/tests/test_hygiene_ux.py` | freeze localdate za complete/save |

Migracije: **nema**.

---

## Uzrok dva dnevna problema

1. **MISSED→DONE:** `close_hygiene_task` i `align_completed_hygiene` promovisanje bez provere statusa/perioda.
2. **Reopen raskorak:** view uvek otvarao `HygieneCheck`; `sync_hygiene_reopen` nije dirao occurrence van perioda.

---

## Zaštita MISSED

- `assert_occurrence_not_missed` na complete/close/reopen.
- `align_completed_hygiene` radi **samo** na `OPEN` (nikad MISSED).
- UI + backend odbijaju complete/save na MISSED; link ka `missed_task_explain`.

---

## Pravila reopen-a

- Van perioda / MISSED: **zabranjeno** (check ostaje DONE).
- U aktivnom periodu: dozvoljeno; check+occurrence u istoj transakciji; **HygieneLine se ne briše**; `completed_by`/`completed_at` ostaju kao trag poslednjeg završetka.
- **Ograničenje audita:** nema event tabele za reopen — prijavljeno; H2 ne uvodi nove modele.

---

## Transakcijska zaštita

- `complete_daily_hygiene` / `reopen_daily_hygiene` / `close_hygiene_task`: `transaction.atomic`
- `select_for_update(of=('self',))` kad backend podržava (B9 PG lekcija)

---

## HygieneAccessTests

Fixture: `Industry.objects.get_or_create(code='pekara')` — ERROR uklonjen; permission testovi se izvršavaju.

---

## Preostali rizici

1. **H3:** t2w/t2m i dalje jedan-klik bez kontrolne liste / dokaza.
2. **Reopen audit:** nema event istorije ponovnog otvaranja — `completed_by`/`completed_at` ostaju kao minimalni trag.
3. **Django admin** i dalje može menjati istorijski OB-11 (van operativnog toka).
4. Poznati alert UI FAIL-ovi i PG wipe ERROR — van H2.
