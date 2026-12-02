---
name: record
description: "Legt klassifizierte Belege im Buchhaltungssystem an — über die Public API mit tools/lexoffice.py, einzeln, mit Dublettenprüfung davor und Zurücklesen danach; Ausnahmen und die Zahlungszuordnung in der Oberfläche. Schreibt fortlaufend mit, damit ein Abbruch ohne Doppelbuchung wiederaufgenommen werden kann. Triggers on: /bookkeeping-kit:record <YYYY-MM>"
disable-model-invocation: true
argument-hint: "<YYYY-MM>"
---

Du schreibst in ein fremdes System. Das ist die einzige Phase des Laufs, die sich nicht durch
einen weiteren Durchlauf reparieren lässt — eine doppelt angelegte Rechnung muss jemand von
Hand suchen und löschen, und Löschen ist dir verboten (P-03).

Deshalb gilt hier eine andere Haltung als in den Lesephasen: **einzeln, mit Gegenprüfung nach
jedem Beleg.** Schnell ist das trotzdem, weil das Werkzeug `tools/lexoffice.py` über die
Public API schreibt und jeden Beleg selbst gegenprüft: Bestand vorher und nachher, Zurücklesen
des Gespeicherten. Die Oberfläche brauchst du nur noch für die Belege, die das Werkzeug
auslässt, und für die Zahlungszuordnung — dafür hat die Public API keinen Endpunkt.

Diese Skill läuft im Hauptkontext. Sie bedient einen Browser, stößt auf Sitzungen, die
ablaufen, und auf Dialoge, die nicht im Drehbuch stehen — sie muss fragen können.

## Vorbedingungen

Brich ab, wenn eines davon nicht gilt:

- `30-klassifikation.jsonl` liegt vor und Gate C ist durchlaufen
- keine offene Entscheidung auf einem Beleg, den du anlegen sollst: `entscheidung_noetig` ohne
  Feld `entscheidung`
- jeder Fremdwährungsbeleg hat einen entschiedenen Umrechnungskurs (F-01)
- jeder `ig_erwerb_satz_offen` hat einen zugewiesenen Satz (E-05)

Belege, die Gate A oder Gate B blockiert hat, werden **nicht** erfasst. Sie fehlen im Ergebnis
und stehen im Bericht — das ist richtig so.

## Vor dem ersten Beleg

1. **Freigaben** aus `freigaben` im Context. Sie sind Entscheidungen des Menschen und gelten,
   bis sie im Context geändert werden:

   | Freigabe | Werte | Wirkung |
   |---|---|---|
   | `hochladen` | `ja`, `nur_vorbereiten` | `ja`: schreiben. `nur_vorbereiten`: nur der Trockenlauf des Werkzeugs, dann Rückgabe — nichts wird geschrieben |
   | `zu_pruefen_fertigstellen` | `ja`, `nein` | `ja`: „zu prüfen“-Belege abschließen. `nein`: sie bleiben liegen und stehen im Bericht |
   | `zuordnung` | `exakt`, `kurstoleranz` | Betragsregel der Zuordnungsregel im Zuordnungsdurchgang |

   Hat die aufrufende Skill sie schon erfragt, gelten deren Antworten. Sonst frag alle
   fehlenden **einmal gebündelt** (AskUserQuestion, feste Optionen) — vor dem ersten Beleg,
   nicht beim ersten Treffer — und biete an, sie als stehende Freigabe unter `freigaben` in den
   Context zu schreiben, mit `seit: <JJJJ-MM-TT>`. Erst mit seinem Ja schreibst du sie dorthin.
   Was im Context steht, fragst du nicht noch einmal: Jede Rückfrage hält den Lauf an, bis
   jemand antwortet.
2. **Schlüssel.** `buchhaltungssystem.api_schluessel_dienst` aus dem Context ist der
   Dienstname des Public-API-Schlüssels im Schlüsselbund. Fehlt das Feld oder ist es leer,
   arbeitest du ganz in der Oberfläche wie bisher: jeder Beleg über den Oberflächenweg unten.
3. **Kit-Pfad.** `<Kit>` ist der absolute Pfad des Plugins: die Zeile „Base directory for this
   skill“ dieser Skill, zwei Ebenen darüber. Ein relativer Pfad läuft im Mandantenprojekt ins
   Leere, dort liegt kein `tools/`. Lies `<Kit>/docs/LEXOFFICE_UI.md` bzw. das Bedienwissen
   zum System aus dem Context.
4. **Ausgangsstand.** Ohne die Zahl der Belege vor Beginn kannst du später nicht beweisen, dass
   genau die angelegt wurden, die du anlegen wolltest. Für das Werkzeug nennt die erste Zeile
   seiner Zusammenfassung Bestand vorher und nachher; vor dem ersten Beleg in der Oberfläche
   zählst du selbst: alle Belege und, wenn du dort „zu prüfen“-Belege fertigstellst, die unter
   „zu prüfen“.
5. **Vorgebuchte Umsätze.** Hat lexoffice einen Kontoumsatz schon per angenommenem
   Kategorie-Vorschlag ohne Beleg gebucht, bucht ein Beleg dazu — angelegt oder „zu prüfen“
   fertiggestellt — den Betrag ein zweites Mal. Lies deshalb die Umsätze über die interne
   Schnittstelle, nur lesend (`docs/LEXOFFICE_UI.md`, „Kontoumsätze und Belege lesen“;
   Kategorie ohne Beleg heißt `bookingState: COMPLETELY_ASSIGNED` mit
   `proposal.proposalType: CATEGORY` und `proposalReviewResult: ACCEPTED`), und zwar von
   Zeitraumbeginn −5 bis Zeitraumende +10 Tage: So weit kann der Umsatz zu einem Beleg des
   Zeitraums nach der Zuordnungsregel liegen. Liegt das Belegdatum einer Zeile außerhalb des
   Zeitraums, lies für sie auch die Umsätze von ihrem Belegdatum −5 bis +10 Tage. Passt eine Zeile
   der Klassifikation zu einem solchen Umsatz — Empfänger ist der Lieferant, Betrag nach der
   Zuordnungsregel (Zuordnungsdurchgang), Belegdatum zwischen Umsatzdatum −10 und +5 Tagen —,
   setz in ihr `umsatz_vorgebucht` auf die Umsatz-ID (`financialTransactionId`). Das Werkzeug
   lässt sie dann aus (Tabelle „Übersprungene“). Vor jedem weiteren Aufruf des Werkzeugs, auch
   mit `--nur`, prüfst du neu.

## Erfassen mit dem Werkzeug

`<lauf>` ist der absolute Pfad des Laufordners
`<Projektwurzel>/.claude/bookkeeping-log/<zeitraum>`.

```bash
python3 "<Kit>/tools/lexoffice.py" erfassen --zeitraum <JJJJ-MM> \
    --klassifikation "<lauf>/30-klassifikation.jsonl" --belege "<lauf>/20-belege.jsonl" \
    --erfassung "<lauf>/40-erfassung.jsonl" --api-log "<lauf>/42-api.jsonl" \
    --lexoffice "<lauf>/belege/lexoffice.jsonl" --projektwurzel "<Projektwurzel>" \
    --schluessel-dienst <api_schluessel_dienst> \
    [--zu-pruefen-fertigstellen] [--nur <belegnr> …] [--trocken]
```

- `--lexoffice` nur, wenn `belege/lexoffice.jsonl` im Laufordner liegt; `collect` legt sie an,
  wenn es Belege aus lexoffice geholt hat.
- `--zu-pruefen-fertigstellen` nur bei `zu_pruefen_fertigstellen: ja`.
- `--nur` beschränkt auf einzelne Belegnummern, etwa auf die Belege, die nach einer
  Entscheidung dazukommen.

**Eingabe.** Grundlage ist jede Zeile der Klassifikation mit `richtung: eingang`; dazu gehört
die Belegzeile aus `20-belege.jsonl` mit gleichem `belegnr` und `lieferant`, sonst mit gleicher
`datei`. Die Felder, auf die es dabei ankommt, heißen so:

```
30-klassifikation.jsonl  belegnr · lieferant · richtung · datei · lexoffice_id · behandlung
                         kategorie · steuersatz · netto_eur · steuer_eur · betrag_erfassung
                         aufteilung · regel · konfidenz · umsatz_vorgebucht
20-belege.jsonl          belegnr · lieferant · belegdatum (JJJJ-MM-TT) · waehrung · netto
                         steuer · brutto · saetze [{satz, netto, steuer}] · datei · lexoffice_id
```

Die Namen der Klassifikation stammen aus `agents/tax-classifier.md` („Was du ausgibst“), die
der Belegzeile aus `agents/receipt-reader.md` („Rückgabe“); `umsatz_vorgebucht` setzt du
selbst („Vor dem ersten Beleg“, Schritt 5). Dazu liest das Werkzeug
`entscheidung`, das die aufrufende Skill setzt, wenn sie eine Antwort übernimmt (`monthly-run`,
„Entscheidungsvorlagen“): Mit ihm erfasst es die Zeile, auch wenn `konfidenz` noch
`entscheidung_noetig` lautet. `belege_lesen.py` gibt die Nummer
als `belegnummer` und den Bruttobetrag als `betrag` aus; in der Belegzeile heißen sie `belegnr`
und `brutto`. In `40-erfassung.jsonl` heißt die Nummer dagegen weiter `belegnummer` — das ist
der Name dort (Format unten).

Je Beleg prüft das Werkzeug zuerst auf Dubletten (P-04): gleiche Belegnummer mit gleichem Datum
und Bruttobetrag; ohne `lexoffice_id` zusätzlich „zu prüfen“-Belege ohne Nummer mit gleichem
Bruttobetrag, Belegdatum ±10 Tage. Dann Bestand vorher, Anlegen samt Datei bzw. Abschließen
eines „zu prüfen“-Belegs, Bestand nachher, Zurücklesen und Vergleich mit dem Gesendeten,
zuletzt die Zeile in `40-erfassung.jsonl` — sofort auf die Platte, bevor der nächste Beleg
beginnt. Jede Anfrage steht in `42-api.jsonl`, ohne Schlüssel und ohne Kopfzeilen.

### 1. Trockenlauf

Erst mit `--trocken`, sonst mit denselben Schaltern wie der Schreiblauf — nur dann zeigt er,
was der Schreiblauf tun wird. Er liest Kategorien, Dubletten und Bestand, schreibt nichts, gibt
je Beleg eine Zeile `status: geplant` mit dem Payload aus und lässt `40-erfassung.jsonl`
unberührt.

Prüf die Zählung auf stderr: geplant gegen übersprungen, und jede Begründung. Ein Lauf, in dem
fast alles übersprungen wird, ist ein Befund, kein Ergebnis — etwa weil `kategorie` in der
Klassifikation fehlt oder ein Name von der Bezeichnung im System abweicht. Dann schreibst du
nicht, sondern meldest die Ursache.

Bei `hochladen: nur_vorbereiten` endest du hier: Rückgabe mit den geplanten Belegen.

### 2. Schreiblauf

Derselbe Aufruf ohne `--trocken`. Danach den Exit-Code prüfen:

| Exit | Bedeutung | Du |
|---|---|---|
| 0 | durchgelaufen, auch mit übersprungenen Belegen | weiter mit 3 |
| 2 | Haltepunkt: Bestand stimmt nicht, Zurückgelesenes weicht ab, ein Schreibaufruf blieb ohne Antwort, oder ein unerwarteter Fehler im Werkzeug (`ANGEHALTEN: unerwarteter Fehler`) | **anhalten und melden, nicht wiederholen** — der Grund steht in der ersten Zeile auf stderr |
| 1 | Aufruffehler | Meldung auf stderr lesen, Aufruf berichtigen |

Nach einem Haltepunkt ist der Zustand im System unklar. Ein zweiter Aufruf kann denselben Beleg
noch einmal anlegen — genau das, wovor diese Phase schützt. Weiterarbeiten vervielfacht den
Fehler; weiter geht es erst nach der Rückmeldung des Menschen. Die Wiederaufnahme übernimmt
dann das Werkzeug über `40-erfassung.jsonl` und die Dublettenprüfung.

`fehlgeschlagen` gehört nicht in die Oberfläche: Mit `beleg_id` liegt der Beleg schon im System
(etwa „Beleg ohne Datei angelegt“), ohne braucht der Fehlertext der API erst eine Ursache. Beides
meldest du, nichts davon legst du ein zweites Mal an.

### 3. Übersprungene

Das Werkzeug überspringt, was es nicht sicher anlegen kann, und nennt den Grund; links steht
der Anfang seiner Begründung. Sieh bei jedem in die Klassifikation, bevor du ihn einordnest:

| Übersprungen, weil … | Weiter |
|---|---|
| „Bewirtung“, „Gutschrift“, „Aufteilung auf mehrere Kategorien“ | Oberflächenweg unten |
| „Kategorie … lässt sich nicht aufteilen“ (`splitAllowed: false`, etwa §13b mit mehreren Positionen) | auch in der Oberfläche kein einzelner Beleg (`docs/LEXOFFICE_UI.md`): Prüffall melden, zwei Belege oder eine andere Option entscheidet der Mensch |
| „Kategorie mehrdeutig“ | den Namen gibt es in lexoffice mehrmals: Prüffall; welche Kategorie gemeint ist, sagt der Mensch, dann Oberflächenweg unten |
| „schon erfasst“ | nichts — das ist die Wiederaufnahme |
| „früherer Halt“ | der Beleg liegt aus einem früheren Lauf mit `angehalten`, `abweichung` oder `fehlgeschlagen` im System: Der Mensch prüft ihn in lexoffice (Kategorie, Satz, Datei) und korrigiert in der Oberfläche. Danach gibst du ihn frei — Zeile `bereits_vorhanden` mit derselben `belegnummer`, demselben `lieferant`, dieser `beleg_id` und `begruendung: "nach Prüfung freigegeben"` anhängen. Die Haltezeile nie löschen, sie ist die Spur |
| „Teiltreffer“, „liegt schon als zu prüfen vor“, „liegt evtl. schon als zu prüfen vor“, „Dateien gehören zu verschiedenen lexoffice-Belegen“ | nicht anlegen, als Prüffall melden. Ob es eine Korrekturrechnung, ein Lesefehler oder derselbe Beleg ist, entscheidest du nicht |
| „Dublette im System“ | derselbe Beleg liegt zweimal in lexoffice: Prüffall, einen davon löscht der Mensch (P-03), nie du; danach erneut erfassen, mit `--nur` |
| „Umsatz schon per Kategorie gebucht“ | der Umsatz ist ohne Beleg gebucht, mit dem Beleg stünde der Betrag doppelt da: als Prüffall melden. Erst nach dem Ja des Menschen die Kategorie-Buchung in der Bankansicht lösen, `umsatz_vorgebucht` aus der Zeile entfernen, mit `--nur` erfassen und im Zuordnungsdurchgang zuordnen |
| „liegt als zu prüfen im System; Fertigstellen nicht freigegeben“ | bleibt liegen, im Bericht nennen |
| „Entscheidung offen“, „ig_erwerb_satz_offen“ (E-05) | wartet auf den Menschen; nach seiner Antwort setzt die aufrufende Skill `entscheidung` in der Klassifikation (`monthly-run`, „Entscheidungsvorlagen“), dann erneut erfassen, mit `--nur` |
| „regel fehlt“ (P-07), „behandlung unbekannt“, „Kategorie fehlt“, „Kategorie unbekannt“, „Steuersatz … nur 19 oder 7“, „kein Euro-Betrag“, „kein Betrag“, „Fremdwährung ohne Euro-Betrag“ (F-01) | Klassifikation nachbessern: zurück an den `tax-classifier`, dann erneut erfassen, mit `--nur`. Nicht in der Oberfläche nachholen — dort fehlt dieselbe Angabe |
| „Belegzeile fehlt“, „belegnr fehlt“, „belegdatum fehlt“, „saetze fehlen“, „saetze: Eintrag ohne satz, netto oder steuer“, „Summen nicht prüfbar“, „lexoffice_id ungültig“, „Datei nicht gefunden“ | Belegzeile nachbessern: zurück an das Auslesen (`receipt-reader`), dann erneut erfassen, mit `--nur`. Nicht in der Oberfläche nachholen |
| „Summen gehen nicht auf“ | Belegzeile gegen den Beleg prüfen: falsch gelesen → zurück an das Auslesen; geht der Beleg selbst nicht auf → Prüffall (Gate B, „Rechnet der Beleg auf?“) |
| „Inland in Fremdwährung“ | Währung in der Belegzeile prüfen (G-11): falsch gelesen → zurück an das Auslesen; stimmt sie → Prüffall, die Euro-Beträge je Satz klärt der Mensch (F-01), dann Oberflächenweg unten |
| „keine Datei und keine lexoffice_id“ | zurück an die Sammlung (`collect`); findet sie den Beleg nicht, ins Register `.claude/bookkeeping-open-items.md` |

Zu einzelnen Gründen:

- „Belegzeile fehlt“: erst `belegnr` und `lieferant` in Klassifikation und `20-belege.jsonl`
  vergleichen. Weichen sie ab, liegt der Fehler in der Klassifikation.
- „belegnr fehlt“: Vergibt der Anbieter keine Nummer, gilt wie im Oberflächenweg die
  Bezeichnung aus dem Context-Schema, nie eine erfundene.
- „Datei nicht gefunden“: Eine zerlegte Sammeldatei führt `belege_lesen.py` als
  „name.pdf [NR]“ — das ist kein Pfad.
- Auch `bereits_vorhanden` kann einen Auftrag tragen: Endet die Begründung mit
  „zusätzlich im System: <id> (P-03)“, liegt der Beleg doppelt in lexoffice — melden, eine
  Kopie löscht der Mensch.

## Oberflächenweg — je Beleg, in dieser Reihenfolge

Für die Ausnahmen aus der Tabelle oben, und ohne `api_schluessel_dienst` für jeden Beleg. Die
Regeln hier sind an echten Fehlern entstanden und gelten unverändert.

### 1. Dublettenprüfung **vor** dem Anlegen (P-04)

Suche im System nach dem Schlüssel, mit den Werten der Belegzeile:

```
lieferant + belegnr + belegdatum + brutto
```

Treffer → **nicht anlegen**, Status `bereits_vorhanden` mit der gefundenen Beleg-ID. Das ist
kein Fehler, sondern der Normalfall bei einem wiederaufgenommenen Lauf.

Teiltreffer (gleiche Nummer, anderer Betrag) → nicht anlegen, als Prüffall melden. Ein
abweichender Betrag bei gleicher Nummer ist entweder eine Korrekturrechnung oder ein
Lesefehler; beides entscheidest du nicht.

Ein „zu prüfen“-Beleg ohne Nummer fällt durch diesen Schlüssel. Such deshalb zusätzlich nach
„zu prüfen“-Belegen ohne Nummer mit gleichem Bruttobetrag, Belegdatum ±10 Tage — dasselbe
Fenster wie beim Werkzeug. Treffer → nicht anlegen, als Prüffall melden: Ob es derselbe Beleg
ist, entscheidest du nicht.

Hat der Beleg eine `lexoffice_id`, liegt er selbst schon im System; sein eigener Eintrag zählt
nicht als Treffer. Jeder andere Treffer heißt dann: derselbe Beleg zweimal im System → nicht
fertigstellen, als Prüffall melden; welcher gelöscht wird, entscheidet der Mensch (P-03).

Trägt die Zeile `umsatz_vorgebucht`, ist ihr Umsatz schon per Kategorie gebucht → weder anlegen
noch fertigstellen, Prüffall wie in der Tabelle „Übersprungene“.

### 2. Anlegen — oder „zu prüfen“ fertigstellen

Felder aus der Klassifikation, nichts aus dem Gedächtnis. Führt sie `aufteilung`, leg je
Eintrag eine Position mit dessen `kategorie`, `betrag_erfassung` und `steuersatz` an.

**Mit `lexoffice_id`** — etwa Bewirtung, Aufteilung oder Gutschrift, die `collect` aus
lexoffice geholt hat — liegt der Beleg schon im System. Leg ihn nicht neu an:

- Steht er noch unter „zu prüfen“: im Stapel „zu prüfen“ öffnen, nach der Klassifikation
  ausfüllen und speichern — nur bei `freigaben.zu_pruefen_fertigstellen: ja`. Sonst bleibt er
  liegen: Zeile `uebersprungen`, im Bericht nennen.
- Steht er dort nicht mehr, ist er schon gebucht: `bereits_vorhanden`, nichts ändern.

Zwei wiederkehrende Fallen:

- **Die Steuerbehandlung hängt oft an der Kategorie, nicht am Steuersatzfeld.** Reverse
  Charge und innergemeinschaftlicher Erwerb werden über eine eigene Kategorie gebucht; wer
  den Steuersatz auf 0 % setzt und die Standardkategorie lässt, erzeugt einen steuerfreien
  Inlandsbezug statt der gegengleichen Position. Die Zahllast stimmt dann zufällig, die
  Kennziffern nicht.
- **Die Belegnummer ist Pflicht**, auch wenn der Anbieter keine vergibt. Dann nimm die
  Bezeichnung aus dem Context-Schema, nie eine erfundene fortlaufende Nummer.

### 3. Bankvorschlag prüfen, speichern — und nachsehen

Das Speichern übernimmt den Bankvorschlag (`docs/LEXOFFICE_UI.md`). Prüf ihn deshalb **vor**
dem Speichern, nach der Zuordnungsregel im Zuordnungsdurchgang:

- Vorschlag passt → übernehmen und gleich die Zeile `zahlung_zugeordnet` anhängen.
- Vorschlag passt nicht → ablehnen; den passenden Umsatz sucht der Zuordnungsdurchgang.

Ein Klick, der nicht gelandet ist, sieht aus wie ein Klick, der gelandet ist.

- **Vor jedem Klick ein frischer Bildschirmabzug.** Koordinaten aus einem älteren Abzug
  treffen nicht, sobald sich die Fensterskalierung ändert.
- Öffnet das System den Bearbeiten-Dialog in einem eigenen Fenster, kann dieses Fenster die
  Schaltfläche darunter verdecken. Reagiert ein Klick wiederholt nicht, liegt es häufiger an
  einem überlagernden Fenster als am Klick.
- **Erfolg wird am Bestand geprüft, nicht an der Rückmeldung der Oberfläche.** Nach jedem
  Beleg: Zähler bzw. Liste neu laden und prüfen, dass genau **ein** Beleg hinzugekommen ist.
  Beim Fertigstellen gilt stattdessen: „zu prüfen“ −1, Belege gesamt ±0.

Zwei hinzugekommene Belege → sofort anhalten und melden; beim Fertigstellen ebenso, wenn der
Gesamtbestand wächst oder „zu prüfen“ nicht um genau einen sinkt. Weiterarbeiten vervielfacht
den Fehler.

### 4. Mitschreiben — sofort, nicht am Ende

Hänge **nach jedem Beleg** eine Zeile an `40-erfassung.jsonl` an, im Format unten, mit
`weg: oberflaeche`. Einen fertiggestellten „zu prüfen“-Beleg schreibst du mit
`status: angelegt`, seiner `lexoffice_id` als `beleg_id` und
`begruendung: "zu prüfen fertiggestellt"`.

## Zuordnungsdurchgang

Ein gebuchter Beleg ohne Kontoumsatz bleibt in der Bankansicht offen, und der Umsatz auch.
Deshalb am Ende **ein** Durchgang in der Bankansicht für alle Belege dieses Laufs, statt je
Beleg zwischendurch:

1. Die offenen Umsätze des Zeitraums einmal lesen, über die internen Schnittstellen — nur
   lesend (`docs/LEXOFFICE_UI.md`, „Kontoumsätze und Belege lesen“; offen heißt
   `bookingState: UNASSIGNED`).
2. Je Beleg mit `beleg_id` die Kandidaten bestimmen, nach der **Zuordnungsregel**. Ein Umsatz
   passt zu einem Beleg, wenn alle drei stimmen:
   - Empfänger ist der Lieferant
   - Belegdatum zwischen Umsatzdatum −10 und +5 Tagen — Rechnungen kommen meist bis zehn
     Tage vor der Belastung, Quittungen bis fünf Tage danach
   - Betrag nach `freigaben.zuordnung` — `exakt`: gleicher Betrag; `kurstoleranz`: ebenso,
     bei Fremdwährung aber die Belastung laut Bank statt des Rechnungsbetrags
3. Genau ein Kandidat → in der Oberfläche zuordnen. Mehrere oder keiner → nicht raten,
   `zuordnung_offen` mit den Kandidaten. Ein Umsatz, der für zwei Belege passt, ist für keinen
   eindeutig.
4. Je Beleg eine Zeile anhängen: `status: zahlung_zugeordnet` mit der Umsatz-ID in `zuordnung`,
   oder `status: zuordnung_offen` mit den Kandidaten; `weg: oberflaeche`.

Ein Beleg, der schon eine Zeile `zahlung_zugeordnet` hat oder in der Belegliste als `paid`
steht, braucht keinen Kandidaten. Ruft `match-receipts` dich nur zum Zuordnen auf — für Belege,
die schon fertig im System liegen —, läuft nur dieser Durchgang, für die übergebenen Belege.

## `40-erfassung.jsonl`

`.claude/bookkeeping-log/<zeitraum>/40-erfassung.jsonl`, eine Zeile je Beleg und Vorgang:

```
datei · lieferant · belegnummer · belegdatum · betrag · waehrung
behandlung · kategorie · regel
status      angelegt | bereits_vorhanden | uebersprungen | fehlgeschlagen | abweichung
            | angehalten — im Zuordnungsdurchgang: zahlung_zugeordnet | zuordnung_offen
zuordnung   beim Erfassen "offen"; im Zuordnungsdurchgang Umsatz-ID bzw. Kandidaten
beleg_id    Kennung im System
zeitpunkt
begruendung bei allem außer "angelegt"; beim Fertigstellen in der Oberfläche
            "zu prüfen fertiggestellt"
weg         api_neu | api_fertiggestellt (schreibt das Werkzeug) | oberflaeche (schreibst du)
```

Diese Datei ist der Wiederaufnahmepunkt. Bricht der Lauf ab — Sitzung abgelaufen, Fenster zu,
Kontext voll —, beginnt der nächste Durchgang mit genau den Belegen, die hier **nicht**
stehen; das Werkzeug überspringt, was hier `angelegt` oder `bereits_vorhanden` steht. Sammelst
du erst am Ende, ist nach einem Abbruch unklar, was passiert ist, und jemand muss von Hand
nachzählen.

## Sitzungsabbruch

Wirst du auf eine Anmeldemaske umgeleitet, **gib keine Zugangsdaten ein** (P-02). Halte an,
lass den Tab offen, sag Bescheid, prüfe nach der Rückmeldung den zuletzt begonnenen Beleg auf
Dublette und mach weiter.

## Was du nicht tust

- **Nicht übermitteln.** Keine Voranmeldung absenden, keine Freigabe erteilen, keinen Schritt
  tun, der eine Meldung an die Finanzverwaltung auslöst (P-01). Auch dann nicht, wenn die
  Oberfläche es als nächsten logischen Schritt anbietet.
- Keinen bestehenden Beleg löschen oder ändern, der nicht aus diesem Lauf stammt (P-03) —
  außer „zu prüfen“-Belege abschließen, wenn `zu_pruefen_fertigstellen: ja`.
- Keine Originaldatei verschieben, umbenennen oder verändern (P-05).
- Keine Zahlung zuordnen, die nicht klassifiziert wurde.
- Den API-Schlüssel nicht selbst abfragen: `security find-generic-password … -w` gibt ihn im
  Klartext aus, und dann steht er im Verlauf. Ihn liest nur das Werkzeug.

## Rückgabe

```
Zeitraum <x>
Bestand Werkzeug     vorher <n>, nachher <m>, Differenz <m-n> — erwartet <api_neu angelegt>
Bestand Oberfläche   vorher <n>, nachher <m>, Differenz <m-n> — erwartet <oberflaeche neu angelegt>
Bestand „zu prüfen“  vorher <n>, nachher <m>, Differenz <m-n> — erwartet −<oberflaeche fertiggestellt>

angelegt            <n>  je Weg: api_neu <a>, api_fertiggestellt <b>,
                         oberflaeche <c> (davon „zu prüfen“ fertiggestellt <d>)
bereits vorhanden   <n>
übersprungen        <n>  <Datei — Grund>
fehlgeschlagen      <n>  <Datei — Grund>
Zahlung zugeordnet  <n>
Zuordnung offen     <n>  <Beleg — Kandidaten>

Nicht erfasst, weil blockiert: <Liste mit Gate und Grund>
```

Stimmt eine Bestandsdifferenz nicht mit der Zahl der angelegten Belege überein, ist das das
wichtigste Ergebnis dieser Phase. Nenne es zuerst.
