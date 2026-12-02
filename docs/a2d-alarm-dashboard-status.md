# A2d — Politika prikaza aktivnih alarma na početnoj

**Datum:** 2026-11-30  
**Obim:** status i brojači na `/danas/` (+ usklađen prikaz vremena poslednjeg merenja). Bez izmene AlarmEpisode lifecycle-a, oporavka, Task Engine-a, t1 gate-a, OB-01, granica, IoT-a. Bez A2e.

---

## 1. Prioritet statusa (`temp_status` / pažnja)

| Prioritet | Uslov | Tone / label |
|-----------|--------|--------------|
| 1 | Aktivna neoporavljena `AlarmEpisode` (bilo koji datum) | `bad` · **Aktivan alarm** |
| 2 | Legacy critical `open_alerts` **samo** ako nema aktivnih epizoda | `bad` · **Aktivan alarm** |
| 3 | Oporavljena epizoda bez reakcije (`needs_handling`) | `warn` · **Potrebna reakcija** |
| 4 | Nedostaje današnje merenje | `warn` · **Nije potvrđeno** |
| 5 | Sve izmereno, nema aktivnih problema / potrebne reakcije | `ok` · **U redu** |

Poslovna pravila:

- Evidentirana reakcija **ne** uklanja kritičan status.
- Prelazak ponoći, izvršen t1 i zatvoren OB-01 **ne** uklanjaju aktivan alarm.
- Oporavljena + reakcija = istorija (ne ulazi u pažnju).
- „U redu“ **nije** dozvoljeno samo zato što su današnja merenja OK dok postoji aktivna epizoda ili `needs_handling`.

Razdvojeno: današnja merenja (`measured_today` / foot), t1 obaveza (zadaci), aktivni alarmi (date-independent), `needs_handling`, missing.

---

## 2. Brojači

| Broj | Značenje |
|------|----------|
| `episode_count` | Broj aktivnih alarmnih epizoda |
| `spot_count` / `value` | Broj **pogođenih mernih pozicija** (manual + sensor na istoj poziciji = 1) |
| Sažetak | Ako `episode_count > spot_count`: „N aktivna alarma · M pozicija“; inače „M pozicija · aktivan alarm“ |

Primarni izvor: `alarm_episode_board`. Legacy `open_alerts` samo kao fallback bez epizode — bez dvostrukog brojanja. Istorijski legacy se ne proširuje.

Staro merenje: prikazuje se vreme poslednjeg merenja (`poslednje dd.mm. HH:MM` / foot „poslednje merenje …“), ne kao „trenutno danas“.

---

## 3. Izmenjeni fajlovi

| Fajl | Izmena |
|------|--------|
| `ops/views.py` | `_today_attention`, `_today_temp_status`, `_compact_temp_summary`, `today()` — A2d prioritet; `episode_board` jednom; spot vs episode; last-reading stamp |
| `templates/ops/today.html` | Foot: poslednje merenje uz `measured_today` |
| `ops/tests/test_today_ux.py` | Usklađeni assertioni (aktivan alarm / sensor_fault → bad) |
| `ops/tests/test_a2d_today_alarm_status.py` | **novo** — 15 regresija, A2a clock freeze |
| `docs/a2d-alarm-dashboard-status.md` | ovaj izveštaj |

---

## 4. UI pregled (lokalni `127.0.0.1:8002`, Zaga)

Scenario: aktivni manual alarm nastao **29.11.** (juče), bez današnjeg merenja.

| Površina | Nalaz |
|----------|--------|
| `/danas/` | Pažnja: „Temperatura iznad granice“ + spot + vrednost + **poslednje 29.11. 14:00**; stat **Aktivan alarm 1**; kartica „1 pozicija · aktivan alarm“; foot „Danas izmereno 0/5 · poslednje merenje 29.11. 14:00“; **nema** „U redu“ |
| `/temperature/` | Spot sa **Aktivan alarm** i stamp-om ručnog merenja 29.11.; ostale pozicije „Nema današnjeg merenja“ |
| `/alerti/?tab=active` | Epizoda **Aktivan alarm** · Ručno OB-10 · trajanje > 24 h |

Komponente i dizajn zadržani; nema novog dashboarda. Terminologija A2b.

---

## 5. Test rezultati

| Suite | Baseline (A2c) | Posle A2d |
|-------|----------------|-----------|
| SQLite | 733 / 0 FAIL / 29 skip | **748** / 0 FAIL / **29** skip (+15 A2d) |
| PostgreSQL | 733 / 0 FAIL / 1 skip | **748** / 0 FAIL / **1** skip |
| PG concurrency inventar | 30/30 | **30/30 OK** (isti inventar; A2d ne dodaje concurrency) |

Regresije u `test_a2d_today_alarm_status.py`: danas / juče / više dana; reakcija bez remjerenja; t1 DONE + alarm; zatvoren OB-01 + alarm; normalizacija ± reakcija; missing bez alarma; warn+bad kombinacija; manual+sensor spot count; no double-count; tenant; arhiviran objekat; ponoć.

---

## 6. Šta nije dirano

- AlarmEpisode lifecycle / pravila oporavka  
- Task Engine, t1 completion gate, OB-01 lifecycle  
- Temperaturne granice, IoT, deaktivacija pozicije  
- `missing_reading_threshold_minutes`  
- Novi modeli / migracije  
- **A2e** nije započet  
