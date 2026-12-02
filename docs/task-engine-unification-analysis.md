# Analiza: jedinstveni Task Engine (sistemski + custom + dokazi)

Datum: 2026-11-28  
Obim: **samo analiza**. Bez izmene modela, migracija, poslovne logike i podataka.  
Preduslovi: t1 B1–B9, H1 analiza, H2 dnevni integritet, custom zadaci (migration `0020`).

**Status H3:** nije započet. Nema `docs/h3*`, nema migracije koja proširuje `HygieneCheck` na cadence/period, `complete_hygiene_periodic` i dalje radi jedan-klik bez kontrolne liste. U ovoj sesiji nije menjana higijenska logika za H3 — samo čitanje koda i pokretanje lokalnog servera.

---

## A. Trenutna arhitektura Task Engine-a

### A.1 Zajednički kičmeni stub

```
TaskDefinition (katalog platforme ILI org-custom)
        │
        ▼
OrganizationTask (+ weekday/monthday/due_time override, enabled, active_from)
        │
        ▼
OrganizationTaskActivation [started_on, ended_on]
        │
        ▼
TaskOccurrence (period_start/end, due_at, status open|done|missed|cancelled)
        │
        ├── zatvaranje zavisi od kind + record_key / specijalnih pravila
        └── opciono FK / reverse dokaz (hygiene_check, goods_receipt, obligations…)
```

**Scheduler:** `ensure_occurrences` (UI + B7 `sync_haccp_tasks`) generiše pojave za daily/weekly/monthly. EVENT (prijem) se ne generiše ovde. Delimični periodi pri aktivaciji usred nedelje/meseca se ne duguju (nema lažnog MISSED).

**Tabla:** `load_task_board` / `load_tasks_screen` — jedan UI za sve tipove, sa posebnim prezentacijama po ključu evidencije.

### A.2 Tipovi definicije (`TaskDefinition.Kind`)

| Kind | Namena u katalogu | Kako se stvarno zatvara |
|---|---|---|
| **CONFIRM** | Potvrda izvršenja | `complete_task` ili `complete_custom_confirm` (checklist/napomena); **izuzeće:** t1 blokiran |
| **RECORD** | Evidencija / dokument | Zatvaranje kroz specijalizovani dokument (higijena, prijem); `complete_task` vraća `False` |
| **AUTO** | Automatska provera | Trenutno bez implementiranih `auto_key` |

Postojeći `kind` + `record_key` / `auto_key` / `hygiene_line_code` već nose ideju „zajednički lifecycle, različit dokaz“ — bez potrebe za novim enum tipovima.

### A.3 Dokazni putanje (danas)

| Zadatak | Kind (katalog) | Dokaz | Zatvaranje |
|---|---|---|---|
| t1 | CONFIRM (istorijski) | `TemperatureDutyObligation` (+ merenja) | `close_temperature_duty_if_complete`; manuelni confirm zabranjen |
| t2 | RECORD `hygiene` | `HygieneCheck` + `HygieneLine` (OB-11) | `complete_daily_hygiene` + H2 zaštite |
| t2w / t2m | RECORD `hygiene` + `hygiene_line_code` | **Nema** kontrolne liste / OB-11 period-dokaza | `complete_hygiene_periodic` jedan klik |
| t3 | RECORD `receiving` | `GoodsReceipt` + linije (OB-15) | `complete_goods_receipt` |
| t4 | CONFIRM | Legacy | Isključen; naslednik t2w |
| Custom | CONFIRM (obavezno) | `TaskOccurrence.note` + `TaskOccurrenceCheckItem` | `complete_custom_confirm` / `complete_task` |

### A.4 Dva mehanizma „kontrolne liste“

1. **Custom / CONFIRM extras**  
   - Konfiguracija: `TaskDefinitionChecklistItem`  
   - Izvršenje: `TaskOccurrenceCheckItem` (snapshot pri prvom otvaranju pojave)  
   - Nema `code`, `cadence`, `is_required`, `done_by`/`done_at` po stavci

2. **Higijena OB-11**  
   - Konfiguracija: hardkodovani `DEFAULT_LINES` u `ops/hygiene.py`  
   - Izvršenje: `HygieneLine` na `HygieneCheck` (snapshot pri kreiranju check-a)  
   - Ima `code`, SP/NP/MP, `is_required`, actor po liniji; unique `(organization, work_date)`

Ovo su **funkcionalno slični**, ali **poslovno različiti** mehanizmi: potvrda sa checklistom ≠ HACCP dokument OB-11.

---

## B. Preklapanja između custom zadataka i higijene

### B.1 Uporedna tabela lifecycle-a

| Korak | Custom CONFIRM | Higijena t2 (dnevna) | Higijena t2w/t2m |
|---|---|---|---|
| Kreiranje zadatka | Owner: `create_custom_task` | Platform katalog + `assign_organization_tasks` | Isto + `activate_periodic_hygiene…` |
| Stavke | Owner unosi labele | Fiksni `DEFAULT_LINES` | Metadata `hladnjaci`/`prostor`; nema sopstvene liste |
| Učestalost | Owner menja cadence D/W/M | Fiksno daily | Fiksno weekly/monthly |
| Rok | `due_time` na def/org_task | Obično EOD | Due dan (weekday/monthday) |
| Aktivacija | `OrganizationTask.enabled` + activation windows | Isto | Isto (+ t4 retire) |
| Snapshot liste | `TaskOccurrenceCheckItem` copy-once | `HygieneLine` pri seed | Nema |
| Napredak | Draft save na detail | Save linija + note | Nema |
| Završavanje | Sve stavke + note policy | Sve SP required → DONE check + occurrence | Jedan klik → DONE occurrence |
| Reopen | U periodu; briše `done_by`/`done_at` | U periodu; **čuva** `completed_by`/`completed_at`; H2 | Nema reopen tok |
| Istorija | Task board history | `/higijena/` + board | Samo occurrence DONE |
| MISSED | Scheduler | Scheduler + H2 zabrana MISSED→DONE | Scheduler + covers_period filter |
| Audit | Minimalan (stamp na occurrence) | Check + line actors; bez reopen event tabele | Samo `done_by`/`done_at` |
| Arhiviranje | Custom complete **ne** zove eksplicitno `assert_organization_operational` | H2 zove | Periodic zove |
| Room | Nema | Nema na liniji | Nema |

### B.2 Šta se stvarno preklapa

| Preklapanje | Ocena |
|---|---|
| Raspored (cadence, due, activation, MISSED) | **Isti engine** — već zajednički |
| Tabla / URL-ovi zadataka | **Isti UI sloj** |
| „Kontrolna lista“ kao UX | **Sličan UX**, različiti modeli |
| Soft enable/disable | **Isti** `OrganizationTask` |
| Owner podešavanje rasporeda kataloga | Delimično na `/podesavanja/zadaci/` |
| Per-org konfiguracija stavki higijene | **Ne postoji** (custom ima; higijena nema) |
| Period-scoped OB-11 za t2w/t2m | **Ne postoji** (H3 gap) |

### B.3 Lažno preklapanje koje treba raskinuti

Na dnevnom OB-11 postoje NP/MP checkboxi (`hladnjaci`, `prostor`) koji **nisu** povezani sa t2w/t2m `TaskOccurrence`. Paralelno, t2w/t2m se zatvaraju jednim klikom. To stvara utisak dva sistema za isto — jer i jesu: opcioni dnevni checkbox + periodični confirm bez dokaza.

---

## C. Funkcionalnosti koje već možemo ponovo koristiti

1. **TaskDefinition / OrganizationTask / Activation / Occurrence** — jedinstveni lifecycle za sistemske i custom.  
2. **`ensure_occurrences` + B7 scheduler** — periodi, MISSED, anti-false-MISSED.  
3. **Task board prezentacija** — href / modal / detail page routing.  
4. **Custom settings UI** (`/podesavanja/zadaci/`) — obrazac za cadence, rok, enable, checklist labele.  
5. **Snapshot pattern** — „kopiraj šablon jednom, kasnije izmene kataloga ne diraju otvoreno“.  
6. **H2 period/MISSED/reopen pravila** — treba ih proširiti na sve hygiene cadence, ne reinvenisati.  
7. **RECORD evidence gate pattern** — t1 i receiving već dokazuju da CONFIRM/RECORD nisu dovoljni sami: zatvaranje ide kroz specijalizovani servis.  
8. **`record_key` routing** — board već grana po `hygiene` / `receiving`.

---

## D. Funkcionalnosti koje su opravdano specifične

| Specifičnost | Zašto ne spajati nasilno |
|---|---|
| **HygieneCheck / HygieneLine** | OB-11 je formalni dokument: status check-a, note, `completed_by`/`at`, CorrectiveAction veza, SP required semantika, istorija po dokumentu |
| **TemperatureDutyObligation** | OB-10 dokaz merenja/izuzimanja; ne checklist |
| **GoodsReceipt** | OB-15 dokument sa linijama robe i rezultatom kontrole |
| **Custom = samo CONFIRM** | Namerno bez `record_key`/`document` — korisnik ne sme da „konfiguriše“ lažni OB-11 |
| **Sistemski kind/record_key** | Zaključani dokazni put; owner menja samo enable/raspored, ne vrstu dokaza |
| **t1 kind=CONFIRM** | Istorijski constraint; runtime već evidence-gated |

**Zaključak:** ne treba jedan model za sve dokaze. Treba jedan **konfiguracioni + occurrence** sloj, i **plug-in dokazi** po `record_key` / specijalnim pravilima.

---

## E. Predlog jedinstvenog sistema

### E.1 Princip

```
[ Konfiguracija zadatka ]     zajednički
[ Raspored / aktivacija ]     zajednički
[ TaskOccurrence ]            zajednički lifecycle
[ Evidence adapter ]          specifičan po tipu dokaza
```

Evidence adapteri (postojeći ili planirani):

| Adapter | Dokaz | Koriste |
|---|---|---|
| `confirm` | occurrence (+ opciona checklist/napomena) | custom, obični confirm |
| `hygiene` | `HygieneCheck` + `HygieneLine` | t2, **i** t2w/t2m posle H3 |
| `temperature` | `TemperatureDutyObligation` | t1 |
| `receiving` | `GoodsReceipt` | t3 |

### E.2 Da li custom checklist može biti zajednički sistem konfiguracije?

**Delimično da — kao šablon stavki, ne kao dokaz izvršenja.**

- `TaskDefinitionChecklistItem` je dobar **UX/šablon** za labele koje owner uređuje.  
- Za higijenu **ne** treba materializovati napredak u `TaskOccurrenceCheckItem`, jer:
  - gubi se OB-11 dokument i H2 semantika;
  - nema `code` / required / line-level actor;
  - meša se confirm-dokaz sa HACCP evidencijom;
  - istorijski OB-11 i CorrectiveAction ostaju na `HygieneCheck`.

**Preporuka:**  
- Custom i dalje: `TaskDefinitionChecklistItem` → `TaskOccurrenceCheckItem`.  
- Higijena: šablon stavki (platform default + kasnije per-org override) → snapshot u `HygieneLine` na `HygieneCheck`.  
- Zajednički može biti **servisni sloj** („učitaј šablon za definition/cadence“) i **settings UI**, ne nužno isti ORM red za izvršenje.

### E.3 Da li higijena može koristiti isti mehanizam definisanja stavki i ponavljanja?

| Sloj | Odgovor |
|---|---|
| Ponavljanje (D/W/M) | **Već koristi** — isti `TaskDefinition.cadence` + scheduler |
| Definisanje stavki | **Treba uvesti** org/platform šablon; danas je hardkod |
| Dokaz | **Ostaje HygieneCheck/Line** (proširen na period), ne OccurrenceCheckItem |
| Završavanje | Zajednički „evidence gate“: occurrence DONE tek kad je dokaz DONE |

### E.4 NP/MP na dnevnom OB-11

Predlog (poslovna odluka pre koda):

1. **Kratkoročno (H3):** t2w/t2m dobijaju sopstveni period-scoped `HygieneCheck` sa obaveznim stavkama; dnevni NP/MP checkbox ostaje opcioni / legacy UI (nije dokaz za t2w/t2m).  
2. **Srednjoročno (H4/H7):** ukloniti ili jasno označiti NP/MP na dnevnom obrascu kao „nije periodična evidencija“, da nestane dvostruki tok.  
3. **Ne** mapirati postojeće čekirane NP/MP u DONE t2w/t2m retroaktivno.

---

## F. Predlog modela i odnosa

### F.1 Zadržati

- `TaskDefinition`, `OrganizationTask`, `OrganizationTaskActivation`, `TaskOccurrence`  
- `TaskDefinitionChecklistItem` / `TaskOccurrenceCheckItem` za **CONFIRM/custom**  
- `HygieneCheck` / `HygieneLine` kao **OB-11 dokaz**  
- `TemperatureDutyObligation`, `GoodsReceipt`  
- `TaskOccurrence.hygiene_check` FK

### F.2 Predloženo proširenje (tek posle odluke; nije implementacija)

**HygieneCheck** (minimalno za periodični dokaz):

- `cadence` ∈ {daily, weekly, monthly} (default `daily` za postojeće redove)  
- `period_start`, `period_end` (za daily = `work_date`)  
- `due_at` opciono (iz occurrence semantike)  
- unique **ne** samo `(organization, work_date)` već `(organization, cadence, period_start)` (ili ekvivalent)  
- `work_date` zadržati radi kompatibilnosti (npr. = `period_start` ili dan završetka — dogovoriti)

**Šablon stavki higijene** (jedna od opcija):

| Opcija | Opis | Pros | Cons |
|---|---|---|---|
| **A. Proširiti `TaskDefinitionChecklistItem`** | Dodati `code`, `is_required`, opciono `line_cadence`; vezati na t2/t2w/t2m definicije | Jedan settings obrazac | Meša confirm checklist sa HACCP šablonom; custom danas nema code |
| **B. Novi `HygieneChecklistTemplate` / Item** | Poseban šablon samo za hygiene record_key | Čista semantika OB-11 | Još jedan model |
| **C. Ostaje `DEFAULT_LINES` + org override JSON/model u H4** | H3 koristi fiksne liste po cadence | Najmanji rizik za H3 | Konfiguracija ownera kasnije |

**Preporuka analize:** za H3 uzeti **C ili tanki A samo za sistemske hygiene definicije**, a owner konfiguraciju stavki ostaviti za H4. Ne forsiraти spajanje sa custom checklist ORM-om u istoj etapi.

### F.3 Relacije posle H3 (ciljno)

```
TaskDefinition (t2 / t2w / t2m)
    └── checklist šablon (platform/org) ──seed──► HygieneLine[]
TaskOccurrence ──FK──► HygieneCheck (1:1 po periodu)
HygieneCheck { cadence, period_start, period_end, status, … }
```

Custom ostaje:

```
TaskDefinition (org CONFIRM)
    └── TaskDefinitionChecklistItem ──copy──► TaskOccurrenceCheckItem
TaskOccurrence (bez HygieneCheck)
```

### F.4 Centralno upravljanje — šta već postoji

| Želja vlasnika | Danas |
|---|---|
| Pregled sistemskih zadataka | **Da** — `/podesavanja/zadaci/` |
| Kreiranje custom zadataka | **Da** |
| Dodavanje kontrolnih stavki (custom) | **Da** |
| Menjanje učestalosti (custom) | **Da**; katalog **ne** (fiksno) |
| Podešavanje rokova | **Da** (override na katalogu i custom) |
| Aktivacija / deaktivacija | **Da** |
| Prilagođavanje higijenskih kontrolnih lista | **Ne** |
| Veza aktivnosti ↔ prostorije | **Ne** na zadacima (Room postoji za ColdSpot) |

**Zaštita sistemskih dokaza (obavezno zadržati):**

- Owner **ne sme** promeniti `kind` / `record_key` / `document` kataloga.  
- t1 ostaje evidence-gated.  
- t2/t2w/t2m ostaju RECORD→OB-11 (posle H3 i periodični).  
- t3 ostaje RECORD→OB-15.  
- Custom ostaje bez document/record_key.

---

## G. Potrebne izmene i eventualne migracije (tek posle odluke)

| Faza | Izmene | Migracija |
|---|---|---|
| H3 (revidirano) | Period-scoped `HygieneCheck`; evidence gate t2w/t2m; ukloniti one-click; UI link sa boarda na listu | Da — proširenje `HygieneCheck` + backfill daily cadence; legacy DONE flag bez izmišljenih linija |
| H4 | Per-org šablon stavki; settings UI; room opciono | Da — template model ili proširenje checklist item |
| H5 | Pass/fail / reakcije / OB-01 policy | Po odluci |
| H6 | Scheduler-side snapshot/audit reopen događaja | Po odluci |
| H7 | UI usklađivanje (ukloniti dvostruki NP/MP tok) | Moguće bez teške migracije |
| Unifikacija settings | Isti ekran: katalog + custom + hygiene templates | UI + servis; oprez sa custom form constraints |

**Nije predloženo:** brisanje `TaskOccurrenceCheckItem` niti migracija istorijskih OB-11 u occurrence checklist.

---

## H. Rizici po postojeće funkcionalnosti

| Rizik | Uticaj | Mitigacija |
|---|---|---|
| Spajanje HygieneLine ≡ OccurrenceCheckItem | Gubitak OB-11 / H2 / CA veza | **Ne spajati dokaze** |
| Dozvoliti custom RECORD/OB obrasce | Zaobilaženje HACCP dokaza | Zadržati `clean()` zabrane |
| Menjanje unique `(org, work_date)` bez backfill | Duplikati / pad migracije | Backfill cadence=daily; novi unique sa cadence+period |
| H3 one-click uklanjanje | Lomi postojeće testove koji očekuju „Označi urađeno“ | Ažurirati periodic complete testove na evidence tok; audit test ostaje specifikacija |
| Katalog checklist na t2 menja seed | Stari checkovi OK (snapshot); novi drugačiji | Dokumentovati; test snapshot stabilnosti |
| Archive guard na custom | Rupa u odnosu na H2 | Poseban mali fix van H3 ili uz unifikaciju complete servisa |
| Reopen stamp razlika (custom briše done_*, higijena čuva completed_*) | Konfuzija audita | Ujednačiti politiku u H6, ne tiho sada |
| Room na hygiene liniji prerano | Scope creep | H4+ |
| Paralelan „WeeklyHygieneCheck“ model | Dupli engine | **Zabranjeno** — proširiti postojeći HygieneCheck |

---

## I. Revidirani plan H3–H8

| Korak | Sadržaj | Napomena |
|---|---|---|
| **H3** | Period-scoped OB-11 dokaz za t2/t2w/t2m na **istom** `HygieneCheck`; evidence gate; ukloniti one-click; H2 pravila na sve cadence; legacy DONE bez lažnog backfill-a; minimalni UI | **Ne** gradi drugi checklist ORM; **ne** meša sa custom `TaskOccurrenceCheckItem` kao dokazom |
| **H4** | Jedinstvena konfiguracija stavki higijene (per-org); settings na `/podesavanja/zadaci/` ili sekcija; opciono room; razdvojiti NP/MP sa dnevnog obrasca od periodičnog dokaza | Custom checklist UI kao uzor, ne kao storage dokaza |
| **H5** | Pass/fail / odstupanja / reakcije / OB-01 policy | Tek posle poslovne odluke |
| **H6** | Request-nezavisan snapshot/scheduler audit; reopen event istorija; ujednačiti archive/operate guard | |
| **H7** | Finalni hygiene UI; board copy; istorija cadence jasno; ukloniti zbunjujući dvostruki NP/MP | |
| **H8** (novo u planu) | Unifikacija „Task settings“ kao jednog upravljačkog centra: sistemski (zaključan dokaz) + custom + hygiene templates; dokumentovati evidence-adapter ugovor; regresija t1/H2/custom | Arhitekturni sloj, ne novi kind enum |

### Redosled odluka pre koda

1. Potvrditi: **HygieneCheck ostaje jedini OB-11 dokaz** (daily+weekly+monthly).  
2. Potvrditi: **custom checklist ostaje CONFIRM dokaz**, ne OB-11.  
3. Odlučiti šablon stavki za H3: `DEFAULT_LINES` po cadence vs rani template model.  
4. Odlučiti sudbinu NP/MP checkboxa na dnevnom OB-11 (zadrži legacy / sakrij / ukloni u H4/H7).  
5. Tek onda implementirati H3.

---

## Zaključak

Task Engine **već jeste** jedinstven na nivou definicije, aktivacije, pojave i schedulera. Dupliranje koje boli nije raspored — već **dva checklist mehanizma** (custom confirm vs OB-11) plus **periodična higijena bez dokaza**.

Ispravan smer nije „sve strpati u `TaskOccurrenceCheckItem`“, već:

- zajednički lifecycle + settings,
- razdvojeni evidence adapteri,
- higijena t2/t2w/t2m zatvorena istim OB-11 dokumentom (`HygieneCheck`),
- custom zadržan kao potvrda sa svojom checklistom.

**Čeka se arhitektonska odluka pre nastavka H3 implementacije.**
