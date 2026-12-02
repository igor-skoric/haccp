# Task Engine — završni QA (H5)

Datum: 2026-11-29  
Obim: B1–B9 + H1–H4 (bez novih feature-a)  
Referenca: `docs/h3-hygiene-checklist.md`, `docs/h4-appear-time.md`, `docs/h2-hygiene-integrity.md`

**Status: Task Engine spreman za development / uslovno za pilot; produkcija uz operativne preduslove.**

---

## A. Inventar tipova zadataka

| Kod | Naziv | Konfiguracija | Generisanje | Izvršavanje | Dokaz | Istorija | Appear (H4) | Spremnost |
|---|---|---|---|---|---|---|---|---|
| **t1** | Pregled temperatura vitrina | `/podesavanja/zadaci/` (due_time); cold spots | `ensure_occurrences` + t1 obligation snapshot | OB-10 merenja / izuzeća | `TemperatureDutyObligation` + reading | DONE / MISSED / CANCELLED N/A | ne | **READY** |
| **t2** | Higijena radnog prostora | uključeno/due | dnevni period | OB-11 `HygieneCheck` / linije | HygieneCheck DONE | DONE / MISSED | ne | **READY** (H2) |
| **t2w** | Nedeljna higijena | weekday, appear, due, checklist override | weekly period | CONFIRM + checklist detail | `TaskOccurrenceCheckItem` | DONE / MISSED | da | **READY** (H3/H4) |
| **t2m** | Mesečna higijena | monthday 1–28, appear, due, checklist | monthly period | isto kao t2w | checklist snapshot | DONE / MISSED | da | **READY** (H3/H4) |
| **t3** | Prijem sirovina | event, uključeno | event (nema periodične pojave) | OB-15 goods receipt | GoodsReceipt | DONE preko prijema | ne | **READY** |
| **t4** | Nedeljno čišćenje vitrina (legacy) | katalog; **default disabled**; retire pri aktivaciji t2w | samo ako owner ručno uključi | stari confirm (bez checklist engine-a) | potvrda | istorijski DONE/MISSED | ne | **LEGACY** — neaktivan po defaultu |
| **t5** | Reši otvoren alert | katalog; auto `open_alert` | **ne** (`IMPLEMENTED_AUTO_KEYS` prazan) | nema | — | — | ne | **STUB** — nije implementiran |
| **custom + checklist** | org-specifični | modal Dodaj zadatak | daily/weekly/monthly | task_detail | check items + note_policy | DONE / MISSED | da | **READY** |
| **custom bez stavki** | org-specifični | isto | isto | one-click `task_done` / `complete_task` | status DONE | DONE / MISSED | da | **READY** (namerna semantika) |

### Legacy bez stvarne funkcionalnosti

- **t4**: u UI-ju i dalje vidljiv u podešavanjima; za nove dodele `enabled=False`; aktivacija periodične higijene ga povlači. Nema „živog“ dvostrukog nedeljnog zadatka dok je isključen.
- **t5**: enabled može biti True, ali se pojave **ne generišu** (prazan `IMPLEMENTED_AUTO_KEYS`). Nije aktivna operativna obaveza.
- Duplikat higijene t4+t2w moguć **samo** ako vlasnik namerno uključi t4 — dokumentovano kao ostatak rizika, ne bloker.
- Polje `hygiene_line_code` u katalogu je prazno za sve redove — rezervisano, nije aktivna funkcionalnost.
- Inventar potvrđen i nezavisnim pregledom koda ([Task Engine inventory](1bc99aae-ca7e-4a2b-bc1f-674d7abe44e6)).

---

## B. Potvrđene funkcionalnosti

### Custom workflow
Pokryveno regresijama (`organizations.tests.test_custom_tasks`, H3/H4) + UI:

- kreiranje, checklist (više linija = redosled), dnevno/nedeljno/mesečno, dan, appear/due, enable/disable;
- delimičan save, complete (sve stavke za nepraznu listu / t2w/t2m), reopen u periodu, istorija;
- obavezna checklista: incomplete → ValidationError;
- custom **bez** stavki: one-click ostaje.

### Higijena t2w/t2m
- CONFIRM + isti checklist mehanizam kao custom;
- per-org override (`checklist_override`) izolovan;
- prazna lista → nije DONE;
- snapshot occurrence-a se ne menja izmenom šablona posle formiranja stavki;
- bez one-click bypass-a; bez OB-11 dokaza;
- t2 / OB-11 netaknut (H2).

### Dozvole
- configure: owner (+ platform); staff ne menja definicije;
- operate: staff complete;
- tenant izolacija na GET/POST detail/done;
- arhiviran objekat: operacije blokirane;
- CSRF na formama; appear gate na detail/done/save/complete/reopen.

---

## C. Scheduler i vremenska semantika

### `sync_haccp_tasks` / B7
Potvrđeno postojećim B7 + B9 concurrency:

- generisanje bez UI-ja; daily/weekly/monthly; MISSED na isteku perioda;
- aktivacioni spanovi; watermark; catch-up chunk; skipped_locked; idempotentnost;
- arhiviranje: bez novih occurrence-a;
- appear_at se upisuje pri create; postojeći redovi se ne prepisuju.

### Appear / due / period (H4)
| Trenutak | Očekivano | Status |
|---|---|---|
| pre appear_at | nije na tabli / brojačima; POST zabranjen | OK |
| ≥ appear_at | vidljiv, operativan | OK |
| > due_at, period traje | „Kasni“, ostaje | OK |
| > period_end | MISSED; ne DONE | OK |
| null appear_time | legacy (od period_start) | OK |
| promena rasporeda | samo nove pojave | OK |
| monthday 1–28 | postojeća politika | OK |
| Europe/Belgrade + DST | `_at` via ZoneInfo | OK (granični DST i dalje pratiti u produkciji) |

Pre-appear OPEN ostaje u bazi (namerno). Ne ulazi u `for_today` / active counters. Za arhiviranje: nije „due“ dok `due_at` nije prošao → cancellable, ne bloker.

---

## D. Integritet checklist snapshot-a

**Trenutak formiranja (posle H5.1 ispravke):** pri **kreiranju** OPEN `TaskOccurrence` u istoj transakciji (`_save_new_occurrence` → `snapshot_occurrence_checklist_at_create`), uz flag `checklist_snapshotted`.

| Scenario | Ishod |
|---|---|
| OPEN create + šablon | stavke snimljene odmah (per-org override u tom trenutku) |
| Namerno prazan custom | `checklist_snapshotted=True`, 0 stavki; kasniji šablon se **ne** dodaje |
| Prazan t2w/t2m | snimljeno prazno; DONE zabranjen |
| Izmena šablona pre appear_at / prvog open | postojeći snapshot netaknut |
| MISSED catch-up | **bez** rekonstrukcije liste iz trenutnog šablona |
| DONE/MISSED istorija | bez fiktivnih stavki |
| Legacy OPEN (`snapshotted=False`, 0 stavki) | `ensure_custom_checklist` jednom backfill-uje iz **trenutnog** šablona (original se ne može pouzdano rekonstruisati), zatim postavlja flag |

Migracija: `ops/migrations/0030_taskoccurrence_checklist_snapshotted.py` (default `False`).

---

## E. SQLite rezultati

| Metrika | Vrednost |
|---|---|
| Found/Ran | **713** (H5 + snapshot-at-create testovi) |
| FAIL | **3** (manual alert UI — van Task Engine-a) |
| ERROR | **0** |
| Skip | **28** |
| check / makemigrations | OK / No changes |
| Migracije 0029 + **0030** na `db.sqlite3` | **primenjene** |

---

## F. PostgreSQL rezultati

| Metrika | Vrednost |
|---|---|
| Found/Ran | **713** |
| FAIL | **3** (isti manual alert UI) |
| ERROR | **0** |
| Skip | **1** (uspešan wipe = SQLite-only) |

### Wipe ERROR (tačka 9)

Uzrok: **pogrešna pretpostavka testa**, ne bug zaštite. `_wipe_environment_ok` namerno zahteva SQLite.

Ispravka u `TemperatureDutyWipeAndUiAuditTests`:

- uspešan wipe → `skipTest` na non-SQLite;
- novi test: sa `HASAP_ALLOW_DESTRUCTIVE_WIPE=True` na PG → `PermissionDenied`, podaci ostaju.

Zaštita destruktivnih operacija **nije** oslabljena.

---

## G. Kompletni concurrency rezultati

Pokrenut **pun inventar** (ne samo H4 set 21):

| Klasa | Testova | OK | Skip |
|---|---|---|---|
| `B9T1ConcurrencyPostgresTests` | 10 | 10 | 0 |
| `TemperatureDutyObligationConcurrencyTests` | 1 | 1 | 0 |
| `TemperatureDutyEvidenceLockConcurrencyTests` | 1 | 1 | 0 |
| `AlarmConcurrencyPostgresTests` (`test_alarm_concurrency_postgres`) | 7 | 7 | 0 |
| `AlarmConcurrencyPostgresTests` (late-rebuild) | 1 | 1 | 0 |
| `ManualAlarmEpisodeConcurrencyTests` | 1 | 1 | 0 |
| `CorrectiveActionNumberConcurrencyTests` | 1 | 1 | 0 |
| `H2HygieneConcurrencyTests` | 2 | 2 | 0 |
| `H3PeriodicHygieneConcurrencyTests` | 1 | 1 | 0 |
| `H4AppearConcurrencyTests` | 1 | 1 | 0 |
| `B8CConcurrentConfigTests` | 2 | 2 | 0 |
| `ChecklistSnapshotConcurrencyTests` | 1 | 1 | 0 |
| **Ukupno (H5.1)** | **29** | **29** | **0** |

`Ran 29 tests — OK` na `haccp.settings_postgres_test` (posle snapshot-at-create).

Napomena: B7 `ConcurrencyAndCommandTests` (skipped_locked) je deo SQLite/PG full suite, ne ovog TransactionTestCase inventara.

H2 „24“ vs H3 „20“: drugačiji **izbor** labela (vidi `docs/h4-appear-time.md`); H5 inventar bio 28; H5.1 = **29**.

---

## H. UI pregled

Lokalni server `127.0.0.1:8002`, objekat Zaga:

| Površina | Nalaz |
|---|---|
| `/danas/` | Brojači, t1 progress, higijena, zaostale — OK |
| `/zadaci/?tab=active` | t1 + t2; tabovi Aktivni/Završeni/Propušteni — OK |
| `/zadaci/?tab=done` | Istorija uključujući t2w „Detalji“ — OK |
| `/zadaci/?tab=missed` | MISSED + evidentiraj razlog; bez naknadnog DONE — OK |
| `task_detail` (t2w DONE) | Pregled + Ponovo otvori (u periodu) — OK; tenant 404 za tuđu lokaciju — OK |
| `/podesavanja/zadaci/` | **Dodaj zadatak** modal: naziv, ritam, dan, appear, due, napomena, checklista — jasno |
| t2w/t2m settings | Appear + Rok + Checklista — OK; t1/t2/t3 bez appear — OK |
| Mobilni (~390px) | Skraćeni nav (Temp.), liste čitljive — OK |

Bez redizajna.

---

## I. Preostali rizici

1. **Legacy OPEN bez snapshot flaga** — backfill iz trenutnog šablona ne garantuje originalne stavke (jednokratno, dokumentovano).
2. **t4** može biti ručno uključen pored t2w — nizak; UI i dalje prikazuje legacy red.
3. **t5** stub u katalogu — nizak; ne generiše pojave.
4. **3× manual alert UI FAIL** — van Task Engine-a; ne dirati AlarmEpisode radi zelenih testova.
5. **DST / ponoć** — pokriveno modelom Belgrade; produkcijski monitoring preporučen.
6. **Istorijski t2w DONE bez check_items** — očekivano pre H3; pregled radi.

### H5.1 — snapshot-at-create (završna TE ispravka)

Implementirano: `checklist_snapshotted` + snimanje u `_save_new_occurrence` za OPEN confirm. Testovi: `ops/tests/test_checklist_snapshot_at_create.py`.

**Razvoj Task Engine-a je zaključen** nakon ove ispravke.

---

## J. Konačna ocena spremnosti

| Okruženje | Ocena | Napomena |
|---|---|---|
| **Development** | **READY** | SQLite 703 / 3 FAIL van TE; 0029 primenjena; UI OK |
| **Pilot** | **CONDITIONAL READY** | TE zelen (uključujući snapshot-at-create); t4/t5 komunikacija vlasniku; alert UI FAIL van obima |
| **Produkcija** | **CONDITIONAL** | Isti TE; preduslovi: cron `sync_haccp_tasks`, backup/monitoring, PG; ne oslanjati se na destructive wipe |

### Zaključak

**Razvoj HACCP Task Engine-a (B1–B9, H1–H4 + H5.1 snapshot-at-create) je zaključen.**  
Nove feature etape nisu otvorene. Preostali rizici su dokumentovani; jedina H5 ispravka (snapshot-at-create) je implementirana i pokrivena testovima.
