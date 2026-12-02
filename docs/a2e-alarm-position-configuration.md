# A2e — Integritet alarma pri konfiguraciji i deaktivaciji pozicije

**Datum:** 2026-11-30  
**Obim:** ColdSpot granice + deaktivacija + `process_observations` guard za `is_active`. Bez izmene Task Engine / t1 gate / OB-01 / OB-11 / OB-15. Bez produkcione IoT integracije. Bez `missing_reading_threshold_minutes`. Bez A3. Bez nove migracije za administrativno razrešenje.

Podržani klijenti: samo ručno · samo senzor · kombinovano. Konfiguracija je po **pojedinačnoj** mernoj poziciji.

---

## 1. Implementirane izmene

### Promena temperaturnih granica (`update_cold_spot_config`)

| Pravilo | Ponašanje |
|---------|-----------|
| Buduća merenja | Koriste nove granice |
| Istorijska merenja / ocene | Netaknuta (`TemperatureReading.min_c/max_c`) |
| t1 dokazi | Netaknuti (`TemperatureDutyObligation` evidence snapshot) |
| Istorijske epizode | Netaknute (`snapshot_*`, `recovered_at`, reakcije) |
| Otvorena epizoda (manual **ili** sensor) | **Blokada** promene `temp_min_c` / `temp_max_c` |
| Ostala polja (label, room, …) | Dozvoljena i uz otvoreni alarm |
| Audit | Postojeći `ColdSpotConfigurationEvent` + `ColdSpotThresholdAudit` |

Poruka korisniku (ValidationError): promena granica nije dozvoljena dok postoji otvorena alarmna epizoda; nove granice ne bi zatvorile alarm.

### Deaktivacija (`set_cold_spot_active`)

| Ne sme | Osigurano |
|--------|-----------|
| Obrisati istoriju | Samo `is_active`; readings/epizode/reakcije ostaju |
| Zatvoriti aktivan alarm | Blokada dok `recovered_at IS NULL` |
| Simulirati oporavak | Nema `recovered_at` |
| Obrisati reakciju / zatvoriti OB-01 | Nema takvog side-effecta |
| Ukloniti nastale t1 obaveze | Postojeći B7/B8 snapshot tok zadržan |

Poruka: deaktivacija nije dozvoljena dok postoji otvorena epizoda; deaktivacija ≠ oporavak.

Jedini konfiguracioni put za `is_active` ostaje `set_cold_spot_active` (nije u `update_cold_spot_config` allowed set). Settings UI i dalje hvata `ValidationError` u poruke — bez redizajna.

### Merenja na deaktiviranoj poziciji

| Ulaz | Ponašanje |
|------|-----------|
| Ručni `record_temperature` | I dalje `ValidationError` (postojeće) |
| `process_observations` | **Ledger upsert** (sirovi audit) · **bez** operativne obrade (nema novih epizoda, nema rebuild) |
| Zakašneli / duplikati | Ledger; `applied=False` za nova očitavanja |
| Već applied pre deaktivacije | Netaknuto |
| Ponovna aktivacija | Nova operativna obrada dozvoljena |

Razdvajanje: `AlarmObservation` = sirovi trag; operativni alarm samo dok je `ColdSpot.is_active`.

### Konkurentnost

Izmene i merenja koriste postojeći `select_for_update` na ColdSpot (+ FOR UPDATE na otvorenim epizodama pri provere). PG testovi: alarm vs deaktivacija, alarm vs granice, paralelni manual+sensor tokovi.

---

## 2. Izmenjeni / novi fajlovi

| Fajl | Uloga |
|------|--------|
| `ops/temperatures.py` | Blokade granica/deaktivacije; helper `_open_unrecovered_episodes_for_spot` |
| `ops/alarm_episodes.py` | `is_active` guard u `process_observations` |
| `ops/tests/test_a2e_alarm_position_configuration.py` | **novo** — funkcionalni + PG concurrency |
| `docs/a2e-alarm-position-configuration.md` | ovaj izveštaj |

---

## 3. Predlog: administrativno razrešenje (trajno uklonjena oprema)

**Problem:** klijent fizički ukloni frižider; normalizacija merenjem nije moguća; arhiviranje objekta i deaktivacija pozicije ostaju blokirani otvorenim alarmom.

**Zahtev:** razrešenje ≠ temperaturni oporavak (bez fiktivnog merenja i bez `recovered_at` koji glasi kao normalizacija).

### Predloženi oblik (za odobrenje — **nije implementirano**)

Nova eksplicitna administrativna zatvarajuća akcija, npr. `administratively_close_alarm_episode` / status `closed_administratively` (ili odvojeni timestamp `administratively_closed_at` + metadata), **odvojeno** od `recovered_at`.

Obavezna polja (append-only audit događaj):

| Polje | Sadržaj |
|-------|---------|
| Ovlašćeno lice | `can_configure` (owner / platform) — ne staff-operate |
| Datum/vreme | lokalni trenutak akcije |
| Razlog | npr. trajno uklanjanje opreme / nepopravljiv kvar |
| Postupanje sa hranom | tekstualni zapis |
| Preduzete aktivnosti | tekstualni zapis |
| Audit | `ColdSpotConfigurationEvent` ili novi `AlarmEpisodeAdminClosure` (append-only) |

Efekti posle odobrenja:

1. Epizoda više nije „otvorena“ za UI / blokade konfiguracije / arhiviranje — ali **nije** prikazana kao „normalizovana temperaturom“.
2. Unique open constraint: zatvorena administrativno mora izaći iz `recovered_at__isnull=True` skupa **ili** constraint proširiti — potrebna migracija i jasan model.
3. OB-01: ne zatvara se automatski; ostaje nezavisan tok (kao danas).
4. Reakcija: ostaje ako postoji; admin zatvaranje je poseban događaj.
5. Terminologija (A2b): npr. „Administrativno zatvoreno“ ≠ „Normalizovano“.

**Alternativa (slabija):** forsiran `recovered_at` + obavezna admin-reakcija — odbacuje se jer lažno predstavlja normalizaciju.

**Implementirano u A2f** — vidi `docs/a2f-alarm-administrative-closure.md`.

---

## 4. Test rezultati

| Suite | Baseline (A2d) | Posle A2e |
|-------|----------------|-----------|
| SQLite | 748 / 0 FAIL / 29 skip | **768** / 0 FAIL / **32** skip (+17 A2e, +3 conc skip) |
| PostgreSQL | 748 / 0 FAIL / 1 skip | **768** / 0 FAIL / **1** skip (teardown: leftover PG sessions na destroy — testovi OK) |
| PG concurrency inventar | 30/30 | **33/33 OK** (+3 A2e) |

Pokriveno: manual-only, sensor-only, combo, dual source na istoj poziciji, granice ± alarm, deaktivacija ± alarm, istorija, t1 snapshot, ledger-only na neaktivnoj, late/duplikat, reaktivacija, tenant, staff/owner, PG races.

Usklađeni postojeći B9 testovi koji su ranije menjali granice uz otvoreni alarm (`test_b9_history_integrity`, `test_b9_t1_lifecycle`).

---

## 5. Preostali rizici

1. **Administrativno zatvaranje nije u kodu** — objekat sa „večitim“ alarmom i fizički uklonjenom opremom i dalje ne može da se deaktivira/arhiviše bez merenja.  
2. Org-nivo `OrganizationSettings` granice nisu blokirane po otvorenoj epizodi na poziciji bez sopstvenih granica (A2e fokus = ColdSpot).  
3. Direktni ORM `ColdSpot.is_active = False` u testovima/bypass-u i dalje zaobilazi servis (produkcijski UI koristi servis).  
4. IoT produkcija / `missing_reading_threshold_minutes` — van obima.  

---

## 6. Zaključak

A2e zatvara konfiguracione rupe iz A1: otvoreni alarm blokira promenu granica i deaktivaciju; deaktivirana pozicija ne hrani operativni alarmni motor; sirovi senzorski ledger ostaje. Administrativno razrešenje za uklonjenu opremu je **predloženo**, čeka odobrenje pre migracije/lifecycle izmene.
