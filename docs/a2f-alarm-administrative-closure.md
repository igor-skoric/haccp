# A2f — Administrativno zatvaranje alarmne epizode

**Datum:** 2026-11-30  
**Obim:** izuzetno zatvaranje bez temperaturne normalizacije (uklonjena / nepopravljiva oprema). Poslednja funkcionalna dopuna pre A3 QA.

Ne menja redovni alarmni workflow, pravila oporavka, Task Engine, OB-01/11/15, IoT.

---

## 1. Poslovna namena

Koristi se samo kada merenje u granicama nije moguće (trajno uklanjanje / povlačenje / zamena opreme).  
**Nije** zamena za kontrolno merenje ni zaobilaženje redovnog toka. Važi za **manual** i **sensor** epizode.

---

## 2. Model

Nova polja na `AlarmEpisode` (migracija `0031_alarm_episode_administrative_closure`):

| Polje | Sadržaj |
|-------|---------|
| `administratively_closed_at` | vreme zatvaranja |
| `administratively_closed_by` | ovlašćeno lice (`can_configure`) |
| `administrative_closure_reason` | razlog |
| `administrative_food_disposition` | postupanje sa hranom (obavezno i ako hrane nije bilo) |
| `administrative_actions_taken` | preduzete aktivnosti |

- **`recovered_at` se ne koristi** za admin zatvaranje.  
- Nema fiktivnog merenja / `AlarmObservation` oporavka.  
- Zapis je nepromenljiv (`save()` odbija izmene / nametanje `recovered_at`).  
- Unique open: `recovered_at IS NULL AND administratively_closed_at IS NULL`.

Operativno otvoreno = `is_open` / `is_active_alarm` (isključuje admin-zatvorene).

---

## 3. Servis i dozvole

`administratively_close_alarm_episode(...)` u `ops/alarm_episodes.py`:

- samo `can_configure` (owner / platform sa tenantom); staff → `PermissionDenied` / 403  
- `assert_organization_operational` (arhiva blokirana)  
- validacija obaveznih polja  
- `deactivate_spot=True`: atomarno zatvara **sve** otvorene triggered epizode na poziciji (isti audit tekst po epizodi) pa `set_cold_spot_active(False)`  
- ne dira OB-01, t1, reakcije, istorijska merenja  

UI: POST `/alerti/epizoda/<id>/administrativno-zatvori/` + CSRF.

---

## 4. Životni ciklus / UI

| Stanje | Prikaz |
|--------|--------|
| Admin zatvoreno | **Administrativno zatvoren** (istorija, ne aktivno) |
| Temperaturni oporavak | nepromenjen (`recovered_at`) |

- Board: active isključuje admin-zatvorene; history uključuje.  
- Dashboard / temperature board / A2e blokade koriste operativno-otvorene epizode.  
- Naknadna merenja ne menjaju zatvorenu epizodu; mogu otvoriti **novu** na aktivnoj poziciji.  
- Detalj: sekundarna forma „Administrativno zatvori alarm“ + prikaz zapisa u istoriji. Bez redizajna.

---

## 5. Izmenjeni fajlovi

| Fajl | Uloga |
|------|--------|
| `ops/models.py` | polja, properties, unique, immutability |
| `ops/migrations/0031_…` | migracija |
| `ops/alarm_episodes.py` | upiti, board/card, servis |
| `ops/temperatures.py` | open-episodes filter; stale `is_active` fix |
| `ops/temperature_board.py` | aktivne epizode |
| `organizations/archiving.py` | preflight aktivnih alarma |
| `ops/forms.py` / `views.py` / `urls.py` | forma + POST |
| `templates/ops/alarm_episode_detail.html` | UI |
| `ops/tests/test_a2f_alarm_administrative_closure.py` | regresija + PG concurrency |
| `docs/a2f-alarm-administrative-closure.md` | ovaj izveštaj |

---

## 6. Test rezultati

| Suite | Baseline (A2e) | Posle A2f |
|-------|----------------|-----------|
| SQLite | 768 / 0 FAIL | **783 / 0 FAIL** (skipped=34) |
| PostgreSQL | 768 / 0 FAIL | **783 / 0 FAIL** (skipped=1) |
| PG concurrency inventar | 33/33 | **35/35 OK** (+2 A2f) |

A2f unit: 15 (2 PG-only skip na SQLite).  
Konkurentnost: paralelno admin zatvaranje (idempotentno); senzor tokom zatvaranja (serializovano).  
Lock redosled u `administratively_close_alarm_episode`: **ColdSpot → AlarmEpisode** (`select_for_update(of=('self',))`), usklađen sa `process_observations` — sprečava PG deadlock.

---

## 7. Preostali rizici / A3

- Org-nivo granice i dalje van A2e/A2f fokusa.  
- QuerySet `.update()` na closure poljima teoretski zaobilazi `save()` (isti klasa rizika kao ostali append-only zapisi).  
- A3: završni QA (suite, UI, inventar).  
