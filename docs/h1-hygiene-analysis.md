# H1 — Analiza higijenskih evidencija (t2, t2w, t2m / OB-11)

Datum: 2026-11-27  
Obim: isključivo analiza postojećeg sistema. **Bez izmene koda, modela, migracija i podataka.**  
Preduslov: t1 + B9 završeni; PG concurrency 22/22 OK.

Status: **ANALIZA SPREMNA — čeka odobrenje pre implementacije.**

---

## A. Postojeća arhitektura

### A.1 Pregled veza

```
TaskDefinition (katalog)
  t2  daily  record_key=hygiene  hygiene_line_code=''     document=OB-11
  t2w weekly record_key=hygiene  hygiene_line_code=hladnjaci
  t2m monthly record_key=hygiene hygiene_line_code=prostor
        │
        ▼
OrganizationTask (+ OrganizationTaskActivation: started_on/ended_on)
        │
        ▼
TaskOccurrence (period_start/end, status open|done|missed|cancelled)
        │
        ├─ t2:  FK hygiene_check ← close_hygiene_task()
        └─ t2w/t2m: DONE via complete_hygiene_periodic()  (BEZ HygieneCheck)

HygieneCheck (OB-11, 1/org/dan) ── seed_lines() ──► HygieneLine[]
  status open|done
  note, created_by, completed_by/at
  lines: code, label, cadence SP|NP|MP, is_required, is_done, done_by/at

CorrectiveAction (OB-01) ──opcioni FK──► HygieneCheck
  (create_draft_from_hygiene_check postoji; UI higijene ga NE poziva)
```

### A.2 Modeli (ključni)

| Model | Fajl | Uloga |
|---|---|---|
| `HygieneCheck` | `ops/models.py` | Dnevni OB-11 zapis; unique `(organization, work_date)` |
| `HygieneLine` | `ops/models.py` | Stavke ček-liste; boolean `is_done` (nema pass/fail) |
| `TaskDefinition` / `OrganizationTask` / `OrganizationTaskActivation` / `TaskOccurrence` | `ops/models.py` | Task Engine raspored i status |
| `DEFAULT_LINES` | `ops/hygiene.py` | Centralni hardkodovani katalog SP/NP/MP (nije DB model) |

**Nije u upotrebi za t2/t2w/t2m:** `TaskDefinitionChecklistItem` / `TaskOccurrenceCheckItem` (custom confirm putanja).

### A.3 Servisi

| Modul | Funkcije |
|---|---|
| `ops/hygiene.py` | `seed_lines`, `split_lines`, `required_progress_label` |
| `ops/hygiene_periodic.py` | katalog t2w/t2m, aktivacija, **`complete_hygiene_periodic`** (jedan klik) |
| `ops/task_board.py` | `close_hygiene_task`, `sync_hygiene_reopen`, `align_completed_hygiene`, board |
| `ops/scheduling.py` | `assign_organization_tasks`, `ensure_occurrences`, periodi |
| `ops/task_scheduler.py` | cron `sync_haccp_tasks` → `ensure_occurrences` (bez posebne higijene logike) |
| `ops/corrective_actions.py` | `create_draft_from_hygiene_check` (ručni/servisni OB-01) |

### A.4 View / URL / template

| URL | View | Template |
|---|---|---|
| `/higijena/` | `hygiene_list` | `hygiene_list.html` |
| `/higijena/danas/` | `hygiene_open_today` | redirect → detail |
| `/higijena/<pk>/` | `hygiene_detail` | `hygiene_detail.html` |
| `/higijena/<pk>/stavka/<line_id>/` | `hygiene_toggle` | — |
| `/zadaci/higijena-periodicna/<pk>/` | `hygiene_periodic_done` | POST sa `_task_row.html` |

Nema dedicirane Django Form klase za higijenu — raw POST (`line_{pk}`, `action`, `note`).

### A.5 Konfiguracija (odgovori)

| Pitanje | Odgovor |
|---|---|
| Kako vlasnik definiše šta se kontroliše? | **Ne definiše stavke.** Vlasnik uključuje/isključuje `OrganizationTask` (t2/t2w/t2m) i može menjati `weekday` / `monthday` / `due_time` u podešavanjima zadataka. Stavke liste su fiksne. |
| Centralni katalog? | **Da** — `DEFAULT_LINES` u kodu + `TaskDefinition` katalog za zadatke. |
| Sopstvene stavke objekta? | **Ne** za OB-11 linije. Custom zadaci postoje odvojeno, ali nisu SP katalog. |
| Veza za prostorije? | **Ne** — `HygieneLine` nema FK na room. |
| Različite liste po objektu? | **Ne** — svi objekti dobijaju isti `DEFAULT_LINES` snapshot. |
| Učestalost dnevna/nedeljna/mesečna? | `TaskDefinition.cadence` (+ weekday/monthday). SP/NP/MP na liniji je samo UI grupisanje na dnevnom OB-11. |
| Deaktivacija / izmena stavke? | Izmena `DEFAULT_LINES` utiče **samo na nove** `HygieneCheck`. Postojeće linije ostaju. Nema org-nivoa deaktivacije linije. Admin može ručno menjati `HygieneLine` na starom zapisu. |

---

## B. Kompletan lifecycle po tipu

### B.1 Dnevna higijena — t2 / OB-11

1. **Nastanak obaveze:** `ensure_occurrences` kreira `TaskOccurrence` (daily period = dan).
2. **Generisanje OB-11:** korisnik otvara `/higijena/danas/` → `HygieneCheck` + `seed_lines(DEFAULT_LINES)`.
3. **Popunjavanje:** checkbox `is_done` po stavci; `done_by` / `done_at` po liniji; napomena na check-u.
4. **Delimičan napredak:** `action=save` čuva bez zatvaranja.
5. **Rezultat odgovara/ne odgovara:** **ne postoji** — samo urađeno / nije urađeno.
6. **Završavanje:** sve SP (`is_required`) moraju biti `is_done` → check DONE → `close_hygiene_task` (occurrence → DONE + FK).
7. **Ponovno otvaranje:** check → OPEN; `sync_hygiene_reopen` vraća occurrence na OPEN **samo ako je danas u periodu**.
8. **Istorija:** `/higijena/` lista po `work_date`.
9. **MISSED:** scheduler/`ensure_occurrences` zatvara istekli OPEN occurrence u MISSED (isto kao ostali periodic).
10. **Naknadni unos:** UI dozvoljava complete starog OPEN check-a; `close_hygiene_task` **bez zaštite** može MISSED→DONE (audit FAIL #2).

**Stabilnost skupa dnevnih stavki:** snapshot u trenutku kreiranja check-a. Kasnija izmena kataloga ne menja postojeći OB-11. Skup **nije** per-org konfigurabilan.

### B.2 Nedeljna — t2w

1. Occurrence: ponedeljak–nedelja; due tipično petak (`weekday=4`).
2. **Nema sopstvene kontrolne liste** kao zasebnog dokumenta.
3. Na dnevnom OB-11 postoji NP linija `hladnjaci` (opciona, ne zatvara t2w).
4. Završetak: dugme **„Označi urađeno“** na `/zadaci/` → `complete_hygiene_periodic` → DONE + `done_by`/`done_at`.
5. **Nema** `hygiene_check` FK, **nema** per-stavka rezultata, **nema** obaveznog dokaza.
6. `hygiene_line_code='hladnjaci'` je katalog metadata („kasnija veza“), ne runtime dokaz.

### B.3 Mesečna — t2m

Isto kao t2w, cadence monthly (`monthday=1`), linija metadata `prostor`.  
Na lokalnom „Zaga“ u trenutku analize: `t2m` enabled, ali **nema generisanih occurrence** (verovatno aktivacioni prozor / `tasks_started_on` / lookback) — signal da periodična aktivacija treba posebno proveriti u implementaciji.

### B.4 Zajednički mehanizam?

**Da, preporučeno:** jedan tip period-scoped kontrolne liste (proširenje ili paralelni `HygieneCheck` po cadence-u), snapshot stavki, zatvaranje `TaskOccurrence` tek uz dokaz. t2/t2w/t2m = ista infrastruktura, različita učestalost. Ne kopirati `TemperatureDutyObligation` — `HygieneCheck` već jeste evidencija; treba je ujednačiti sa periodičnim zadacima.

---

## C. Poslovni i tehnički problemi

1. **t2w/t2m su confirm bez evidencije** — jedan klik, bez OB-11 dokaza.
2. **NP/MP checkbox na dnevnom OB-11** nisu povezani sa t2w/t2m occurrence (dvostruki, neusklađeni tokovi).
3. **Nema pojma „neodgovarajuće“** — samo checkbox urađeno.
4. **Istorijski reopen** otvara check van perioda, occurrence ostaje DONE.
5. **Naknadni complete** briše MISSED klasifikaciju.
6. **Nema per-org / per-room konfiguracije** kontrolnih stavki.
7. **OB-01** nije vezan za negativan rezultat linije (niti postoji negativan rezultat).
8. **t2m occurrence** može izostati ako aktivacija/scheduler nije uhvatio period (ops rizik).

---

## D. Integritet istorijskih dokaza

| Promena | Uticaj na postojeći OB-11 |
|---|---|
| Dodavanje stavke u `DEFAULT_LINES` | Samo novi checkovi |
| Brisanje / izmena naziva u `DEFAULT_LINES` | Samo novi checkovi |
| Deaktivacija (nema org flag) | N/A |
| Promena učestalosti TaskDefinition | Novi occurrence periodi; stari zapisi netaknuti |
| Promena prostorije | N/A (nema veze) |
| Promena odgovornog | Nema „odgovornog“ na liniji konfiguracije; `done_by` je actor na izvršenju |
| Django admin edit `HygieneLine` | **Može promeniti istoriju** (nema append-only zaštite kao B8C) |

**Snapshot:** da — `HygieneLine` redovi su kopija u trenutku kreiranja.  
**Rezultat stavke:** samo `is_done` + ko/kad; nema zadovoljava/ne zadovoljava.  
**Zaključak:** istorija dnevnog OB-11 je relativno stabilna kao snapshot labela/kodova, ali **nije zaključana** ORM zaštitom; periodični zadaci **nemaju** listu-dokaz.

---

## E. Analiza postojećih neuspešnih testova

Izvor: `ops/tests/test_task_engine_audit_regressions.py` (namerno dokumentuju rizik; header: ne popravljati u toj fazi).

### E.1 Istorijski reopen — check OPEN, occurrence DONE

- **Test:** `test_historical_reopen_must_keep_check_and_occurrence_aligned`
- **Reprodukcija:** DONE check + DONE t2 za `PAST`; POST `action=reopen` sa „danas“ van perioda.
- **Uzrok:** `hygiene_detail` uvek otvara check; `sync_hygiene_reopen` namerno **ne** dira occurrence van perioda → raskorak.
- **Predlog:** zabraniti reopen van perioda **ili** reopen oba entiteta usklađeno uz audit flag „late amendment“ (poslovna odluka).

### E.2 Naknadni complete OPEN check-a pretvara MISSED → DONE

- **Test:** `test_completing_past_open_check_must_not_convert_missed_occurrence_to_done`
- **Reprodukcija:** PAST occurrence = MISSED; OPEN check za PAST; complete sa svim SP.
- **Uzrok:** `close_hygiene_task` bez uslova postavlja DONE.
- **Predlog:** late complete čuva MISSED (ili poseban status/late flag) i ne briše „propušteno“; evidencija ostaje na HygieneCheck.

### E.3 Periodični complete bez dokaza

- **Test:** `test_periodic_completion_should_require_linked_evidence`
- **Reprodukcija:** POST `hygiene_periodic_done` za OPEN t2w bez OB-11 linije/dokaza.
- **Uzrok:** `complete_hygiene_periodic` zahteva samo OPEN + tekući period + aktivnost.
- **Predlog:** zahtevati povezan dokaz (period-scoped check / linija / snapshot) pre DONE.

### E.4 HygieneAccessTests ERROR

- **Fajl:** `ops/tests/test_hygiene_access.py` `setUpTestData`
- **Uzrok:** `Industry.objects.create(code='pekara')` sudara sa seed-om (`organizations.0007_more_industries`).
- **Predlog:** `get_or_create` / `get(code=...)`. Nije t1/t2 poslovni bug — fixture.

---

## F. Predlog zajedničke arhitekture (za odobrenje)

**Cilj:** t2, t2w, t2m = ista kontrolna lista infrastruktura, različita učestalost.

1. **Zadržati** `HygieneCheck` + `HygieneLine` kao dokaz (ne uvoditi TemperatureDutyObligation paralel).
2. **Proširiti** check na period (dan / nedelja / mesec) ili uvesti jasan tip `cadence` + `period_start/end` na check-u.
3. **Snapshot stavki** pri otvaranju perioda (kao sadašnji `seed_lines`).
4. **Zatvaranje occurrence** samo kada postoji povezan DONE check (ili ekvivalentan dokaz) — za sve tri cadence.
5. **Ukloniti / razdvojiti** lažnu spregu: NP/MP checkbox na dnevnom listu ≠ t2w/t2m complete.
6. **Zaštite:** reopen i late complete usklađeni sa occurrence statusom (MISSED ne briše se tiho).
7. **OB-01:** ne auto-otvarati; tek posle poslovne odluke o „neodgovarajuće“.
8. **Konfiguracija stavki** (per-org / room): zasebna etapa ako treba — nije preduslov za dokaznu usklađenost t2w/t2m.

---

## G. Šta već postoji i ne treba ponovo graditi

| Kapacitet | Izvor |
|---|---|
| Scheduler / watermark / lock | B7 `sync_haccp_tasks` |
| TaskOccurrence + MISSED | `scheduling.ensure_occurrences` |
| Aktivacioni periodi | `OrganizationTaskActivation` |
| Dnevni OB-11 snapshot + UI | `HygieneCheck` / `HygieneLine` / templates |
| Actor stamp na liniji i check-u | `done_by`, `completed_by` |
| Tenant izolacija | `require_tenant` + org FK |
| Arhiviranje / read-only org | B8A/B8B |
| Idempotentan first-writer na periodic complete | `complete_hygiene_periodic` (DONE čuva prvog) |
| Board sakrivanje dnevnog t2 dok je open check | `load_task_board` |
| Audit testovi kao specifikacija rizika | `test_task_engine_audit_regressions.py` |

**Ne kopirati slepo:** `TemperatureDutyObligation`, ColdSpot config audit, alarm ledger.

---

## H. Otvorena poslovna pitanja (odluka pre koda)

1. Da li t2w/t2m **moraju** imati kontrolnu listu sa stavkama, ili dovoljan jedan dokazni zapis + napomena?
2. Da li NP/MP ostaju na dnevnom OB-11 kao opcioni checkbox, ili se potpuno sele na nedeljni/mesečni dokument?
3. Reopen istorije: **zabraniti**, ili dozvoliti uz usklađen occurrence + audit?
4. Naknadni unos posle MISSED: dozvoljen kao late evidence **bez** brisanja MISSED, ili potpuno zabranjen?
5. Treba li pojam **neodgovarajuće** (pass/fail) na stavci, odvojeno od „urađeno“?
6. Ako fail postoji: da li ikad auto OB-01, ili samo ručni draft?
7. Da li vlasnik sme da **konfiguriše** stavke / prostorije u H2, ili ostaje centralni katalog?
8. Šta sa postojećim t2w DONE bez dokaza (migracija / backfill / ostaviti legacy)?

---

## I. Predloženi redosled implementacije (posle odobrenja)

| Korak | Sadržaj | Napomena |
|---|---|---|
| H2 | Popravke audit rizika: reopen policy, MISSED zaštita, evidence gate za t2w/t2m | Bez novog feature scope-a |
| H3 | Zajednički period-scoped dokaz (check) za weekly/monthly + UI | Koristi postojeći HygieneCheck obrazac |
| H4 | Uskladiti board/today (ukloniti dvostruki NP/MP tok) | UX bez redizajna |
| H5 | Fixture HygieneAccess + regressioni testovi zeleni | |
| H6 | (Opciono) per-org katalog / room / pass-fail / OB-01 policy | Tek posle H2–H4 i poslovnih odgovora |

---

## UI pregled (postojeće, bez redizajna)

Pregledano lokalno (Zaga, 2026-11-27):

| Stranica | Stanje |
|---|---|
| `/higijena/` | Istorija: otvoreni/završeni OB-11; CTA „Kreiraj za danas“ |
| `/higijena/<pk>/` (open) | SP lista + collapsible NP/MP + napomena + Sačuvaj / Završi |
| `/higijena/<pk>/` (done) | Readonly checkboxi + actor/vreme + **Ponovo otvori** |
| `/zadaci/` | Link „Higijena radnog prostora · Dnevna kontrola“; t2w jedan-klik kad je OPEN u periodu („Označi urađeno“) |
| Napredak | „N od 5 svakodnevnih kontrola“ (samo SP) |
| Negativan rezultat | **Nema UI** — samo checkbox |

Screenshot sesija: browser na `127.0.0.1:8002` (istorija, otvoreni detail 25.11., završeni detail 24.11. sa reopen, zadaci).

---

## Zaključak

Dnevni t2 ima stvaran OB-11 dokument sa snapshot stavkama. Nedeljni/mesečni zadaci dele Task Engine raspored, ali **ne dele dokazni mehanizam** — zato audit FAIL-ovi. Najjednostavniji održiv put: proširiti postojeći HygieneCheck model na sve tri cadence, zatvoriti occurrence samo uz dokaz, i zatvoriti rupe reopen/MISSED — **bez** TemperatureDutyObligation i **bez** auto OB-01 dok poslovno ne odlučite.

**Čeka se odobrenje pre bilo kakve implementacije.**
