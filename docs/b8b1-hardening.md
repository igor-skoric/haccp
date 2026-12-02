# B8B.1 — Tehničko ojačavanje nakon arhiviranja

## Migracije (lokalni SQLite)

- Baza: `D:\projects\hasap\db.sqlite3` (`haccp.settings`, isti default kao UI)
- Backup: `db.sqlite3.backup-b8b1-*`
- Primljeno: `ops.0022`, `0023`, `0024` (bez `--fake`)
- `organizations.0009` već bila primenjena
- Org broj sačuvan; `migrate --check` OK

## TemperatureReading

- `QuerySet.update` / `delete` / **`bulk_update`** blokiraju locked merenja
- Django `bulk_update` ne poziva `update()` — zato je poseban override
- Admin: nema delete permission za locked
- Direktan SQL nije pokriven

## TemperatureDutyObligation

- QuerySet `update` / `bulk_update` / `delete` + Model `save` / `delete`
- Prvo prihvatanje / izuzeće i dalje radi preko `filter(...__isnull=True).update(...)`
- `unsafe_hard_delete` samo za test/wipe

## Same-day reaktivacija

- `operations_effective_from` iz lifecycle payload
- `assert_organization_operational` / middleware / context banner do `effective_from`
- Uklanjanje `archived_at` ne otvara operativni rad prerano

## Scheduler watermark

- Reaktivacija **ne** postavlja `last_success_date = effective − 1`
- Catch-up PRE arhive ostaje
- Dani u archive gap-u se preskaču bez ensure/MISSED

## Wipe

- Flag podrazumevano off
- Zahteva: flag + (DEBUG|test) + SQLite + nije `HASAP_ENV=production`
- Komanda: slug + basename baze + eksplicitna potvrda
- Nema HTTP putanje do wipe
