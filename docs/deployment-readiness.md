# Deployment readiness — priprema produkcije

**Datum:** 2026-12-01  
**Status:** spremno za **odobreni** deploy; **deploy nije izvršen**.  
**Referenca:** `docs/admin-and-deployment-analysis.md`, ADMIN-2/3/4.

---

## 1. Stanje trenutne verzije

| Stavka | Vrednost |
|--------|----------|
| Branch | `master` (tracks `origin/master`) |
| Poslednji commit na origin | `6d5d23d` — *Add catalog assign button…* (2026-11-18) |
| Working tree | **Veliki necommitovani skup** (P2 TE/alarmi/OB-15 + ADMIN-2/3/4 + docs + migracije) |
| Python | **3.12.10** (venv + sistem) |
| Django | **5.2.18** (`requirements.txt`) |
| WSGI | `haccp.wsgi.application` |
| Hosting model (dok.) | cPanel Python App / Passenger (`CPANEL_DEPLOY.txt`) |
| TIME_ZONE | `Europe/Belgrade` |
| Lokalna DB | SQLite `db.sqlite3` (sve migracije primenjene lokalno) |
| Produkciona DB wiring | **Dodato:** `DATABASE_URL` ili `HASAP_PG_*` u `haccp/settings.py` (default i dalje SQLite) |

**Zaključak:** kod za release **nije** na remote tagu. Pre deploy-a treba release commit/tag (bez `.env`, bez `db.sqlite3`, bez `tmp_*.txt`, bez lokalnih backup fajlova).

---

## 2. Bezbednosna ispravka: `view_as` = read-only

### Politika

| Režim | Dozvoljeno |
|-------|------------|
| **view_as** | Samo pregled (GET/HEAD/OPTIONS) |
| **work mode** | Operativni i konfiguracioni rad; `request.user` = stvarni `platform_admin` |

### Implementacija

- `accounts.middleware.ViewAsReadOnlyMiddleware` — blokira `POST`/`PUT`/`PATCH`/`DELETE` dok je `request.impersonator` postavljen.
- Dozvoljeni POST: samo `view_as_stop`, `logout`.
- Banner: oznaka **„samo pregled“** + dugme Izađi.
- `view_as_start` briše work-mode session i upisuje `LEAVE_WORK` ako je rad bio aktivan (bez stacking-a).
- Work mode attribution **nije** menjana (i dalje admin kao actor).

### Testovi

- `accounts.tests.test_view_as` — read-only config/evidence/profile POST → 403; stop dozvoljen; leave pri startu.
- `organizations.tests.test_admin4_final_qa` — view_as temp POST → 403; work mode i dalje `recorded_by=admin`.

### Suite posle ispravke

| Suite | Rezultat |
|-------|----------|
| SQLite | **841 / 0 FAIL / 36 skip · EXIT=0** |
| PostgreSQL | **841 / 0 FAIL / 1 skip · EXIT=0** |
| PG concurrency | **37/37 · EXIT=0** |
| `manage.py check` | EXIT=0 |
| `manage.py check --deploy` (sim. DEBUG=0) | EXIT=0; upozorenja W004 HSTS, W019 X_FRAME (SAMEORIGIN namerno zbog iframe dokumenata) |
| `migrate --check` / `makemigrations --check` | EXIT=0 lokalno |

---

## 3. Produkcioni preduslovi

### Environment (imena — bez tajni)

Obavezno na serveru:

- `DJANGO_DEBUG=0`
- `DJANGO_SECRET_KEY` (jak, jedinstven)
- `DJANGO_ALLOWED_HOSTS=<produkcijski-domen>`
- `DJANGO_CSRF_TRUSTED_ORIGINS=https://<produkcijski-domen>`
- `DJANGO_SECURE_SSL_REDIRECT=1` (ili `0` ako hosting pravi SSL petlju)
- PostgreSQL: `DATABASE_URL=postgresql://…` **ili** `HASAP_PG_HOST/PORT/NAME/USER/PASSWORD`
- `HASAP_ALLOW_DESTRUCTIVE_WIPE=0`
- Opciono: `DJANGO_MEDIA_ROOT`, `DJANGO_DB_CONN_MAX_AGE`

**Ne koristiti** `HASAP_PG_TEST_*` za produkciju (to je samo lokalni test nalog).

Secure cookies / SSL: kad `DEBUG=False`, settings uključuju `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE`, `SECURE_SSL_REDIRECT`, `SECURE_PROXY_SSL_HEADER`.

### Static / media

- Static: WhiteNoise + `collectstatic` → `staticfiles/`
- Media: `MEDIA_ROOT` (default `<app>/media`); mora biti upisivo; **backup zasebno**

### Migracije (lokalni inventar — mora ući u isti release)

Ključne nove / kasne: `accounts` 0002–0004, `organizations` 0005–0011, `ops` 0017–0031, documents seed već postoji.  
Na **produkcionom** PG-u poslednja migracija **nije** proverena iz ovog okruženja (nema produkcionog DSN u lokalnom `.env`). To moraš potvrditi na serveru pre `migrate`.

### Produkciona baza

- Cilj: **PostgreSQL**.
- Lokalno **nema** `DATABASE_URL` / `HASAP_PG_NAME` za produkciju — samo test PG.
- **Ne** kopirati lokalni `db.sqlite3` preko serverske baze.
- **Ne** uvoziti lokalne test klijente/evidencije bez odobrenja.

---

## 4. Tačan redosled deployment koraka (nakon odobrenja)

### A. Freeze & artifact

1. Pregled `git status`; isključi tajne/tmp/sqlite iz commita.  
2. Release branch + commit + tag (npr. `v0.p2.admin4`).  
3. Push tag na remote.  
4. Potvrdi suite na tom SHA (SQLite/PG/concurrency).

### B. Backup (pre bilo kakve izmene na serveru)

5. `pg_dump` produkcione baze (custom ili plain SQL) + checksum.  
6. Tar/rsync `MEDIA_ROOT`.  
7. Zabeleži trenutni git SHA / release na serveru.  
8. (Poželjno) probe restore dump-a na staging/privremenu bazu.

### C. Kod na server

9. Pull/checkout taga u application root.  
10. Aktiviraj venv iz cPanel Python App.  
11. `pip install -r requirements.txt`  
12. Podesi env (PG + Django security); **restart App** da učita env.  
13. Provera: `python manage.py showmigrations` (zabeleži „before“).  
14. `python manage.py migrate` (forward only).  
15. `python manage.py collectstatic --noinput`  
16. Restart Python App / Passenger.

### D. Scheduler

17. Cron svakih 5 min (vidi §5).

### E. Smoke

18. Login `platform_admin` → `/klijenti/`.  
19. Work mode: ulazak/izlazak; banner admin.  
20. view_as: banner „samo pregled“; POST evidencije → odbijen; Izađi radi.  
21. Jedan owner login na postojećem klijentu → `/danas/`.

---

## 5. Scheduler (`sync_haccp_tasks`)

Predlog (cPanel Cron / sistemski cron), **Europe/Belgrade**:

```bash
*/5 * * * * cd /PATH/TO/APP && \
  /PATH/TO/VENV/bin/python manage.py sync_haccp_tasks \
  >> /PATH/TO/APP/logs/sync_haccp_tasks.log 2>&1
```

Provere:

| Tema | Napomena |
|------|----------|
| Venv | Puna putanja do `python` iz Python App |
| Env | Cron mora videti iste env kao app (`.env` se učitava iz app root-a u settings) |
| TZ | App `TIME_ZONE=Europe/Belgrade`; na hostu podesi cron TZ ili koristi server TZ usklađen sa Belgrade |
| Konkurentnost | Komanda ima lock (`skipped_locked`); bezbedno na */5 |
| Neuspesi | Exit ≠ 0 za `failed` / `skipped_locked`; prati log fajl |
| Wipe | Nikad ne dodavati destructive wipe flag u cron |

Kreirati `logs/` na serveru (upisivo) pre prvog run-a.

---

## 6. Backup i rollback

### Backup

| Artefakt | Komanda / akcija |
|----------|------------------|
| PostgreSQL | `pg_dump -Fc -f hasap_prod_YYYYMMDD.dump …` (kredencijali van ovog dokumenta) |
| Media | `tar -czf media_YYYYMMDD.tar.gz -C MEDIA_ROOT .` |
| Kod | git tag SHA + arhiva release foldera po želji |

### Rollback koda (preferirano)

1. Checkout prethodnog taga/SHA.  
2. Restart App.  
3. **Ne** radi automatski `migrate` reverse.  
4. Potvrdi cron i smoke.

### Rollback baze (samo ako migrate ošteti podatke)

1. Stop/maintenance app.  
2. Restore iz `pg_dump` na **istu** bazu (ili cutover na restore-ovanu).  
3. Checkout kompatibilnog koda (SHA pre migrate).  
4. Restart + integrity smoke (broj firmi, poslednji reading, jedan OB).

**Migracije nisu sve reverzibilne** (seed, data backfill, AlterField). Preferiraj forward-compatible kod + restore baze umesto `migrate` reverse.

---

## 7. Produkciona administracija (`platform_admin`)

Bezbedno kreiranje (na serveru, u venv-u, **posle** migrate):

```bash
python manage.py shell
```

```python
from accounts.models import User
u = User.objects.create_user(
    username='…',           # produkcijsko korisničko ime
    password='…',           # jaka lozinka; ne lokalni test
    role=User.Role.PLATFORM_ADMIN,
)
# organization ostaje None
assert u.organization_id is None
```

Alternativa: `createsuperuser` daje `is_superuser` (takođe prolazi `is_platform_admin`), ali preferirati eksplicitni `role=PLATFORM_ADMIN` bez suvišnih Django admin prava osim ako treba `/admin/`.

Pristup: login → redirect na `/klijenti/` → hub ADMIN-3.

---

## 8. Finalni test rezultati (ovaj run)

| Suite | Baseline ADMIN-4 | Posle view_as fix |
|-------|------------------|-------------------|
| SQLite | 838 / 0 FAIL | **841 / 0 FAIL / 36 skip · EXIT=0** |
| PostgreSQL | 838 / 0 FAIL | **841 / 0 FAIL / 1 skip · EXIT=0** |
| PG concurrency | 37/37 | **37/37 · EXIT=0** (~82 s) |

---

## 9. Šta je potrebno od tebe (pristup / konfiguracija)

Bez slanja lozinki u chat ako možeš — dovoljni su potvrđeni podaci / checklist:

1. **Produkcijski domen** i da li je i dalje `haccp.rs.itbranch.rs`.  
2. **SSH / cPanel** pristup (ili deploy putem kojim inače ideš).  
3. **PostgreSQL**: host, port, ime baze, user — da li baza već postoji i da li već ima Django tabele.  
4. **Poslednja serverska migracija** (`showmigrations` output) ili potvrda „prazna baza“.  
5. **Python App** putanja (application root + venv path).  
6. **Da li server trenutno radi na SQLite ili PG.**  
7. Odobrenje za: release commit/tag, backup, deploy korake iz §4.  
8. Odluka: da li na produkciju idu **samo** postojeći serverski podaci (preporučeno) ili neki seed.  
9. Ko kreira prvi `platform_admin` i kojim kanalom se predaje lozinka.  
10. Odobrenje za cron `*/5` i putanju log fajla.

---

## 10. Hard blockeri pre deploy-a

| Bloker | Status |
|--------|--------|
| Necommitovan release artifact | **DA — treba commit/tag** |
| Produkcijski PG DSN u env | **Čeka tvoje podatke** |
| Potvrda stanja serverske migracije / backup | **Čeka server** |
| view_as lažna atribucija | **Zatvoreno** (read-only) |

Unapređenja posle cutover-a: HSTS (`SECURE_HSTS_SECONDS`), centralizovani LOGGING, staging restore probe.

**Deploy nije izvršen.**
