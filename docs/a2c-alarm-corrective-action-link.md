# A2c — Povezivanje alarma sa OB-01 (UI)

**Datum:** 2026-11-30  
**Obim:** UI + tanki view/servis helperi oko postojećeg `create_draft_from_alarm_episode`. Bez novih modela/migracija. Bez A2d.

---

## 1. Način povezivanja

| Element | Rešenje |
|---------|---------|
| Veza | Postojeći FK `CorrectiveAction.alarm_episode` + `source_type=alarm_episode` |
| Kreiranje | `create_draft_from_alarm_episode` (idempotentno za aktivnu meru) |
| Prefill | `alarm_episode_default_description`: spot, prostorija, izvor (ručno/senzor), tip, vreme, vrednost, granice |
| Ne popunjava se | uzrok, planirana mera, odgovorno lice, verifikacija, terenska reakcija |
| GET | ne kreira zapis (`405` na create URL) |
| POST | CSRF + `can_operate` + `assert_organization_operational` |

Životni ciklusi ostaju nezavisni: OB-01 ne zatvara/ne oporavlja alarm; normalizacija ne zatvara OB-01; reakcija ne otvara OB-01.

---

## 2. Dozvole

| Uloga | CTA / kreiranje |
|-------|-----------------|
| Staff / Owner (`can_operate`) | Da |
| Platform admin (izabrani objekat) | Da |
| Drugi tenant | 404 |
| Bez CSRF | 403 |
| Arhiviran objekat | ValidationError → poruka, bez zapisa |

---

## 3. Zaštita od duplikata

1. Unique constraint `uniq_active_ob01_alarm_episode`.  
2. `_find_active` pre kreiranja.  
3. `_create_draft` hvata `IntegrityError` i vraća postojeći aktivan nalog.  
4. UI: ako postoji aktivna mera → „Otvori OB-01“, bez CTA kreiranja.  
5. PG concurrency: `A2cAlarmOb01ConcurrencyTests` — paralelni create → 1 aktivan OB-01.

Zatvorene mere ostaju u listi „povezane mere“; posle zatvaranja CTA kreiranja se ponovo prikazuje (postojeće pravilo unique-a).

---

## 4. UI pregled

**Detalj alarma** (`/alerti/epizoda/<id>/`):

- Sekcija „Korektivna mera (OB-01)“.  
- CTA: **Kreiraj korektivnu meru (OB-01)** (POST).  
- Ili aktivna mera: broj/status + **Otvori OB-01**.  
- Istorijske povezane mere: link Pregled.

**Detalj OB-01**:

- Link **Izvorni alarm** → epizoda (kada je `source_type=alarm_episode` i epizoda triggered).

Ručni `/korektivne/nova/` ostaje netaknut.

---

## 5. Izmenjeni fajlovi

| Fajl | Izmena |
|------|--------|
| `ops/corrective_actions.py` | `alarm_episode_default_description`, `active_corrective_for_alarm_episode`, `corrective_actions_for_alarm_episode`; bogatiji default opis |
| `ops/views.py` | kontekst OB-01 na detalju; `alarm_episode_create_corrective`; link `source_episode` |
| `ops/urls.py` | `alarm_episode_create_corrective` |
| `templates/ops/alarm_episode_detail.html` | sekcija OB-01 |
| `templates/ops/corrective_detail.html` | link na alarm |
| `ops/tests/test_a2c_alarm_ob01_link.py` | **novo** — UI + concurrency |

---

## 6. Test rezultati

| Suite | Baseline | Posle A2c |
|-------|----------|-----------|
| SQLite | 718 / 0 FAIL / 28 skip | **733** / 0 FAIL / **29** skip (+15 UI, +1 conc skip) |
| PostgreSQL | 718 / 0 FAIL / 1 skip | **733** / 0 FAIL / **1** skip |
| PG concurrency inventar | 29/29 | **30/30** (uključuje A2c parallel create) |

Nema FAIL-ova.

---

## 7. Napomena

A2d (višednevni kritični status na Početnoj) — vidi `docs/a2d-alarm-dashboard-status.md`.
