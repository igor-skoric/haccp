# A2b — Terminologija i UI prikaz alarma

**Datum:** 2026-11-30  
**Obim:** samo copy / prezentacija postojećih stanja. Bez izmene lifecycle-a, oporavka, OB-01 toka, Task Engine-a, A2c CTA ili A2d day-scope.

---

## 1. Cilj

Zaposlenom je jasno da **evidentirana reakcija ≠ rešen alarm**. Alarm ostaje aktivan dok temperaturno odstupanje traje, čak i uz jednu ili više reakcija.

---

## 2. Rečnik (dosledan)

| Stanje | Značenje |
|--------|----------|
| **Aktivan alarm** | Temperaturno odstupanje još traje (sa ili bez reakcije) |
| **Reakcija evidentirana** | Zaposleni je upisao preduzetu aktivnost |
| **Potrebna reakcija** | Temperatura normalizovana, reakcija nije evidentirana |
| **Rešeno** | Temperatura normalizovana **i** postoji evidentirana reakcija |

Odvojeno: **potvrda** = „video sam alarm“ (nije dokaz aktivnosti). **OB-01** = formalni nalog na `/korektivne/`, nije terenska reakcija.

---

## 3. Izmenjeni fajlovi

### Produkcija (copy / label)

| Fajl | Uloga |
|------|--------|
| `ops/alarm_episodes.py` | `tech_status`: Potrebna reakcija / Rešeno |
| `ops/temperatures.py` | Legacy board labeli + poruke validacije reakcije |
| `ops/views.py` | Početna attention + flash poruke reakcije |
| `ops/mock_data.py` | Demo CTA |
| `templates/ops/alerts.html` | Brojači, tabovi, empty state |
| `templates/ops/_alarm_episode_card.html` | Flag „Reakcija evidentirana“ |
| `templates/ops/_manual_alert_card.html` | Bez „korektivna mera“; placeholder |
| `templates/ops/alarm_episode_detail.html` | Pill, hintovi, potvrda ≠ aktivnost |
| `templates/ops/temperatures.html` | Link „Aktivan alarm“ |
| `templates/ops/temperature_spot_history.html` | Napomena o rezervnom unosu |
| `templates/ops/corrective_list.html` | Empty state razdvaja OB-01 od reakcije |

### Testovi

| Fajl | Uloga |
|------|--------|
| `ops/tests/test_a2b_alarm_terminology.py` | **novo** — 5 testova terminologije |
| `ops/tests/test_manual_alert_phases.py` | Assertioni |
| `ops/tests/test_manual_episode_ui.py` | Assertioni |
| `ops/tests/test_temp_alerts_ux.py` | Assertioni |
| `ops/tests/test_unified_alerts.py` | Assertioni |
| `ops/tests/test_alarm_episode_ui.py` | Assertioni |
| `ops/tests/test_temperature_board_ui.py` | Link copy |

---

## 4. Stare → nove formulacije

| Staro | Novo |
|-------|------|
| Oporavljeno — čeka obradu | Potrebna reakcija |
| Oporavljeno · obrađeno | Rešeno |
| Čeka obradu (tab/brojač) | Potrebna reakcija |
| Obrađeno (brojač) | Rešeno |
| Aktivno (pill na detalju) | Aktivan alarm |
| Čeka reakciju (flag) | Bez reakcije *(na aktivnom / dok nema napomene)* |
| Reakcija (kratki flag) | Reakcija evidentirana |
| Reakcija / korektivna mera | Reakcija |
| Unesi korektivnu meru | Evidentiraj reakciju |
| Reakcija evidentirana · čeka proveru (legacy OOR) | Aktivan alarm (+ flag reakcije) |
| Alarmni incident (Temperature) | Aktivan alarm |
| Empty: dokumentovati reakciju → OB-01 | OB-01 je formalni nalog; reakcija na Alertima |
| Još nema obrađenih epizoda | Još nema rešenih alarma |

---

## 5. Test rezultati

| Suite | Baseline | Posle A2b |
|-------|----------|-----------|
| SQLite | 713, 0 FAIL, 28 skip | **718**, 0 FAIL, 28 skip (+5 terminologija) |
| PostgreSQL | 713, 0 FAIL, 1 skip | **718**, 0 FAIL, 1 skip |
| PG concurrency | 29/29 OK | **29/29 OK** |

Nema preostalih FAIL-ova.

---

## 6. Preostali UX (van A2b)

- **A2d:** višednevni aktivni alarm vs day-scope `temp_status` na Početnoj.
- **A2c:** CTA „Otvori OB-01“ sa detalja alarma.
- Legacy polje modela `TemperatureReading.corrective_action` i dalje nosi staro ime u bazi (nije migracija; UI label je „Reakcija“).
- Model verbose name OB-01 i dalje „korektivna mera“ — ispravno za formalni nalog.

---

## 7. Zaključak

A2b usklađuje prezentaciju: aktivan alarm ostaje aktivan uz reakciju; „Rešeno“ zahteva normalizaciju + reakciju; OB-01 je jezički odvojen. A2c nije započet.
