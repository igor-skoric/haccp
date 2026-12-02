# ADMIN-3 — Platform admin panel (`/klijenti/`)

## Status

**COMPLETE** — platform hub na postojećem `/klijenti/` bez paralelnog admin sistema; bez deployment-a.

## Šta je već postojalo (ADMIN-2)

- Uloge: `platform_admin`, `owner`, `manager`, `staff`
- Ownership zaštite u `organizations/members.py` + actor-based role choices
- Osnovni `/klijenti/` list + company detail (lokacije, rename, archive)
- Location work mode (`enter_location` / `leave_location_work`)
- B8B arhiviranje bez destruktivnog brisanja

## Šta je dopunjeno

### Servisi / model

- `organizations/platform.py`
  - `platform_overview_stats()` — aktivne/arhivirane firme, lokacije, korisnici ukupno + po ulozi (bez `platform_admin`)
  - `create_platform_client(...)` — firma + prva lokacija + OWNER; samo platform admin bez `organization_id`; atomic
  - `reactivate_company(...)` — reaktivacija lokacija + firme; lifecycle event
  - `companies_with_location_counts(...)`
- `PlatformSupportEvent` (append-only): `ENTER_WORK` / `LEAVE_WORK`
- Migracija `organizations.0011_platform_support_event`

### Views / URL

- `platform_clients` — stats, tabovi aktivni/arhivirani, modal „Novi klijent“
- `platform_client_detail` — hub: firma, korisnici (add/edit/remove + lozinka), objekti + „Uđi u rad“, archive/reactivate
- `platform_documents` — `/klijenti/dokumenti/` read-only katalog `DocumentTemplate`
- `_clear_work_mode` upisuje `LEAVE_WORK` (zatvoren audit gap pri povratku u hub)
- `leave_location_work` vraća na `platform_client_detail` i upisuje `LEAVE_WORK`

### UI

- Tabbar hub: **Klijenti | Dokumenti | Podešavanja**
- Support banner: firma · lokacija · „Podrška · administrator platforme“ · Izađi iz rada
- Inter + Lucide; postojeće komponente; bez izmene klijentskog operativnog dizajna

### Testovi

- `organizations/tests/test_platform_admin_panel.py` (11) — 403 za owner/manager/staff, stats, create (+ CSRF), detail/members, last-owner zaštita, archive/reactivate, enter/leave audit, hub-clear LEAVE, documents

## Bezbednost (provera)

| Kontrola | Ishod |
|----------|--------|
| Hub samo `platform_admin` van impersonacije | DA (`_require_platform_hub`) |
| Owner/manager/staff → 403 na hub/detail/docs/POST | DA (testovi) |
| CSRF na create | DA |
| Ownership / last owner | DA (postojeći `members.py`) |
| Role choices bez `platform_admin` za klijentske forme | DA |
| Arhivirane lokacije — bez ulaska u rad | DA |
| Nema destruktivnog delete firme/HACCP istorije | DA |
| Work mode: `request.user` ostaje pravi admin | DA (nije `view_as` swap) |
| Audit ENTER/LEAVE actor = stvarni admin | DA (UI + testovi) |
| Ops evidencije: `recorded_by`/`actor` = `request.user` (admin u work mode) | DA |

## Dokumentacija (katalog)

- Pregled postojećeg `DocumentTemplate` kataloga (read-only)
- **Nije** urađeno (buduća etapa dokumentacije): document builder, editor obrazaca, per-org enablement, izmene istorijskih popunjenih obrazaca

## UI pregled (lokalno `:8002`)

- Hub `/klijenti/`: stats (aktivne/arhivirane/lokacije/korisnici/vlasnici/menadžeri/zaposleni), tabovi, lista firmi, „Novi klijent“
- Detail `/klijenti/<id>/`: status, korisnici po ulozi, objekti, Uđi u rad, archive
- Work mode `/danas/`: banner sa firmom, lokacijom, administratorskim kontekstom, izlazom
- Dokumenti: katalog šablona + napomena „samo pregled“
- `PlatformSupportEvent`: `enter_work`/`leave_work` sa `actor=admin`

## Test rezultati

Okruženje: `DJANGO_SECURE_SSL_REDIRECT=0`, `DJANGO_DEBUG=1` (inače HTTP TestClient dobija 301).

| Suite | Baseline | ADMIN-3 |
|-------|----------|---------|
| SQLite full | 812 / 0 FAIL / 36 skip · EXIT=0 | **823 / 0 FAIL / 36 skip · EXIT=0** |
| PostgreSQL full | 812 / 0 FAIL / 1 skip · EXIT=0 | **823 / 0 FAIL / 1 skip · EXIT=0** |
| PG concurrency inventar | 37/37 · EXIT=0 | **37/37 · EXIT=0** (~62 s) |
| `manage.py check` | OK | **EXIT=0** |
| `makemigrations --check --dry-run` | OK | **EXIT=0** |
| `migrate --check` | OK | **EXIT=0** (posle 0011) |

Ciljani: `organizations.tests.test_platform_admin_panel` → **11 OK** (SQLite + PostgreSQL).

## Preostali rizici

| Rizik | Ocena |
|-------|--------|
| Napušten work mode bez leave (zatvoren browser) — nema LEAVE dok se hub ne otvori | Nizak; ENTER ostaje u auditu |
| `view_as` i dalje menja `request.user` (odvojeno od work mode) | Srednji za impersonaciju; hub zabranjen tokom view_as |
| Django `/admin/` i dalje može menjati `User.role` | Samo staff; van company UI |
| Nema pretplata / billing / IoT / novih OB formi | Namerno van opsega |
| Per-org uključivanje dokumenata | Future docs etapa |

**ADMIN-3 status: COMPLETE.**
