# A2a — Stabilizacija vremenski zavisnih alarm UI testova

**Datum:** 2026-11-30  
**Obim:** samo test clock freeze; bez izmene produkcijske logike, AlarmEpisode motora, Task Engine-a, OB-01 ili UI.

---

## 1. Problem

Tri manual alert UI testa koriste fiksni `NOW = 2026-11-18`, dok `open_alerts`, `sensor_cards`, `measured_today_count` i `task_clock_date()` koriste **stvarni lokalni dan** preko `django.utils.timezone`.

Posledica: kada se suite pokrene posle 18.11.2026, legacy kartice i dnevni `temp_status` ne vide merenja sa `work_date=NOW.date()`.

---

## 2. Izmena

Isti obrazac kao H4 (`patch.multiple` na `django.utils.timezone.now` + `localdate`):

| Fajl | Izmena |
|------|--------|
| `ops/tests/test_manual_alert_phases.py` | `freeze()` helper; omotan `test_reaction_without_remeasurement` |
| `ops/tests/test_manual_episode_ui.py` | `freeze()` helper; omotani `test_legacy_toro_without_episode`, `test_no_double_count_new_and_legacy` |

Assertion-i **nisu** menjani. Produkcijski kod **nije** menjan.

`freeze()` pokriva `timezone.now` / `localdate`, pa time i `task_clock_date()` (`localtime(now()).date()`), view-ove i temperature servise koji čitaju isti modul.

---

## 3. Rezultati

### Pre (baseline A1)

| Suite | Found/Ran | FAIL | ERROR | Skip |
|-------|-----------|------|-------|------|
| SQLite | 713 | **3** | 0 | 28 |
| PostgreSQL | 713 | **3** | 0 | 1 |
| PG concurrency inventar | 29 | 0 | 0 | 0 |

FAIL pre:

1. `ManualAlertPhaseTests.test_reaction_without_remeasurement` — `temp_status.tone` `'warn' != 'bad'`
2. `ManualEpisodeUiTests.test_legacy_toro_without_episode` — `active` `0 != 1`
3. `ManualEpisodeUiTests.test_no_double_count_new_and_legacy` — `active` `1 != 2`

### Posle A2a

| Suite | Found/Ran | FAIL | ERROR | Skip | Napomena |
|-------|-----------|------|-------|------|----------|
| Tri ciljana testa | 3 | **0** | 0 | 0 | sva tri OK |
| SQLite full (`haccp.settings`) | 713 | **0** | 0 | 28 | `OK (skipped=28)` |
| PostgreSQL full (`haccp.settings_postgres_test`) | 713 | **0** | 0 | 1 | `OK (skipped=1)` |
| PG concurrency inventar | 29 | **0** | 0 | 0 | `OK` |

**Preostalih FAIL-ova nema.** Clock freeze je bio dovoljan; A2d produkcijska izmena nije bila potrebna da ovi testovi prođu.

---

## 4. Zašto FAIL 1 sada prolazi (bez A2d)

Uz zamrznut sat na `NOW`, OOR merenje ima `work_date` = „danas“, pa `sensor_cards` / `_today_temp_status` vide `status=alert` → `tone=bad`. Assertion ostaje isti i validan za scenario **istog dana**.

Scenario **višednevnog** aktivnog alarma (epizoda juče, nema današnjeg OOR carda) i dalje nije pokriven ovim testom — to je A2d.

---

## 5. Poslovna odluka za A2d (samo dokumentovano — nije implementirano)

Odobreno za buduću etapu:

1. **Aktivna, neoporavljena** alarmna epizoda mora biti vidljiva na početnoj **nezavisno od datuma nastanka**.
2. **Evidentirana reakcija nije oporavak** alarma.
3. Dok aktivno temperaturno odstupanje traje, status ostaje **kritičan**, uključujući alarme nastale prethodnih dana.
4. **Normalizovana** epizoda **bez reakcije** = nezavršena obaveza evidentiranja reakcije (`needs_handling`), **ne** aktivno temperaturno odstupanje.

Implikacija za implementaciju (A2d, kasnije):

- `attention` već prioritizuje aktivne epizode (OK).
- `temp_status` danas gleda samo dnevna merenja — treba uskladiti sa tačkom 3 (npr. `bad` dok postoji aktivna TEMP epizoda), ili jasan UI razdvoj „status danas“ vs „aktivni incidenti“, uz nove/prilagođene testove za višednevni scenario.

**A2a ne implementira ovu politiku.**

---

## 6. Šta nije dirano

- AlarmEpisode motor, Task Engine, OB-01, UI templatei/views produkcije  
- A2b–A2e implementacija  
- Assertion-i u tri testa  

---

## 7. Zaključak

A2a zatvara clock drift. Baseline 713/3 FAIL → **713/0 FAIL** na SQLite i PostgreSQL; concurrency **29/29 OK**. Sledeće: A2b (copy) po odobrenju; A2d kada se implementira politika sa §5.
