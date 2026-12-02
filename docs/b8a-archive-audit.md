# B8A — Audit destruktivnih putanja i predlog arhiviranja

**Status:** samo analiza. B8B nije implementiran.  
**Datum:** 2026-11-26  
**Baseline:** 594 SQLite testa — 6 FAIL + 1 ERROR + 12 skip.

## Arhitektura (postojeće)

| Pojam | Model | Napomena |
|-------|--------|----------|
| Firma | `organizations.Company` | Klijent platforme |
| Objekat / lokacija | `organizations.Organization` | Operativni HACCP tenant; FK `company` **PROTECT** |
| Prostorija | `Room` | CASCADE sa Organization; ColdSpot→Room **PROTECT** |
| Merna pozicija | `ColdSpot` | Soft `is_active`; hard delete samo preko wipe/admin |

**Organization danas nema** `archived_at` / `is_active` / status arhive.

---

## A. Putanje trajnog brisanja

### A1. Kritično — org-wide wipe (produkciono dostupno)

| Ulaz | Dozvola | DEBUG? | Efekat |
|------|---------|--------|--------|
| `platform_client_detail` `action=delete_client` | platform_admin | **Ne** | `delete_company` → wipe svih lokacija + brisanje korisnika |
| `platform_location_detail` `action=delete_location` | platform_admin | **Ne** | `delete_location` → wipe |
| `settings_location_detail` `action=delete_location` | owner / `can_add_location` | **Ne** | **isti wipe** ako firma ima ≥2 lokacije |

Kod: `organizations/clients.py` (`_wipe_location_data`, `delete_location`, `delete_company`).  
UI: `templates/organizations/platform_location_detail.html`, `platform_client_detail.html`.

**Nema** izolacije na test/dev okruženje.

### A2. `_wipe_location_data` redosled (tvrdo briše)

1. CorrectiveAction  
2. AlarmObservation  
3. AlarmEpisode  
4. TemperatureDutyObligation *(pre readings zbog PROTECT)*  
5. TemperatureReading  
6. ColdSpotThresholdAudit  
7. ColdSpot  
8. TaskMissedEvent / TaskMissedHandling  
9. TaskOccurrence  
10. GoodsReceipt  
11. HygieneCheck  
12. OrganizationTask  

Zatim `Organization.delete()` CASCADE-uje Room, Settings, Membership, documents, InspectionRecord, OrganizationTaskSyncState, …

**Rizik redosleda:** GoodsReceipt → TaskOccurrence je **PROTECT**; wipe briše occurrences *pre* receipts → potencijalni `ProtectedError` ako postoji vezan prijem (nije pokriveno postojećim wipe testom).

### A3. Ostale hard-delete putanje

| Putanja | Šta briše | Zaštita |
|---------|-----------|---------|
| `delete_room` | Room bez ColdSpot-ova | Blokira ako postoji bilo koji ColdSpot |
| `discard_open_goods_receipt` | Prazan OPEN prijem | Sa stavkama → cancel, ne delete |
| `delete_goods_receipt_line` | Stavka OPEN prijema | Operativno |
| Documents `action=delete` | Opšti dokument + fajl | `can_operate`; istorija inspekcija nije u wipe listi ali pada CASCADE-om |
| Django admin | Većina HACCP modela | Staff delete perm; CA `Model.delete` blokira single, **bulk zaobilazi** |
| `deactivate_company_member` | Soft (is_active=False) | Ne briše HACCP |
| ColdSpot UI hard delete | **Ne postoji** | Soft samo preko `set_cold_spot_active` (nije u UI) |

### A4. CASCADE vs PROTECT (Organization → deca)

Sva operativna HACCP deca: **CASCADE** na Organization.  
PROTECT postoji *između* evidencija (reading→spot, obligation→reading, CA→episode, …) — zato wipe postoji: da „razveže“ PROTECT pre brisanja lokacije.

---

## B. Tabela gubitka podataka

| Operacija | TemperatureReading | t1 dokaz / Obligation | AlarmEpisode | OB-01 | OB-11 Hygiene | OB-15 Receiving | TaskOccurrence | Dokumenti |
|-----------|--------------------|-----------------------|--------------|-------|---------------|-----------------|----------------|-----------|
| `delete_location` / wipe | **OBRISANO** | **OBRISANO** | **OBRISANO** | **OBRISANO** | **OBRISANO** | **OBRISANO** | **OBRISANO** | CASCADE |
| `delete_company` | sve lokacije | isto | isto | isto | isto | isto | isto | isto |
| `delete_room` (sa spotovima) | — | — | — | — | — | — | — | blokirano |
| ColdSpot `is_active=False` | ostaje | dnevna obaveza ostaje (B6) | ostaje | — | — | — | — | — |
| Admin delete Reading (locked) | moguće | PROTECT može spriječiti ako FK ostane | — | — | — | — | — | — |
| `QuerySet.update` na locked reading | **menja vrednost** (B6.5) | snapshot na obligation ostaje | — | — | — | — | — | — |
| CA admin bulk delete | — | — | — | **OBRISANO** (zaobilazi Model.delete) | — | — | — | — |

---

## C. Predlog arhitekture arhiviranja (B8B)

### C1. Model (minimalno)

Na `Organization` (objekat/lokacija):

- `archived_at` (DateTimeField, null)
- `archived_by` (FK User PROTECT, null)
- `archive_reason` (TextField)
- opciono `reactivated_at` / audit događaji u novom `OrganizationLifecycleEvent`

**Ne** uvoditi generički soft-delete za sve modele.

Firma (`Company`) ostaje; arhivira se lokacija. Ako treba arhiva cele firme → arhivirati sve lokacije (posebna odluka).

### C2. Semantika

| Stanje | Operativni rad | Scheduler | Istorija |
|--------|----------------|-----------|----------|
| Aktivan (`archived_at is null`) | da | da | da |
| Arhiviran | ne (read-only) | **ne** nove obaveze | da, read-only |

Arhiviranje ≠ deaktivacija ColdSpot-a.

### C3. UI

Tabovi: **Aktivni** | **Arhivirani**  
Aktivan: Uđi / Izmeni / **Arhiviraj** (ne Obriši)  
Arhiviran: datum, razlog, Pregled istorije, Ponovo aktiviraj  

Ukloniti `delete_location` / `delete_client` iz redovnog toka gde postoji HACCP istorija.

---

## D. Otvoreni slučajevi pri arhiviranju

**Predlog (za odobrenje pre B8B):**

1. **Pre arhiviranja** prikaži checklistu:
   - OPEN TaskOccurrence (uključujući t1)
   - aktivni AlarmEpisode (`recovered_at is null`)
   - OB-01 status ∈ {DRAFT, OPEN, EXECUTED}
   - OPEN GoodsReceipt
   - OPEN HygieneCheck
2. **Blokiraj** arhiviranje dok korisnik ne potvrdi da je video listu (`confirm_open_items=yes`).
3. **Ne** auto-DONE, **ne** auto-recover AlarmEpisode, **ne** auto-verify OB-01.
4. OPEN zadaci: predlog — ostaju OPEN u arhivi (vidljivi u read-only istoriji) **ili** `CANCELLED` + `NOT_APPLICABLE` + marker `archived_location` **samo nakon eksplicitne potvrde** (poslovno pitanje J1).
5. Aktivni alarme/OB-01: **ne zatvarati automatski**; ostaju otvoreni u arhivi dok se ne dovrše kontrolisanim workflow-om (J2).

---

## E. Ponovno aktiviranje

1. Isti `Organization.pk`, isti podaci.
2. `archived_at` → null; audit event `reactivated`.
3. `OrganizationTaskActivation`: zatvoriti span na dan arhiviranja (ako nije); otvoriti novi span na dan reaktivacije — **bez** MISSED za arhivirani interval.
4. `tasks_started_on` **ne dirati**.
5. Scheduler watermark: postaviti `last_success_date` na dan pre reaktivacije ili na `reactivated_on - 1` da catch-up ne izmisli arhivirani period.
6. Zaključani t1 dokazi nepromenjeni.

---

## F. Scheduler (B7) izmene za B8B

- `_eligible_organizations()`: isključi `archived_at__isnull=False`
- `ensure_occurrences` / request-driven: ako je org arhiviran → no-op (ili samo read)
- `load_task_board` / `temperature_duty_progress`: na arhiviranom — `ensure=False`, `accept=False`
- Race: arhiviranje u transakciji sa `select_for_update` na Organization; sync proverava `archived_at` posle lock-a
- Ne kreirati MISSED za dane ≥ `archived_at.date()`

---

## G. Zaštita zaključanih dokaza (B8B predlog)

| Sloj | Mere |
|------|------|
| Servis | Zabraniti mutacije locked reading-a u svim ops servisima |
| Admin | `has_delete_permission=False` za locked reading / obligation evidence polja; onemogućiti bulk delete CA/events |
| QuerySet | Opciono: custom Manager koji odbija `.update()` na PK-ovima koji su `satisfied_reading`; ili DB trigger / CHECK (PostgreSQL) |
| Wipe | Ukloniti iz redovnog UI; development-only komanda sa `HASAP_ALLOW_DESTRUCTIVE_WIPE=1` + potvrda stringa |

**Ne tvrditi** da `TemperatureReading.save` sam garantuje neizmenjivost.

---

## H. Migracije (plan za B8B)

1. `Organization`: `archived_at`, `archived_by`, `archive_reason` (+ index)
2. Opciono: `OrganizationLifecycleEvent`
3. Opciono: proširenje `ColdSpotThresholdAudit` ili novi `ColdSpotConfigAudit` (is_active, monitoring, room, label) — **može zasebna etapa** ako B8B preraste
4. Data migration: nema backfill-a arhive
5. **Ne** menjati postojeće PROTECT → CASCADE

---

## I. Testovi (B8A)

Fajl: `ops/tests/test_b8a_archive_audit.py`

| Test | Ishod | Tip |
|------|-------|-----|
| `risk_owner_location_delete_must_not_wipe_haccp_history` | **FAIL** (namerno) | owner wipe iz settings |
| `risk_platform_delete_client_must_not_wipe_without_archive` | **FAIL** (namerno) | platform delete_client |
| `risk_wipe_helper_destroys_locked_t1_evidence` | **FAIL** (namerno) | `_wipe_location_data` |
| `risk_queryset_update_bypasses_locked_reading_save` | **FAIL** (namerno) | B6.5 bypass |
| `risk_corrective_action_bulk_delete_bypasses_model_guard` | **FAIL** (namerno) | CA QuerySet.delete |
| `room_delete_blocked_while_spots_exist` | PASS | potvrđena zaštita |
| `organization_has_no_archive_fields_yet` | PASS | dokumentuje jaz |

B7 / B5 lock suite: bez regresije.  
PostgreSQL: nije pokrenut.  
Poslovna logika / modeli / migracije: **nisu menjani** u B8A.

---

## J. Otvorena poslovna pitanja (blokiraju delove B8B)

| # | Pitanje | Predlog |
|---|---------|---------|
| J1 | OPEN zadaci pri arhiviranju: ostaju OPEN ili CANCELLED N/A? | Checklist + eksplicitna potvrda; default ostavi OPEN u arhivi |
| J2 | Aktivni AlarmEpisode / OB-01: blokirati arhivu ili dozvoliti sa upozorenjem? | Dozvoliti uz obaveznu potvrdu; ne auto-zatvarati |
| J3 | Brisanje cele firme (`delete_company`): zameniti arhivom svih lokacija? | Da — wipe van redovnog toka |
| J4 | Owner `settings` wipe (≥2 lokacije): zadržati? | Ne — samo Arhiviraj |
| J5 | Retention / GDPR trajno brisanje? | Zaseban admin proces kasnije; ne u B8B |
| J6 | ColdSpot config audit sada ili zasebno? | Minimalni audit u B8B ili B8C |
| J7 | GoodsReceipt wipe redosled ProtectedError? | Popraviti redosled samo u izolovanom dev wipe-u |

---

## Development wipe (B8B)

```
HASAP_ALLOW_DESTRUCTIVE_WIPE=1
HASAP_WIPE_CONFIRM=<exact org slug>
python manage.py wipe_location_data --org SLUG --i-understand-permanent
```

Bez ovih env → komanda odbija. UI wipe uklonjen.
