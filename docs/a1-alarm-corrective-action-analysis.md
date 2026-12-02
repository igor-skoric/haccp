# A1 — Analiza alarma i korektivnih mera

**Datum:** 2026-11-29  
**Obim:** samo analiza; bez izmene koda, Task Engine-a, obrazaca, prijema sirovina ili IoT integracije.  
**Baseline:** SQLite 713 / 3 FAIL; PostgreSQL 713 / 3 FAIL, 0 ERROR; PG concurrency 29/29 OK.

---

## 1. Trenutno stanje

Sistem ima **dva slojа** za temperaturne alarme:

| Sloj | Uloga | Status |
|------|--------|--------|
| **AlarmEpisode + AlarmObservation** | Glavni ledger kontinuiranih neusaglašenosti (ručno i senzor) | Potpuno implementiran (backend + `/alerti/` + detalj) |
| **Legacy `open_alerts` / `TemperatureReading.corrective_*`** | Stari OB-10 kartice po pojedinačnom merenju istog dana | Delimično — ostaje za zapise bez epizode; nova merenja idu u epizode |
| **CorrectiveAction (OB-01)** | Formalni nalog (DRAFT→OPEN→EXECUTED→CLOSED) | Servis potpun; UI samo za **ručni** nacrt; veza sa alarmom postoji u API-ju servisa, ne u UI toku |
| **OFFLINE / SENSOR_FAULT** | Tipovi na modelu | Delimično — tipovi postoje; automatsko generisanje OFFLINE nije u produkcijskom toku (IoT van opsega A1) |

Zaposleni vidi probleme na `/alerti/` (Aktivni / Čeka obradu / Istorija) i na Početnoj (`attention` + `temp_status`). Formalne OB-01 mere žive na `/korektivne/`, odvojeno od reakcije na alarm.

---

## 2. Inventar funkcionalnosti

### 2.1 AlarmEpisode — potpuno

- Jedna **otvorena** epizoda po `(organization, cold_spot, parameter, source)` (DB constraint).
- `source=manual` i `source=sensor` su **odvojeni tokovi** na istoj poziciji.
- Stanja: kandidat (`triggered_at=null`) → potvrđen alarm → oporavljen (`recovered_at`).
- Agregati: extrema, `violating_reading_count`, snapshot granica, `consecutive_good_count`.
- Potvrda zaposlenog (`acknowledged_*`) i reakcije (`reaction_note` + `AlarmEpisodeReaction`) odvojene od tehničkog oporavka.
- Board: `alarm_episode_board` → active / needs_handling / history.
- UI: kartice, detalj sa grafikonom, potvrda, višestruke reakcije.

### 2.2 AlarmObservation — potpuno

- Ledger svakog očitavanja u alarmni tok (idempotentnost po PK merenja / `external_measurement_id`).
- `applied` flag; late ručni unos može ostati `applied=False` bez rebuild-a.
- Senzor: late merenje → in-place rebuild otvorenog toka; ručno: `rebuild_if_late=False`.

### 2.3 TemperatureReading — potpuno (za A1)

- Snima vrednost, granice u trenutku unosa, `is_within_limits`, `work_date`, `source`, opcioni `measured_at`.
- Polja `corrective_action` / `corrective_by` / `corrective_at` = **legacy napomena reakcije na merenje**, ne OB-01 model.
- Nakon snimanja: `process_temperature_reading` → AlarmObservation/Episode.
- Zaključano dokazno merenje (T1) ne sme se menjati/brisati.

### 2.4 Reakcije na alarme — potpuno (epizode); delimično (legacy)

| Mehanizam | Šta radi | Šta ne radi |
|-----------|----------|-------------|
| `record_alarm_reaction` + `AlarmEpisodeReaction` | Append-only napomene; prva puni `episode.reaction_note` | Ne zatvara epizodu; nije OB-01 |
| Legacy `add_corrective_action` na reading | Napomena na OOR merenju | Ne zatvara alarm; nije OB-01; samo za kartice bez epizode |
| Potvrda (`acknowledge`) | „Vidim alarm“ | Nije reakcija niti oporavak |

### 2.5 CorrectiveAction / CorrectiveActionEvent / OB-01

| Deo | Status |
|-----|--------|
| Model + constrainti (jedan aktivan OB-01 po izvoru) | Potpuno |
| Servis: draft / open / execute / verify (pass→close, fail→OPEN) | Potpuno |
| Append-only `CorrectiveActionEvent` | Potpuno (tip `NOTE` na modelu **nije** pisan iz servisa) |
| `create_draft_from_alarm_episode` / `…_temperature_reading` / hygiene / goods | Servis postoji |
| UI kreiranje iz alarma | **Nedostaje** — UI zove samo `create_draft_manual` |
| Automatsko kreiranje OB-01 pri OOR | **Namerno nema** (ispravno) |
| Veza UI alarm ↔ OB-01 | **Nedostaje** (nema CTA sa detalja epizode) |
| Cancel / void / standalone close | **Nedostaje** — zatvaranje samo uspešnom verifikacijom |

### 2.6 Manual alert workflow — potpuno (nova merenja)

1. Ručno merenje van granica → odmah `triggered_at` (bez tolerancije).  
2. Ponovljena OOR na istoj poziciji → ista epizoda (`violating_reading_count++`).  
3. Reakcija zaposlenog (opciono, može više puta) — epizoda ostaje aktivna.  
4. Prvo merenje u granicama → `recovered_at`.  
5. Ako nema reakcije → tab „Čeka obradu“; sa reakcijom → „Istorija“.  
6. Novo OOR posle oporavka → **nova** epizoda.

### 2.7 Sensor alert workflow — potpuno (osim OFFLINE generisanja)

1. OOR → kandidat; potvrda nakon `alarm_tolerance_minutes`.  
2. Oporavak: `recovery_good_readings` uzastopnih dobrih.  
3. Late/out-of-order: kategorije A (bezbedan rebuild otvorenog toka) / B (unutar recovered intervala, ledger only) / C (nesigurna granica, ledger only); duplikat `external_measurement_id` ne uvećava brojače.  
4. Ručno merenje **ne zatvara** senzorsku epizodu i obrnuto.  
5. Produkcijski IoT ingest → `process_observations` **nije** ušao u A1 opseg (`missing_reading_threshold_minutes` na ColdSpot-u ne koristi engine).

---

## 3. Životni ciklus alarma

```
OOR merenje
    │
    ├─ manual: odmah triggered
    └─ sensor: kandidat → triggered nakon tolerancije
    │
    ▼
Jedna otvorena epizoda (isti spot+param+source)
    │  + ponovljena OOR se agregiraju
    │
    ├─ (opciono) potvrda zaposlenog
    ├─ (opciono) jedna ili više reakcija  ≠  oporavak
    │
    ▼
Dobra merenja (manual: 1; sensor: N)
    │
    ▼
recovered_at set
    │
    ├─ bez reakcije → needs_handling
    └─ sa reakcijom → history
    │
    ▼
Novo OOR → nova epizoda (nema „besplatnog“ duplog aktivnog alarma)
```

### Sprečavanje više alarma za isti kontinuirani problem

**Da** — unique constraint na otvorenu epizodu po `(org, spot, parameter, source)`. Kontinuirano odstupanje ostaje jedna kartica; broj odstupanja je `violating_reading_count`.

### Ručno vs senzor (kratko)

| | Ručno OB-10 | Senzor |
|--|-------------|--------|
| Trigger | Odmah | Tolerancija (min) |
| Recovery | 1 dobro | `recovery_good_readings` |
| Late unos | Bez rebuild otvorenog toka | Rebuild otvorenog toka |
| UI oznaka | „Ručno OB-10“ | „Automatski senzor“ |

### Istorija

- Epizode sa reakcijom posle oporavka → `/alerti/?tab=history`.  
- Observation ledger + reaction timeline na detalju.  
- Legacy recovered kartice mogu se još pojaviti u istom boardu ako nemaju epizodu.

---

## 4. Korektivne mere (OB-01)

### Kada nastaje OB-01

- **Samo eksplicitno** — nije automatska posledica temperaturnog odstupanja.
- Izvori u modelu: `manual`, `alarm_episode`, `temperature_reading`, `hygiene_check`, `goods_receipt`.
- U UI danas: zaposleni sa `can_operate` kreira **ručni nacrt** na `/korektivne/nova/`.

### Ko može

| Akcija | Pravo |
|--------|--------|
| Nacrt, otvaranje, izvršenje | `can_operate` |
| Verifikacija | `can_configure` (vlasnik/podešavanja) |
| Izvršilac ≠ verifikator | Enforced |

### Tok

1. **DRAFT** — opis neusaglašenosti (+ opciona polja).  
2. **OPEN** — broj `YYYY-NNN`, obavezno: procena uticaja, planirana mera, odgovorno lice, rok.  
3. **EXECUTED** — opis izvršenja.  
4. **CLOSED** — uspešna verifikacija; fail vraća na OPEN (audit u eventima).

### Povezivanje sa alarmom

- Servis: `create_draft_from_alarm_episode` (idempotentno dok je aktivan OB-01 za tu epizodu).  
- UI: **nema** dugmeta „Otvori OB-01“ sa detalja alarma — rupa u proizvodnom toku, ne u modelu.

### Reakcija zaposlenog ≠ OB-01

| | Reakcija na alarm | OB-01 |
|--|-------------------|-------|
| Svrha | Brza evidencija šta je urađeno na terenu | Formalni HACCP nalog |
| Obavezno pri OOR? | Ne (ali „čeka obradu“ ako nema posle oporavka) | Ne |
| Zatvara temperaturu? | Ne | Ne |
| Broj / verifikacija | Ne | Da |
| UI hint | „Nije OB-01 i ne zatvara incident“ | Odvojena stranica |

**Ne pretpostavljati** da svako odstupanje zahteva OB-01 — trenutni dizajn to poštuje.

---

## 5. Tri FAIL testa (manual alert UI)

Pokrenuto: `ops.tests.test_manual_episode_ui` + `test_manual_alert_phases` → **3 FAIL** (ostalo OK).

Zajednički kontekst: testovi koriste fiksni `NOW = 2026-11-18`, a `open_alerts` / `sensor_cards` / `temp_status` koriste **`task_clock_date()` = stvarni lokalni dan** (npr. 2026-11-29). Epizode **nisu** day-scoped; legacy open_alerts i dnevni temp status **jesu**.

### FAIL 1 — `ManualAlertPhaseTests.test_reaction_without_remeasurement`

| | |
|--|--|
| **Očekivano** | Posle reakcije na aktivnu epizodu, Početna: `temp_status.tone == 'bad'` |
| **Trenutno** | `tone == 'warn'` („Nije potvrđeno“) |
| **Uzrok** | Merenje je na `work_date=2026-11-18`. `sensor_cards` za „danas“ ne vidi OOR → status `missing` → warn. `attention` i dalje ispravno prikazuje epizodu (`kind=episode`). |
| **Kod vs test** | **Mešavina.** Test pretpostavlja zamrznut sat. Dodatno: `temp_status` **namerno** gleda današnja merenja, ne aktivne epizode — pa višednevni aktivni alarm može imati `attention=bad` i `temp_status=warn/ok`. |
| **Minimalna ispravka** | (1) U testu zamrznuti `timezone` / `task_clock_date` na `NOW` — dovoljno da assertion odgovara ugovoru testa. (2) Odvojeno (proizvodna odluka): da li `temp_status` treba da postane `bad` dok postoji aktivna TEMP epizoda čak i bez današnjeg OOR carda — **ne dirati test samo da „prođe“ bez te odluke**. |

### FAIL 2 — `ManualEpisodeUiTests.test_legacy_toro_without_episode`

| | |
|--|--|
| **Očekivano** | Legacy OOR bez epizode → `episode_counts.active == 1`, kind `legacy` |
| **Trenutno** | `active == 0` |
| **Uzrok** | `_legacy_oor(..., NOW)` snima `work_date=NOW.date()`. `unified_alerts_board` zove `open_alerts(organization)` bez `today=` → filtrira stvarni dan → legacy kartica nije u boardu. |
| **Kod vs test** | **Zastarelo očekivanje testa usled kalendara**, ne regresija legacy logike. Isti scenario sa `when=timezone.localtime().replace(...)` na „danas“ prolazi. |
| **Minimalna ispravka** | Freeze clock / `task_clock_date` u setUp-u ovih UI testova na `NOW.date()`. Ne uklanjati legacy podršku. |

### FAIL 3 — `ManualEpisodeUiTests.test_no_double_count_new_and_legacy`

| | |
|--|--|
| **Očekivano** | Epizoda + legacy na drugoj poziciji → `active == 2`, kinds `{episode, legacy}` |
| **Trenutno** | `active == 1` (samo epizoda) |
| **Uzrok** | Isti day-scope na legacy kao FAIL 2. |
| **Kod vs test** | Test clock drift. |
| **Minimalna ispravka** | Isti freeze clock kao FAIL 2. |

**Zaključak:** sva tri FAIL-a dele **clock drift** (fiksni `NOW` vs živi `task_clock_date`). FAIL 1 dodatno otkriva **proizvodnu neusklađenost** `temp_status` vs aktivne epizode preko dana — to nije „pokvari test“, već tema za A2 plan.

---

## 6. Granični slučajevi

| Slučaj | Ponašanje danas | Ocena |
|--------|-----------------|-------|
| Odstupanje više dana | Epizoda ostaje otvorena dok ne dođe dovoljno dobrih merenja; traje na Aktivni | OK; Početna `temp_status` može lagati (vidi FAIL 1) |
| Reakcija bez ponovnog merenja | Epizoda aktivna; reakcija evidentirana | OK (namerno) |
| Normalizacija bez reakcije | recovered → „Čeka obradu“; arhiviranje objekta blokira | OK |
| Više reakcija | Append-only lista; `reaction_note` = prva | OK |
| Ponovno OOR posle normalizacije | Nova epizoda | OK |
| Zakasnela / duplirana senzorska | Rebuild / idempotency po external id | OK |
| Različit redosled prijema | Senzor rebuild; ručno late bez rebuild | OK (različita politika) |
| Nestanak komunikacije senzora | Tipovi OFFLINE/SENSOR_FAULT postoje; `ensure_no_offline_without_iot` je samo guard; nema automatskog otvaranja | Rupa (IoT van A1) |
| Promena temperaturnih granica | Nova merenja koriste nove granice; stara čuvaju snapshot; config change **ne** oporavlja otvorenu epizodu | OK; bez auto re-eval |
| Deaktivacija pozicije sa aktivnim alarmom | `record_temperature` odbija neaktivnu; `set_cold_spot_active` i `process_observations` **ne** zatvaraju/skrivaju epizodu | Rizik — alarm „visi“ |
| Arhiviranje objekta | Blokeri: aktivne epizode, recovered bez reakcije, otvoreni OB-01; bez auto-close | OK |

---

## 7. UI pregled

### Zaposleni — `/alerti/`

| Pitanje | Jasno? | Napomena |
|---------|--------|----------|
| Gde je problem | Da | Spot + tip + izvor na kartici |
| Koliko dugo | Da | Trajanje na kartici/detalju |
| Šta da uradi | Delimično | Potvrdi / unesi reakciju / idi na Temperature za novo merenje — nema eksplicitnog CTA „ponovo izmeri“ |
| Da li treba reakcija | Da | Flag + tab „Čeka obradu“ |
| Da li je fizički rešen | Da | „Još traje“ vs oporavljeno; odvojeno od reakcije |
| Da li treba OB-01 | **Ne** | Nema mosta ka `/korektivne/`; empty state OB-01 meša jezik („dokumentovati reakciju“) |

Detalj epizode je jak: hero stanje, grafikon, timeline reakcija, eksplicitno „Nije OB-01“.

### Početna

- `attention` prioritizuje aktivne epizode — dobro.  
- `temp_status` = dnevna pokrivenost merenja — može biti warn dok attention kaže aktivan alarm (višednevni incident).

### Legacy kartice

- Tekst „Unesi korektivnu meru“ zbunjuje (misli se na napomenu, ne OB-01).

### Vlasnik — istorija

- `/alerti/?tab=history`: oporavljene + obrađene epizode, trajanje, potvrda/reakcija.  
- `/korektivne/?tab=closed`: zatvoreni OB-01 sa brojem.  
- Nema jedinstvenog „vlasničkog“ timeline-a alarm+OB-01 — dva odvojena arhiva.

---

## 8. Nedostaci (bez predloga implementacije van plana)

1. UI most alarm → OB-01 (`create_draft_from_alarm_episode` neiskorišćen u views); isto za hygiene/receiving/reading creatore.  
2. Terminološko mešanje: legacy „korektivna mera“ / empty state OB-01 vs reakcija.  
3. `temp_status` ne reflektuje aktivne epizode van „danas“.  
4. Deaktivacija pozicije ne tretira aktivni alarm (nema bloka ni auto-zatvaranja); `process_observations` ne proverava `is_active`.  
5. Promena granica ne dira otvorenu epizodu.  
6. OFFLINE/stale automatika i live IoT ingest van opsega; `missing_reading_threshold_minutes` neiskorišćen.  
7. Tri UI testa nestabilna zbog clock-a.  
8. Nema cancel/void OB-01; `CorrectiveActionEvent.NOTE` neiskorišćen.

---

## 9. Rizici

| Rizik | Uticaj |
|-------|--------|
| Zaposleni misli da je reakcija = OB-01 | Audit rupa za formalne mere |
| Višednevni alarm + „Nije potvrđeno“ na Početnoj | Lažan osećaj da nema kritičnog problema u temp kartici |
| Deaktivacija sa otvorenim alarmom | Večiti aktivni incident / blok arhive |
| Legacy + epizode u istom boardu | Duplo brojanje ako clock/filter pogreši (testovi to hvataju) |
| Zelenjenje testova bez freeze clock-a | Prikriva day-scope ugovor `open_alerts` |

---

## 10. Minimalan plan daljeg razvoja (predlog — čeka odobrenje)

**Ne implementirati dok se ne odobri.**

### A2a — Stabilizacija testa (nisko, bez promene proizvoda) — **URAĐENO 2026-11-30**

- Freeze `timezone.now` / `localdate` (pa `task_clock_date`) u tri FAIL testa.  
- Rezultat: SQLite/PG **713/0 FAIL**; concurrency **29/29**. Vidi `docs/a2a-alarm-test-clock.md`.

### A2b — Pojašnjenje UI jezika (nisko) — **URAĐENO 2026-11-30**

- Terminologija: Aktivan alarm / Reakcija evidentirana / Potrebna reakcija / Rešeno.  
- Vidi `docs/a2b-alarm-ui-terminology.md`. Suite 718/0 FAIL.

### A2c — Most ka OB-01 (srednje) — **URAĐENO 2026-11-30**

- CTA sa detalja alarma → `create_draft_from_alarm_episode`; prikaz aktivne mere; link nazad.  
- Vidi `docs/a2c-alarm-corrective-action-link.md`. Suite 733/0 FAIL; concurrency 30/30.

### A2d — Početna / višednevni alarm (srednje) — **završeno**

Politika implementirana na `/danas/` (`temp_status` / pažnja): aktivna epizoda kritična nezavisno od datuma/reakcije/t1/OB-01/ponoći; `needs_handling` = upozorenje; „U redu“ samo bez aktivnih problema. Vidi `docs/a2d-alarm-dashboard-status.md`. Suite 748/0 FAIL; concurrency 30/30.

### A2e — Granični slučajevi konfiguracije (srednje+) — **završeno**

Blokada promene granica i deaktivacije uz otvorenu epizodu; `process_observations` ne gradi operativne alarme na neaktivnoj poziciji (ledger ostaje). Vidi `docs/a2e-alarm-position-configuration.md`.

### A2f — Administrativno zatvaranje — **završeno**

Odvojeni lifecycle marker (ne `recovered_at`); `can_configure`; atomarno zatvaranje + deaktivacija; UI sekundarna akcija. Vidi `docs/a2f-alarm-administrative-closure.md`.

### Van A1/A2

- OFFLINE/SENSOR_FAULT automatika → IoT etapa.  
- Task Engine, obrasci, prijem, IoT — ne dirati.

---

## 11. Rezime

Alarmni motor (epizode + observation ledger + ručni/senzorski tokovi + reakcije) je **zreo**. OB-01 servis je **zreo**, ali **nije povezan** u UI sa alarmima i ne sme se mešati sa terenskom reakcijom. Tri FAIL-a su pre svega **clock drift u testovima**, uz jedan stvarni UX gap na Početnoj za višednevne alarme. Sledeći korak: odobriti A2a–A2e prioritet pre bilo kakve izmene koda.
