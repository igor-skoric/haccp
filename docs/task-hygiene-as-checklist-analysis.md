# Higijenski zadaci kao obični checklist zadaci (revizija H3)

Datum: 2026-11-28  
Status: **ANALIZA — bez izmene koda**  
Superseduje predlog iz `task-engine-unification-analysis.md` da t2w/t2m koriste `HygieneCheck`/`HygieneLine` kao dokaz.

Poslovno pravilo: **zadaci ≠ dokumentacija**.  
Čišćenje = checklist zadatak. OB-11 = zasebna evidencija.

---

## 1. Šta već imamo implementirano

Na `/podesavanja/zadaci/` vlasnik već može za **custom** zadatak:

| Zahtev | Status |
|---|---|
| Kreirati zadatak | Da |
| Naziv | Da |
| Dodati / menjati / ukloniti stavke | Da (`TaskDefinitionChecklistItem`) |
| Učestalost D/W/M | Da |
| Dan u nedelji (nedeljni) | Da (`weekday` 0–6) |
| Dan u mesecu (mesečni) | Da (`monthday` 1–28) |
| Vreme | Da (`due_time`) |
| Aktivirati / deaktivirati | Da |

Izvršenje već postoji:

- snapshot stavki → `TaskOccurrenceCheckItem` (pri prvom otvaranju pojave);
- draft napredak + complete na `/zadaci/<pk>/`;
- complete zabranjen dok sve stavke nisu označene **ako checklist postoji**;
- reopen u aktivnom periodu;
- isti scheduler / MISSED / activation windows kao katalog.

**t2 (dnevni) + OB-11:** ostaje RECORD + `HygieneCheck`/`HygieneLine` + H2. To je obaveza **dokumentacije**, ne „običan“ checklist čišćenja.

**t2w / t2m:** sistemski RECORD, jedan-klik `complete_hygiene_periodic`, **bez** `TaskOccurrenceCheckItem`. Metadata `hygiene_line_code` / `document=OB-11` ne stvara dokaz.

---

## 2. Šta konkretno nedostaje u custom task sistemu

Za cilj „Nedeljna higijena sa 5 stavki“ custom je **skoro dovoljan**. Rupice:

1. **Prazna checklista dozvoljava jedan-klik** — ako nema stavki i napomena nije obavezna, ide modal → `complete_task` bez dokaza stavki. Za obavezne higijenske liste treba pravilo: checklist ne sme biti prazna (ili complete mora zahtevati ≥1 stavku).
2. **Sistemski t2w/t2m nisu na ovom putu** — `kind=record`, nema checklist item-a, poseban POST endpoint.
3. **Katalog se ne uređuje kao custom** — vlasnik na t2w/t2m menja samo enable + weekday/monthday/due_time, ne naziv/stavke (osim ako ih prebacimo na custom ili proširimo settings).
4. **Archive / `assert_organization_operational`** na custom complete/reopen nije eksplicitno kao kod H2 (manji operativni gap).
5. **Nema odvojenog polja „kad se zadatak pojavi“** — vidi §3.
6. UI label „Vreme izvršenja“ = `due_time` (rok), ne poseban start prikaza.

Nije potrebno: novi Hygiene* modeli, pass/fail, OB-01, poseban scheduler, obavezna veza sa OB-11.

---

## 3. Dan i vreme — pojavljivanje vs rok

Scheduler **jeste** podržava izbor dana u nedelji i mesecu, ali to **nije** dan prvog pojavljivanja na tabli.

| Cadence | Period na tabli (`current`) | Šta rade `weekday` / `monthday` / `due_time` |
|---|---|---|
| Daily | Taj kalendarski dan | `due_at` = dan + `due_time` (ili EOD) |
| Weekly | **Ceo** pon–ned | `weekday` + `due_time` → **rok** unutar te nedelje |
| Monthly | **Ceo** mesec 1…poslednji | `monthday` + `due_time` → **rok** unutar tog meseca |

Primer „petak 15:00“: pojava nastaje za nedelju (vidljiva od ponedeljka); **kasni** posle petka 15:00; MISSED tek posle nedelje (`period_end`).

**Zaključak:** biramo dan/vreme **roka**, ne zaseban „appear_on“. Ako treba da se zadatak vidi tek u petak, to danas **ne postoji** kao polje — bila bi nova semantika (van minimalnog obima, osim ako se eksplicitno zatraži).

---

## 4. Kako rešiti postojeće t2 / t2w / t2m

### t2 — dokumentacija OB-11

- Ostaje sistemski RECORD `hygiene`.
- Zatvaranje samo preko `HygieneCheck` (H2 netaknut).
- NP/MP checkbox na dnevnom OB-11 **nije** izvršenje t2w/t2m (i dalje razdvojiti u UX kasnije).
- Ne pretvarati t2 u custom checklist čišćenja.

### t2w / t2m — obični checklist zadaci

Cilj: isti mehanizam kao custom (`TaskDefinitionChecklistItem` → `TaskOccurrenceCheckItem`), bez `HygieneCheck`.

**Preporučeni pravac (bez paralelnog sistema):**

1. Prevesti katalog t2w/t2m na **CONFIRM + obavezna checklista** (platform podrazumevane stavke; vlasnik kasnije može menjati ako proširimo settings, ili koristi override kroz disable + custom — dogovoriti u implementaciji).
2. Ukloniti one-click `hygiene_periodic_done` / `complete_hygiene_periodic` kao put bez stavki.
3. Board vodi na postojeći `task_detail` checklist workflow.
4. Skinuti runtime zavisnost zatvaranja od `record_key=hygiene` / OB-11.
5. Istorijske DONE/MISSED **ne dirati**; OPEN pojave dobijaju snapshot stavki pri prvom otvaranju (kao custom).
6. Ne kreirati paralelne custom kopije dok je katalog t2w/t2m još enabled — izbegava duple obaveze.

**Alternativa:** isključiti t2w/t2m u katalogu i ostaviti vlasniku da napravi custom „Nedeljna higijena“. Jednostavnije kodno, ali gubi podrazumevane HACCP obaveze za nove objekte — lošije za usklađenost osim ako seed-ujemo iste custom šablone pri dodeli.

### Periodic audit FAIL

Test `test_periodic_completion_should_require_linked_evidence` očekuje: POST one-click **ne** sme da zatvori t2w bez dokaza.

Po novom pravilu dokaz = **izvršene checklist stavke na pojavi**, ne OB-11.

Ispravka: ukloniti bypass; complete samo kada su sve stavke done. Test ostaje zelen po istom ishodu (ostaje OPEN), uz ažuriran docstring („checklist evidence“, ne „OB-11 linija“). **Ne brisati test.**

---

## 5. Minimalne izmene (predlog, još ne kod)

| # | Izmena | Zašto |
|---|---|---|
| 1 | t2w/t2m → CONFIRM + seed `TaskDefinitionChecklistItem` | Isti workflow kao custom |
| 2 | Ukloniti / preusmeriti one-click periodic complete | Evidence gate |
| 3 | Board: t2w/t2m → detail checklist (kao custom sa stavkama) | UX bez „Označi urađeno“ |
| 4 | Complete zahteva nepraznu listu + sve stavke | Sprečava prazan dokaz |
| 5 | Migracija: backfill checklist na definicije; **ne** statuse occurrence | Bezbedan prelaz |
| 6 | Ažurirati periodic complete / audit testove | Specifikacija novog dokaza |
| 7 | (Opciono) dozvoliti edit stavki t2w/t2m u settings | Owner konfiguracija |
| 8 | **Ne dirati** HygieneCheck/H2/t2/OB-11 obrasce | Dokumentacija zasebno |

Van obima: appear-only-on-due-day, room, pass/fail, OB-01, novi moduli.

---

## 6. Bezbedan prelazak

1. **Migracija definicija** t2w/t2m: kind CONFIRM, checklist seed, očistiti `record_key`/`hygiene_line_code` za zatvaranje (ili ih ostaviti prazne); historical occurrence redovi ostaju.  
2. **Ne resetovati** DONE/MISSED; ne brisati pojave.  
3. **OPEN** t2w/t2m: pri prvom otvaranju `ensure_custom_checklist` (isti servis); dok nema stavki ili nisu sve done — ne DONE.  
4. **Legacy DONE** bez `check_items`: ostaju DONE; UI oznaka „ranije bez checkliste“ po želji; bez izmišljenog backfill-a stavki.  
5. **Jedna obaveza po periodu:** ne seedovati dodatni custom paralelno sa aktivnim t2w/t2m.  
6. **t2 / OB-11 / H2:** netaknuti.  
7. **Audit test:** zadržati; expected = OPEN bez kompletirane checkliste.  
8. Tek posle odobrenja — implementacija umesto starog H3 (HygieneCheck za t2w/t2m).

---

## Zaključak

Za nedeljnu/mesečnu higijenu **već imamo ~90% rešenja** u custom Task Engine-u. Nedostaje uglavnom: prebaciti t2w/t2m sa one-click RECORD na isti checklist CONFIRM tok, zabraniti complete bez stavki, i jasno ostaviti OB-11 kao dokumentacionu obavezu (t2).

**Čeka se odobrenje pre izmene koda.**
