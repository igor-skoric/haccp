# P1 — Analiza i audit prijema sirovina (OB-15)

**Datum:** 2026-12-01  
**Obim:** samo analiza. Bez izmene koda, modela, migracija, podataka ili Task Engine-a.  
**Baseline (posle A3):** SQLite 783 / 0 FAIL / 34 skip · PostgreSQL 783 / 0 FAIL / 1 skip · PG concurrency 35/35.  
**Napomena o PG:** pun suite može vratiti EXIT≠0 isključivo zbog `destroy_test_db` (zaostale sesije) iako su testovi OK — to nije FAIL suite-a.

---

## A. Trenutno stanje

### Inventar implementacije

| Sloj | Šta postoji |
|------|-------------|
| Modeli | `GoodsReceipt`, `GoodsReceiptLine` (`ops/models.py`); FK na `TaskOccurrence`; OB-01 `CorrectiveAction.goods_receipt` + `SourceType.GOODS_RECEIPT` |
| Migracije | `0006` create · `0008` cancel · `0010` LOT · `0014` OB-01 veza |
| Servis | `ops/receiving.py` — create, add/update/delete line, complete, cancel/discard, verify, `active_receiving_task` |
| Forme | `GoodsReceiptLineForm`, `ReceivingVerifyForm`, `ReceivingCancelForm` |
| URL / view | `/prijem/`, `/prijem/novi/`, `/prijem/otvoreni/`, `/prijem/<pk>/` |
| Template | lista, detalj, session modal (više proizvoda), line modal, kartica na Zadacima |
| Katalog | `t3` · `document_code=OB-15` · `record_key=receiving` · `cadence=event` |
| Dokument biblioteka | `documents/library/catalog.json` — papirni OB-15 |
| Admin | **nije** registrovan za GoodsReceipt / Line |
| IoT | **nema** — prijem je 100% ručni unos |

### Papirni OB-15 (iz kataloga) vs digital

Papirne kolone: **Datum · Sirovina · Proizvođač · Količina · Vizuelna kontrola · Bezbednost proizvoda · Potpis · Napomena** + verifikacija (datum, ime, funkcija, potpis).

| Stavka | Digital | Napomena |
|--------|---------|----------|
| Datum prijema | `received_on` | samo datum (nema vreme) |
| Sirovina | `raw_material` | obavezno pri čuvanju stavke |
| Proizvođač | `manufacturer` | nije isto što „dobavljač“ |
| Količina | `quantity` | slobodan tekst |
| Vizuelna / bezbednost | `ok` / `not_ok` | |
| Napomena | `note` | opciono |
| Potpis | korisnički FK (created/completed) | |
| Verifikacija | polja + forma | `can_configure`, ≠ completer |
| **LOT** | `lot_number` | **dopuna** u odnosu na papir |
| Dobavljač | **nema** | |
| Broj pratećeg dokumenta | **nema** | |
| Rok upotrebe | **nema** | |
| Temperatura proizvoda | **nema** | |
| Stanje ambalaže | **nema** | posebno polje; može u napomenu / vizuelnu |

**Zaključak:** digitalni OB-15 prati papirni obrazac + LOT. Polja iz šireg „prijem robe“ checklist-a (dobavljač, dokument, rok, temp, ambalaža) **nisu** u papirnom OB-15 i **nisu** u modelu — to nije regresija papira, već potencijalni poslovni gap ako objekti očekuju više od obrasca.

---

## B. Kompletan workflow prijema

```
Novi prijem (POST)
  → GoodsReceipt OPEN + TaskOccurrence OPEN (isti dan, event)
  → Session modal / detalj: dodaj stavke jednu po jednu
  → Gotovo (session) → DONE + occurrence DONE + result passed|failed
       → (opciono) Verifikacija na detalju
  → Kasnije / otkaži:
       prazan → hard delete + occurrence CANCELLED
       sa stavkama → CANCELLED (istorija) + occurrence CANCELLED
```

| Korak | Implementirano | Gde |
|-------|----------------|-----|
| Kreiranje | DA | `create_goods_receipt` · Zadaci / lista |
| Dobavljač | NE | — |
| Datum / vreme | delimično | samo `received_on` |
| Broj dokumenta | NE | — |
| Proizvodi / količine / LOT | DA | linije |
| Rok upotrebe | NE | — |
| Temperatura proizvoda | NE | — |
| Stanje ambalaže | NE (posebno) | može u vizuelnu / napomenu |
| Kontrolne stavke | DA | vizuelna + bezbednost |
| Napomene | DA | po stavci |
| Prihvatanje / odbijanje | DA | po stavci `ok`/`not_ok` |
| Delimično prihvatanje | delimično | mešovite stavke; ishod prijema = **FAILED** ako bilo koja nije ok |
| Završavanje | DA | **samo session „Gotovo“** (detalj **nema** complete) |
| Verifikacija | DA | detalj, owner/configure |
| Otkazivanje | DA | discard/cancel |
| Ponovno otvaranje | NE (namerno) | zaključano |
| Istorija | DA | tab Istorija |

**Izvršenje vs rezultat**

| Osovina | Značenje |
|---------|----------|
| Izvršenje kontrole | `status` open/done/cancelled + `completed_*` |
| Rezultat kontrole | `control_result()` → `TaskOccurrence.result` passed/failed; cancelled → `None` |
| Verifikacija | odvojena; ne menja rezultat |

Odbijena / neispravna roba (`not_ok`) **i dalje može** završiti prijem kao DONE sa `failed` — kontrola **jeste** izvršena.

---

## C. Poslovni nedostaci

1. **Nema header polja** dobavljač / broj dokumenta / vreme prijema — ako praksa objekata zahteva sledljivost isporuke izvan LOT+proizvođač.  
2. **Nema roka upotrebe ni temperature** na stavci — UP-1 (uputstvo) pominje rok i uslove skladištenja; papirni OB-15 ih nema. Treba odluka: ostati verni papiru ili proširiti.  
3. **Delimično prihvatanje** nije prvorazredni status (npr. „delimično prihvaćeno“) — samo mešovite linije → ukupno Neispravno.  
4. **Detalj otvorenog prijema ne nudi „Završi“** — završetak samo iz session modala; rizik da zaposleni ostavi OPEN ako uđe preko detalja/istorije putanje.  
5. **OB-01 iz neispravnog OB-15** — servis postoji (`create_draft_from_goods_receipt`), **UI i auto-draft ne postoje** (ispravno da nema auto za svaku nepravilnost; nedostaje ručni CTA).  
6. **Razlog otkazivanja** u formi postoji, u session/detail UI se **ne unosi** (samo confirm).  
7. Količina bez jedinice / tipa — prihvatljivo za jednostavnost; slaba struktura za izveštaje.

**Nije nedostatak za IoT:** prijem ne zahteva senzore.

---

## D. UX nedostaci

Pregledano live (`127.0.0.1:8002`): Zadaci (kartica „Novi prijem“), `/prijem/` otvoreni/istorija, detalj završenog (Brasno + Secer, 2 stavke), verifikacija; mobile viewport.

| Nalaz | Ocena |
|-------|--------|
| Više proizvoda od istog „prijema“ | Session: dodaj jednu po jednu → lista → Gotovo. Jednostavno. |
| Jedan proizvod | Isto, jedna stavka. |
| Rashlađeno / zamrznuto / ambient | Nema temp polja; razlika se ne modeluje. |
| Neispravna stavka | vizuelno `is-bad`; rezultat Neispravno. |
| Detalj bez „Završi“ | **UX gap** — otvoren detalj: dodaj/izmeni/otkaži, ali ne complete. |
| OB-01 sa neispravnog prijema | **nema** dugmeta. |
| Cancel reason | **nema** polja u UI. |
| Redizajn | nije potreban; fokus na kompletnost akcija. |

---

## E. Integritet evidencija

| Provera | Stanje |
|---------|--------|
| Izmena završenog | blokirana (`_reject_locked_changes`) |
| Ponovno otvaranje | zabranjeno |
| Otkazivanje | samo OPEN; terminalno |
| Verifikacija | jednom; ≠ completer; `can_configure` |
| Duplo završavanje | idempotentno (čuva prvog) |
| Tenant | filter + `can_operate` |
| Arhiva | OPEN prijemi blokiraju (`open_receiving`) |
| Linije na DONE/CANCELLED | ne menjaju se / ne brišu se |
| Concurrent | `select_for_update` na receipt/occurrence u complete/cancel/verify; **nema** namenskog PG concurrency testa za receiving |

---

## F. Povezivanje sa t3 i OB-01

### t3 (event)

| Scenario | Ponašanje |
|----------|-----------|
| Više prijema istog dana | N receipts → N occurrence-a |
| Nezavršen | ostaje OPEN (nema MISSED za EVENT); vidi se u Otvoreni (i preko dana) |
| Start danas / finish sutra | `received_on` ostaje dan kreiranja; complete dozvoljen |
| Odbijena roba | DONE + `failed` — zadatak **izvršen** |
| Otkazan | CANCELLED; nije izvršenje kontrole |
| Dokaz | OneToOne `task_occurrence`; result sync na complete |
| Board | receiving occurrence-i ne idu kao običan „današnji“ red; kartica + open count |

**Razdvojeno:** izvršenje (`status`/DONE) ≠ rezultat (`passed`/`failed`) ≠ verifikacija.

### OB-01

| Sloj | Stanje |
|------|--------|
| Model FK + unique aktivni po prijemu | DA |
| `create_draft_from_goods_receipt` | DA (idempotent) |
| Auto pri FAILED complete | **NE** (ispravno po zahtevu) |
| UI / URL sa detalja prijema | **NE** |
| Deep-link sa OB-01 nazad na prijem | slab / nema kao kod alarma |

---

## G. Pokrivenost testovima

| Modul | Broj testova (approx) | Fokus |
|-------|----------------------|--------|
| `test_goods_receipt.py` | 8 | model, pass/fail, immutability |
| `test_receiving_service.py` | 11 | t3 occurrence, multi-day, result, roles |
| `test_receiving_ui.py` | 11 | create, session Gotovo, CSRF, isolation |
| `test_receiving_cancel.py` | 14 | cancel/discard, history |
| Adjacent | today_ux, corrective service/models | open count; draft from receipt |

**Praznine**

- UI / workflow OB-15 → OB-01  
- Complete sa **detalja** (trenutno namerno odsustvo)  
- Cancel reason u UI  
- Cross-midnight edge kao eksplicitan test (delimično pokriveno aktivacijom)  
- PG concurrency za receiving  
- Archive blocker specifično za open receiving  
- Delimično prihvatanje kao poslovni scenario (mixed lines → failed + DONE) — verovatno implicitno u fail testovima, nije eksplicitno imenovano

---

## H. Minimalan plan potrebnih izmena

**Ne implementirati dok se plan ne odobri.** Predlog po prioritetu:

### P1a — UX kompletnost (bez novih polja)

1. Dugme **Završi prijem** na detalju OPEN (isti `complete_goods_receipt`).  
2. Opciono polje **razlog otkazivanja** u cancel UI (već u formi/servisu).  
3. Na DONE + `failed`: sekundarni CTA **Kreiraj OB-01** → `create_draft_from_goods_receipt` (bez auto-kreiranja).  
4. Na OB-01 detalju: link nazad na prijem.

### P1b — Poslovna odluka o poljima (samo ako odobrite širenje van papira)

| Polje | Predlog |
|-------|---------|
| Dobavljač | opciono na headeru prijema **ili** alias/help da je „Proizvođač“ dovoljan |
| Broj dokumenta | opciono header |
| Rok upotrebe | opciono na stavci |
| Temp. proizvoda | opciono na stavci (blank = ne primenjuje se) |
| Ambalaža | ostaviti u vizuelnoj / napomeni **ili** treći check |

**Preporuka analize:** prvo P1a; P1b samo uz eksplicitnu odluku da digital sme da nadmaši papirni OB-15.

### P1c — Testovi

- mixed lines → DONE + failed (delimično neprihvatljivo)  
- complete sa detalja  
- OB-01 CTA (bez auto)  
- cancel reason persistence  
- (opciono) PG concurrency complete/cancel  

### Van opsega P1

- IoT / senzori na prijemu  
- izmene Task Engine-a / t3 kataloga  
- auto OB-01  
- redizajn  

---

## Sažetak za odobrenje

| Pitanje | Odgovor |
|---------|---------|
| Da li OB-15 radi bez IoT? | **Da** |
| Da li prati papirni obrazac? | **Da** (+ LOT) |
| Da li t3 razdvaja izvršenje i rezultat? | **Da** |
| Da li odbijena roba ≠ neizvršen zadatak? | **Da** (DONE + failed) |
| Najveći praktični gap | Detalj bez Završi; OB-01 UI; opciona header/stavka polja van papira |
| Hard blocker za pilot ručnog rada? | **Ne** — postojeći tok (session) je upotrebljiv |

**Sledeći korak:** odobriti P1a (± P1b), pa tek onda implementacija.
