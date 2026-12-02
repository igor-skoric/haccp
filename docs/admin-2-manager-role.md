# ADMIN-2 — Manager uloga

**Datum:** 2026-12-01  
**Obim:** dodavanje `manager` uloge i usklađivanje permission sistema. Bez novog admin panela, bez deployment-a, bez IoT/dokumentacije.

**Referenca:** `docs/admin-and-deployment-analysis.md`

---

## 1. Permission matrica

| Sposobnost | platform_admin | owner | manager | staff |
|------------|----------------|-------|---------|-------|
| Operativni rad (`can_operate`) | DA* | DA | DA | DA |
| Podešavanje / verifikacija (`can_configure`) | DA* | DA | DA | NE |
| Upravljanje korisnicima / lokacijama | DA* | DA | DA | NE |
| Sve lokacije firme | — | DA | DA | opciono scoped |
| Dodeliti / promeniti formalnog vlasnika | DA | DA | **NE** | NE |
| Ukloniti / deaktivirati formalnog vlasnika | DA† | DA† | **NE** | NE |
| Dodeliti `platform_admin` | (van company UI) | NE | NE | NE |
| Druga kompanija | DA* | NE | NE | NE |

\* uz izabrani tenant / work mode  
† uz last-owner invarijantu

**Hub:** `ROLE_CAPS` u `organizations/roles.py` — manager ima iste cap-ove kao owner (`operate`, `configure`, `manage_users`). Formalno vlasništvo ostaje `Membership.Role.OWNER`.

---

## 2. Izmenjeni fajlovi

| Fajl | Uloga |
|------|--------|
| `accounts/models.py` | `User.Role.MANAGER` |
| `accounts/permissions.py` | legacy operate/configure uključuju manager |
| `accounts/views.py` | labele Menadžer / Vlasnik / Podešavanje |
| `accounts/migrations/0004_user_manager_role.py` | AlterField choices (nedestruktivno) |
| `organizations/models.py` | `Membership.Role.MANAGER` |
| `organizations/roles.py` | ROLE_CAPS + COMPANY_WIDE_ROLES + mapping |
| `organizations/access.py` | default membership + legacy can_add_location |
| `organizations/members.py` | ownership guardrail-i; list sort |
| `organizations/forms.py` | company-wide za manager; role choices po actoru |
| `organizations/views.py` | actor u formama korisnika |
| `organizations/migrations/0010_membership_manager_role.py` | AlterField choices |
| `ops/forms.py` | assignee queryset uključuje manager |
| `organizations/tests/test_manager_role.py` | **novo** |
| `organizations/tests/test_users_admin.py` | caps assert za manager |
| `docs/admin-2-manager-role.md` | ovaj izveštaj |

---

## 3. Migracije

- `accounts.0004_user_manager_role` — samo proširenje choices; postojeći owner/staff **nepromenjeni**.  
- `organizations.0010_membership_manager_role` — isto.  
- Bez data migracije; bez automatske promene vlasništva.

---

## 4. Ownership zaštita (backend)

- `can_assign_owner_role` — samo formalni owner ili platform_admin.  
- `create_company_user` / `update_company_user` — manager ne može promote/demote owner.  
- `deactivate_company_member` — manager ne može ukloniti formalnog vlasnika.  
- Company role choices **ne** nude `platform_admin`.  
- UI: manager-ov add form ne nudi `owner`; edit postojećeg owner-a zaključava role na Vlasnik.

---

## 5. Test rezultati

| Suite | Baseline | Posle ADMIN-2 |
|-------|----------|---------------|
| SQLite full | 799 / 0 FAIL · EXIT=0 | **812 / 0 FAIL / 36 skip · EXIT=0** (+13 manager) |
| PostgreSQL full | 799 / 0 FAIL · EXIT=0 | **812 / 0 FAIL / 1 skip · EXIT=0** (destroy OK) |
| PG concurrency | 37/37 | **37/37 · EXIT=0** |
| `manage.py check` | OK | **EXIT=0** |
| `makemigrations --check --dry-run` | OK | **EXIT=0** |
| `migrate --check` | OK | **EXIT=0** (posle apply 0004/0010) |

Novi test modul: `organizations.tests.test_manager_role` (13 testova) — paritet, ownership, lokacije, UI, OB-15 verify, temp config, tenant izolacija, POST odbijanje promote-a.

---

## 6. Preostali rizici

| Rizik | Ocena |
|-------|--------|
| Copy „vlasnik“ u starijim template napomenama (npr. nova lokacija) | Nizak UX; nije permission rupa |
| Manager može menjati profilna polja formalnog vlasnika (ime/email), ne ulogu | Namerno; ownership ostaje |
| Django `/admin/` i dalje može menjati `User.role` | Samo platform staff; van company UI |
| ADMIN-3 panel još nije | Očekivano |

**ADMIN-2 status: COMPLETE.**
