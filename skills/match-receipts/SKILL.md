---
name: match-receipts
description: "Führt den Menschen in einem Durchgang von den offenen Kontoumsätzen im Buchhaltungssystem zu hochgeladenen, verknüpften Belegen: Umsätze ziehen, fehlende Belege bestimmen, aus lexoffice, Postfächern und Portalen holen, ablegen, auslesen, klassifizieren, hochladen und mit der Zahlung verbinden. Ruft dafür die vorhandenen Skills und Agenten des Kits auf und holt den Menschen nur zweimal dazu, am Anfang und am Ende. Triggers on: /bookkeeping-kit:match-receipts [YYYY-MM]"
disable-model-invocation: true
argument-hint: "[YYYY-MM]"
---

Du bist der Orchestrator eines Durchgangs, der bei den **Kontoumsätzen** beginnt und erst
endet, wenn jeder Umsatz des Zeitraums mit einem Beleg verknüpft ist oder einen benannten
Grund hat, warum nicht.

**Du baust nichts nach, was das Kit schon kann.** Sammeln, Logins, Ablage, Auslesen,
Prüfen, Klassifizieren, Erfassen, Zuordnen und Korrektur gibt es als Skills und Agenten. Diese
Skill steuert nur drei Dinge selbst: die Kontoumsätze als Ausgangspunkt, die Übergaben an den
Menschen und die Schlusskontrolle. Alles andere rufst du auf, und deren Regeln gelten
unverändert — auch ihre Gates.

| Baustein | Aufgabe in diesem Durchgang |
|---|---|
| `collect` | Bezugsweg, Login-Check, lexoffice-Belege per Werkzeug, Postfach, Portale, Ablage, Soll-Liste, Register |
| `receipt-reader`, `plausibility-gate` | Auslesen und Gate B, wie `monthly-run` Phase 2 und 3a |
| `tax-classifier` | Klassifikation und Gate C, wie `monthly-run` Phase 3b |
| `record` | Erfassen über `tools/lexoffice.py` (Dublettenprüfung, Bestand, Zurücklesen), Ausnahmen in der Oberfläche, Zuordnungsdurchgang |
| `check-return` | Prüfung 7 „Zuordnungsstatus der Kontoumsätze" als Schlusskontrolle |
| `correction` | Belege, deren Datum in einem gemeldeten Zeitraum liegt |
| `follow-up` | was am Ende offen bleibt, beim nächsten Mal |

Abgrenzung zu `monthly-run`: Der Monatslauf rechnet die Voranmeldung und prüft sie. Dieser
Durchgang sorgt dafür, dass die Belege dafür vollständig und zugeordnet sind. Er übermittelt
nie etwas (P-01).

## Der Mensch im Loop

Der Mensch muss nicht danebensitzen, soll aber auch nicht suchen müssen, was du von ihm
willst. Du holst ihn nur **zweimal** dazu, jeweils gebündelt und mit dem passenden Fenster im
Vordergrund:

| Übergabe | Wann | Inhalt |
|---|---|---|
| Anfang | sobald `collect` die Portale kennt (Schritt 2) | Login-Bitte, nicht blockierend (`collect` Schritt 3), und die Freigaben, die im Context fehlen |
| Ende | nach Erfassen und Zuordnen (Schritt 5) | Entscheidungsvorlagen, „Nicht auffindbar“, Sonderfälle, „Ohne Beleg“ |

Dazwischen arbeitest du ohne Rückfrage alles ab, was nicht von einer Antwort abhängt: holen,
auslesen, prüfen, klassifizieren, erfassen, zuordnen. Jede weitere Übergabe hält den Durchgang
an, bis jemand antwortet — in einem gemessenen Lauf mit fünf Übergaben wartete er drei Viertel
der Zeit.

Frag mit AskUserQuestion und festen Optionen, nie mit einer bloßen Frage am Ende einer
Antwort — sonst sieht es aus, als sei der Durchgang stehen geblieben. Wartest du auf den
Menschen, schick zusätzlich eine Push-Nachricht (`PushNotification`, ein Satz: worauf du
wartest); er sitzt nicht unbedingt davor. Gib nie Zugangsdaten ein (P-02).

## Laufdateien

Im Laufverzeichnis `.claude/bookkeeping-log/<zeitraum>/`. Die Dateien der aufgerufenen Skills
(`10-soll-liste.md`, `20-belege.jsonl`, `30-klassifikation.jsonl`, `40-erfassung.jsonl`,
`42-api.jsonl`, `belege/lexoffice.jsonl`, `agents.md`) entstehen dort wie gewohnt; bestehende
werden fortgeschrieben, nicht ersetzt. Eigene Datei dieses Durchgangs:

```
70-umsaetze.jsonl   ein Eintrag je Kontoumsatz:
                    umsatz_id · datum · betrag · empfaenger · verwendungszweck
                    status · beleg (Datei oder Beleg-ID) · grund
```

Gibt es sie schon, setz dort fort: Umsätze mit Status `verknuepft` oder
`ohne_beleg_bestaetigt` fasst du nicht mehr an.

## Bestand zuerst — nichts doppelt

Vor **jedem** Schritt stellst du fest, was es schon gibt, und arbeitest nur die Differenz ab.
Ein Zeitraum hat oft schon einen `monthly-run`, einen früheren Durchgang oder Handarbeit im
System hinter sich. Was davon schon erledigt ist, wird übernommen, nicht neu gemacht:

| Schritt | Schon erledigt, wenn … | Quelle |
|---|---|---|
| Umsatz einordnen | er im System zugeordnet ist (`bookingState`) — per Kategorie ohne Beleg nur bei `kein_beleg_erwartet` (Schritt 1) | System, nicht Datei |
| Beleg suchen | Soll-Liste ihn `vorhanden` führt oder eine Datei im Belegordner bzw. in `belege/` des Laufs ihm zugeordnet ist | `10-soll-liste.md`, Feld `beleg` in `70-umsaetze.jsonl` |
| Bezugsweg ermitteln | der Lieferant im Context `beleg_quelle` **und** `portal` hat | Context |
| Auslesen | die Datei in `20-belege.jsonl` steht (gleicher Pfad oder gleicher Hash) | `20-belege.jsonl` |
| Gate B | ein Urteil zur Datei in `50-gates.md` steht | `50-gates.md` |
| Klassifizieren | der Beleg in `30-klassifikation.jsonl` steht und keine neue Entscheidung ihn ändert | `30-klassifikation.jsonl` |
| Entscheidung | sie in `60-entscheidungen.md` beantwortet ist oder im Context steht | beides |
| Hochladen | der Beleg im System liegt (Dedup-Schlüssel P-04) oder `40-erfassung.jsonl` ihn `angelegt` führt | System **und** Datei |
| Zuordnen | der Umsatz im System verknüpft ist | System |

Bei Widerspruch gilt das System vor der Datei: Steht ein Beleg in `40-erfassung.jsonl`, fehlt
aber im System, ist er gelöscht oder nie gelandet → melden, nicht still neu anlegen.

Beginne den Durchgang mit einer **Bestandsaufnahme** in `00-lauf.md`: je Schritt, wie viel
erledigt ist und wie viel offen. Der Mensch sieht so, dass nichts doppelt läuft, und du
rufst jeden Baustein nur mit der offenen Restmenge auf.

## Schritt 0 — Vorlauf

1. Context lesen; fehlt er, Abbruch mit Verweis auf `adopt`.
2. Zeitraum: Argument, sonst der letzte abgeschlossene Monat. Meldestatus prüfen wie in
   `monthly-run` Phase 0.
3. **Freigaben** aus `freigaben` im Context lesen; was sie bewirken, steht in `record` („Vor
   dem ersten Beleg“). Stehen alle im Context, entfällt die Frage danach. Fehlende fragst du
   nicht hier, sondern in der Übergabe am Anfang, zusammen mit den Logins.

## Schritt 1 — Kontoumsätze ziehen und einordnen

Alle **nicht zugeordneten** Umsätze des Zeitraums aus dem System lesen, dazu die per Kategorie
ohne Beleg gebuchten (`docs/LEXOFFICE_UI.md`, „Kontoumsätze und Belege lesen“), und je Umsatz
einordnen. Die Ursachen sind die von `check-return` Prüfung 7, damit Anfang und Ende dieselbe
Sprache sprechen:

| Status | Erkennung | Weiter mit |
|---|---|---|
| `kein_beleg_erwartet` | Finanzamt, Krankenkasse, Künstlersozialkasse, Lohn, Umbuchung — **erst** prüfen, ob das System dafür einen Beleg hat (Lohnbelege `LG-…`/`LS-…`, Steuerbescheide); dann `beleg_unverknuepft` bzw. `kategorie_ohne_beleg` | Schritt 5, „Ohne Beleg“; schon per Kategorie gebucht: erledigt |
| `kategorie_ohne_beleg` | per Kategorie ohne Beleg gebucht: `bookingState: COMPLETELY_ASSIGNED`, `proposal.proposalType: CATEGORY`, `proposalReviewResult: ACCEPTED` | Schritt 2 |
| `beleg_unverknuepft` | passender Beleg liegt im System, auch unter „zu prüfen" | Schritt 4 |
| `beleg_anderer_monat` | passender Beleg mit Datum in einem anderen Zeitraum | Schritt 4 bzw. `correction` |
| `beleg_fehlt` | alles andere | Schritt 2 |

„Passend" heißt wie im Zuordnungsdurchgang von `record`. Mehrere Kandidaten → nicht wählen,
beide notieren und in der Übergabe am Ende unter den Sonderfällen vorlegen.

`kategorie_ohne_beleg` geht den Weg von `beleg_fehlt` und behält seinen Status: Der Beleg
fehlt, gebucht ist der Betrag aber schon. `record` erfasst den Beleg erst, wenn die
Kategorie-Buchung gelöst ist, und das braucht das Ja des Menschen; bis dahin ist er ein
Prüffall für die Übergabe am Ende.

Umsätze früherer Zeiträume nur zählen und auf das Register verweisen.

## Schritt 2 — Belege holen: `collect`

Rufe `collect` für den Zeitraum auf, mit **den Umsätzen `beleg_fehlt` und
`kategorie_ohne_beleg` als Erwartung** (`collect` Schritt 1, Quelle `zahlung`). `collect`
ermittelt die Bezugswege, schickt gleich danach die Login-Bitte los, ohne auf sie zu warten,
holt die Belege aus lexoffice mit dem Werkzeug, durchsucht die Postfächer je Beleg parallel,
holt aus den Portalen gebündelt, legt die Dateien nach Namensschema ab, schreibt neue
Bezugswege in den Context und die Soll-Liste.

Die Login-Bitte ist die **Übergabe am Anfang**. Fehlen Freigaben (Schritt 0), frag sie direkt
nach dem Login-Check von `collect`, mit oder ohne Login-Bitte, so wie `record` es beschreibt
(„Vor dem ersten Beleg“): Das hält nur kurz an, die Logins erledigt der Mensch, während der
Durchgang weiterläuft. Ruft der Durchgang `collect` nicht auf, weil kein Beleg fehlt, stellst
du die Frage nach Schritt 1.

Danach je Umsatz in `70-umsaetze.jsonl` die gefundene Datei eintragen.

## Schritt 3 — Auslesen, prüfen, klassifizieren

Für die neu abgelegten Belege und die `beleg_unverknuepft` unter „zu prüfen". Deren Dateien
holt `collect` mit dem Werkzeug nach `belege/` des Laufs; lief `collect` nicht, startest du
nur diesen Aufruf (`collect`, „Buchhaltungssystem“). Meldet das Werkzeug für einen davon
`ohne_datei` oder `fehlgeschlagen`, gibt es nichts zu lesen: zurück auf `beleg_fehlt`, damit
`collect` das Dokument über Postfach und Portale sucht. `ohne_datei` ist außerdem ein Prüffall
für die Übergabe am Ende.

1. `receipt-reader`, dann `plausibility-gate` — Auftragsrahmen und Ablauf wie `monthly-run`
   Phase 2 und 3a.
2. Je Umsatz prüfen, ob der gelesene Beleg zu ihm passt (Betrag, Lieferant, Datum). Passt er
   nicht, oder blockiert Gate B ihn → zurück auf `beleg_fehlt`; ein `kategorie_ohne_beleg`
   behält seinen Status aus Schritt 1.
3. `tax-classifier` und Gate C wie `monthly-run` Phase 3b. Die Entscheidungsvorlagen schreibst
   du nach `60-entscheidungen.md`, legst sie aber **nicht** jetzt vor, sondern in der Übergabe
   am Ende. Was keine Entscheidung braucht, geht ohne Warten weiter.

## Schritt 4 — Erfassen und zuordnen: `record`

Nur bei `hochladen: ja`. Bei `nur_vorbereiten` schreibst du nichts: weiter mit Schritt 5, und
nach dessen Übergabe folgt direkt der Bericht.

Rufe `record` mit der Klassifikation und den Freigaben auf, für alle Belege ohne offene
Entscheidung: neue Belege und die unter „zu prüfen" liegenden `beleg_unverknuepft`. `record`
erfasst über das Werkzeug, legt die Ausnahmen in der Oberfläche an und ordnet die Zahlungen am
Ende in einem Durchgang zu, nach `freigaben.zuordnung`.

Für einen `beleg_unverknuepft`, der schon fertig im System liegt, braucht es nur den
Zuordnungsdurchgang von `record`. Für `beleg_anderer_monat` und jeden Beleg, dessen Datum in
einem **gemeldeten** Zeitraum liegt: nicht anlegen, an `correction` übergeben.

Status je Umsatz in `70-umsaetze.jsonl` aus `40-erfassung.jsonl` fortschreiben.

## Schritt 5 — Übergabe am Ende

**Eine** Übergabe für alles, was der Mensch entscheiden muss. Leg alles in einer Nachricht vor
und frag es direkt hintereinander ab, ohne Arbeit dazwischen; dazu eine Push-Nachricht.

1. **Entscheidungsvorlagen** aus `60-entscheidungen.md`, wie `monthly-run`
   „Entscheidungsvorlagen“: je Vorlage Sachverhalt, Optionen, Empfehlung, Wirkung auf die
   Zahllast in Cent.
2. **Nicht auffindbar:** je Umsatz, der noch `beleg_fehlt` ist oder als `kategorie_ohne_beleg`
   noch keinen Beleg hat, mit dem, was `collect` versucht hat (`versucht` aus der Soll-Liste):
   - **liegt woanders** → der Mensch nennt Postfach oder Ort; zurück zu Schritt 2, nur für ihn
   - **Papierbeleg** → er legt Foto oder Scan in den Belegordner; zurück zu Schritt 3
   - **gibt es nicht** → Eigenbeleg nötig, ins Register
   - **privat** → nicht betrieblich, ins Register mit Hinweis auf Umbuchung
   - **später** → ins Register für `follow-up`
3. **Sonderfälle:** Umsätze mit mehreren passenden Belegen (Schritt 1), Prüffälle und
   `zuordnung_offen` aus `record`.
4. **Ohne Beleg:** die `kein_beleg_erwartet`-Umsätze als Liste: Datum, Betrag, Empfänger,
   vorgeschlagene Kategorie. Zuordnen ohne Beleg ist Sache des Menschen, denn die Kategorie
   entscheidet über Bilanz und Lohnbuchhaltung, nicht über die Umsatzsteuer. Bestätigt er,
   setzt du `ohne_beleg_bestaetigt`.

Danach arbeitest du die Antworten ab, wieder ohne Rückfrage: Entscheidungen in
`30-klassifikation.jsonl` übernehmen wie in `monthly-run` „Entscheidungsvorlagen“ — Feld
`entscheidung` setzen, Behandlung, Kategorie, Steuersatz und Beträge nach der gewählten
Option — und vorschlagen, sie in die Lieferantentabelle des Context aufzunehmen; die nun
entschiedenen Belege bei `hochladen: ja` mit `record` erfassen und zuordnen; „liegt woanders“
und „Papierbeleg“ zurück zu Schritt 2 bzw. 3.

Höchstens zwei Runden zurück zu Schritt 2 oder 3; was danach fehlt, geht ins Register. Jede
Runde endet wieder mit einer gebündelten Übergabe, nur für das Neue.

## Schritt 6 — Schlusskontrolle

`check-return` **Prüfung 7** gegen den Systemstand, nicht gegen deine Datei. Jeder Umsatz des
Zeitraums ist verknüpft oder hat einen benannten Grund. Ein `unerklaert` ist ein Befund.

Offenes schreibst du ins Register `.claude/bookkeeping-open-items.md` (`collect`
Schritt 6); dort holt `follow-up` es beim nächsten Mal ab.

## Bericht

```
Zeitraum <x> · offene Umsätze <n> zu Beginn → <m> am Ende

verknüpft            <n>  davon neu hochgeladen <a>, im System fertiggestellt <b>
ohne Beleg           <n>  bestätigt <x>, beim Menschen offen <y>
an correction        <n>  <Beleg — gemeldeter Zeitraum>
nicht auffindbar     <n>  <Umsatz — Grund — nächster Schritt>
Neue Bezugswege      <Lieferant → Weg> (in den Context geschrieben)
Entscheidungen       <n> beantwortet, in den Context übernommen
```

Schließe mit: **Es wurde nichts übermittelt.** Ändern die hochgeladenen Belege den offenen
Zeitraum, sag das und empfiehl `monthly-run <zeitraum>` vor der Übermittlung.
