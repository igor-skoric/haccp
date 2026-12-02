# P2 — Završni QA prijema sirovina (OB-15)

**Datum:** 2026-12-01  
**Obim:** potvrda stabilnosti kompletnog OB-15 posle P1 / P1a / P1c. Bez novih funkcionalnosti, bez P1b polja, bez izmene Task Engine / AlarmEpisode / OB-01 lifecycle / IoT.  
**Referenca:** `docs/p1-goods-receipt-analysis.md`, `docs/p1a-goods-receipt-workflow.md`.

**Baseline (P1a):** SQLite 799 / 0 FAIL / 36 skip · PostgreSQL 799 / 0 FAIL / 1 skip (proces EXIT≠0 zbog destroy) · PG concurrency 37/37.

---

## 1. Inventar funkcionalnosti

| Korak | Status | Gde |
|-------|--------|-----|
| Kreiranje prijema | DA | `create_goods_receipt` · POST `/prijem/novi/` · kartica na Zadacima |
| Jedna / više sirovina | DA | `add_goods_receipt_line` · detalj + session modal |
| Izmena / brisanje stavki (OPEN) | DA | `update_goods_receipt_line` / `delete_goods_receipt_line` |
| Obavezna polja | DA | sirovina, proizvođač, LOT, količina, vizuelna, bezbednost |
| LOT | DA | `lot_number` obavezno |
| Vizuelna / bezbednost / napomena | DA | `ok`/`not_ok` + opciona `note` |
| Završavanje — detalj | DA | „Završi prijem“ → `complete_goods_receipt` |
| Završavanje — session Gotovo | DA | isti `action=complete` → isti servis |
| Verifikacija | DA | `verify_goods_receipt`; `can_configure`; ≠ completer |
| Otkazivanje | DA | prazan → hard delete; sa stavkama → CANCELLED + razlog |
| Istorija | DA | `/prijem/?tab=history` |

**Jedan servis za oba završavanja:** detalj i session POST-uju `action=complete` u `receiving_detail` → `complete_goods_receipt` (ista pravila: potpune stavke, DONE + passed|failed, idempotentno duplo complete).

### Semantika neispravne robe

| Osovina | Značenje |
|---------|----------|
| Izvršenje kontrole | `status` open / done / cancelled |
| Rezultat kontrole | `control_result()` → occurrence `passed` \| `failed` |
| Fizičko postupanje | **nema** posebnog statusa; samo `not_ok` + napomena (+ opciono OB-01) |
| Verifikacija | nezavisna; ne menja rezultat |

- Potpuno neispravna isporuka → DONE + failed (kontrola **jeste** izvršena).  
- Mešovite stavke → ukupno failed (nema „delimično prihvaćeno“).  
- `failed` **ne** dokazuje fizičko odbijanje robe — samo ishod kontrole.

Poslovni gap (mekan, dokumentovan): strukturalno postupanje (povrat / karantin / uništavanje) ostaje u napomeni ili OB-01 tekstu. P1b polja van opsega.

---

## 2. Integritet evidencije

| Provera | Stanje |
|---------|--------|
| Izmena DONE / CANCELLED | blokirana (model + servis + readonly UI) |
| Verifikovani zapis | linije i ishod zaključani; verify jednom |
| Razlog otkazivanja | UI obavezan kad ima stavki; persistira se |
| Istorija | DONE + CANCELLED; prazan otkaz se briše |
| Concurrent complete | `select_for_update` + idempotentno (PG) |
| Concurrent verify | lock + once |
| Concurrent OB-01 | unique aktivni + servis idempotencija (PG) |
| Owner / staff | operate; verify = configure |
| platform_admin | preview uz izabran org |
| Tenant izolacija | filter + can_operate |
| Arhiva | open receiving blokira arhivu; mutate → `assert_organization_operational` |
| `operations_effective_from` | ista assert putanja |
| POST / CSRF | create, detail akcije, OB-01 CTA |

---

## 3. t3 i OB-01

### t3 (`record_key=receiving`, EVENT)

| Scenario | Ponašanje |
|----------|-----------|
| Više prijema / dan | N occurrence-a |
| Preko ponoći | `received_on` = dan kreiranja; complete narednog dana dozvoljen |
| Otvoren | ostaje OPEN (nema EVENT MISSED) |
| Završen ispravan / neispravan | DONE + passed \| failed |
| Otkazan | CANCELLED; `result=None` |
| Duplo završavanje | idempotentno |

**DONE = izvršena kontrola, ne ispravnost robe.** Verifikacija ostaje nezavisna. Task Engine nije menjan.

### OB-01

| Stavka | Stanje |
|--------|--------|
| CTA iz DONE + failed | DA (`receiving_create_corrective`) |
| Veza na izvorni prijem | DA |
| Prikaz aktivne mere | DA |
| Zabrana duplikata | DA (unique + PG race) |
| Povratak OB-01 → prijem | DA (`corrective_detail`) |
| Bez auto-kreiranja | DA |
| Zatvaranje OB-01 ne menja istoriju prijema | DA |

---

## 4. UI pregled (bez redizajna)

Live `127.0.0.1:8002` — desktop + mobile (390×844):

| Površina | Nalaz |
|----------|--------|
| Pregled `/prijem/` | Otvoreni / Istorija tabovi; CTA novi prijem |
| Session modal | Dodaj jednu po jednu; Gotovo disabled dok nema stavki; razlog otkaza kad ima stavki |
| Detalj OPEN | Dodaj / izmeni / obriši; Završi; Otkaži/Obriši |
| Detalj DONE (ispravno) | Stavke readonly; forma verifikacije |
| Detalj CANCELLED | Otkazao + vreme (+ razlog ako upisan) |
| Neispravan DONE | Rezultat „Neispravno“; CTA OB-01 / Otvori postojeću |
| Svakodnevni unos | Brz: Novi → modal → Dodaj → Gotovo |

---

## 5. PostgreSQL teardown — uzrok i rešenje

### Uzrok
`django.db.connection` je thread-local. Worker niti u B9 concurrency testovima (`test_two_simultaneous_manual_readings_same_spot`, `test_measure_vs_exempt_race`, `test_parallel_config_updates_audit_consistency`, delimično scheduler lock) **nisu** zatvarale konekciju u `finally`. Posle smrti niti PostgreSQL backend ostaje `idle` (poslednji upit `COMMIT`). `connections.close_all()` u main threadu **ne vidi** tuđe thread-local konekcije → `destroy_test_db` pada sa `ObjectInUse` na `test_hasap_pg_concurrency` → procesni EXIT≠0 iako su testovi OK.

### Rešenje (uzrok, ne maskiranje)
- `ops/tests/test_b9_concurrency_postgres.py`: helper `_run_threads` + `_parallel` uvek rade `connection.close()` u `finally`; svi raw Thread testovi prebačeni na helper.  
- `test_temperature_duty_*` concurrency: close u `finally` (i na exception putanji).  
- `haccp/settings_postgres_test.py`: `CONN_MAX_AGE = 0`.  

Nije korišćen `--keepdb` kao jedino rešenje. Nisu dirane razvojne/produkcione sesije. Concurrency asserti nisu oslabljeni.

---

## 6. Rezultati testova

| Suite | Baseline (P1a) | Posle P2 |
|-------|----------------|----------|
| SQLite full (`haccp.settings`) | 799 / 0 FAIL / 36 skip · EXIT=0 | **799 / 0 FAIL / 36 skip · EXIT=0** (~824 s) |
| PostgreSQL full (`settings_postgres_test`) | 799 / 0 FAIL / 1 skip · EXIT≠0 (destroy) | **799 / 0 FAIL / 1 skip · EXIT=0** (~1031 s; destroy OK) |
| PG concurrency inventar (37 labela) | 37/37 · EXIT=0 | **37/37 · EXIT=0** (~80 s; destroy OK) |
| `manage.py check` | — | **EXIT=0** |
| `migrate --check` | — | **EXIT=0** |
| `makemigrations --check --dry-run` | — | **EXIT=0** (No changes detected) |

Kod izmene samo u test okruženju (+ `CONN_MAX_AGE` na namenskim PG test settings). Broj produkcionih testova nepromenjen. Suite-ovi nisu vođeni paralelno nad istom testnom bazom.

---

## 7. Preostali rizici

| Rizik | Ocena |
|-------|--------|
| P1b polja (dobavljač, dokument, rok, temp…) | Van opsega; samo ako objekti zahtevaju više od papirnog OB-15 |
| Fizičko postupanje samo preko napomene / OB-01 | Meka poslovna rupa; nije blocker za papirni obrazac |
| Mešoviti prijem → samo „Neispravno“ | Namerno; bez novog statusa |
| Servisni `cancel_goods_receipt(reason='')` | UI zahteva razlog; API sloj ne forsira |
| Concurrent verify nije u inventaru | Nizak; lock postoji |
| Obuka: DONE+failed ≠ nedovršen zadatak | Operativni rizik, ne softverski |

Nema hard poslovnog blockera za zatvaranje OB-15 modula.

---

## 8. Readiness

| Nivo | Ocena |
|------|--------|
| Development | **READY** |
| Pilot (ručni OB-15) | **READY** |
| Production (ručni) | **CONDITIONAL** — isti ops preduslovi kao ostatak sistema (backup, monitoring, cron/scheduler); IoT nije potreban za prijem |

---

## 9. Izmenjeni fajlovi (P2)

| Fajl | Uloga |
|------|--------|
| `ops/tests/test_b9_concurrency_postgres.py` | zatvaranje PG konekcija u worker niti |
| `ops/tests/test_temperature_duty_obligation.py` | finally close |
| `ops/tests/test_temperature_duty_evidence_lock.py` | finally close |
| `haccp/settings_postgres_test.py` | `CONN_MAX_AGE = 0` |
| `docs/goods-receipt-final-qa.md` | ovaj izveštaj |

---

**OB-15 status: CLOSED za ručni režim (P2 QA complete).**  
P1b ostaje opciona poslovna odluka, ne uslov zatvaranja.
