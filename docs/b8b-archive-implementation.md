# B8B — Arhiviranje objekata i zaštita HACCP istorije

## Sažetak

Hard-wipe lokacija/firmi uklonjen je iz redovnog toka. Umesto toga: arhiviranje
sa očuvanom HACCP istorijom, read-only pregled i reaktivacija istog Organization ID.

## Modeli i migracije

- `organizations/migrations/0009_b8b_organization_archive.py`
- `Organization` / `Company`: `archived_at`, `archived_by`, `archive_reason`
- `OrganizationLifecycleEvent` (append-only): archived / reactivated / company_*

## Centralni servisi

`organizations/archiving.py`

- `organization_archive_preflight` — aktivni alarmi, recovered bez reakcije, otvoreni OB-01 / OB-15 / OB-11, dospeli OPEN zadaci
- `archive_organization` / `archive_company` / `reactivate_organization`
- Isti dan arhiviranje+reaktivacija → operativni period od narednog lokalnog dana
- Watermark `OrganizationTaskSyncState.last_success_date = effective - 1 dan`

## Otvoreni zadaci

- DONE / MISSED / CANCELLED ostaju
- Nedospeli OPEN → CANCELLED + NOT_APPLICABLE + note `archived_location`
- Dospeli OPEN → blokada arhiviranja (ensure_occurrences prvo zatvara istekle periode)

## Wipe / delete

- `delete_location` / `delete_company` → `ValidationError`
- Stari POST `delete_*` → poruka, bez arhiviranja i bez brisanja
- `_wipe_location_data` zahteva `HASAP_ALLOW_DESTRUCTIVE_WIPE=1`
- Komanda: `destructive_wipe_location` (+ slug potvrda)

## Read-only

- Banner: „Arhivirani objekat — pregled istorije“
- `ArchiveReadOnlyMiddleware` blokira operativne POST
- `ensure_*` / scheduler / `ensure_cold_spots` ne kreiraju nove obaveze
- `assert_organization_operational` u `record_temperature` / `complete_task`

## Zaključani dokazi

- `TemperatureReadingQuerySet.update/delete` blokira locked rows
- `CorrectiveActionQuerySet.delete` blokiran
- Admin: bez delete/bulk delete za CA; locked reading readonly

## Poznati jaz (nije B8B)

Aktivni alarm kad je uređaj fizički uklonjen i ne može legitimno recovered → arhiviranje ostaje blokirano; nema lažnog recovery merenja. ColdSpot config audit → B8C. GDPR wipe → zaseban admin proces.
