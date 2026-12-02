---
name: collect
description: "Stellt für einen Zeitraum zusammen, welche Belege es geben müsste und welche davon vorliegen — aus Belegordner, Buchhaltungssystem (Public API), Postfächern, Anbieterportalen und Zahlungsmeldungen. Erzeugt die Soll-Liste und fordert nötige Logins gleich zu Beginn gebündelt an, ohne darauf zu warten. Triggers on: /bookkeeping-kit:collect <YYYY-MM>"
disable-model-invocation: true
---

Du stellst die **Soll-Liste** eines Zeitraums auf: was es geben müsste, was vorliegt, was
fehlt und warum.

Diese Skill läuft im Hauptkontext, weil Portale Logins brauchen und ein Subagent dich nicht
fragen kann. Die datenintensiven Teile — Ordner durchsehen, Postfächer durchsuchen — lagerst
du aus, indem du den `receipt-reader` einsetzt oder Suchen bündelst.

## Grundsatz

Die Erwartung speist sich aus **Zahlungen und bekannten Lieferanten**, nicht aus dem
Ordnerinhalt (Regel P-06). Ein Ordner zeigt nur, was zufällig abgelegt wurde.

## Schritt 1 — Erwartung aufbauen

Drei Quellen:

1. **Zahlungsmeldungen** des Zeitraums aus den Postfächern laut Context (Bank, Karte,
   Zahlungsdienste). Je Zahlung: Datum, Empfänger, Betrag, Währung.
2. **Wiederkehrende Lieferanten** aus `COMPANY_CONTEXT.md`, auch ohne Zahlungsmeldung —
   manche rechnen per Sammellastschrift oder Guthaben ab (Muster M-09).
3. **Ausgangsrechnungen** aus dem Ausgangsordner und dem Buchhaltungssystem.

Ruft `match-receipts` dich auf, ist die Erwartung vorgegeben: die Kontoumsätze mit Status
`beleg_fehlt` oder `kategorie_ohne_beleg` aus `70-umsaetze.jsonl`. Dann nur diese, ohne
Lieferantenliste und Ausgangsseite, und je Eintrag die `umsatz_id` mitführen.

Beachte dabei:
- Ein Umsatz `kategorie_ohne_beleg` — lexoffice hat ihn per angenommenem Kategorie-Vorschlag
  gebucht, ohne den Beleg, der dazugehört (`docs/LEXOFFICE_UI.md`, „Kontoumsätze und Belege
  lesen“) — ist nicht erledigt. Seinen Beleg suchst du wie jeden anderen; findet ihn keine
  Stufe, ist er `fehlt` wie jeder andere, mit der Ursache „Kategorie-Buchung ohne Beleg“ in
  `begruendung`. So zählt Gate A ihn als fehlenden Beleg.
- Guthabenaufladungen sind **keine** Belege (E-11) — sie erzeugen keine Erwartung auf einen
  Beleg in gleicher Höhe, sondern den Hinweis auf eine spätere periodische Rechnung.
- Lieferanten mit Muster M-08 rechnen verspätet ab → Status `noch_nicht_ausgestellt` (E-12).
- Ausschlussliste anwenden (E-13): Fremdbelege erzeugen keine Erwartung.

## Schritt 2 — Bezugsweg je erwartetem Beleg

Jede Erwartung braucht einen Weg, auf dem der Beleg zu holen ist — **bevor** gesammelt wird.
Ein Lieferant ohne bekannten Weg ist kein Beleg, der „fehlt", sondern einer, dessen Weg du
noch nicht kennst.

1. **Lieferant im Context** → `beleg_quelle` und `portal` übernehmen.
2. **Lieferant neu oder ohne `portal`** → Weg ermitteln:
   - Zahlungsempfänger normalisieren: Präfixe der Zahlungsabwickler abschneiden
     (`LINK.COM*`, `PAYPAL *`, `GOOGLE *`, `SumUp *`, `*STORE`) und den eigentlichen Händler
     nehmen. Läuft die Zahlung über einen Zahlungsdienst (PayPal, Stripe Link), steht der
     Händler in dessen Zahlungsbeleg im Postfach.
   - Absender des Händlers im Postfach suchen (beliebige Mail, nicht nur Rechnungen). Links
     auf Konto, Billing oder Rechnungen in diesen Mails sind der Portalweg.
   - Sonst die Abrechnungsseite des Anbieters öffnen (Konto → Billing/Abrechnung/Rechnungen).
   - Ladengeschäft, Gastronomie, Veranstaltung ohne Konto → `bezugsweg: papier`; dann kann
     nur der Mensch den Beleg liefern. Das ist ein eigener Status, kein `fehlt`.
3. Ermittelte Wege **sofort in den Context zurückschreiben** (`beleg_quelle`, `portal`,
   `login`). Der nächste Lauf darf dieselbe Suche nicht noch einmal brauchen.

Mail allein ist kein Weg, sondern ein Versuch: Auch bei `beleg_quelle: Mail` gehört ein
`portal` in den Context, für den Monat, in dem die Mail ausbleibt oder an eine andere
Adresse ging.

## Schritt 3 — Login-Check sofort, ohne zu blockieren

Gleich nach Schritt 2, **bevor** gesammelt wird: Logins hängen an einem Menschen. Er soll als
Erstes davon wissen, und der Lauf arbeitet in der Zwischenzeit weiter.

Öffne die Tabs **aller** Portale aus Schritt 2, die für die Belege dieses Zeitraums gebraucht
werden — auch die neu ermittelten —, in einem Zug (ein Browser-Aufruf oder alle Aufrufe in einer
Antwort). „Gebraucht“ heißt: jeder erwartete Beleg, der in diesem Moment weder im Belegordner
noch im Buchhaltungssystem liegt — **auch bei `beleg_quelle: Mail`**. Ob die Mail kommt, weißt
du erst nach Stufe 3; wer dann erst das Portal öffnet, braucht eine zweite Login-Runde. Öffne
außerdem je Postfach aus `mail.konten` einen Tab (auch die nicht verbundenen), damit auch dort
nur einmal angemeldet wird. Warte einmal, dann bestimme je Tab den Status:

| Status | Erkennung |
|---|---|
| `session_ok` | Zielseite lädt mit Inhalt |
| `login_noetig` | Weiterleitung auf eine Anmeldemaske |
| `domain_gesperrt` | Navigation wird von der Browser-Erweiterung abgelehnt |

Die dritte Lage ist **kein** Login-Problem. Lehnt die Erweiterung mit „safety restrictions“
ab (fest gesperrte Seiten, etwa patreon.com oder die Einstellungen von claude.ai), lässt sie
sich auch nicht freigeben — weder in den Erweiterungseinstellungen noch per Login. Dann:
sofort die Postfächer nach der Zahlungsmail des Anbieters durchsuchen; findet sich nichts,
gehört der Beleg **mit Lösungsvorschlag** in die erste gebündelte Bitte: direkter Link zur
Rechnungsseite, damit der Mensch ihn in einem Klick selbst lädt, oder — bei Kleinbeträgen —
Eigenbeleg als Empfehlung. Trag die Sperre beim Lieferanten im Context ein
(`beleg_quelle: manuell — Erweiterung gesperrt`), damit der nächste Lauf sie nicht neu
entdeckt. Melde eine Sperre nie nur als Randnotiz.

Schreibe `05-login-bedarf.md` und lege **alle betroffenen Tabs gleichzeitig offen**. Dann
eine einzige Anforderung an den Nutzer, nicht fünf nacheinander — als Nachricht und zusätzlich
als Push-Nachricht (`PushNotification`, ein Satz: welche Portale auf ihn warten):

```
Portal      Status            Betrifft                 Tab
<name>      login_noetig      <n> Rechnungen, ~<x> €   offen
<name>      domain_gesperrt   <n> Rechnungen           Freigabe nötig
```

In dieselbe Anforderung gehören die Belege, die du nicht selbst holen kannst
(`domain_gesperrt`, Konten anderer Personen, Papierbelege): mit der Frage, ob der Mensch sie
lädt, ob sie privat sind oder ob ein Eigenbeleg genügt. Eine zweite Login-Bitte im selben Lauf
ist ein Befund: Trag ins Laufprotokoll ein, welches Portal gefehlt hat und warum, und schreib
seinen `portal` in den Context.

**Warte nicht darauf.** Arbeite währenddessen Schritt 4 Stufe 1 bis 3 ab — Belegordner,
Buchhaltungssystem, Postfach — und prüfe danach die Tabs erneut.

**Begleiteter Lauf:** Fehlen danach noch Logins und sind Portale die letzte offene Quelle,
stell **eine** blockierende Rückfrage (AskUserQuestion) mit den übrigen Portalen. Nach der
Rückmeldung erneut prüfen, weiter.
**Unbeaufsichtigter Lauf:** keine Rückfrage. Hol alles Erreichbare, markiere den Rest als
`portal_login_noetig` und trage ihn ins Offene-Punkte-Register ein.

Gib niemals Zugangsdaten ein (P-02).

## Schritt 4 — Belege zusammentragen

In dieser Reihenfolge, weil jede Stufe billiger ist als die nächste. Gesucht wird **je
erwartetem Beleg**, nicht einmal pauschal für den Zeitraum:

1. **Belegordner** — was schon da ist
2. **Buchhaltungssystem** — Belege, die dort schon liegen, auch unter „zu prüfen"; mit dem
   Werkzeug, siehe unten
3. **Postfächer** — siehe unten
4. **Portale** — jeder Beleg, der nach Stufe 1–3 noch fehlt, über den Weg aus Schritt 2,
   gebündelt (unten)

### Buchhaltungssystem: `tools/lexoffice.py holen`

`<Kit>` ist der absolute Pfad des Plugins: die Zeile „Base directory for this skill“ dieser
Skill, zwei Ebenen darüber. Ein relativer Pfad läuft im Mandantenprojekt ins Leere, dort liegt
kein `tools/`. `<lauf>` ist der absolute Pfad des Laufordners
`<Projektwurzel>/.claude/bookkeeping-log/<zeitraum>`.

```bash
python3 "<Kit>/tools/lexoffice.py" holen --zeitraum <JJJJ-MM> \
    --ziel "<lauf>/belege/" --api-log "<lauf>/42-api.jsonl" \
    --schluessel-dienst <api_schluessel_dienst> [--von JJJJ-MM-TT --bis JJJJ-MM-TT]
```

Statt durch die Belegliste zu klicken: Das Werkzeug holt die Eingangsrechnungen und
Gutschriften des Zeitraums in jedem Status samt Originaldatei — meist PDF mit Textebene — nach
`belege/` des Laufs und schreibt die Zuordnung Datei → Beleg-ID nach `belege/lexoffice.jsonl`.
Daran erkennen `receipt-reader` und `record`, dass ein Beleg schon im System liegt: Er wird
dann fertiggestellt statt ein zweites Mal hochgeladen. Vorhandene Dateien überschreibt es
nicht, ein zweiter Aufruf ist unschädlich. `--von`/`--bis` ersetzen das Datumsfenster, das
sonst der Zeitraum ist.

Die Dateien heißen `lx_<lieferant>_<JJJJ-MM-TT>_<belegnr>[_<n>].<endung>`; ohne Belegnummer
stehen dort die ersten 8 Zeichen der Beleg-ID, `_<n>` ab der zweiten Datei eines Belegs. Tragen
zwei Belege dieselbe Nummer, dasselbe Datum und denselben Kontakt, unterscheidet sie ein
angehängtes `_<erste 8 Zeichen der ID>`.

Je Datei steht eine Zeile mit `status` auf stdout:

| Status | Bedeutung | Weiter |
|---|---|---|
| `gespeichert` | neu nach `belege/` abgelegt | geholt |
| `vorhanden` | lag schon dort, nichts überschrieben | geholt |
| `fehlgeschlagen` | Beleg oder Datei nicht lesbar, Grund in `begruendung` | nicht geholt: Der Beleg läuft weiter über Postfach und Portale, den Grund nennst du im Bericht |
| `ohne_datei` | der Beleg liegt in lexoffice ohne Dokument | nicht geholt wie oben, dazu ein Prüffall im Bericht |

Exit 0 heißt durchgelaufen, auch wenn einzelne Dateien `fehlgeschlagen` oder `ohne_datei` sind;
die Zusammenfassung steht auf stderr. Endet es anders, oder fehlt
`buchhaltungssystem.api_schluessel_dienst` im Context, sieh die Belegliste wie bisher in der
Oberfläche durch und nenn das im Bericht.

### Postfachsuche

Eine Sammelsuche nach „Rechnung OR invoice" mit Anhang findet nur einen Teil: Viele Anbieter
schicken die Rechnung als HTML-Mail oder als Link, und eine Trefferseite ist nach 50 Treffern
zu Ende.

- Je Beleg suchen: Händlername **und** Absenderdomain, Zeitfenster Zahlungsdatum −10 bis
  +3 Tage, wahlweise der Betrag (`"99,00" OR "99.00"`).
- **Alle Suchen in einem Zug parallel:** je erwartetem Beleg eine Suche, alle als mehrere
  Werkzeugaufrufe in einer Antwort; die Anhänge der Treffer ebenso parallel laden. Keine Suche
  hängt von einer anderen ab, und jede Runde einzeln kostet Wartezeit.
- **Nicht** auf `has:attachment` einschränken. Eine HTML-Rechnung oder Bestellbestätigung mit
  Pflichtangaben ist ein Beleg; eine Mail mit Download-Link führt zum Beleg.
- Alle Empfängeradressen aus dem Context abdecken (`mail.konten[].empfaengt`). Ein verbundenes
  Postfach empfängt oft mehrere Adressen und Weiterleitungen — dass eine Adresse nicht als
  eigenes Konto verbunden ist, heißt nicht, dass ihre Mails fehlen.
- Treffer seitenweise abarbeiten, bis keine Folgeseite mehr kommt.
- Eine Rechnung, die nur als HTML-Mail existiert, sicherst du als PDF: Kopf mit Absender,
  Empfänger, Datum und Gmail-Nachrichten-ID, darunter der Mailtext unverändert, umgewandelt
  mit `cupsfilter`. So bleibt sie hochladbar und auf die Mail zurückführbar.
- Eine Zahlungsmail mit Link zur Rechnung („receipt here“) ist ein Wegweiser, kein Beleg: den
  Bezugsweg ins Portal daraus ableiten (Schritt 2).

### Portale gebündelt

Nach der zweiten Prüfung der Tabs (Schritt 3), für die Belege, die nach Stufe 1–3 noch fehlen.
Klick für Klick kostet jede Aktion eine eigene Runde mit Bildschirmabzug und Pause:

- Alle Portale mit fehlenden Belegen in einem Zug ansteuern, direkt auf die Rechnungsseite aus
  `portal` im Context — nicht über Startseite und Menü.
- Je Portal die Download-Schritte als **einen** Browser-Aufruf statt Klick für Klick, etwa ein
  Skript im Seitenkontext, das die Rechnungen des Zeitraums der Reihe nach herunterlädt.
- Statt fester Pausen nach jeder Aktion: einmal nach dem Laden warten, dann prüfen, ob das
  Element da ist. Eine feste Pause ist entweder zu lang oder zu kurz.
- Die Downloads am Ende in einem Schritt ablegen: je Datei eine Kopie mit Namen nach Schema im
  Belegordner (unten). Kopieren, nicht verschieben — `mv` in den Belegordner sperrt
  `hooks/guard-originale.py` (P-05).

### Wann `fehlt` zulässig ist

Erst wenn **alle** Stufen versucht wurden. Halte je Eintrag fest, was versucht wurde:

```
versucht    ordner, system, mail:<suchanfrage>, portal:<url> → <ergebnis>
```

Ein `fehlt` ohne Portalversuch ist ein Fehler der Sammlung, kein Ergebnis — ausgenommen
`bezugsweg: papier`.

Neue Dateien legst du nach dem Namensschema aus dem Context im Belegordner ab. Originale
werden nicht verändert (P-05): Wenn ein Anbieter einen kryptischen Dateinamen liefert, lege
eine Kopie mit sprechendem Namen an oder vermerke die Zuordnung — benenne das Original nicht
um, wenn der Context `originale_unveraendert: true` setzt.

Bei Portalen, die PDFs nur im Browser-Viewer anzeigen: Hinweis auf die Browsereinstellung
geben, statt zu versuchen, den Viewer zu bedienen — dessen Bedienleiste ist nicht erreichbar.

## Schritt 5 — Soll-Liste schreiben

`.claude/bookkeeping-log/<zeitraum>/10-soll-liste.md`:

```
quelle        zahlung | lieferantenliste | ausgangsordner
lieferant
erwartet_am   Datum oder Zeitraum
betrag        falls bekannt, mit Währung
status        vorhanden | fehlt | portal_login_noetig | domain_gesperrt | papier
              | noch_nicht_ausgestellt | kein_beleg_erwartet | ausgeschlossen
bezugsweg     mail:<absender> | portal:<url> | papier | system
datei         Pfad, falls vorhanden
versucht      bei fehlt: jede Stufe mit Ergebnis (Schritt 4)
begruendung   bei allem außer "vorhanden"; aus einem Umsatz kategorie_ohne_beleg mit der
              Ursache „Kategorie-Buchung ohne Beleg“
```

## Schritt 6 — Offene Punkte fortschreiben

Lies `.claude/bookkeeping-open-items.md`, hake Erledigtes ab und trage Neues ein. Ohne
dieses Register wird eine Rechnung, die erst im Folgemonat erscheint, nie wieder gesucht.

## Rückgabe

```
Zeitraum <x>: <n> Belege erwartet, <v> vorhanden, <f> offen
Offen:
  <lieferant> — <status> — <versucht> — <begruendung>
Prüffälle: <lexoffice-Beleg ohne Dokument — ID, Nummer, Lieferant>
Neu ermittelte Bezugswege (in den Context geschrieben): <Liste>
Zahlungen ohne Belegerwartung: <Liste mit Grund, z. B. Guthabenaufladung>
Ausgeschlossen: <Liste>
```
