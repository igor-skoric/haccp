# ADMIN-1 — Analiza administracije platforme i priprema za deployment

**Datum:** 2026-12-01  
**Obim:** samo analiza. Bez izmene koda, migracija, servera ili deployment-a.  
**Van opsega:** IoT, naplata, pretplate, novi HACCP dokumenti / document builder, izmene Task Engine / alarma / OB-01 / OB-10 / OB-11 / OB-15.

**Test baseline (P2):** SQLite 799 / 0 FAIL / EXIT=0 · PostgreSQL 799 / 0 FAIL / EXIT=0 · PG concurrency 37/37 · check/migrate OK.

---

## A. Trenutno stanje platform_admin panela

### Šta postoji

| Površina | URL / kod | Stanje |
|----------|-----------|--------|
| Lista klijenata | `/klijenti/` · `platform_clients` | DA — lista `Company` + lokacije |
| Detalj firme | `/klijenti/<pk>/` · `platform_client_detail` | DA — izmena naziva, dodaj lokaciju, arhiviraj firmu |
| Detalj lokacije | `/klijenti/<company>/lokacija/<pk>/` · `platform_location_detail` | DA — uredi lokaciju, prostorije, arhiva/reaktivacija, ulaz u rad, „pregled kao“ član |
| Podešavanja (klijent) | `/podesavanja/…` | DA — lokacije, korisnici, konfiguracija, zadaci (isti UI owner-a) |
| Django admin | `/admin/` | Delimično — modeli registrovani; nije SaaS panel |

### Ulaz u klijentsko okruženje (dva mehanizma)

1. **Rad na lokaciji (`enter_location` / work mode)**  
   - Session: `platform_org_id` + `platform_work_mode`.  
   - `platform_admin` ostaje `User.role=platform_admin`, `organization=None`.  
   - `can_operate` / `can_configure` → True za izabrani tenant.  
   - UI: dugme „Izađi iz rada“ (`in_location_work`).  
   - Akcije se beleže na **platform_admin** nalog (nije lažno kao vlasnik) — **poželjno** za podršku.

2. **Pregled kao korisnik (`view_as`)**  
   - `ImpersonationMiddleware` zamenjuje `request.user`.  
   - Banner: „Pregled kao …“.  
   - Akcije se beleže kao **impersonirani** korisnik — **rizik** da podrška izgleda kao rad vlasnika/zaposlenog.  
   - Nema append-only audit loga ulaza/izlaza (samo session).

### Šta nedostaje za željeni admin panel

| Želja | Trenutno |
|-------|----------|
| Kreiranje klijentske firme iz panela | **NE** — firme nastaju registracijom (`RegisterForm` → Company + owner + lokacija) ili ručno |
| Dodeljivanje / promena formalnog vlasnika kao eksplicitna admin akcija | **Delimično** — preko membership/user admin; nema „Assign owner“ wizard |
| Upravljanje menadžerima | **NE** — uloga ne postoji |
| Pregled svih zaposlenih firme sa platform hub-a | **Delimično** — na detalju lokacije / settings users, ne kao firm-level hub |
| Reactivacija cele firme (ne samo lokacije) | **Delimično** — arhiviranje firme postoji; reaktivacija po lokaciji |
| Sistem status (scheduler, health, verzija) | **NE** |
| Centralni katalog dokumenata (dostupnost po klijentu) | **NE** u UI — katalog je seed/library |
| Zaseban profesionalni admin shell (nav, layout) | **NE** — `/klijenti/` deli `base.html` sa klijentskim app-om |
| Evidencija admin podrške (ko je ušao, kada, šta) | **NE** — nema dedicated audit trail |
| Destruktivno brisanje evidencija | **Onemogućeno** (B8B) — ispravno zadržati |

---

## B. Trenutna permission arhitektura

### Modeli

```
User.role ∈ {platform_admin, owner, staff}     # accounts.User
User.organization → matična Organization

Company 1—* Organization (lokacija)
Membership(user, company, location|NULL, role ∈ {owner, staff})
  location NULL = sve lokacije firme
```

Nema posebnog „CompanyMembership“ van `Membership`. Legacy putanja: ako korisnik **nema** nijedan `Membership`, važi stari par `User.organization` + `User.role`.

### Capability sloj (ispravan hub za proširenje)

`organizations/roles.py` → `ROLE_CAPS`:

| Membership role | operate | configure | manage_users |
|-----------------|---------|-----------|--------------|
| owner | ✓ | ✓ | ✓ |
| staff | ✓ | — | — |
| manager | *(komentar u kodu — nije implementiran)* | | |

`accounts/permissions.py`:

- `can_operate` → membership `CAP_OPERATE` **ili** legacy owner/staff  
- `can_configure` → membership `CAP_CONFIGURE` **ili** legacy **samo owner**  
- `can_manage_members` ≡ `can_configure`  
- `is_platform_admin` → `role=platform_admin` ili superuser; sa `organization_id is None` dobija operate/configure na izabranom tenantu  

`organizations/access.py`:

- `membership_grants` — role ∩ capability + scope (wide ili ta lokacija)  
- `can_add_location` — company-wide `CAP_MANAGE_USERS` **ili** legacy owner  
- `accessible_locations` — wide company ∪ scoped locations  

### Tenant middleware

`organizations/middleware.py` · `TenantMiddleware`:

- Član: aktivna lokacija iz session / `?lokacija=` unutar `accessible_locations`  
- Platform admin: `?objekat=` ili `session['platform_org_id']`  

### Owner vs staff danas

| Sposobnost | Owner | Staff |
|------------|-------|-------|
| Operativni unos (temperature, higijena, prijem, alarm reakcije…) | DA | DA |
| Podešavanja / merne pozicije / zadaci / dokumenti konfiguracija | DA (`can_configure`) | NE |
| Verifikacija evidencija | DA (`can_configure`) | NE |
| Upravljanje korisnicima i lokacijama | DA (`manage_users` / `can_add_location`) | NE |
| Formalno vlasništvo firme | DA | NE |

### Hardkodovane owner provere koje bi blokirale manager full access

| Mesto | Efekat | Akcija za manager |
|-------|--------|-------------------|
| `permissions.can_configure` legacy `(OWNER,)` | bez membership → manager ne bi konfigurisao | uključiti MANAGER u legacy tuple |
| `permissions.can_operate` legacy `(OWNER, STAFF)` | isto | uključiti MANAGER |
| `access.ensure_default_membership` samo OWNER/STAFF | manager ne bi dobio membership | tretirati kao company-wide |
| `access.can_add_location` legacy samo OWNER | | uključiti MANAGER ili osloniti se na ROLE_CAPS |
| `roles.user_role_for_membership_role` non-owner → `User.Role.STAFF` | manager bi se snizio na staff na User.role | mapirati MANAGER → User.Role.MANAGER |
| `forms._CompanyMemberLocationsMixin` forsira all_locations samo za OWNER | manager bi mogao biti scoped | manager = company-wide kao owner |
| `ops/forms._org_member_queryset` samo OWNER+STAFF | manager ne bi bio u picker-ima odgovornih | uključiti MANAGER |
| Sort/label u `members.list_company_members` | UI | prikaz manager |

### Owner-only provere koje **treba zadržati** (ne davati manageru)

| Mesto | Zašto |
|-------|--------|
| `_company_owner_count` / zabrana skidanja poslednjeg owner-a | formalno vlasništvo |
| `was_owner and not will_be_owner` guard | menadžer ne uklanja formalnog vlasnika |
| Zabranа menjanja `PLATFORM_ADMIN` u `members.py` | menadžer ne dodeljuje platform prava |
| `is_platform_admin` / hub `/klijenti/` | SaaS nivo |

Verifikacija (`can_configure` + ≠ completer) treba da uključi manager **preko** `can_configure`, bez posebne logike u OB-15/OB-01.

---

## C. Minimalne izmene za manager ulogu

**Princip:** ne duplirati permission if-ove po view-ovima. Proširiti **capability mapu** + uskladiti User/Membership enum i legacy fallback. Operativni moduli (OB-15, alarmi, Task Engine) ostaju netaknuti ako koriste `can_operate` / `can_configure`.

### Predloženi diff (buduća ADMIN-2 implementacija)

1. `Membership.Role.MANAGER = 'manager'` + migracija choices.  
2. `User.Role.MANAGER = 'manager'` + migracija choices.  
3. `ROLE_CAPS[MANAGER] = {operate, configure, manage_users}` — **ista** kao owner.  
4. `user_role_for_membership_role(MANAGER) → User.Role.MANAGER`.  
5. `ensure_default_membership`: manager → company-wide membership (`location=None`), kao owner.  
6. Legacy tuple-i u `can_operate` / `can_configure` / queryset-i: dodati MANAGER.  
7. Forme članova: manager u choices; scope = sve lokacije (kao owner).  
8. Guardrail-i (strože od samog „poslednji vlasnik“):  
   - samo owner ili platform_admin sme **dodeliti / promeniti** ulogu `owner`;  
   - manager **ne sme** deaktivirati / ukloniti **bilo kog** formalnog vlasnika (ne samo poslednjeg);  
   - last-owner invarijanta ostaje dodatna zaštita;  
   - manager **ne sme** dodeliti `platform_admin` (role choices u company UI i danas to ne nude — zadržati).  
9. Testovi: manager ≈ owner za configure/operate/verify/users/locations; manager ≠ promote/remove owner; tenant izolacija.

**Nije potrebno:** novo membership polje, novi middleware, izmene OB/alarm servisa.

---

## D. Predlog administratorskog panela

### Cilj

Zaseban, jasan SaaS admin prostor za `platform_admin`, odvojen od klijentskog „Danas / Zadaci“ shell-a, uz reuse postojećih servisa (`archiving`, `members`, `locations`).

### Predložena URL mapa (buduće)

| Putanja | Svrha |
|---------|--------|
| `/admin-platform/` ili zadržati `/klijenti/` kao hub | Dashboard: broj firmi, arhivirane, upozorenja |
| `/klijenti/` | Lista + **Kreiraj firmu** |
| `/klijenti/<id>/` | Firma: podaci, vlasnik, menadžeri, zaposleni, lokacije, arhiva |
| `/klijenti/<id>/lokacija/<id>/` | Postojeći detalj + rad na lokaciji |
| `/klijenti/dokumenti/` *(kasnije)* | Katalog dostupnosti — ne u ADMIN-1 |
| `/klijenti/sistem/` | Verzija app, poslednji `sync_haccp_tasks`, DEBUG, DB engine |

### Pravila podrške

| Mehanizam | Preporuka |
|-----------|-----------|
| Work mode (`enter_location`) | **Primarni** ulaz za podršku; akcije = platform_admin; jači banner „Podrška · radiš kao administrator platforme na {lokacija}“ |
| `view_as` | Samo dijagnostika UX-a; **ne** za upis evidencija; ili zabraniti mutate dok je impersonacija aktivna |
| Audit | Novi append-only log: enter/leave work mode, view_as start/stop, actor_id, org_id, at — **ne** lažirati `completed_by` kao owner |

### Arhiva / istorija

Zadržati B8B: `archive_company` / `archive_organization` / `reactivate_organization`, preflight open receiving/alarms, bez hard-delete HACCP evidencija. Wipe ostaje samo test/dev flag.

---

## E. Funkcionalnosti koje već postoje

| Oblast | Status |
|--------|--------|
| Lista / detalj klijenata | DA |
| Izmena naziva firme | DA |
| Dodavanje lokacije | DA |
| Arhiviranje firme / lokacije + razlog | DA |
| Reaktivacija lokacije | DA |
| Ulaz u klijentski UI (work mode) | DA |
| Impersonacija člana | DA (audit slab) |
| Upravljanje korisnicima (owner/staff) u firmi | DA (`settings_users` / `members.py`) |
| Zaštita poslednjeg vlasnika | DA |
| Blokada brisanja evidencija | DA |
| Registracija → nova firma + owner | DA (javni tok, ne admin) |
| Podešavanje zadataka / hladnjača / soba | DA (klijentski settings + work mode) |
| Dokument biblioteka (čitanje OB/PR/UP…) | DA za tenant |
| Manager uloga | **NE** |
| Admin kreiranje firme | **NE** |
| Admin katalog dokumenata po klijentu | **NE** |
| System status stranica | **NE** |
| Structured support audit log | **NE** |

### Dokumentacija (stanje)

- Katalog: `documents/library/catalog.json` + migracioni seed (`0002_seed_catalog`).  
- Django admin za `DocumentTemplate`, inspection, general docs.  
- Nema UI za platform_admin da uključuje/isključuje dokumente po firmi.  
- **ADMIN-1:** ne menjati OB-01/10/11/15; ne graditi document builder.

---

## F. Potrebne migracije (za buduće faze, ne sada)

| Faza | Migracija | Napomena |
|------|-----------|----------|
| Manager | `accounts`: proširenje `User.role` choices (+manager) | AlterField choices; bez data loss |
| Manager | `organizations`: proširenje `Membership.role` choices (+manager) | isto |
| Support audit *(opciono ADMIN-2/3)* | nova tabela npr. `PlatformSupportEvent` | append-only |
| Admin katalog docs *(kasnije)* | eventualno M2M company↔template | **van** ADMIN-1; ne dirati OB obrasce |

Postojeće **neprimenjene** migracije u working tree (ops 0017–0031, org 0005–0009, accounts 0002–0003, …) moraju ući u **isti release** kao kod pre produkcionog `migrate` — vidi G.

---

## G. Deployment plan i rollback

### Trenutno Git / verzija

| Stavka | Vrednost |
|--------|----------|
| Branch | `master` @ `6d5d23d` (2026-11-18) — *Add catalog assign button…* |
| Remote | `origin` → `https://github.com/igor-skoric/haccp.git` |
| Working tree | **~192** izmenjenih/nepraćenih putanja (ceo TE/alarmi/OB-15/admin membership sloj + `docs/`) |
| Zaključak | Server na starom tipu koda; lokalno je „stabilna P2“ ali **nije commitovana/tagovana**. Deployment bez release commit-a nije bezbedan. |

### Produkciona podešavanja (kod)

| Tema | Stanje u kodu | Rizik |
|------|---------------|-------|
| `DEBUG` | iz `DJANGO_DEBUG` (default lokalno 1) | Na serveru mora 0 |
| `ALLOWED_HOSTS` / `CSRF_TRUSTED_ORIGINS` | iz env (cPanel dokumentovano) | OK ako env tačan |
| HTTPS | `SECURE_*` kad `not DEBUG` | OK; SSL petlja → `DJANGO_SECURE_SSL_REDIRECT=0` |
| `DATABASES` | **isključivo SQLite** u `haccp/settings.py` | **Blokirajuće** za „PG je produkcija“ bez izmene settings / env wiring |
| PG | samo `settings_postgres_test` + `HASAP_PG_TEST_*` | Nije produkcioni DSN |
| Static | WhiteNoise + `collectstatic` | OK |
| Media | `MEDIA_ROOT` / `DJANGO_MEDIA_ROOT` | Proveriti write perms |
| Logging / monitoring | **nema** `LOGGING` u settings | Slabo; osloniti se na host logove |
| Scheduler | `manage.py sync_haccp_tasks` postoji | Mora cron na serveru |
| Backup | nije u app-u | Obavezan PG dump pre migrate |
| Wipe | `HASAP_ALLOW_DESTRUCTIVE_WIPE` default off + prod guard | Zadržati off |

`CPANEL_DEPLOY.txt` i `.env.example` i dalje opisuju **SQLite** deploy. Treba ih uskladiti u implementation fazi (ne sada).

### Bezbedan plan prebacivanja (predlog — ne izvršavati dok se ne odobri)

**Faza 0 — Freeze & release artifact**

1. Ne dirati završene module osim admin/deploy pripreme.  
2. Napraviti release branch (npr. `release/p2-stable`) i commitovati/tagovati stabilni skup (bez lokalnog `db.sqlite3`, bez `.env`, bez `*.backup`).  
3. Tag npr. `v0.p2.0`.  
4. Potvrditi suite na tagu: SQLite 799 · PG 799 · concurrency 37 · check/migrate.

**Faza 1 — Produkcioni PG wiring (kod, pre deploy-a)**

5. Dodati u settings čitanje produkcionog PG DSN iz env (`DATABASE_URL` ili `HASAP_PG_*` odvojeno od test kredencijala).  
6. Default lokalno ostaje SQLite; server eksplicitno bira PG.  
7. **Nikad** ne uploadovati lokalni `db.sqlite3` preko serverske baze.

**Faza 2 — Server priprema**

8. Full backup serverske PostgreSQL baze (+ potvrda restore probe na staging ako postoji).  
9. Zabeleži trenutni git SHA na serveru.  
10. Proveri env: `DJANGO_DEBUG=0`, secret, hosts, CSRF, SSL, PG kredencijali, `HASAP_ALLOW_DESTRUCTIVE_WIPE=0`, `HASAP_ENV=production`.  
11. Pip install -r requirements.txt (uključuje `psycopg`).

**Faza 3 — Deploy koda**

12. Pull/tag na server (ne force-push destroy).  
13. `migrate` (forward only) na **postojećoj** PG bazi.  
14. `collectstatic --noinput`.  
15. Restart Passenger / Python App.  
16. Uključi/potvrdi cron: `sync_haccp_tasks` (npr. */5).  
17. Smoke: login platform_admin, lista klijenata, ulaz u lokaciju, danas, jedan read-only istorijski zapis.

**Faza 4 — Šta ne raditi**

- Ne `flush` / wipe / drop database.  
- Ne menjati istorijske HACCP redove.  
- Ne pokretati lokalne PG concurrency testove protiv produkcione baze.  
- Ne deploy-ovati manager ulogu i novi admin UI u istom hitnom cutover-u ako nije testirano — vidi H.

### Rollback

1. Vrati kod na prethodni tag/SHA.  
2. Restart app.  
3. Migracije: reverse **samo** ako su reverzibilne i probe-ane; inače ostavi shemu forward-compatible i rollbackuj samo kod (preferirano za data-migration teške release-e).  
4. Restore PG dump **samo** ako migrate ošteti podatke (poslednja linija odbrane).  
5. Cron ostaje; posle rollback proveri lock scheduler-a.

---

## H. Predlog redosleda implementacije

| # | Etapa | Sadržaj | Zavisnosti |
|---|-------|---------|------------|
| 0 | **Release cut** | Commit/tag P2 stabilnog stabla; CI suite | — |
| 1 | **Deploy prep** | PG env u settings, `.env.example` / CPANEL update, backup runbook | 0 |
| 2 | **Deploy P2** | Prebacaj postojeće funkcionalnosti na server **pre** novih admin feature-a | 0–1 |
| 3 | **ADMIN-2 Manager** | Role + ROLE_CAPS + forme + testovi; bez UI redizajna | posle ili paralelno uz 2 ako je nisko-rizik |
| 4 | **ADMIN-3 Platform hub** | Kreiranje firme, assign owner, firm-level users, jači support banner + audit log | 3 |
| 5 | **ADMIN-4 System + docs availability** | System status; kasnije katalog dostupnosti dokumenata | 4; docs bez builder-a |

**Preporuka:** prvo **0→2** (stabilan kod na PG serveru), zatim manager, zatim proširenje panela. Ne mešati manager + novi admin UX + prvi PG cutover u jednom nerazdvojivom deploy-u.

---

## Sažetak za odobrenje

| Pitanje | Odgovor |
|---------|---------|
| Da li manager staje u postojeći capability model? | **Da** — `ROLE_CAPS` je već pripremljen |
| Da li platform panel postoji? | **Delimično** — lista/detalj/arhiva/ulaz; nema create-client ni system/docs admin |
| Da li support audit zadovoljava zahtev? | **Ne potpuno** — work mode OK atribuira admina; view_as lažno pripisuje klijentu; nema event log |
| Da li je bezbedan deploy sada? | **Ne dok** working tree nije release-ovan i settings ne znaju produkcioni PG |
| Šta ne dirati? | TE, alarmi, OB-01/10/11/15, IoT, naplata, destruktivni wipe |

**ADMIN-1 status: COMPLETE (analiza only).**  
Sledeće po odobrenju: release cut + deploy prep, zatim ADMIN-2 (manager) i/ili ADMIN-3 (panel).
