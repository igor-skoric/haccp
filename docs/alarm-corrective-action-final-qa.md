# A3 — Završni QA: alarmi i korektivne mere (OB-01)

**Datum:** 2026-12-01  
**Obim:** potvrda A1 + A2a–A2f kao stabilne celine. Bez novih funkcionalnosti, bez IoT integracije, bez TE/OB-11/OB-15 izmena.

**Baseline (A2f):** SQLite 783 / 0 FAIL / 34 skip · PostgreSQL 783 / 0 FAIL / 1 skip · PG concurrency 35/35.

---

## Rezime

Modul alarma i OB-01 je **spremаn za development i pilot na objektima bez uređaja**.  
Senzorski servisni ulazi (`process_observations` / Observation ledger) su regresiono pokriveni; **stvarna IoT platforma nije deo ovog QA-a** i ne sme se predstavljati kao završena.

| Oblast | Ocena |
|--------|--------|
| Manual-only režim | **PASS** |
| Sensor servisni ulazi (bez IoT) | **PASS** (testovi + API) |
| Mixed (ručno + senzor na objektu/poziciji) | **PASS** |
| AlarmEpisode lifecycle | **PASS** |
| OB-01 lifecycle + nezavisnost | **PASS** |
| Administrativno zatvaranje | **PASS** uz residual R1 |
| Konfiguracija / deaktivacija | **PASS** |
| PG concurrency / CS→AE | **PASS** (35/35) |
| UI razlikovanje stanja | **PASS** (desktop + mobile) |
| check / migrate | **PASS** |

**Hard blocker za zaključivanje:** nema.  
**Residual (nije tihi bypass):** R1 — atomarno `deactivate_spot` ne zatvara *kandidate* (netriggerovane) epizode; transakcija se rollback-uje.

---

## 1. Inventar funkcionalnosti

| Blok | Status | Ključni simboli / docs |
|------|--------|-------------------------|
| AlarmEpisode + Observation ledger | DA | `ops/models.py`, `ops/alarm_episodes.py` |
| Manual vs sensor stream (nezavisni `source`) | DA | unique open po source |
| Reakcije / potvrda | DA | `record_alarm_reaction`, `acknowledge_alarm` |
| Tolerancija / oporavak (sensor) | DA | `alarm_tolerance_minutes`, `recovery_good_readings` |
| Board + A2b terminologija | DA | `docs/a2b-…` |
| Danas status (A2d) | DA | `docs/a2d-…` |
| OB-01 link (A2c) | DA | `create_draft_from_alarm_episode`, unique aktivni OB-01 |
| Config / deaktivacija (A2e) | DA | `update_cold_spot_config`, `set_cold_spot_active` |
| Administrativno zatvaranje (A2f) | DA | `administratively_close_alarm_episode`, migracija `0031` |
| A2a test clock | DA | `docs/a2a-…` |

Otvorena epizoda (A2f): `recovered_at IS NULL AND administratively_closed_at IS NULL` — konzistentno na boardu, temperature boardu, A2e blokadama i arhivnom preflightu.

---

## 2. Tri režima rada

| Režim | Potvrda | Napomena |
|-------|---------|----------|
| **A. Manual-only** | PASS | Live UI objekat „Zaga“: ručne pozicije, aktivan alarm, `/danas/` „Aktivan alarm 1“. Suite: `test_manual_alarm_episodes`, A2f manual, A2d/A2e. |
| **B. Sensor-only (servis)** | PASS | `process_observations` + late rebuild + PG concurrency. Nema claim-a da je IoT pipeline production-ready. |
| **C. Mixed** | PASS | Dual stream na istoj poziciji; ručno ne zatvara senzor i obrnuto; A2e/A2f combo testovi. |

Ručni režim je potpuno funkcionalan bez IoT uređaja, senzora ili monitoring flaga.

---

## 3. AlarmEpisode lifecycle

Pokrito suite-om i UI pregledom:

- prvo / kontinuirano odstupanje, ponovljena merenja;
- senzorska tolerancija i oporavak (`recovery_good_readings`);
- potvrda i jedna/više reakcija;
- kontrolno merenje → normalizacija (`recovered_at`);
- ponovni nastanak; višednevni prikaz trajanja;
- istorija (tab Istorija, oznaka **Rešeno** / **Administrativno zatvoren**).

Ručno rezervno merenje **ne** zatvara senzorsku epizodu (nezavisni `source`).

---

## 4. Zakasnela / duplirana merenja — postojeća politika

Dokumentovano u zaglavlju `ops/alarm_episodes.py` (bez novog replay mehanizma):

| Pravilo | Ponašanje |
|---------|-----------|
| Vremenska osnova | `measured_at` (ne `received_at` / `work_date`) |
| Redosled u batch-u | sort `(measured_at, pk)` |
| Idempotentnost | ledger: OneToOne reading i/ili unique `external_measurement_id` |
| Sensor late (`rebuild_if_late=True`) | A: rebuild otvorene epizode; B: unutar recovered prozora → ledger `applied=False`; C: rupa → ledger only |
| Manual late (`rebuild_if_late=False`) | **bez rebuild-a**; ledger ostaje, `applied=False` |
| Posle admin zatvaranja | zatvorena epizoda se ne menja; novo merenje može otvoriti **novu** epizodu na aktivnoj poziciji |
| Reakcije / audit | ne brišu se |

Out-of-order: senzor — `test_11_out_of_order_and_late_by_measured_at`; manual late — `test_late_manual_not_replayed_into_recovered_stream`; concurrency sa **istim** `measured_at` ostaje poseban slučaj (ne meša se sa različitim timestampovima).

---

## 5. Korektivne mere OB-01

| Korak | Potvrda |
|-------|---------|
| Ručno kreiranje / iz alarma | DA |
| Nacrt → otvaranje → odgovorno lice → izvršenje → verifikacija | DA (`test_corrective_action_*`) |
| Neuspešna verifikacija / ponovno izvršenje / zatvaranje / otkazivanje | DA |
| Istorija događaja | DA |
| Prava / zabrana neovlašćene verifikacije | DA |
| Bez duplog aktivnog OB-01 po alarmu | DA (unique + A2c concurrency) |
| Nezavisnost od AlarmEpisode | DA — kreiranje/zatvaranje OB-01 ne zatvara alarm; admin close ne zatvara OB-01; nema auto OB-01 po odstupanju |

UI: `/korektivne/` jasno razdvaja formalni nalog od terenske reakcije na Alertima.

---

## 6. Administrativno zatvaranje

| Provera | Rezultat |
|---------|----------|
| Samo `can_configure` (owner); staff 403 | PASS |
| Obavezna polja (razlog, hrana, aktivnosti) | PASS |
| `recovered_at` ostaje prazan; bez fiktivnog merenja | PASS |
| Nepromenljiv audit; istorija sa oznakom | PASS |
| Ne zatvara t1 / OB-01 | PASS |
| Atomarno close+deactivate (oba triggered stream-a) | PASS |
| UI sekundarna akcija + checkbox deaktivacije | PASS (live epizoda 11) |

### R1 — residual (nije hard blocker)

**Uzrok:** pri `deactivate_spot=True` sibling filter zahteva `triggered_at__isnull=False`.  
`set_cold_spot_active` blokira deaktivaciju ako ostane **kandidat** (druga `source`, još netriggerovan). Cela transakcija se **rollback-uje** — alarm se ne zatvori „napola“.

**Reprodukcija (A3 probe):** manual triggered + sensor candidate → `ValidationError` na deaktivaciji; `administratively_closed_at` ostaje null; spot aktivan.

**Nije tihi bypass:** zaštita ostaje; putanja „povuci opremu“ može pasti dok postoji kandidat.  
**Operativni rizik:** zatvaranje **bez** `deactivate_spot` ostavlja poziciju aktivnom (namerno, opcioni checkbox) — vlasnik može nastaviti unos na istoj opremi; UI eksplicitno upozorava da deaktivaciju koristi samo pri trajnom povlačenju.

**Minimalna ispravka (predlog, nije urađeno u A3):** pri `deactivate_spot=True` uključiti sve `_operationally_open_q()` siblinge (triggered admin-close; kandidate discard/close), pa tek onda `set_cold_spot_active`.

---

## 7. Konfiguracija mernih pozicija

| Provera | Rezultat |
|---------|----------|
| Promena granica bez aktivnog alarma | PASS |
| Zabrana promene granica sa aktivnim alarmom | PASS (A2e) |
| Deaktivacija / reaktivacija | PASS |
| Config audit (B8C) | PASS — UI `/podesavanja/temperatura/` |
| Istorijske ocene / t1 dokaz | PASS (B9 + A2e) |
| Senzor na deaktiviranoj poziciji | ledger only, bez novog operativnog alarma |
| Zakašnjeli podaci posle reaktivacije | A2e late testovi |

B9 prilikom A2e: **nije oslabljen** — history integrity sada očekuje `ValidationError` na limit change sa open alarmom; 7-dnevni lifecycle uslovno izostavlja limit change dok je alarm otvoren.

---

## 8. Integritet i PostgreSQL konkurentnost

### Lock redosled

Kritične putanje koriste **ColdSpot → AlarmEpisode**:

| Servis | Redosled |
|--------|----------|
| `process_observations` | CS → AE |
| `administratively_close_alarm_episode` | CS → AE (`of=('self',)`) |
| `set_cold_spot_active` / `update_cold_spot_config` | CS → (AE open check) |
| `acknowledge_alarm` / `record_alarm_reaction` | AE only |
| OB-01 create-from-alarm | ne zaključava CS/AE |

Provereno: paralelni alarmi, paralelni OB-01, deactivate vs merenje, duplo admin close, sensor tokom admin close, rollback/idempotentnost.

### Concurrency inventar (A3)

```
Ran 35 tests — OK
```

Uključuje B9(10) + alarm/late/manual + OB-01 + H2–H4 + B8C + snapshot + A2c + A2e(3) + A2f(2).

---

## 9. Bezbednost i istorija

| Stavka | Potvrda |
|--------|---------|
| owner / staff / `can_operate` / `can_configure` | DA (suite + UI owner „b9qa“) |
| platform_admin preview | postojeći access testovi |
| tenant izolacija | DA |
| POST + CSRF | DA (admin close GET ne zatvara) |
| arhivirani objekti / `operations_effective_from` | DA |
| arhiviranje posle admin close | aktivni filter zahteva oba null — admin-zatvorene ne blokiraju |
| očuvanje istorije | DA |

---

## 10. UI pregled (stvarni ekrani)

Pregledano na `127.0.0.1:8002`, desktop i mobile (~390×844):

| Ekran | Nalaz |
|-------|--------|
| `/danas/` | „Potrebna pažnja“, „Aktivan alarm 1“, temperatura sa aktivnim alarmom |
| Temperature board | oznaka „Aktivan alarm“ na poziciji |
| Alerti aktivni / istorija | Aktivan alarm vs Rešeno; brojači |
| Detalj aktivnog alarma | potvrda, reakcija, OB-01 create, **sekundarno** admin zatvaranje + deaktivacija |
| Detalj rešenog | bez admin forme; prikaz normalizacije i reakcije |
| `/korektivne/` | formalni nalog ≠ terenska reakcija |
| `/podesavanja/temperatura/` | granice, monitoring, audit istorija, ručni unos / opciono ID uređaja |

Korisnik razlikuje: aktivan alarm · reakcija · potrebna reakcija · normalizacija · administrativno zatvaranje · OB-01. Bez redizajna.

---

## 11. Finalno testiranje

| Komanda / suite | Rezultat |
|-----------------|----------|
| `manage.py check` | OK (0 issues) |
| `migrate --check` | OK |
| `makemigrations --check --dry-run` | No changes detected |
| Lokalne migracije `ops` | **0031** primenjena |
| SQLite full | **783 / 0 FAIL** (skipped=34) |
| PostgreSQL full | **783 / 0 FAIL** (skipped=1); EXIT≠0 samo zbog `destroy_test_db` (zaostale sesije) — isti poznati A2e fenomen |
| PG concurrency inventar | **35/35 OK** |

---

## 12. Preostali rizici

| ID | Nivo | Opis |
|----|------|------|
| R1 | Srednji (UX putanja) | Admin close + deactivate pada ako postoji kandidat na drugom source-u (vidi §6) |
| R2 | Nizak | `manual_episode_backfill` open filter gleda samo `recovered_at` (admin-closed može tretirati kao open) |
| R3 | Nizak | Multi-spot `process_observations` zaključava spotove po redosledu ulaza (CS–CS deadlock u teoriji) |
| R4 | Nizak | OB-01 create service ne re-proverava `is_open` (UI gate postoji) |
| R5 | Van opsega | Stvarni IoT, offline alarmi, `missing_reading_threshold_minutes` |

---

## 13. Ocena spremnosti

### Aplikacija **bez** uređaja (ručni režim)

| Nivo | Ocena |
|------|--------|
| Development | **READY** |
| Pilot | **READY** (uz obuku: admin close ≠ normalizacija; deaktivacija pri povlačenju opreme) |
| Production (manual) | **CONDITIONAL READY** — operativni runbook + monitoring cron/backup van ovog modula |

### Aplikacija **sa** stvarnim IoT uređajima

| Nivo | Ocena |
|------|--------|
| Development (servisni ulaz) | **READY** za nastavak integracije |
| Pilot / Production IoT | **NOT READY** — nema završene IoT platforme, device provisioning, komunikacionog monitoringa ni missing-reading politike |

---

## 14. Zaključak

A3 potvrđuje da je modul alarma i korektivnih mera **zatvoren kao funkcionalna celina** za ručni rad i za senzorski *service layer* pokriven testovima.  
Nema hard blockera. Residual R1 dokumentovan sa minimalnim predlogom ispravke — nije implementiran u A3 (bez novih feature-a).

**Modul alarma i OB-01: QA COMPLETE (A3).**
