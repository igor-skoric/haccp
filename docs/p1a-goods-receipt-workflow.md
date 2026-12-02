# P1a — OB-15 workflow dopuna (završavanje, otkaz, OB-01)

**Datum:** 2026-12-01  
**Obim:** P1a + P1c iz `docs/p1-goods-receipt-analysis.md`. Bez P1b polja. Bez izmene Task Engine / AlarmEpisode / OB-01 lifecycle / IoT.

**Baseline (A3):** SQLite 783 / 0 FAIL / 34 skip · PostgreSQL 783 / 0 FAIL / 1 skip · PG concurrency 35/35.

---

## 1. Poslovna logika

### Završavanje
- Detalj otvorenog prijema: akcija **Završi prijem** → isti `complete_goods_receipt`.
- Session **Gotovo** nepromenjen; ista pravila.
- Prazan / nepotpun → ostaje OPEN.
- DONE + `passed` | `failed` (izvršenje ≠ rezultat).
- Duplo complete idempotentno.

### t3
- `received_on` / `period_start` ostaju dan kreiranja; complete narednog dana dozvoljen (dokumentovana semantika, bez izmene pravila).
- Više prijema istog dana = više occurrence-a.

### Otkazivanje
- Razlog obavezan kada ima stavki (`ReceivingCancelForm(require_reason=True)`).
- Prazan prijem: hard delete bez razloga.
- Otkaz ≠ odbijanje robe; DONE/verified se ne otkazuju.

### OB-01
- CTA na DONE + failed: `receiving_create_corrective` (POST + CSRF).
- `create_draft_from_goods_receipt` — opis iz failed stavki/napomena; zahteva DONE+failed.
- Aktivna mera: broj/status + Otvori; bez dupliranja.
- OB-01 detalj: link na izvorni prijem.
- Bez auto-kreiranja; CA ne menja rezultat prijema.

---

## 2. Izmenjeni fajlovi

| Fajl | Uloga |
|------|--------|
| `ops/forms.py` | `ReceivingCancelForm.require_reason` |
| `ops/corrective_actions.py` | `active_corrective_for_goods_receipt`, opis, DONE+failed guard |
| `ops/views.py` | complete poruka/redirect; cancel reason; OB-01 kontekst + view |
| `ops/urls.py` | `receiving_create_corrective` |
| `templates/ops/receiving_detail.html` | Završi, otkaz sa razlogom, OB-01 |
| `templates/ops/_receiving_session_modal.html` | razlog pri otkazu sa stavkama |
| `templates/ops/corrective_detail.html` | link na OB-15 |
| `ops/tests/test_p1a_goods_receipt_workflow.py` | **novo** P1c + PG concurrency |
| `ops/tests/test_today_ux.py` | očekuje Završi na detalju |
| `ops/tests/test_corrective_action_service.py` | fixture DONE+failed |

---

## 3. UI pregled

Live `127.0.0.1:8002`:
- Detalj otvorenog (prazan): **Završi prijem** (disabled), Obriši + potvrda.
- Session: Gotovo + razlog otkaza kada ima stavki.
- Neispravan DONE: CTA OB-01 / Otvori postojeću.
- Bez redizajna.

---

## 4. Test rezultati

| Suite | Baseline | Posle P1a |
|-------|----------|-----------|
| SQLite | 783 / 0 FAIL / 34 skip | **799 / 0 FAIL / 36 skip** (EXIT=0) |
| PostgreSQL | 783 / 0 FAIL / 1 skip | **799 / 0 FAIL / 1 skip** (test OK; proces EXIT≠0) |
| PG concurrency inventar | 35/35 | **37/37 OK** (+2 P1a; EXIT=0) |

P1a unit: 14 (+2 PG concurrency skip na SQLite).

### PostgreSQL destroy_test_db
Pun PG suite: `Ran 799 … OK (skipped=1)`, zatim `OperationalError: database "test_hasap_pg_concurrency" is being accessed by other users` pri destroy → **procesni EXIT≠0**.  
Test ishod: **0 FAIL**. Destroy nije FAIL suite-a. Terminacija sesija vršena samo nad `test_hasap_pg_concurrency` (ne produkcija/dev).

---

## 5. Preostali rizici

- P1b polja (dobavljač, dokument, rok, temp…) i dalje van opsega.
- Session otkaz sa stavkama zahteva razlog u polju iznad akcija — zaposleni mora upisati pre korpe.
- `create_draft_from_goods_receipt` sada odbija non-DONE/non-failed (namerno strože).

**P1a status: COMPLETE.**
