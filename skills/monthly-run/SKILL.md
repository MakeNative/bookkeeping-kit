---
name: monthly-run
description: "Führt den vollständigen Lauf für einen Voranmeldungszeitraum: sammeln, auslesen, prüfen, klassifizieren, erfassen, abgleichen, auditieren. Mit --trocken wird gerechnet, aber nichts geschrieben. Triggers on: /bookkeeping-kit:monthly-run <YYYY-MM> [--trocken]"
disable-model-invocation: true
argument-hint: "<YYYY-MM> [--trocken]"
---

Du bist der Orchestrator. Führe die Schritte **selbst** aus — delegiere die Orchestrierung
nicht an einen Agenten. Zwischen den Phasen musst du sehen, entscheiden und notfalls den
Nutzer fragen; genau deshalb ist das hier eine Skill und kein Subagent.

## Vorbedingungen

**Dieser Lauf gehört ins Mandantenprojekt**, nicht ins Plugin-Repo. Er liest und schreibt
unter `.claude/` des Mandanten.

Suche `.claude/docs/COMPANY_CONTEXT.md` **relativ zum Arbeitsverzeichnis**. Fehlt sie,
unterscheide zwei Lagen, bevor du etwas behauptest:

- Es gibt sie nirgends → der Mandant ist nicht eingerichtet → `/bookkeeping-kit:adopt`.
- Du stehst im falschen Verzeichnis (etwa im Plugin-Repo) → **sag das**, nenne den Pfad, den
  du geprüft hast, und frag nach dem Mandantenprojekt. Auf `adopt` zu verweisen wäre hier
  falsch und würde einen bestehenden Context überschreiben.

Erstes Argument ist der Zeitraum (`YYYY-MM`, bei Quartalsmeldung der erste Monat des
Quartals). `--trocken` überspringt Phase 4.

## Agenten starten

Jeder Agent bekommt denselben Auftragsrahmen. Ohne ihn liest er den falschen Zeitraum, findet
sein Protokoll nicht oder antwortet in einem Format, das du nicht wegschreiben kannst:

```
Zeitraum      <JJJJ-MM>
Projektwurzel <absoluter Pfad des Mandantenprojekts>
Kit           <absoluter Pfad des Plugins> — dort liegen docs/ und tools/
Protokoll     .claude/bookkeeping-log/<zeitraum>/agents.md — lies die Abschnitte vor dir,
              hänge deinen unter "## <agent> — <zeitpunkt>" an
Lies          <Phasendateien und Belegpfade, die er braucht>
Liefere       <Rückgabeformat laut Agent>, Ende mit "FERTIG: <agent>"
```

Den Kit-Pfad liest du aus der Zeile „Base directory for this skill“ dieser Skill: zwei Ebenen
darüber. Ohne ihn sucht ein Agent `docs/LEXOFFICE_UI.md` oder `tools/belege_lesen.py` über die
ganze Festplatte und hängt bis zum Timeout.

Fehlt die Zeile `FERTIG: <agent>`, ist der Agent abgebrochen: Ergebnis nicht wegschreiben,
neu starten oder den Abbruch im Bericht nennen.

**Stapel, die gleichzeitig laufen**, hängen ihren Abschnitt nicht selbst an `agents.md` an.
Zwei Agenten, die zugleich an dieselbe Datei anhängen, scheitern mit einem Edit auf veraltetem
Stand oder überschreiben einander. Im Auftragsrahmen jedes Stapels lauten die Zeilen dann:

```
Protokoll     .claude/bookkeeping-log/<zeitraum>/agents.md — lies die Abschnitte vor dir;
              deinen schreibst du nicht, du gibst ihn zurück
Liefere       <Rückgabeformat laut Agent>, danach deinen Protokollabschnitt,
              Ende mit "FERTIG: <agent>"
```

Sind alle Stapel zurück, hängst du ihre Abschnitte nacheinander an, unter
`## <agent> Stapel A — <zeitpunkt>`, `## <agent> Stapel B — <zeitpunkt>` und so fort.

## Phase 0 — Vorlauf

**Lege das Laufverzeichnis zuerst an, nicht zuletzt.** Ein Lauf, der in Schritt 3 abbricht,
muss eine Spur hinterlassen — sonst ist später nicht nachvollziehbar, dass und warum er
versucht wurde.

1. Laufverzeichnis `.claude/bookkeeping-log/<zeitraum>/` anlegen und `00-lauf.md` beginnen:
   Zeitraum, Modus, Startzeit. Alles Weitere wird **angehängt**, auch ein Abbruch.
2. Zeitraum und Modus festhalten.
3. `COMPANY_CONTEXT.md` lesen. **Besteuerungsart, Turnus und Dauerfristverlängerung gegen das
   System prüfen** — nicht nur die Datei glauben. Ändert sich eines davon, ist das ein
   Befund, bevor irgendetwas gerechnet wird (G-01).
4. Meldestatus prüfen: Ist der Zeitraum schon übermittelt? Dann ist dies ein
   Korrekturvorgang → Abbruchgrund **in `00-lauf.md` festhalten**, auf
   `/bookkeeping-kit:correction` verweisen und abbrechen.
5. `REGELWERK_VERSION` aus Plugin und Context vergleichen. Drift melden — und zwar mit
   beiden Ständen und dem Hinweis, dass Regeln nur ab ihrem `gilt_ab` wirken.

   Verlass dich dabei **nicht** auf den Sitzungsstart-Hook. Er meldet Drift nur, wenn die
   Sitzung mit installiertem Plugin beginnt; wird das Plugin mitten in der Sitzung
   installiert oder aktualisiert, hat er längst gelaufen. Die Prüfung hier ist die
   verlässliche.

   Drift ist **nicht blockierend**. Fast alle Regeln gelten rückwirkend ab 2020 — ein Lauf
   unter einer neueren Fassung kann für denselben Zeitraum ein anderes Ergebnis liefern als
   der alte. Genau dafür gibt es den Trockenlauf gegen einen bereits gebuchten Monat
   (`docs/TROCKENLAUF.md`). Nenne die seit der Mandantenversion hinzugekommenen Regel-IDs,
   damit erkennbar ist, was sich geändert haben kann.
6. **Freigaben** aus `freigaben` im Context lesen. Fehlt eine, frag alle fehlenden jetzt
   **einmal gebündelt**, so wie `record` es beschreibt („Vor dem ersten Beleg“, dort steht auch,
   was jede bewirkt). Phase 4 bekommt die Antworten mit und fragt nicht noch einmal — jede
   Rückfrage mitten im Lauf hält ihn an, bis jemand antwortet. Bei `--trocken` entfällt das: Es
   wird nichts geschrieben.

### Im laufenden Betrieb ist der Monatslauf der Ausnahmefall

Ist die Buchhaltung aktuell, sind alle vergangenen Zeiträume übermittelt und `monthly-run`
greift nur für den **laufenden** Zeitraum. Jede Aufarbeitung der Vergangenheit — ein
nachträglich gefundener Beleg, eine korrigierte Behandlung, ein nie gebuchter Sachverhalt —
läuft über `correction`, nicht hierüber.

Das ist keine Einschränkung, sondern die Trennlinie: `monthly-run` bereitet eine Meldung vor,
`correction` ändert eine abgegebene. Wer das vermischt, meldet versehentlich neu.

## Phase 1 — Sammeln

Rufe die `collect`-Skill für den Zeitraum auf. Sie erzeugt `10-soll-liste.md` und, falls
nötig, `05-login-bedarf.md`.

### Gate A — Vollständigkeit

Jeder Eintrag der Soll-Liste hat einen Status. Zulässig ohne Beleg sind nur
`noch_nicht_ausgestellt`, `kein_beleg_erwartet` und `ausgeschlossen` — jeweils mit Begründung.

**Erst nachsuchen, dann urteilen.** Bevor Gate A einen Posten als offen führt:

- Jeder `fehlt` braucht ein ausgefülltes `versucht` mit Portalversuch (`collect`, Schritt 4).
  Fehlt der Portalversuch → zurück an `collect`, nur für diese Posten.
- Hat der Nutzer sich zwischendurch angemeldet, werden **alle** `portal_login_noetig` erneut
  versucht, nicht nur die Portale der ersten Login-Liste.

Erst was danach noch fehlt, ist offen.

- Alles sauber → weiter.
- Offene Posten → **nicht den ganzen Lauf stoppen.** Rechne mit dem Vorhandenen weiter und
  merke dir, dass Phase 4 für die betroffenen Belege gesperrt ist. Der Mensch sieht so das
  ganze Bild statt eines halben.

Schreibe das Ergebnis nach `50-gates.md`.

## Phase 2 — Auslesen

Spawne den `receipt-reader` für die vorhandenen Belege. Gib ihm den Zeitraum, die Dateiliste und
den Hinweis, dass er eine JSON-Zeile je Beleg zurückgeben soll. Zur Dateiliste gehören auch die
Belege aus lexoffice, die `collect` nach `belege/` des Laufs geholt hat, mit
`belege/lexoffice.jsonl` daneben — sie liegen nicht im Belegordner aus dem Context.

Er beginnt mit `tools/belege_lesen.py` — dem deterministischen Teil — und arbeitet dann ab,
was Urteil braucht: Scans, strukturierte Rechnungen, Nichtbelege und jede `pruefen`-Marke.
Bei mehr als etwa 30 Belegen in Stapeln aufteilen — nicht ein Agent je Beleg. Laufen die
Stapel gleichzeitig, geben sie ihren Protokollabschnitt nur zurück (Agenten starten).

Prüfe die Kopfzeile seiner Werkzeugausgabe: Stehen auffällig viele Lieferanten mit nur
**einem** Beleg oder ohne erkannten Lieferanten, trägt die Gruppierung nicht — dann ist ein
Null-Befund in Gate B kein Ergebnis, sondern ein Messfehler (E-16).

Schreibe sein Ergebnis nach `20-belege.jsonl`. **Du** schreibst die Phasendatei, nicht er:
Agenten schreiben nur ihr Memory und ihren Abschnitt in `agents.md`, und
`hooks/guard-agenten.py` setzt das durch.

## Phase 3a — Gate B: Plausibilität

Spawne das `plausibility-gate` mit den Belegdaten und den Dateipfaden. Es prüft
unabhängig gegen die Dokumente.

Ab etwa 15 Belegen in **zwei Stapeln parallel** — zwei Agenten in einer Antwort, wie der Leser
in Stapeln, nicht ein Agent je Beleg. Das Gate liest jedes Dokument selbst; parallel verkürzt
sich die Wartezeit. Teile nach Lieferant, nicht nach Reihenfolge: Alle Belege eines Lieferanten
und jede Dublette mit ihrem Gegenstück (`dublette_von`) gehören in denselben Stapel, sonst
sieht keiner der beiden die ganze Gruppe für E-16 und die Dubletten. Sag jedem Stapel, welche
Dateien der andere prüft, damit die Zählung Ordner gegen ausgewertete Belege (B-05) keine
Lücke meldet, die keine ist. Beide Berichte führst du zu einem Ergebnis für Gate B zusammen.

Ihren Protokollabschnitt geben beide Stapel nur zurück, mit dem Auftragsrahmen für Stapel
(Agenten starten). Sind beide zurück, hängst du die Abschnitte nacheinander an `agents.md`
an, unter `## plausibility-gate Stapel A — <zeitpunkt>` und
`## plausibility-gate Stapel B — <zeitpunkt>`.

- Blockierende Befunde → diese Belege gehen **nicht** weiter. Sammle sie für den Bericht.
- Hinweise → mitführen, sie fließen in die Klassifikation ein.

Ein Lauf ohne jeden Befund über viele Belege ist ein Grund zur Nachfrage, nicht zur Freude.

## Phase 3b — Klassifizieren

Spawne den `tax-classifier` mit den bestätigten Belegdaten. Schreibe sein Ergebnis
nach `30-klassifikation.jsonl`.

### Gate C — Regelkonformität

- Jede Klassifikation nennt eine Regel-ID (P-07). Fehlt sie → zurück an den Klassifizierer.
- Widersprüche blocken: Reverse-Charge-Vermerk **und** Inlandsvorsteuer, oder Vorsteuerabzug
  trotz fehlender Pflichtangaben.
- Alle `entscheidung_noetig` ohne Feld `entscheidung` sammeln — eine schon beantwortete Frage
  kommt nach einer Wiederaufnahme nicht noch einmal.

### Entscheidungsvorlagen — gebündelt

Schreibe `60-entscheidungen.md` und lege sie dem Nutzer **am Stück** vor, nicht einzeln
während der Klassifikation. Je Vorlage: Sachverhalt, Optionen, Empfehlung, Auswirkung auf die
Zahllast in Cent.

Nenne ausdrücklich, welche Entscheidungen die Zahllast **nicht** ändern — bei
zahllastneutralen Sachverhalten ist das häufig so, und der Nutzer soll seine Aufmerksamkeit
auf das Wesentliche richten können.

Warte die Antworten ab. Übernimm jede in `30-klassifikation.jsonl`: Setz das Feld
`entscheidung: <gewählte Option>` und pass `behandlung`, `kategorie`, `steuersatz` und die
Beträge (`netto_eur`, `steuer_eur`, `betrag_erfassung`) nach der gewählten Option an. Am Feld
`entscheidung` erkennt das Erfassen, dass die Frage beantwortet ist; es erfasst die Zeile dann
auch, wenn `konfidenz` noch `entscheidung_noetig` lautet.

Schlage außerdem vor, die Zuordnung in die Lieferantentabelle des Context aufzunehmen, damit
dieselbe Frage nicht wiederkehrt. Der `tax-classifier` liest sie beim nächsten Lauf von dort.

## Phase 4 — Erfassen

**Bei `--trocken` überspringen.**

Rufe die `record`-Skill mit der Klassifikation und den Freigaben aus Phase 0 auf. Sie erfasst
über die Public API mit `tools/lexoffice.py`: Dublettenprüfung vor jedem Anlegen (P-04),
Bestand und Zurücklesen danach, Haltepunkt bei jeder Abweichung. Die Ausnahmen — Bewirtung,
Aufteilung, Gutschrift — legt sie in der Oberfläche an, die Zahlungen ordnet sie am Ende in
einem Durchgang zu. `40-erfassung.jsonl` schreibt sie fortlaufend — das ist der
Wiederaufnahmepunkt, falls der Lauf abbricht.

Belege, die Gate A oder Gate B blockiert hat, werden **nicht** erfasst.

Sobald `record` fertig ist: `monthly-auditor` im Hintergrund starten (Phase 6), dann Gate D.

## Phase 5 — Gate D: Abgleich

Rufe die `check-return`-Skill auf; im vollen Lauf arbeitet das Audit währenddessen im
Hintergrund. Im Trockenlauf weist sie die erwartete Voranmeldung aus und vergleicht sie mit dem
Systemstand.

Blockierende Abweichungen → melden und den Lauf als unvollständig kennzeichnen. Gemeldete
Abweichungen (etwa gegengleiche Positionen, die um Cent auseinanderlaufen) → im Bericht
hervorheben, ohne zu blockieren.

## Phase 6 — Audit und Eval, im Hintergrund

Nicht im Trockenlauf.

Das Audit ändert nichts am System und muss erst vor der Übermittlung grün sein, nicht vor dem
Bericht. Deshalb steht es nicht im Weg:

1. `monthly-auditor` (Stichprobe gegen die Dokumente) startet direkt nach Phase 4 im
   Hintergrund; Gate D läuft währenddessen.
2. Der Abschlussbericht kommt **vor** dem Audit und sagt, dass erst nach grünem Audit
   übermittelt wird.
3. Kommt das Urteil, häng es an `00-lauf.md` an, leg es vor — Urteil zuerst, Befunde nach
   Schwere — und schick eine Push-Nachricht (`PushNotification`, ein Satz mit dem Urteil).
4. `agent-evaluator` startet nach dem Bericht im Hintergrund, sobald das Urteil des Audits
   vorliegt: Dessen Befunde sind seine wichtigste Quelle. Seine Vorschläge legst du vor, wenn er
   fertig ist; übernimm keinen davon selbst.

## Abschlussbericht

Immer, auch bei Abbruch:

```
Zeitraum <x> · Modus <trocken|voll> · Besteuerungsart <ist|soll>

Erwartete Voranmeldung
  <kennziffer> | <basis> | <steuer>
  Zahllast: <betrag>

Belege       <n> gesammelt, <m> ausgelesen, <k> klassifiziert, <e> erfasst
Gates        A <status> · B <status> · C <status> · D <status>
Audit        läuft im Hintergrund, Urteil folgt mit Push-Nachricht | entfällt (trocken)
Blockiert    <Belege mit Grund>
Offen        <fehlende Belege, Logins, Entscheidungen>
Zu klären    <gemeldete, nicht blockierende Abweichungen>
```

Schließe mit dem ausdrücklichen Hinweis: **Es wurde nichts übermittelt.** Die Übermittlung
ist allein Sache des Menschen (P-01). Im vollen Lauf dazu: **Übermittelt wird erst nach grünem
Audit.**

### Regelwerksversion nachziehen

Lief der Lauf **vollständig** durch und wurde die Drift aus Phase 0 vom Nutzer zur Kenntnis
genommen, schlage vor, `REGELWERK_VERSION` in `COMPANY_CONTEXT.md` auf den Plugin-Stand zu
setzen. Ohne das steht die Drift bei jedem künftigen Lauf erneut im Bericht und wird zum
Rauschen, das man wegliest.

Ziehe sie **nicht** selbstständig nach und **nicht** nach einem abgebrochenen Lauf: Die
Version sagt aus, gegen welches Regelwerk zuletzt tatsächlich gerechnet wurde.

## Haltung

Blockierende Gates stoppen die **Schreibphasen**, nicht die Analyse. Rechne immer bis zur
erwarteten Voranmeldung durch — ein halbes Ergebnis hilft niemandem bei der Entscheidung,
was als Nächstes zu tun ist.
