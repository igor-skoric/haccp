# H4 — Vreme pojavljivanja zadataka (appear_time / appear_at)

Datum: 2026-11-28  
Referenca: `docs/h3-hygiene-checklist.md`  
**Status: IMPLEMENTIRANO**

## Poslovno pravilo

Pojavljivanje ≠ rok. Vlasnik može da odredi **kada** se zadatak nudi zaposlenima (`appear_time`), nezavisno od roka izvršavanja (`due_time`), uz isti dan (weekday / monthday).

- Pre `appear_at` — nije operativno dostupan (tabla, brojači, GET/POST).
- Od `appear_at` — prikazuje se zaposlenima.
- Posle `due_at` — oznaka **Kasni** (ostaje vidljiv dok traje period).
- Posle `period_end` — OPEN → **MISSED**; MISSED ≠ DONE.
- `appear_time` prazno — dosadašnje ponašanje (dostupan od početka perioda).
- `appear_time` ne sme biti posle `due_time`.

## Opseg (prva etapa)

| Tip | appear |
|---|---|
| custom | da |
| t2w / t2m | da |
| t1, t2 (OB-11), t3, event | **ne** (appear_at ostaje null) |

## Vremenska semantika

| Polje | Nivo | Značenje |
|---|---|---|
| `appear_time` | `TaskDefinition` + override `OrganizationTask` | Vreme u danu pojavljivanja |
| `appear_at` | `TaskOccurrence` | **Snapshot** datetime za tu pojavu |
| `due_at` | postojeće | Rok (isti dan kao appear u ovoj etapi) |
| `period_start` / `period_end` | postojeće | Kalendarski period (dan / nedelja / mesec) |

Scheduler (`ensure_occurrences`) i dalje gradi periode; ako pojava već postoji, **ne** prepisuje `appear_at` / `due_at`. Promena rasporeda važi samo za nove pojave.

Lokalna zona: `Europe/Belgrade` (isto kao ostali Task Engine satovi). Politika kraćih meseci: **monthday 1–28** (postojeća).

## Migracija

`ops/migrations/0029_task_appear_at_h4.py` — nedestruktivno:

1. `TaskDefinition.appear_time` (nullable)
2. `OrganizationTask.appear_time` (nullable override)
3. `TaskOccurrence.appear_at` (nullable snapshot)

Postojeći redovi ostaju `NULL` → legacy ponašanje.

## Izmenjeni fajlovi

| Fajl | Promena |
|---|---|
| `ops/models.py` | polja + validacija appear ≤ due |
| `ops/migrations/0029_task_appear_at_h4.py` | migracija |
| `ops/task_appear.py` | helperi: supports / appeared / assert / operable |
| `ops/scheduling.py` | `appear_at` u periodima (isti dan kao due) |
| `ops/task_board.py` | `current` = u periodu ∧ appeared; `complete_task` gate |
| `ops/custom_tasks.py` | create/update + save/complete/reopen gate |
| `ops/views.py` | `task_done` / `task_detail` GET+POST gate |
| `organizations/forms.py` | Vreme pojavljivanja + Rok izvršavanja |
| `organizations/views.py` | prolaz `appear_time` |
| templates task settings | UI polja + help tekst |
| `ops/tests/test_h4_appear_time.py` | regresija |

## Backend zaštita

Nije dovoljno sakriti karticu. Gate na:

- `task_detail` (GET OPEN pre appear → redirect + poruka; POST preko servisa)
- `save_custom_confirm_progress` / `complete_custom_confirm` / `reopen_custom_confirm`
- generički `task_done` / `complete_task`

Tenant izolacija, CSRF i postojeće dozvole ostaju.

## Concurrency set: H2 „24“ vs H3 „20“

Nije gubitak testova — **drugačiji izbor skupa**:

| Etapa | Broj | Sastav |
|---|---|---|
| B9 baseline | **22** | b9(10) + obligation(1) + evidence_lock(1) + alarm(7) + late-rebuild(1) + manual_alarm(1) + corrective(1) |
| H2 | **24** | tih 22 + 2 H2 hygiene |
| H3 | **20** | b9(10) + alarm(7) + H2(2) + H3(1) — bez obligation/evidence/late/manual/corrective |
| H4 | **21** | H3 set + 1 `H4AppearConcurrencyTests` |

Moduli nisu obrisani; H3 je samo uži „higijenski“ label.

## Test rezultati (2026-11-28)

| Suite | Rezultat |
|---|---|
| `manage.py check` | OK |
| `makemigrations --check --dry-run` | No changes |
| H4 unit (`ops.tests.test_h4_appear_time`) | **13/13 OK** (1 PG concurrency skip na SQLite) |
| SQLite full | Found/Ran **702** — **3 FAIL**, 0 ERROR, 26 skip |
| PG concurrency (H3 set + H4) | **21/21 OK** |
| PG full | Found/Ran **702** — **3 FAIL + 1 ERROR** |

### Razdvajanje neuspeha

| Stavka | Tip | Napomena |
|---|---|---|
| 3× manual alert UI | poznato pre H3/H4 | van appear_time |
| `test_wipe_location_…` (PG) | poznato | SQLite-only wipe guard |
| H4 regresije | **PASS** | board, gate, MISSED, counters, t2w, tenant |

### PG concurrency sastav (21)

b9(10) + alarm(7) + H2(2) + H3(1) + H4(1)

Vs H3 baseline (688 / 3 FAIL / 20 conc): +14 testa (H4), isti poznati FAIL/ERROR skup.

## Preostali rizici

- Appear dan ≠ due dan još nije u opsegu (samo isto weekday/monthday).
- t1/t2/t3/event namerno bez appear UI — ručni admin set na definiciji ne bi se primenio (`supports_appear_schedule`).
- DST: `_at` koristi Belgrade zone; granični trenuci oko pomeranja sata treba pratiti u produkciji.
- OPEN occurrence u bazi pre appear ostaje (namerno); samo operativni UI/API ga ne nudi.
- PG full suite zahteva svežu test bazu (posle TransactionTestCase `--keepdb` seed Industry može biti obrisan).
