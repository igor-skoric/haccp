# ADMIN-4 — Završni QA uloga, admin panela i tenant izolacije

**Datum:** 2026-12-01  
**Obim:** verifikacija + ciljane regresije. Bez novih poslovnih modula, IoT, naplate, document builder-a, deployment-a.  
**Baseline (ADMIN-3):** SQLite 823 / 0 FAIL / 36 skip · PG 823 / 0 FAIL / 1 skip · concurrency 37/37.

---

## 1. Permission matrica

| Sposobnost | platform_admin | owner | manager | staff |
|------------|----------------|-------|---------|-------|
| Operativni rad (zadaci, temp, alarmi, higijena, prijem…) | DA* | DA | DA | DA |
| Podešavanja / konfiguracija | DA* | DA | DA | NE |
| Verifikacija evidencija | DA* | DA | DA | NE |
| Upravljanje korisnicima | DA* | DA | DA† | NE |
| Sve lokacije firme | DA* | DA | DA | scoped |
| Arhiviranje firme/lokacije | DA | DA | DA | NE |
| Formalni vlasnik (assign/demote/remove) | DA‡ | DA‡ | **NE** | NE |
| Platform hub `/klijenti/` | DA | NE | NE | NE |
| Kreiranje klijenta | DA | NE | NE | NE |
| Dodeliti `platform_admin` / `is_superuser` iz UI | NE (van company UI) | NE | NE | NE |

\* uz izabrani tenant / work mode (`organization_id is None`)  
† bez promene formalnog OWNER  
‡ uz last-owner invarijantu  

**Paritet owner/manager:** isti `ROLE_CAPS` (`operate`, `configure`, `manage_users`). Razlika je samo formalno vlasništvo.

---

## 2. Tenant izolacija

Scenario: Firma A (2 lokacije) + Firma B (1 lokacija); owner/manager/staff A vs owner/staff B.

| Provera | Rezultat |
|---------|----------|
| Owner A → settings users remove/edit user B | **404** / bez mutacije |
| Owner A → settings location detail B | **403/404** |
| Staff A → switch/`?lokacija=` na B | **403** / ostaje na svojoj |
| Platform location URL sa pogrešnim `company_pk` | **404** |
| Manager create u drugoj firmi (servis) | **PermissionDenied** (postojeći) |
| Ops object-level izolacija (temp/higijena/alarmi/CA…) | Pokriveno postojećim ops suite-ovima |

Novi modul: `organizations/tests/test_admin4_final_qa.py`.

---

## 3. Ownership zaštita

| Napad | Ishod |
|-------|--------|
| Manager remove formal owner (POST) | Odbijeno; membership ostaje; `is_active` |
| Manager promote self/staff → OWNER (POST) | Odbijeno |
| Owner/manager POST `role=platform_admin` | Forma/servis odbija; korisnik se ne kreira |
| Last owner remove (platform hub) | Blokirano (ADMIN-3) |
| `is_staff=True` na owner nalogu → hub | **403** (ne otključava platformu) |

---

## 4. Platform admin workflow

E2E (test + UI): create client + owner → add manager/staff → add location → enter work → leave → archive/reactivate.  
Owner/manager/staff → hub **403**.  
CSRF na create bez tokena → **403**.

---

## 5. Support work mode i audit

| Stavka | Ishod |
|--------|--------|
| ENTER/LEAVE `PlatformSupportEvent` actor=admin | DA |
| Hub clear → LEAVE + čisti `platform_org_id` | DA (ADMIN-4 usklađivanje) |
| Temp merenje u work mode → `recorded_by=admin` | DA |
| Enter na arhiviranu lokaciju | Blokirano; bez ENTER |
| **view_as** mutacije → actor = target (owner/staff) | Dokumentovano (vidi rizike) |
| Logout / napuštena sesija bez LEAVE | Soft gap |

**Minimalne preporuke (ne urađeno u ADMIN-4):**  
1. `view_as` read-only ili beleženje `impersonator` na write putanjama.  
2. LEAVE na logout.  
3. Zabraniti stacking `view_as` + work mode.

---

## 6. UI pregled (`:8002`)

| Uloga | Pregled |
|-------|---------|
| platform_admin | Hub stats/klijenti/dokumenti; detail; support banner |
| owner | Danas, podešavanja, korisnici, temp, alerti, zadaci; hub 403 |
| manager | Isti operativni/settings pristup; location switcher (sve lokacije); hub 403 |
| staff | Danas/temp/alerti/obrasci; korisnici 403; konfiguracija 403; hub 403 |

Mobile + desktop (1280×800): postojeći layout; bez redizajna.

---

## 7. Bezbednosna provera

| Kontrola | Status |
|----------|--------|
| Auth + CSRF | OK |
| Autorizacija po ulozi | OK |
| Session tenant + work mode | OK |
| Deaktivirani login | OK (`authenticate` → None) |
| view_as na inactive | OK (**ADMIN-4:** `can_view_as` zahteva `is_active`) |
| Password set via edit | OK; cross-tenant 404 |
| Arhiva / bez destruktivnog delete | OK (B8B) |
| Django `is_staff` ≠ platform hub | OK |

---

## 8. Izmene u ADMIN-4 (minimalne)

| Fajl | Zašto |
|------|--------|
| `organizations/tests/test_admin4_final_qa.py` | 15 regresija |
| `organizations/views.py` | hub leave čisti `platform_org_id`; remove_member → 404 cross-company |
| `accounts/impersonation.py` | `can_view_as` odbija inactive |
| `organizations/tests/test_platform_admin_panel.py` | assert `platform_org_id` clear |

---

## 9. Test rezultati

| Suite | Baseline | ADMIN-4 |
|-------|----------|---------|
| SQLite full | 823 / 0 FAIL / 36 skip | **838 / 0 FAIL / 36 skip · EXIT=0** (+15) |
| PostgreSQL full | 823 / 0 FAIL / 1 skip | **838 / 0 FAIL / 1 skip · EXIT=0** |
| PG concurrency | 37/37 | **37/37 · EXIT=0** (~57 s) |
| `manage.py check` | EXIT=0 | **EXIT=0** |
| `migrate --check` | EXIT=0 | **EXIT=0** |
| `makemigrations --check --dry-run` | EXIT=0 | **EXIT=0** |

Ciljani: `organizations.tests.test_admin4_final_qa` → **15 OK**.

---

## 10. Hard blockeri vs unapređenja

### Hard blockeri za multi-tenant produkciju
**Nema** — permission matrica, HTTP tenant izolacija na kritičnim putanjama, ownership, hub gates i work-mode atribucija su potvrđeni.

### Unapređenja koja mogu sačekati
| Stavka | Prioritet |
|--------|-----------|
| `view_as` lažno pripisuje mutacije target-u | Visok UX/audit; koristiti **work mode** za podršku |
| LEAVE na logout / orphan ENTER | Nizak |
| Per-org document enablement / builder | Van opsega |
| Pretplate / IoT | Van opsega |
| Django `/admin/` i dalje može menjati role | Samo `is_staff` nalozi |

---

## 11. Ocena spremnosti za deployment

**CONDITIONAL READY** za deploy trenutne verzije na produkcioni server sa više klijenata, uz:

1. Work mode kao podržani put podrške (ne `view_as` za upise).  
2. Suite-ovi zeleni (gore).  
3. Operativni checklist van koda: backup, HTTPS, env secrets, scheduler cron, monitoring (ADMIN-1 deployment deo).

**ADMIN-4 status: COMPLETE.**
