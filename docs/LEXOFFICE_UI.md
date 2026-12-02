# lexoffice / Lexware Office — Bedienhinweise

Systemwissen für die `record`-Skill. Gilt für jeden Mandanten, der lexoffice nutzt —
deshalb plugin-seitig und nicht im Mandantenkontext.

Stand: 2026-10. Beobachtet an `app.lexware.de`.

---

## Public API

Angelegt wird über die offizielle Public API (`tools/lexoffice.py`, Skill `record`). Die
Oberfläche, die die Abschnitte danach beschreiben, bleibt für die Ausnahmen — Bewirtung,
Aufteilung, Gutschrift — und für die Zuordnung der Zahlungen. Stand: 2026-12, aus der
API-Dokumentation; die Darstellung je Behandlung lesend am echten Konto geprüft.

- Basis `https://api.lexware.io/v1`, Kopfzeilen `Authorization: Bearer <schlüssel>` und
  `Accept: application/json`.
- **Schlüssel im Schlüsselbund.** Der Mensch legt den Schlüssel im macOS-Schlüsselbund ab,
  unter dem Dienstnamen aus `buchhaltungssystem.api_schluessel_dienst` im Context (Standard
  `lexoffice-api`): `security add-generic-password -s lexoffice-api -a <konto> -w` — mit `-w`
  am Ende fragt `security` den Schlüssel ab, statt ihn in die Shell-Historie zu schreiben. Das
  Werkzeug liest ihn mit `security find-generic-password -s <dienst> -w`. Er steht nie in einer
  Datei, einem Protokoll oder einer Ausgabe.
- **Höchstens 2 Anfragen pro Sekunde** („A client can make up to 2 requests per second“).
  Darüber antwortet die API mit HTTP 429, und zwar vor der Verarbeitung — auch ein POST oder PUT
  ist dann nicht angekommen und darf wiederholt werden.
- Ein Schreibaufruf **ohne verwertbare Antwort** — Netzfehler, Zeitüberschreitung, 5xx — kann
  angekommen sein. Ihn zu wiederholen kann den Beleg doppelt anlegen; erst Bestand und Beleg
  prüfen.

| Zweck | Aufruf |
|---|---|
| Belege eines Zeitraums | `GET /v1/voucherlist?voucherType=purchaseinvoice,purchasecreditnote&voucherStatus=any` mit `voucherDateFrom`, `voucherDateTo`, `size=250`, alle Seiten |
| Dublette suchen | dieselbe Liste ohne Zeitraum, mit `voucherNumber=<belegnr>`; „zu prüfen“-Belege ohne Nummer mit `voucherStatus=unchecked` und Belegdatum ±10 Tage |
| Bestand | `totalElements` derselben Liste ohne Zeitraum, mit `size=1` |
| Beleg lesen | `GET /v1/vouchers/{id}` — mit `version`, Positionen und Datei-IDs |
| Datei holen | `GET /v1/files/{fileId}` mit `Accept: */*`; Endung aus dem Content-Type |
| Kategorien | `GET /v1/posting-categories`, Ausgaben mit `type: outgo`; `splitAllowed` sagt, ob eine Kategorie mehr als eine Position nimmt |
| Beleg anlegen | `POST /v1/vouchers` mit `type: purchaseinvoice`, `voucherStatus: open`, `taxType: gross`, `useCollectiveContact: true` und `contactName` |
| Datei anhängen | `POST /v1/vouchers/{id}/files`, multipart, Feld `file` |
| „zu prüfen“ abschließen | `PUT /v1/vouchers/{id}` mit dem vollen Beleg, `voucherStatus: open`, der aktuellen `version` und `files` aus dem GET davor; 409 heißt, jemand hat ihn inzwischen geändert |

### Darstellung je Behandlung

So stellt die API einen per Oberfläche gebuchten Beleg dar, und so legt das Werkzeug ihn an:
immer `taxType: gross`, Beträge in Euro mit zwei Nachkommastellen, jede Position mit der
`categoryId` der Kategorie. `totalGrossAmount` ist die Summe der `amount`, `totalTaxAmount` die
Summe der `taxAmount`. `voucherDate` ist ein Zeitstempel mit dem Versatz von Europe/Berlin an
diesem Tag (`2026-11-26T00:00:00.000+01:00`), `dueDate` gleich `voucherDate`; verglichen wird
nur der Datumsteil. Kontakt ist der Sammelkontakt mit dem Namen des Lieferanten
(`useCollectiveContact: true`, `contactName`).

| Behandlung | Positionen |
|---|---|
| `inland_19`, `inland_7`, `inland_7+inland_19` | je Eintrag in `saetze`: `amount` = netto + steuer, `taxAmount` = steuer, `taxRatePercent` = satz. Nur bei Euro; in Fremdwährung übersprungen (F-01). Weicht die Summe von netto + steuer um mehr als 1 Cent von `brutto` ab, übersprungen |
| `§13b_eu`, `§13b_drittland`, `ig_erwerb`, `ig_erwerb_19`, `ig_erwerb_7` | eine: `amount` = `betrag_erfassung`, sonst `netto_eur`; `taxAmount` = 0; `taxRatePercent` aus `steuersatz` der Klassifikation, wenn 19 oder 7, sonst aus der Endung `_19`/`_7`, sonst `steuer_eur` / `netto_eur` × 100, gerundet. Nur 19 oder 7, sonst übersprungen |
| `ig_erwerb_satz_offen` | übersprungen: Satz nicht entschieden (E-05) |
| `kein_vorsteuerabzug`, `steuerfrei` | eine: `amount` = `betrag_erfassung`, sonst bei Euro `brutto`, sonst `netto_eur`; `taxAmount` = 0; `taxRatePercent` = 0 |

Bei § 13b und Erwerb trägt die Position den Satz, aber keinen Steuerbetrag — wie in der
Oberfläche, die die Steuer „intern … hinzugerechnet aber nicht angezeigt“ führt
(Abschnitte unten).

Verlangt die Klassifikation eine Aufteilung auf mehrere Kategorien (nicht leeres Feld
`aufteilung`), legt das Werkzeug den Beleg nicht an, sondern überspringt ihn für die Oberfläche.

### Grenzen

- **„Zu prüfen“ nur zu „offen“.** Ein Beleg mit `voucherStatus: unchecked` lässt sich per API
  nur auf `open` setzen (Changelog der API, 14.07.2026).
- **PUT ersetzt den ganzen Beleg.** `files` muss die vorhandenen Datei-IDs enthalten, sonst löst
  lexoffice die Dateien vom Beleg. Eine gelöste Datei lässt sich nicht wieder verknüpfen
  (406 `invalid_file_ids`), nur per `POST /v1/vouchers/{id}/files` neu anhängen (am echten Konto
  beobachtet, 2026-12).
- **`voucherNumber` filtert unscharf.** Die Belegliste mit `voucherNumber=<belegnr>` liefert
  auch Belege, deren Nummer die gesuchte nur enthält (am echten Konto beobachtet, 2026-12). Als
  Dublette oder Teiltreffer zählt nur die exakt gleiche Nummer — Leerzeichen am Rand zählen
  nicht, Groß- und Kleinschreibung schon (wie gedruckt).
- **Kein Endpunkt für Bankumsätze oder Zuordnung.** Zahlungen ordnet `record` in der
  Oberfläche zu. Kontoumsätze liest es über die internen Schnittstellen, nur lesend
  (Abschnitt „Kontoumsätze und Belege lesen“).

## Reverse Charge läuft über die Kategorie, nicht über den Steuersatz

Das Feld **Steuer** kennt nur `19 %`, `7 %` und `Keine`. Es gibt dort **keine**
Reverse-Charge-Option. Die Steuerschuldnerschaft wird über die **Kategorie** gesteuert.

Im Kategorie-Suchfeld `13b` eintippen → es erscheinen die § 13b-Kategorien, jeweils in einer
EU- und einer Drittland-Variante. Beobachtete Liste (alphabetisch):

```
Bauleistungen §13b
Beratung §13b                      Beratung §13b Drittland
Fortbildung §13b                   Fortbildung §13b Drittland
Fremdleistungen §13b               Fremdleistungen §13b Drittland
Lizenzen und Konzessionen §13b     Lizenzen und Konzessionen §13b Drittland
...
```

Jede § 13b-Kategorie behält das Aufwandskonto ihrer Normalvariante — der Wechsel von
„Lizenzen und Konzessionen" auf „Lizenzen und Konzessionen §13b" ändert also nur die
Steuerbehandlung, nicht die Kontierung.

Nach der Auswahl blendet lexoffice einen Hinweis ein:

> **Reverse Charge Verfahren** — Erfasse im Feld Gesamtbetrag den Rechnungsbetrag. Der
> Steuerbetrag wird intern für den Ausweis in der Umsatzsteuer-Voranmeldung hinzugerechnet
> aber nicht angezeigt.

Das Feld **Steuer** springt dabei auf `19 %`, und im Feld **Gesamtbetrag** bleibt der
**Rechnungsbetrag** stehen — nicht Betrag plus Steuer.

## Innergemeinschaftlicher Erwerb ist eine eigene Kategorie

Suchbegriff `erwerb` → **„Innergemeinschaftlicher Erwerb"**. Eine einzige Kategorie, die alle
Sätze abdeckt; der Satz wird anschließend im Feld **Steuer** gewählt (dort stehen dann nur
`19 %` und `7 %` zur Auswahl). Gleicher Hinweistext wie bei § 13b, gleiche Logik:
Rechnungsbetrag eintragen, Steuer wird intern ergänzt.

Das ist **nicht** § 13b und **nicht** Inlandsvorsteuer — eine dritte Kategorie.

## Pflichtfelder

**Belegnummer ist Pflicht.** Belege ohne Rechnungsnummer (Zahlungsbestätigungen, Receipts)
lassen sich sonst nicht speichern. Behelf: die Transaktions-ID des Belegs verwenden und die
Herkunft im Beschreibungsfeld dokumentieren.

## Vorbelegungen sind oft falsch

- Der vorgeschlagene Steuersatz ist regelmäßig `19 %`, auch bei Büchern und
  Personenbeförderung (→ Regelwerk E-02).
- Der Belegtyp wird bei Zahlungsbestätigungen gelegentlich als **Einnahme** statt Ausgabe
  erkannt.
- Beträge und Belegdaten werden mitunter frei erfunden, wenn das Dokument keine Rechnung ist.

Jedes vorbelegte Feld gegen das Dokument prüfen (→ Regelwerk B-01).

## Der Beleg-Editor ist ein eigenes Fenster

Das wirkt sich auf die Automatisierung aus:

- Die Zugänglichkeitsstruktur der Seite zeigt den Editor **nicht** — Element-Referenzen
  greifen dort nicht, nur Koordinaten.
- Die Fenstergeometrie driftet. Screenshots kommen mal 1:1, mal verkleinert zurück. **Vor
  jedem Klick ein frischer Screenshot**, Koordinaten daraus ableiten, Ergebnis verifizieren.
- Ein über dem Fenster liegender Dialog kann den Speichern-Button verdecken. Reagiert
  Speichern nicht, ist das die wahrscheinlichste Ursache.
- Nach Auswahl einer § 13b- oder Erwerb-Kategorie schiebt der Hinweiskasten alle darunter
  liegenden Felder nach unten — Koordinaten danach neu bestimmen.
- Speichern greift nicht immer beim ersten Klick. Nach dem Klick prüfen, ob der Zähler
  („Beleg x von y") gesunken ist; sonst wiederholen.

## Navigation im Belegstapel

„Speichern + nächster Beleg" rückt im gefilterten Stapel vor. Die Pfeile oben rechts
blättern **ohne** zu speichern — der richtige Weg, um einen Beleg zu überspringen.

## Anmeldung kann unbemerkt ablaufen

Der Aufruf von `app.lexoffice.de` kann auf die Lexware-Anmeldemaske umleiten, obwohl die
Sitzung als aktiv galt. **Nach jeder Navigation prüfen**, ob eine Anmeldemaske sichtbar ist,
bevor geklickt wird.

## PDF-Anzeige im Browser

Manche Portale (z. B. Händler-Rechnungen) öffnen PDFs im Chrome-Viewer statt sie
herunterzuladen. Die Toolbar dieses Viewers gehört **nicht** zur Webseite und ist für
Automatisierung nicht erreichbar. Abhilfe: in Chrome unter
`chrome://settings/content/pdfDocuments` auf „PDFs herunterladen" umstellen.

## Upload

Die Belegliste nimmt Dateien per Datei-Eingabefeld entgegen — PDF, JPEG, PNG **und XML**.
Der XML-Pfad ist für strukturierte E-Rechnungen der verlässlichere (→ Regelwerk B-03).
Mehrere Dateien gleichzeitig sind möglich und deutlich schneller als einzeln.

## Reverse-Charge-Kategorien lassen sich nicht aufteilen

Eine §13b-Kategorie (etwa „Lizenzen und Konzessionen §13b Drittland“) nimmt keine zweite
Position an. „Betrag aufteilen“ meldet dann, die Aufteilung sei bei dieser Kategorie nicht
möglich. Eine Klassifikation, die §13b auf einen Teilbetrag und den Rest als Aufwand ohne
Vorsteuer verlangt, lässt sich in **einem** Beleg nicht erfassen. Beobachtet 2026-11 bei der
Rechnung eines US-Anbieters mit ausgewiesener DE-USt und RC-Satz. Der Klassifizierer legt
deshalb nur Optionen vor, die als ein Beleg erfassbar sind, oder sagt ausdrücklich, dass es zwei
Belege bräuchte.

## Bankvorschläge beim Speichern

Zeigt der Beleg-Editor einen Bankvorschlag an, **übernimmt das Speichern ihn**, ohne eigene
Rückfrage. Der Vorschlag kann falsch sein: beobachtet wurde die Zahlung an einen Versandhändler
als Vorschlag für die Rechnung eines anderen Anbieters über denselben Betrag. Den richtigen
Umsatz schlägt das System dann nicht vor; er bleibt in der Bankansicht offen. Deshalb Vorschlag
vor dem Speichern prüfen und den passenden Umsatz notfalls selbst suchen (→ `record`,
Oberflächenweg Schritt 3 und Zuordnungsdurchgang).

## Kontoumsätze und Belege lesen

Die Bankansicht (`/fis/app/transactions`) und die Belegliste laden ihre Daten über interne
Schnittstellen. Aus dem Seitenkontext heraus (JavaScript `fetch` mit `credentials:
'include'`, in einem angemeldeten Tab) lassen sie sich direkt lesen. Das ist schneller und
vollständiger als Blättern und Abzählen in der Oberfläche:

```
Kontoumsätze  /fis/finance-rest/financialtransactionservice/v3/financialTransactions
              ?pageNumber=<n>&pageSize=200&ignored=false
              Felder: financialTransactionId, transactionDate, amount, openAmount,
              recipientOrSenderName, purpose, bookingState, numberOfVouchers,
              proposal {proposalType, proposalReviewResult}
              bookingState: UNASSIGNED | COMPLETELY_ASSIGNED
Belege        /grld-rest/voucherservice/1/v200/vouchers
              ?ascending=false&deletedIds=&firstRow=<n>&numRows=250&orderBy=voucherDate
              Felder: voucherDate, identificationNumber, contactName, totalGrossAmount,
              billingStatus (unchecked = „zu prüfen", open, overdue, paid)
```

**Kategorie ohne Beleg.** Einen Umsatz, den lexoffice per angenommenem Kategorie-Vorschlag
gebucht hat, erkennt man an `bookingState: COMPLETELY_ASSIGNED` mit
`proposal.proposalType: CATEGORY` und `proposal.proposalReviewResult: ACCEPTED`: gebucht,
aber ohne Beleg. `numberOfVouchers` ist dabei trotzdem 1 und taugt nicht als Merkmal. Ein
Beleg, der dazu angelegt oder „zu prüfen“ fertiggestellt wird, bucht den Betrag ein zweites
Mal — erst die Kategorie-Buchung lösen, dann erfassen und zuordnen (`record`). Beobachtet
2026-12.

Grenzen:

- **Nur lesen.** Angelegt und „zu prüfen“ abgeschlossen wird über die Public API (Abschnitt
  oben), geändert und zugeordnet über die Oberfläche, wie in `record` beschrieben. Die
  Schnittstellen sind undokumentiert; ein Schreibaufruf daran vorbei umginge
  Dublettenprüfung und Sichtkontrolle.
- Sie können sich ohne Ankündigung ändern. Liefert ein Aufruf nicht die erwarteten Felder,
  in die Oberfläche ausweichen und das im Bericht nennen.
- Die Browser-Erweiterung kann Ausgaben zurückhalten, die wie Cookies oder Query-Strings
  aussehen. Dann `=` und `;` in der Ausgabe ersetzen.

## Was nicht geht

Kein Verschieben eines Belegs aus der Belegliste in eine reine Dokumentenablage. Für
Dokumente, die keine Belege sind (→ B-02), bleibt nur: liegen lassen oder löschen. Löschen
ist ein manueller, einzeln freizugebender Vorgang (→ P-03).
