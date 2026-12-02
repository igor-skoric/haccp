# t1 Task Engine — završni QA (B9)

Datum: 2026-11-27  
Obim: B1–B8C + B9 QA (bez novih funkcionalnosti, bez t2).

**Status B9: ZAVRŠEN** — PostgreSQL concurrency 22/22 OK; pun PG suite izvršen; SQLite + UI potvrđeni.

---

## A. Potvrđene funkcionalnosti B1–B8C

| Blok | Potvrda |
|---|---|
| B1–B5 t1 snapshot / evidence lock / DONE | DA (regresioni suite) |
| B6 izuzeće / late / MISSED | DA |
| B7 scheduler / watermark / lock | DA (SQLite + PG concurrency) |
| B8A/B8B/B8B.1 arhiviranje + ORM lock | DA |
| B8C ColdSpot configuration audit | DA (18 testova + UI baseline) |
| B9 7-dnevni lifecycle | DA (`ops.tests.test_b9_t1_lifecycle`) |
| B9 history integrity | DA (`ops.tests.test_b9_history_integrity`) |
| B9 PG concurrency | DA (`ops.tests.test_b9_concurrency_postgres` + postojeći moduli) |

---

## B. SQLite rezultati

### B1–B9 relevantni set (2026-11-27)

```
Found 195 / Ran 195
OK (skipped=12)
```

Uključuje B1–B8C + coldspot + B9 lifecycle/integrity + B9 PG concurrency (10 skip na SQLite).

### Kompletan SQLite suite (finalni B9 run)

| Metrika | Vrednost |
|---|---|
| Found | **664** |
| Ran | **661** |
| Uspešni (OK) | **632** (= 661 − 6 FAIL − 1 ERROR − 22 skip) |
| FAIL | **6** (isti poznati skup) |
| ERROR | **1** (HygieneAccessTests) |
| Skip | **22** (uključujući 10 B9 PG concurrency + postojeće) |

`manage.py check` — OK  
`migrate --check` — OK  
`makemigrations --check --dry-run` — OK (No changes detected)

---

## C. PostgreSQL rezultati

**IZVRŠENO** na PostgreSQL 17.4, namenski nalog `hasap_pg_test`, baza `test_hasap_pg_concurrency` (Django kreira/uništava po run-u).

Podešavanja: `haccp.settings_postgres_test` (forsira `DEBUG=True` / bez SSL redirect zbog produkcionog `.env`).

### Concurrency suite (2026-11-27)

```
Ran 22 tests in ~40s
OK
```

Moduli:

- `ops.tests.test_b9_concurrency_postgres` (10)
- `TemperatureDutyObligationConcurrencyTests` (1)
- `TemperatureDutyEvidenceLockConcurrencyTests` (1)
- `ops.tests.test_alarm_concurrency_postgres` (7)
- `AlarmConcurrencyPostgresTests` late-rebuild (1)
- `ManualAlarmEpisodeConcurrencyTests` (1)
- `CorrectiveActionNumberConcurrencyTests` (1)

### Kompletan PG suite

| Metrika | Vrednost |
|---|---|
| Found | **664** |
| Ran | **661** |
| FAIL | **6** (isti skup kao SQLite — sekcija I) |
| ERROR | **2** (HygieneAccess + wipe SQLite-only guard) |
| Trajanje | ~801 s |

Dodatni ERROR vs SQLite: `test_wipe_location_is_hard_delete_path_not_ops_flow` — `PermissionDenied` jer wipe zahteva SQLite runtime (namerno; nije t1 regresija).

---

## D. Concurrency rezultati

| Stavka | Status |
|---|---|
| SQLite paralelni testovi | Nisu zamena — skipUnless postgresql |
| Postojeći PG concurrency moduli | **22/22 OK** |
| Novi `ops.tests.test_b9_concurrency_postgres` | **10/10 OK** |
| Pokrivenost | parallel occurrences/obligations, 2× manual reading, parallel accept, DONE idempotency, measure vs exempt, scheduler lock, config audit race, scheduler+request sync |

### Minimalne PG-lock popravke tokom B9 (bez novih feature-a)

- `ops/temperatures.py` — `select_for_update(of=('self',))` kad backend podržava (nullable OUTER JOIN na room)
- `ops/temperature_duty.py` — `@transaction.atomic` na `accept_obligation_evidence` (SELECT FOR UPDATE)
- B9 / obligation concurrency setUp — `Industry.objects.get_or_create` + `seed_task_catalog` posle `TransactionTestCase` flush-a
- Manual alarm concurrency test — isti `measured_at` (izbegava false late pri paralelnoj obradi)

---

## E. Scheduler QA

Pokkriveno postojećim B7 + B9 lifecycle (SQLite) + PG scheduler lock concurrency:

- redovni/ponovljeni sync, lock, skipped_locked, partial org failure
- watermark / catch-up semantika
- MISSED catch-up sledećeg dana
- arhivirani gap bez lažnog MISSED
- `--force` i dvosmerni lock: potvrđeno na PG

Produkcioni cron: **nije aktiviran** (otvoreno pitanje).

---

## F. Integritet istorijskih podataka

`ops.tests.test_b9_history_integrity` potvrđuje:

- TemperatureReading save/update/delete blokada za zaključano
- TemperatureDutyObligation evidence update blokada; legitimno izuzeće radi
- ColdSpotConfigurationEvent append-only
- Admin deny add/change/delete za audit; delete deny za locked reading
- AlarmEpisode + reakcija ostaju posle promene granica (recovery algoritam netaknut)
- OrganizationLifecycleEvent na arhivu

Direktan SQL: **nije pokriven ORM zaštitom** (zaseban nivo pristupa).

---

## G. Tenant i permission zaštita

Potvrđeno kroz postojeće suite-ove + B8C/B9:

- owner / staff / platform_admin semantika
- can_operate / can_configure
- tenant izolacija merenja, obaveza, audita
- arhiviran objekat: operativni unos → ValidationError
- CSRF na konfiguracionim POST putanjama (postojeći testovi)

---

## H. UI pregled

Stvarno pregledano lokalnim `runserver` + browser automation (2026-11-27).

Nalog: lokalni QA owner na lokaciji **Zaga** (testni podaci).

Pregledane rute:

- `/danas/` — t1 napredak, **Nastavi**, nema dugmeta „Potvrdi“
- `/zadaci/` — Unesi po poziciji, Propušteni tab dostupan
- `/temperature/` — 5 pozicija, empty/missing stanja, bez horizontal overflow (390px)
- `/podesavanja/temperatura/` — **Istorija promena**, baseline događaji („Početno stanje audita“, izvor Sistem)

Viewporti:

- ~390 px (mobile) — screenshotovi snimljeni
- 1280 px metrics override postavljen za settings

Screenshotovi (Cursor browser-screenshots):

- `b9-danas-390.png`
- `b9-zadaci-390.png`
- `b9-temperature-390.png`
- settings + istorija (modal otvoren)

Napomena UI: labela „Nije potvrđeno“ / „Status nije potvrđen“ i dalje postoji kao statusni tekst; staro t1 **dugme Potvrdi** nije prisutno (`bodyHasPotvrdi=false` na `/temperature/`).

360/430/1920 px nisu svaki pojedinačno snimljeni; 390 + 1280 jesu. Arhivirani read-only UI nije ručno otvoren u ovoj sesiji (pokkriven testovima).

---

## I. Klasifikacija FAIL + ERROR

### SQLite + PG (zajednički)

#### 1. ERROR — `HygieneAccessTests` (setUpClass)

- **Assertion/traceback:** `IntegrityError: UNIQUE constraint failed: organizations_industry.code` pri `Industry.objects.create(code='pekara')`
- **Uzrok:** fixture/seed već ima `pekara`; test koristi `create` umesto `get_or_create`
- **Ozbiljnost:** niska (test hygiene)
- **Uticaj na t1:** NE
- **Tip:** fixture problem / zastareo setup
- **Predlog:** `Industry.objects.get_or_create(code='pekara', defaults={...})`

#### 2. FAIL — `ManualAlertPhaseTests.test_reaction_without_remeasurement`

- **Assertion:** `temp_status['tone']` → `'warn' != 'bad'`
- **Uzrok:** UI tonalitet posle reakcije bez re-merenja očekuje `bad`, dobija `warn`
- **Ozbiljnost:** niska–srednja (alert UX, ne t1 engine)
- **Uticaj na t1:** NE

#### 3–4. FAIL — `ManualEpisodeUiTests` legacy TORO

- **Assertion:** active count očekuje legacy kartice
- **Uticaj na t1:** NE

#### 5–7. FAIL — Hygiene / periodic audit (t2 / t2w / t2m)

- MISSED→DONE na starom OB-11, reopen misalignment, periodic DONE bez evidence
- **Uticaj na t1:** NE (eksplicitno t2) — **ne dirati u B9**

### Samo PostgreSQL

#### 8. ERROR — `TemperatureDutyWipeAndUiAuditTests.test_wipe_location_is_hard_delete_path_not_ops_flow`

- **Uzrok:** wipe guard zahteva SQLite test runtime
- **Uticaj na t1:** NE (namerna zaštita)

**Zaključak za t1:** nijedan FAIL/ERROR ne blokira ručni t1 engine. PG concurrency je zelen.

---

## J. Otvoreni rizici

| Rizik | Blokira ručni produkcijski režim? | IoT? |
|---|---|---|
| Admin razrešenje alarma bez recovery | NE (UX/ops) | delimično |
| Nova merenja posle promene granica vs AlarmEpisode | NE za t1 dokaz; DA za alarm semantiku | DA |
| Direktan SQL bypass ORM lock | DA ako DBA/app ima raw SQL | NE |
| Produkcioni cron deployment | DA za aut. MISSED bez app open | NE |
| Stvarni sensor ingest | NE za ručni | DA |
| Istorijski dani bez snapshot-a | dokumentovano nepotpuno | NE |
| Legacy DONE bez locked evidence | legacy rizik | NE |
| GDPR brisanje | compliance, ne ops t1 | NE |
| t2/t2w/t2m audit FAIL (#5–#7) | NE za t1; DA za pun HACCP higijenski paket | NE |

---

## K. Ocena spremnosti

| Režim | Ocena | Obrazloženje |
|---|---|---|
| Lokalni development | **READY** | SQLite + PG concurrency + check/migrate OK |
| Pilot kod klijenta (ručni) | **CONDITIONAL** | t1 + PG lock potvrđeni; ostaje operativni cron plan + monitoring |
| Produkcijski ručni režim | **CONDITIONAL** | Ista osnova; blokeri: cron, monitoring/backup (PG concurrency više nije bloker) |
| Mešoviti režim | **NOT READY** | Sensor ingest nije povezan |
| Potpuno automatski IoT | **NOT READY** | Van obima B1–B9 |

---

## Dodati regresioni testovi (B9)

- `ops/tests/test_b9_t1_lifecycle.py`
- `ops/tests/test_b9_history_integrity.py`
- `ops/tests/test_b9_concurrency_postgres.py` (PostgreSQL only)

Nove migracije: **nema**.

---

## Završne komande (izvršeno u B9 sesiji)

| Komanda | Rezultat |
|---|---|
| B1–B9 relevantni set | Found/Ran 195 — OK (skipped=12) |
| `manage.py test` (SQLite full) | Found 664 / Ran 661 — 6 FAIL + 1 ERROR + 22 skip |
| PostgreSQL concurrency (22) | **OK** (~40 s) |
| PostgreSQL full | Found 664 / Ran 661 — 6 FAIL + 2 ERROR |
| `manage.py check` | OK |
| `migrate --check` | OK |
| `makemigrations --check --dry-run` | OK |

---

## Sledeći korak

1. B9 zatvoren za t1.
2. Razmotriti t2 / higijenske audit FAIL (#5–#7) u zasebnom bloku.
3. Operativno: produkcioni cron za `sync_haccp_tasks`, monitoring, backup.
