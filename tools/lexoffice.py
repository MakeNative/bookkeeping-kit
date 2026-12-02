#!/usr/bin/env python3
"""Belege über die lexoffice Public API erfassen und holen.

Dieses Werkzeug macht den **mechanischen** Teil des Erfassens (Phase 4) und des Sammelns
aus lexoffice: Positionen je Behandlung bilden, vor jedem Anlegen auf Dubletten prüfen
(P-04), den Bestand vorher und nachher zählen, das Gespeicherte zurücklesen, jede Zeile
sofort mitschreiben; dazu die Eingangsbelege eines Zeitraums samt Originaldatei holen.

Warum als Code und nicht als Anweisung an ein Modell: Ein Schreibaufruf lässt sich nicht
zurücknehmen. Eine doppelt angelegte Rechnung muss jemand von Hand suchen und löschen, und
Löschen ist dem Lauf verboten (P-03). Code prüft jeden Beleg gleich, wiederholt nie einen
Schreibaufruf, dessen Antwort ausblieb, und hält bei jeder Abweichung an, statt
weiterzumachen. Getestet wird er gegen eine Attrappe (`tools/selbsttest_lexoffice.py`), nie
gegen ein echtes Konto.

Was dieses Werkzeug **nicht** entscheidet, weil es Urteil braucht:
  - Behandlung, Kategorie und Steuersatz eines Belegs (Klassifikation, E-01 bis E-18)
  - den Euro-Betrag eines Fremdwährungsbelegs (F-01): ohne ihn wird nicht erfasst
  - ob ein Teiltreffer oder ein „zu prüfen“-Beleg derselbe Vorgang ist (P-04)
  - welche von zwei Dubletten im System gelöscht wird (P-03)
  - Bewirtung, Gutschrift und Aufteilung: die bleiben in der Oberfläche
  - die Zuordnung der Zahlungen: dafür hat die Public API keinen Endpunkt
Was es nicht sicher anlegen kann, überspringt es mit Grund und reicht es weiter.

Der Schlüssel kommt aus dem macOS-Schlüsselbund und steht in keiner Ausgabe, keinem
Protokoll und keiner Fehlermeldung.

Aufruf:
    python3 lexoffice.py holen --zeitraum 2026-11 --ziel <lauf>/belege/ \
        --api-log <lauf>/42-api.jsonl [--von JJJJ-MM-TT --bis JJJJ-MM-TT] [--trocken] \
        [--schluessel-dienst lexoffice-api]

    python3 lexoffice.py erfassen --zeitraum 2026-11 \
        --klassifikation <lauf>/30-klassifikation.jsonl --belege <lauf>/20-belege.jsonl \
        --erfassung <lauf>/40-erfassung.jsonl --api-log <lauf>/42-api.jsonl \
        [--lexoffice <lauf>/belege/lexoffice.jsonl] [--projektwurzel <pfad>] \
        [--zu-pruefen-fertigstellen] [--nur <belegnr> ...] [--trocken] \
        [--schluessel-dienst lexoffice-api]

Ausgabe: eine JSON-Zeile je Beleg (bei `holen` je Datei) auf stdout, Zusammenfassung auf
stderr. Exit 0 durchgelaufen (auch mit übersprungenen Belegen), 2 angehalten, 1 Aufruffehler.
"""
import argparse, collections, contextlib, dataclasses, datetime, decimal, http.client, json
import os, pathlib, re, subprocess, sys, time, traceback, unicodedata, uuid, zoneinfo
import urllib.error, urllib.parse, urllib.request

BASIS = "https://api.lexware.io"
BELEGTYPEN = "purchaseinvoice,purchasecreditnote"
SEITE = 250
SEITEN_HOECHSTENS = 400
ABSTAND_S = 0.5
PAUSE_NACH_429_S = 1.0
WIEDERHOLUNGEN_NACH_429 = 3
ZEITLIMIT_S = 60
ANTWORT_ZEICHEN = 2000
FENSTER = datetime.timedelta(days=10)
BERLIN = zoneinfo.ZoneInfo("Europe/Berlin")
CENT = decimal.Decimal("0.01")
NULL = decimal.Decimal(0)

INLAND = ("inland_19", "inland_7", "inland_7+inland_19")
RC_UND_ERWERB = ("§13b_eu", "§13b_drittland", "ig_erwerb", "ig_erwerb_19", "ig_erwerb_7")
OHNE_VORSTEUER = ("kein_vorsteuerabzug", "steuerfrei")
SAETZE_RC_UND_ERWERB = (19, 7)
ERFASST = ("angelegt", "bereits_vorhanden")
GEHALTEN = ("angehalten", "abweichung", "fehlgeschlagen")
# 40-erfassung.jsonl führt bewusst belegnummer und betrag, die Eingaben heißen belegnr und brutto.
# Das Format beschreibt skills/record/SKILL.md; die Datei lesen match-receipts, audit,
# monthly-auditor und agent-evaluator. Kein Formatwechsel: die Wiederaufnahme sucht diese Namen.
ERFASSUNG_BELEGNUMMER, ERFASSUNG_BETRAG = "belegnummer", "betrag"

BELEGZEILE_FELDER = {
    "belegnr": ("belegnr", "belegnummer", "rechnungsnummer"),
    "lieferant": ("lieferant", "lieferant_name"),
    "brutto": ("brutto", "gesamtbetrag", "betrag"),
    "saetze": ("saetze", "summen"),
}
BELEGZEILE_DATUM = ("belegdatum", "rechnungsdatum")

ENDUNGEN = {"application/pdf": "pdf", "image/png": "png", "image/jpeg": "jpg", "image/jpg": "jpg",
            "application/xml": "xml", "text/xml": "xml"}
MEDIENTYPEN = {"pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg",
               "jpeg": "image/jpeg", "xml": "application/xml"}
LESBARE_ANTWORTEN = ("application/json", "application/problem+json", "text/plain", "text/html")

RECHTSFORMEN = {"gmbh", "ug", "haftungsbeschränkt", "ag", "se", "kg", "kgaa", "ohg", "gbr", "ek",
                "co", "inc", "llc", "ltd", "limited", "pbc", "corp", "corporation",
                "incorporated", "plc", "bv", "nv", "aps", "as", "oü", "ou", "ab", "oy", "sa",
                "sas", "srl", "sarl", "pty"}
KENNUNG = re.compile(r"[0-9A-Za-z-]+")
UMLAUTE_ASCII = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue",
                               "ß": "ss"})


class Aufruffehler(Exception):
    pass


class Lesefehler(Exception):
    pass


class Uebersprungen(Exception):
    def __init__(self, grund, beleg_id=None):
        super().__init__(grund)
        self.beleg_id = beleg_id


def melden(text):
    print(text, file=sys.stderr)


def ausgeben(zeile):
    print(json.dumps(zeile, ensure_ascii=False))


def jetzt():
    return datetime.datetime.now().isoformat(timespec="seconds")


def erstes(*werte):
    return next((w for w in werte if w is not None), None)


def text(wert):
    if wert is None or isinstance(wert, (bool, dict, list)):
        return None
    return str(wert).strip() or None


def zahl(wert):
    if isinstance(wert, bool) or not isinstance(wert, (int, float, str, decimal.Decimal)):
        return None
    try:
        d = decimal.Decimal(str(wert).strip())
    except decimal.InvalidOperation:
        return None
    return d if d.is_finite() else None


def auf_cent(d):
    return d.quantize(CENT, rounding=decimal.ROUND_HALF_UP)


def cent(wert):
    d = zahl(wert)
    return None if d is None else auf_cent(d)


def in_cent(d):
    return int(auf_cent(d) * 100)


def ganzzahl(wert):
    d = zahl(wert)
    return int(d) if d is not None and d == d.to_integral_value() else None


def tag(wert):
    if not isinstance(wert, str) or not re.match(r"\d{4}-\d{2}-\d{2}", wert.strip()):
        return None
    try:
        return datetime.date.fromisoformat(wert.strip()[:10])
    except ValueError:
        return None


def datum_in_berlin(wert):
    roh = str(wert or "").strip()
    try:
        zeitpunkt = datetime.datetime.fromisoformat(roh)
    except ValueError:
        return tag(roh).isoformat() if tag(roh) else None
    if zeitpunkt.tzinfo is not None:
        zeitpunkt = zeitpunkt.astimezone(BERLIN)
    return zeitpunkt.date().isoformat()


def lexoffice_datum(t):
    return datetime.datetime(t.year, t.month, t.day, tzinfo=BERLIN).isoformat(timespec="milliseconds")


def monat(zeitraum):
    m = re.fullmatch(r"(\d{4})-(\d{2})", str(zeitraum or ""))
    if not m or not 1 <= int(m.group(2)) <= 12:
        raise Aufruffehler(f"--zeitraum {zeitraum!r}: erwartet JJJJ-MM")
    erster = datetime.date(int(m.group(1)), int(m.group(2)), 1)
    folgender = (erster + datetime.timedelta(days=31)).replace(day=1)
    return erster, folgender - datetime.timedelta(days=1)


def waehrung_ist_euro(waehrung):
    return (text(waehrung) or "").upper() in ("EUR", "€")


def lieferant_schluessel(name):
    klein = unicodedata.normalize("NFKC", str(name or "")).casefold()
    return "".join(w for w in re.findall(r"\w+", re.sub(r"[./]", "", klein)) if w not in RECHTSFORMEN)


def lieferant_passt(kontakt, lieferant):
    schluessel = lieferant_schluessel(kontakt)
    return not schluessel or schluessel == lieferant_schluessel(lieferant)


def jsonzeilen(pfad, *, pflicht):
    p = pathlib.Path(pfad)
    if not p.is_file():
        if pflicht:
            raise Aufruffehler(f"Datei fehlt: {p}")
        return []
    try:
        roh = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as fehler:
        raise Aufruffehler(f"{p} nicht lesbar ({type(fehler).__name__})") from None
    zeilen = []
    for nr, inhalt in enumerate(roh.splitlines(), 1):
        if not inhalt.strip():
            continue
        try:
            obj = json.loads(inhalt)
        except json.JSONDecodeError as fehler:
            raise Aufruffehler(f"{p} Zeile {nr}: kein JSON ({fehler.msg})") from None
        if not isinstance(obj, dict):
            raise Aufruffehler(f"{p} Zeile {nr}: kein JSON-Objekt")
        zeilen.append(obj)
    return zeilen


def zum_anhaengen(pfad):
    p = pathlib.Path(pfad)
    p.parent.mkdir(parents=True, exist_ok=True)
    f = open(p, "a+b")
    f.seek(0, os.SEEK_END)
    if f.tell():
        f.seek(-1, os.SEEK_END)
        if f.read(1) != b"\n":
            f.write(b"\n")
    return f


def zeile_schreiben(f, zeile):
    f.write((json.dumps(zeile, ensure_ascii=False) + "\n").encode("utf-8"))
    f.flush()
    os.fsync(f.fileno())


def anhaengen(pfad, zeile):
    with zum_anhaengen(pfad) as f:
        zeile_schreiben(f, zeile)


def abfrage(query):
    return urllib.parse.urlencode({k: v for k, v in query.items() if v is not None}, safe=",")


def pfad_mit_query(pfad, query):
    return f"{pfad}?{abfrage(query)}" if query else pfad


def json_bytes(obj):
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def ascii_dateiname(name):
    umschrieben = unicodedata.normalize("NFC", name).translate(UMLAUTE_ASCII)
    flach = unicodedata.normalize("NFKD", umschrieben).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^A-Za-z0-9._-]", "_", flach) or "beleg"


def mehrteilig(pfad):
    pfad = pathlib.Path(pfad)
    grenze = f"bookkeeping-kit-{uuid.uuid4().hex}"
    medientyp = MEDIENTYPEN.get(pfad.suffix.lower().lstrip("."), "application/octet-stream")
    kopf = (f"--{grenze}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{ascii_dateiname(pfad.name)}"\r\n'
            f"Content-Type: {medientyp}\r\n\r\n")
    daten = kopf.encode("ascii") + pfad.read_bytes() + f"\r\n--{grenze}--\r\n".encode("ascii")
    return daten, f"multipart/form-data; boundary={grenze}"


def echter_transport(schluessel, oeffnen=urllib.request.urlopen):
    def anfrage(methode, pfad, query=None, json=None, datei=None, accept=None):
        kopf = {"Authorization": f"Bearer {schluessel}", "Accept": accept or "application/json"}
        daten = None
        if json is not None:
            daten, kopf["Content-Type"] = json_bytes(json), "application/json"
        elif datei is not None:
            daten, kopf["Content-Type"] = mehrteilig(datei)
        anforderung = urllib.request.Request(BASIS + pfad_mit_query(pfad, query), data=daten,
                                             headers=kopf, method=methode)
        try:
            antwort = oeffnen(anforderung, timeout=ZEITLIMIT_S)
        except urllib.error.HTTPError as abgelehnt:
            with abgelehnt:
                return abgelehnt.code, abgelehnt.headers, abgelehnt.read()
        with antwort:
            return antwort.status, antwort.headers, antwort.read()
    return anfrage


def fehlertext(daten):
    if not isinstance(daten, dict):
        return None
    if text(daten.get("message")):
        return text(daten["message"])
    probleme = daten.get("IssueList") or daten.get("issueList")
    if isinstance(probleme, list) and probleme:
        return "; ".join(" ".join(str(p.get(f)) for f in ("source", "i18nKey", "type") if p.get(f))
                         for p in probleme if isinstance(p, dict))
    return text(daten.get("error"))


@dataclasses.dataclass
class Antwort:
    status: int | None
    kopf: object
    inhalt: bytes
    fehler: str | None = None

    @property
    def ok(self):
        return self.status is not None and 200 <= self.status < 300

    @property
    def abgelehnt(self):
        return self.status is not None and 400 <= self.status < 500

    def daten(self):
        try:
            return json.loads(self.inhalt.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None

    def inhaltstyp(self):
        wert = self.kopf.get("Content-Type") if self.kopf is not None else None
        return str(wert or "").split(";")[0].strip().lower()

    def meldung(self):
        if self.fehler:
            return f"ohne Antwort ({self.fehler})"
        lesbar = fehlertext(self.daten()) or self.inhalt.decode("utf-8", "replace").strip()
        return f"→ {self.status}" + (f": {lesbar[:300]}" if lesbar else "")

    def fuer_protokoll(self):
        if self.fehler:
            return self.fehler[:ANTWORT_ZEICHEN]
        if self.inhaltstyp() and self.inhaltstyp() not in LESBARE_ANTWORTEN:
            return f"<{len(self.inhalt)} Bytes {self.inhaltstyp()}>"
        return self.inhalt.decode("utf-8", "replace")[:ANTWORT_ZEICHEN]


class Client:
    def __init__(self, anfrage, api_log=None, uhr=time.monotonic, schlafen=time.sleep):
        self.anfrage, self.api_log, self.uhr, self.schlafen = anfrage, api_log, uhr, schlafen
        self.letzter_start = self.protokoll = None

    def schliessen(self):
        if self.protokoll is not None:
            self.protokoll.close()
            self.protokoll = None

    def get(self, pfad, query=None, accept=None):
        return self.senden("GET", pfad, query=query, accept=accept)

    def post(self, pfad, json=None, datei=None):
        return self.senden("POST", pfad, json=json, datei=datei)

    def put(self, pfad, json):
        return self.senden("PUT", pfad, json=json)

    def senden(self, methode, pfad, *, query=None, json=None, datei=None, accept=None):
        nach_429, get_wiederholt = 0, False
        while True:
            antwort = self.einmal(methode, pfad, query, json, datei, accept)
            if antwort.status == 429 and nach_429 < WIEDERHOLUNGEN_NACH_429:
                nach_429 += 1
                self.schlafen(PAUSE_NACH_429_S)
                continue
            ohne_antwort = antwort.status is None or antwort.status >= 500
            if methode == "GET" and ohne_antwort and not get_wiederholt:
                get_wiederholt = True
                continue
            return antwort

    def einmal(self, methode, pfad, query, json, datei, accept):
        if self.letzter_start is not None:
            rest = self.letzter_start + ABSTAND_S - self.uhr()
            if rest > 0:
                self.schlafen(rest)
        start = self.letzter_start = self.uhr()
        try:
            status, kopf, inhalt = self.anfrage(methode, pfad, query=query, json=json, datei=datei,
                                                accept=accept)
            antwort = Antwort(status, kopf, inhalt or b"")
        except (OSError, http.client.HTTPException) as fehler:
            antwort = Antwort(None, None, b"", f"{type(fehler).__name__}: {fehler}")
        if self.api_log:
            if self.protokoll is None:
                self.protokoll = zum_anhaengen(self.api_log)
            zeile_schreiben(self.protokoll, dict(
                zeitpunkt=jetzt(), methode=methode, pfad=pfad_mit_query(pfad, query),
                status=antwort.status, dauer_ms=round((self.uhr() - start) * 1000),
                antwort=antwort.fuer_protokoll()))
        return antwort


def daten_oder_lesefehler(antwort, was, art):
    daten = antwort.daten() if antwort.ok else None
    if not isinstance(daten, art):
        raise Lesefehler(f"{was} {antwort.meldung()}")
    return daten


def belegliste(client, **filter_):
    eintraege = []
    for seite in range(SEITEN_HOECHSTENS):
        antwort = client.get("/v1/voucherlist", query=dict(voucherType=BELEGTYPEN, **filter_,
                                                            size=SEITE, page=seite))
        daten = daten_oder_lesefehler(antwort, "GET /v1/voucherlist", dict)
        inhalt = daten.get("content")
        if not isinstance(inhalt, list):
            raise Lesefehler("GET /v1/voucherlist: Antwort ohne content")
        eintraege += [e for e in inhalt if isinstance(e, dict)]
        letzte = daten.get("last")
        if letzte is None:
            letzte = seite + 1 >= (ganzzahl(daten.get("totalPages")) or 1)
        if letzte or not inhalt:
            return eintraege
    raise Lesefehler(f"GET /v1/voucherlist: mehr als {SEITEN_HOECHSTENS} Seiten")


def bestand(client):
    antwort = client.get("/v1/voucherlist", query=dict(voucherType=BELEGTYPEN, voucherStatus="any",
                                                        size=1))
    anzahl = daten_oder_lesefehler(antwort, "GET /v1/voucherlist (Bestand)", dict).get("totalElements")
    if isinstance(anzahl, bool) or not isinstance(anzahl, int):
        raise Lesefehler("GET /v1/voucherlist (Bestand): Antwort ohne totalElements")
    return anzahl


def beleg_lesen(client, beleg_id):
    return daten_oder_lesefehler(client.get(f"/v1/vouchers/{beleg_id}"),
                                 f"GET /v1/vouchers/{beleg_id}", dict)


def belegzeile(roh):
    zeile = dict(roh)
    for feld, namen in BELEGZEILE_FELDER.items():
        zeile[feld] = next((roh[n] for n in namen if roh.get(n) not in (None, "", [])), None)
    zeile["belegdatum"] = next((roh[n] for n in BELEGZEILE_DATUM if tag(roh.get(n))), None)
    return zeile


def dateischluessel(datei):
    eintraege = datei if isinstance(datei, list) else [datei]
    return tuple(d for d in eintraege if isinstance(d, str) and d) or None


def kopf_aus(k, b):
    b = b or {}
    return dict(
        belegnr=text(k.get("belegnr")) or text(b.get("belegnr")),
        lieferant=k.get("lieferant") or b.get("lieferant"),
        datei=b.get("datei") or k.get("datei"),
        belegdatum=b.get("belegdatum") or (k.get("belegdatum") if tag(k.get("belegdatum")) else None),
        brutto=b.get("brutto"), waehrung=b.get("waehrung"),
        behandlung=k.get("behandlung"), kategorie=k.get("kategorie"), regel=k.get("regel"))


def vorgebuchter_umsatz(k):
    wert = k.get("umsatz_vorgebucht")
    if isinstance(wert, str):
        return wert.strip() or None
    return json.dumps(wert, ensure_ascii=False) if wert else None


def ist_gutschrift(k, b):
    arten = {(text(z.get(f)) or "").lower() for z in (k, b) for f in ("belegtyp", "belegart")}
    if arten & {"gutschrift", "purchasecreditnote"}:
        return True
    saetze = b.get("saetze") if isinstance(b.get("saetze"), list) else []
    werte = [b.get("brutto"), k.get("betrag_erfassung"), k.get("netto_eur")] + [
        s.get("netto") for s in saetze if isinstance(s, dict)]
    return any((d := zahl(w)) is not None and d < 0 for w in werte)


def satz_rc_und_erwerb(behandlung, k):
    angegeben = ganzzahl(k.get("steuersatz"))
    if angegeben in SAETZE_RC_UND_ERWERB:
        return angegeben
    for satz in SAETZE_RC_UND_ERWERB:
        if behandlung.endswith(f"_{satz}"):
            return satz
    netto, steuer = zahl(k.get("netto_eur")), zahl(k.get("steuer_eur"))
    if netto and steuer is not None:
        return int((steuer / netto * 100).quantize(decimal.Decimal(1), rounding=decimal.ROUND_HALF_UP))
    return None


def positionen(behandlung, k, b, in_euro):
    if behandlung in INLAND:
        if not in_euro:
            raise Uebersprungen(f"Inland in Fremdwährung {b.get('waehrung')}: Sätze nicht in Euro (F-01)")
        saetze = b.get("saetze")
        if not isinstance(saetze, list) or not saetze:
            raise Uebersprungen("saetze fehlen in der Belegzeile")
        posten = []
        for s in saetze:
            eintrag = s if isinstance(s, dict) else {}
            satz, netto, steuer = (ganzzahl(eintrag.get("satz")), zahl(eintrag.get("netto")),
                                   zahl(eintrag.get("steuer")))
            if satz is None or netto is None or steuer is None:
                raise Uebersprungen(f"saetze: Eintrag ohne satz, netto oder steuer: "
                                    f"{json.dumps(s, ensure_ascii=False)}")
            posten.append((auf_cent(netto) + auf_cent(steuer), auf_cent(steuer), satz))
        summe, brutto = sum((menge for menge, _, _ in posten), NULL), zahl(b.get("brutto"))
        if brutto is None:
            raise Uebersprungen("Summen nicht prüfbar: brutto fehlt in der Belegzeile")
        if abs(in_cent(summe) - in_cent(brutto)) > 1:
            raise Uebersprungen(f"Summen gehen nicht auf: netto + steuer der saetze {summe}, "
                                f"brutto {auf_cent(brutto)}")
        return posten
    if behandlung in RC_UND_ERWERB:
        betrag = erstes(zahl(k.get("betrag_erfassung")), zahl(k.get("netto_eur")))
        if betrag is None:
            raise Uebersprungen("kein Euro-Betrag: weder betrag_erfassung noch netto_eur")
        satz = satz_rc_und_erwerb(behandlung, k)
        if satz not in SAETZE_RC_UND_ERWERB:
            raise Uebersprungen(f"Steuersatz {'nicht bestimmbar' if satz is None else satz}: nur 19 oder 7 "
                                f"zulässig (steuersatz, Endung _19/_7, steuer_eur / netto_eur)")
        return [(betrag, NULL, satz)]
    betrag = erstes(zahl(k.get("betrag_erfassung")), zahl(b.get("brutto")) if in_euro else None,
                    zahl(k.get("netto_eur")))
    if betrag is None:
        raise Uebersprungen("kein Betrag: weder betrag_erfassung noch brutto in Euro noch netto_eur")
    return [(betrag, NULL, 0)]


def nutzlast_bilden(kopf, belegtag, posten, kategorie_id, zeitraum):
    gerundet = [(auf_cent(menge), auf_cent(steuer), satz) for menge, steuer, satz in posten]
    datum = lexoffice_datum(belegtag)
    summe = sum((menge for menge, _, _ in gerundet), NULL)
    return summe, dict(
        type="purchaseinvoice", voucherStatus="open", voucherNumber=kopf["belegnr"],
        voucherDate=datum, dueDate=datum, totalGrossAmount=float(summe),
        totalTaxAmount=float(sum((steuer for _, steuer, _ in gerundet), NULL)),
        taxType="gross", useCollectiveContact=True, contactName=kopf["lieferant"],
        remark=f"bookkeeping-kit {zeitraum}, Regel {text(kopf['regel'])}",
        voucherItems=[dict(amount=float(menge), taxAmount=float(steuer), taxRatePercent=satz,
                           categoryId=kategorie_id) for menge, steuer, satz in gerundet])


def nutzlast_zum_fertigstellen(nutzlast, eigen):
    koerper = dict(nutzlast, version=eigen.get("version"))
    if "files" in eigen:
        koerper["files"] = eigen["files"]
    return koerper


def positionsschluessel(posten):
    return sorted(((p.get("categoryId"), cent(p.get("amount")), cent(p.get("taxAmount")),
                    zahl(p.get("taxRatePercent"))) for p in posten or [] if isinstance(p, dict)),
                  key=repr)


def abweichungen(gesendet, gelesen, dateien_mindestens):
    gefunden = []
    if gelesen.get("voucherNumber") != gesendet["voucherNumber"]:
        gefunden.append(f"voucherNumber {gelesen.get('voucherNumber')!r} statt {gesendet['voucherNumber']!r}")
    if datum_in_berlin(gelesen.get("voucherDate")) != datum_in_berlin(gesendet["voucherDate"]):
        gefunden.append(f"voucherDate {gelesen.get('voucherDate')} statt {gesendet['voucherDate']}")
    if gelesen.get("voucherStatus") != "open":
        gefunden.append(f"voucherStatus {gelesen.get('voucherStatus')} statt open")
    for feld in ("totalGrossAmount", "totalTaxAmount"):
        if cent(gelesen.get(feld)) != cent(gesendet[feld]):
            gefunden.append(f"{feld} {gelesen.get(feld)} statt {gesendet[feld]}")
    if positionsschluessel(gelesen.get("voucherItems")) != positionsschluessel(gesendet["voucherItems"]):
        gefunden.append(f"voucherItems {json.dumps(gelesen.get('voucherItems'), ensure_ascii=False)} "
                        f"statt {json.dumps(gesendet['voucherItems'], ensure_ascii=False)}")
    dateien = len(gelesen.get("files") or [])
    if dateien < dateien_mindestens:
        gefunden.append(f"{dateien} Dateien am Beleg statt mindestens {dateien_mindestens}")
    return gefunden


@dataclasses.dataclass
class Vorhaben:
    kopf: dict
    belegtag: datetime.date
    lexoffice_id: str | None
    dateien: list
    summe: decimal.Decimal
    nutzlast: dict


def dublette(v, treffer):
    eigen = v.lexoffice_id
    exakt, teil = [], []
    gleiche_nummer = [e for e in treffer if text(e.get("voucherNumber")) == v.kopf["belegnr"]]
    for e in gleiche_nummer:
        if not text(e.get("id")) or e.get("id") == eigen:
            continue
        abweichend = []
        if datum_in_berlin(e.get("voucherDate")) != v.belegtag.isoformat():
            abweichend.append(f"Datum {datum_in_berlin(e.get('voucherDate'))} statt {v.belegtag.isoformat()}")
        if cent(e.get("totalAmount")) != v.summe:
            abweichend.append(f"Betrag {e.get('totalAmount')} statt {v.summe}")
        if not abweichend and not lieferant_passt(e.get("contactName"), v.kopf["lieferant"]):
            abweichend.append(f"Lieferant {e.get('contactName')!r} statt {v.kopf['lieferant']!r}")
        (teil if abweichend else exakt).append((e, abweichend))
    if exakt:
        kopien = ([eigen] if eigen else []) + [e["id"] for e, _ in exakt]
        if any(e.get("voucherStatus") == "unchecked" for e, _ in exakt):
            if len(kopien) > 1:
                return ("uebersprungen", eigen, f"Dublette im System: {' und '.join(kopien)}; "
                                                f"eine davon löscht der Mensch (P-03)")
            return ("uebersprungen", None, f"liegt schon als zu prüfen vor: {kopien[0]} "
                                           f"(gleiche Nummer, gleiches Datum, gleicher Betrag)")
        vorhanden = exakt[0][0]["id"]
        weitere = [i for i in kopien if i != vorhanden]
        zusatz = f"; zusätzlich im System: {', '.join(weitere)} (P-03)" if weitere else ""
        return ("bereits_vorhanden", vorhanden,
                f"Dublette {vorhanden}: gleiche Nummer, gleiches Datum, gleicher Betrag{zusatz}")
    if teil:
        e, abweichend = teil[0]
        return "uebersprungen", eigen, f"Teiltreffer {e['id']}: gleiche Nummer, " + ", ".join(abweichend)
    return None


@dataclasses.dataclass
class Ergebnis:
    zeile: dict
    schreiben: bool = True
    halt: str | None = None
    wiederaufnahme: bool = False


class Erfassung:
    def __init__(self, client, *, zeitraum, klassifikation, belege, erfassung, lexoffice,
                 projektwurzel, zu_pruefen_fertigstellen, nur, trocken):
        monat(zeitraum)
        self.client, self.zeitraum, self.trocken = client, zeitraum, trocken
        self.fertigstellen = zu_pruefen_fertigstellen
        self.laufordner = pathlib.Path(os.path.realpath(klassifikation)).parent
        self.projektwurzel = (pathlib.Path(os.path.realpath(os.path.expanduser(str(projektwurzel))))
                              if projektwurzel else None)
        self.klassifikation = jsonzeilen(klassifikation, pflicht=True)
        self.belegzeilen = [belegzeile(z) for z in jsonzeilen(belege, pflicht=True)]
        self.erfassung = pathlib.Path(erfassung)
        fruehere = jsonzeilen(erfassung, pflicht=False)
        self.erfasst = {(text(z.get(ERFASSUNG_BELEGNUMMER)), z.get("lieferant")): z
                        for z in fruehere if z.get("status") in ERFASST}
        self.gehalten = {(text(z.get(ERFASSUNG_BELEGNUMMER)), z.get("lieferant")): z
                         for z in fruehere if z.get("status") in GEHALTEN and text(z.get("beleg_id"))}
        self.register = {}
        for z in jsonzeilen(lexoffice, pflicht=True) if lexoffice else []:
            if text(z.get("datei")) and text(z.get("lexoffice_id")):
                self.register[os.path.realpath(z["datei"])] = text(z["lexoffice_id"])
        self.nur = {str(n) for n in ([nur] if isinstance(nur, str) else nur)} if nur else None
        self.nur_ohne_treffer, self.ohne_eingang, self.nicht_bearbeitet = [], 0, 0
        self.ergebnisse, self.halt, self.neu_angelegt = [], None, 0
        self.bestand_start = self.bestand_ende = None

    def ausfuehren(self):
        self.kategorien = self.kategorien_laden()
        try:
            self.bestand_start = bestand(self.client)
        except Lesefehler as fehler:
            raise Aufruffehler(f"Bestand nicht lesbar: {fehler}") from None
        kandidaten = self.kandidaten()
        for nr, k in enumerate(kandidaten):
            ergebnis = self.bearbeiten(k)
            self.festhalten(ergebnis)
            if ergebnis.halt:
                self.halt = (ergebnis.zeile.get(ERFASSUNG_BELEGNUMMER), ergebnis.halt)
                self.nicht_bearbeitet = len(kandidaten) - nr - 1
                break
        if not self.trocken:
            with contextlib.suppress(Lesefehler):
                self.bestand_ende = bestand(self.client)
        self.zusammenfassen()
        return 2 if self.halt else 0

    def kategorien_laden(self):
        antwort = self.client.get("/v1/posting-categories")
        daten = antwort.daten() if antwort.ok else None
        if not isinstance(daten, list):
            raise Aufruffehler(f"Kategorien nicht lesbar: GET /v1/posting-categories {antwort.meldung()}"
                               f" — Schlüssel und Schlüsselbund-Dienst prüfen")
        kategorien = collections.defaultdict(list)
        for e in daten:
            if isinstance(e, dict) and e.get("type") == "outgo" and text(e.get("id")) and e.get("name"):
                kategorien[e["name"]].append((e["id"], e.get("splitAllowed")))
        return kategorien

    def kandidaten(self):
        eingang = [k for k in self.klassifikation if k.get("richtung") == "eingang"]
        self.ohne_eingang = len(self.klassifikation) - len(eingang)
        if self.nur is None:
            return eingang
        gewaehlt = [k for k in eingang if text(k.get("belegnr")) in self.nur]
        self.nur_ohne_treffer = sorted(self.nur - {text(k.get("belegnr")) for k in gewaehlt})
        return gewaehlt

    def belegzeile_zu(self, k):
        nr, lieferant, datei = text(k.get("belegnr")), k.get("lieferant"), dateischluessel(k.get("datei"))
        if nr is not None:
            gleich = [b for b in self.belegzeilen
                      if text(b.get("belegnr")) == nr and b.get("lieferant") == lieferant]
            if gleich:
                return next((b for b in gleich if dateischluessel(b.get("datei")) == datei), gleich[0])
        if datei:
            return next((b for b in self.belegzeilen if dateischluessel(b.get("datei")) == datei), None)
        return None

    def zeile(self, kopf, status, *, beleg_id=None, begruendung=None, weg=None):
        return {"datei": kopf["datei"], "lieferant": kopf["lieferant"],
                ERFASSUNG_BELEGNUMMER: kopf["belegnr"], "belegdatum": kopf["belegdatum"],
                ERFASSUNG_BETRAG: kopf["brutto"], "waehrung": kopf["waehrung"],
                "behandlung": kopf["behandlung"], "kategorie": kopf["kategorie"], "regel": kopf["regel"],
                "status": status, "zuordnung": "offen", "beleg_id": beleg_id, "zeitpunkt": jetzt(),
                "begruendung": begruendung, "weg": weg}

    def bearbeiten(self, k):
        b = self.belegzeile_zu(k)
        kopf = kopf_aus(k, b)
        schluessel = (kopf["belegnr"], kopf["lieferant"])
        frueher = self.erfasst.get(schluessel) if kopf["belegnr"] else None
        if frueher:
            return Ergebnis(self.zeile(kopf, "uebersprungen", beleg_id=frueher.get("beleg_id"),
                                       begruendung=f"schon erfasst: {frueher.get('status')} "
                                                   f"({frueher.get('zeitpunkt')})"),
                            schreiben=False, wiederaufnahme=True)
        halt = self.gehalten.get(schluessel) if kopf["belegnr"] else None
        if halt:
            return Ergebnis(self.zeile(kopf, "uebersprungen", beleg_id=halt.get("beleg_id"),
                                       begruendung=f"früherer Halt: {halt.get('status')} bei Beleg "
                                                   f"{halt.get('beleg_id')} ({halt.get('zeitpunkt')}); erst "
                                                   f"nach Freigabe durch den Menschen weiter"),
                            schreiben=False)
        try:
            return self.ueber_api(self.vorhaben(k, b, kopf))
        except Uebersprungen as grund:
            return Ergebnis(self.zeile(kopf, "uebersprungen", beleg_id=grund.beleg_id,
                                       begruendung=str(grund)))
        except Lesefehler as fehler:
            return Ergebnis(self.zeile(kopf, "fehlgeschlagen",
                                       begruendung=f"Lesen fehlgeschlagen, nichts geschrieben: {fehler}"))

    def pfade(self, datei):
        p = pathlib.Path(os.path.expanduser(datei))
        if p.is_absolute():
            return [p]
        return [self.laufordner / p] + ([self.projektwurzel / p] if self.projektwurzel else [])

    def dateien(self, kopf):
        roh = kopf["datei"] if isinstance(kopf["datei"], list) else [kopf["datei"]]
        eintraege = [d.strip() for d in roh if isinstance(d, str) and d.strip()]
        gefunden, fehlend, aus_register = [], [], []
        for d in eintraege:
            kandidaten = self.pfade(d)
            treffer = next((p for p in kandidaten if p.is_file()), None)
            (gefunden if treffer else fehlend).append(treffer or d)
            aus_register += [self.register[r] for r in dict.fromkeys(map(os.path.realpath, kandidaten))
                             if r in self.register]
        return eintraege, gefunden, fehlend, list(dict.fromkeys(aus_register))

    def vorhaben(self, k, b, kopf):
        if umsatz := vorgebuchter_umsatz(k):
            raise Uebersprungen(f"Umsatz schon per Kategorie gebucht: {umsatz} — erst die Kategorie-Buchung "
                                f"lösen (Mensch), dann erfassen und zuordnen")
        entschieden = k.get("entscheidung") not in (None, "", [], {})
        if (k.get("konfidenz") == "entscheidung_noetig" or k.get("vorlage")) and not entschieden:
            raise Uebersprungen("Entscheidung offen: wartet auf den Menschen")
        if b is None:
            raise Uebersprungen("Belegzeile fehlt in 20-belege.jsonl")
        kategorie, behandlung = kopf["kategorie"], kopf["behandlung"]
        if isinstance(kategorie, str) and kategorie.startswith("Bewirtung"):
            raise Uebersprungen(f"Bewirtung, Kategorie {kategorie}: in der Oberfläche erfassen")
        if k.get("aufteilung"):
            raise Uebersprungen("Aufteilung auf mehrere Kategorien: Oberfläche")
        if ist_gutschrift(k, b):
            raise Uebersprungen("Gutschrift: in der Oberfläche erfassen")
        if not text(kopf["regel"]):
            raise Uebersprungen("regel fehlt: ohne Regelbezug keine Erfassung (P-07)")
        if behandlung == "ig_erwerb_satz_offen":
            raise Uebersprungen("ig_erwerb_satz_offen: Steuersatz nicht entschieden (E-05)")
        if behandlung not in INLAND + RC_UND_ERWERB + OHNE_VORSTEUER:
            raise Uebersprungen(f"behandlung unbekannt: {behandlung}")
        if not text(kategorie):
            raise Uebersprungen("Kategorie fehlt in der Klassifikation")
        treffer = self.kategorien.get(kategorie, [])
        if len(treffer) != 1:
            raise Uebersprungen(f"Kategorie {'unbekannt' if not treffer else 'mehrdeutig'} in lexoffice "
                                f"(Ausgaben): {kategorie}")
        kategorie_id, teilbar = treffer[0]
        if not kopf["belegnr"]:
            raise Uebersprungen("belegnr fehlt: lexoffice verlangt eine Belegnummer")
        belegtag = tag(kopf["belegdatum"])
        if belegtag is None:
            raise Uebersprungen("belegdatum fehlt oder ist kein Datum JJJJ-MM-TT")
        in_euro = waehrung_ist_euro(b.get("waehrung"))
        if not in_euro and zahl(k.get("betrag_erfassung")) is None and zahl(k.get("netto_eur")) is None:
            raise Uebersprungen(f"Fremdwährung ohne Euro-Betrag: waehrung {b.get('waehrung')}, weder "
                                f"betrag_erfassung noch netto_eur (F-01)")
        posten = positionen(behandlung, k, b, in_euro)
        anzahl = len(b["saetze"]) if behandlung in RC_UND_ERWERB and isinstance(b.get("saetze"), list) else 0
        anzahl = max(anzahl, len(posten))
        if teilbar is not True and anzahl > 1:
            raise Uebersprungen(f"Kategorie {kategorie} lässt sich nicht aufteilen (splitAllowed: "
                                f"{json.dumps(teilbar)}), Beleg hat {anzahl} Positionen")
        eintraege, gefunden, fehlend, aus_register = self.dateien(kopf)
        lexoffice_id = text(k.get("lexoffice_id")) or text(b.get("lexoffice_id"))
        if not lexoffice_id and len(aus_register) > 1:
            raise Uebersprungen(f"Dateien gehören zu verschiedenen lexoffice-Belegen: {', '.join(aus_register)}")
        lexoffice_id = lexoffice_id or (aus_register[0] if aus_register else None)
        if lexoffice_id and not KENNUNG.fullmatch(lexoffice_id):
            raise Uebersprungen(f"lexoffice_id ungültig: {lexoffice_id!r}")
        if not lexoffice_id and not eintraege:
            raise Uebersprungen("keine Datei und keine lexoffice_id: nichts zum Anhängen")
        if not lexoffice_id and fehlend:
            raise Uebersprungen(f"Datei nicht gefunden: {', '.join(fehlend)}")
        summe, nutzlast = nutzlast_bilden(kopf, belegtag, posten, kategorie_id, self.zeitraum)
        return Vorhaben(kopf, belegtag, lexoffice_id, gefunden, summe, nutzlast)

    def ueber_api(self, v):
        urteil = dublette(v, belegliste(self.client, voucherStatus="any", voucherNumber=v.kopf["belegnr"]))
        if urteil:
            status, beleg_id, grund = urteil
            return Ergebnis(self.zeile(v.kopf, status, beleg_id=beleg_id, begruendung=grund))
        eigen = None
        if v.lexoffice_id is None:
            offen = [e.get("id") for e in belegliste(
                self.client, voucherStatus="unchecked",
                voucherDateFrom=(v.belegtag - FENSTER).isoformat(),
                voucherDateTo=(v.belegtag + FENSTER).isoformat())
                if not text(e.get("voucherNumber")) and cent(e.get("totalAmount")) == v.summe]
            if offen:
                raise Uebersprungen(f"liegt evtl. schon als zu prüfen vor: {', '.join(map(str, offen))}")
        else:
            eigen = beleg_lesen(self.client, v.lexoffice_id)
            if eigen.get("voucherStatus") != "unchecked":
                return Ergebnis(self.zeile(v.kopf, "bereits_vorhanden", beleg_id=v.lexoffice_id,
                                           begruendung=f"liegt schon im System, Status "
                                                       f"{eigen.get('voucherStatus')}"))
            if not self.fertigstellen:
                raise Uebersprungen("liegt als zu prüfen im System; Fertigstellen nicht freigegeben "
                                    "(--zu-pruefen-fertigstellen)", v.lexoffice_id)
        if self.trocken:
            return self.geplant(v, eigen)
        vorher = bestand(self.client)
        if eigen is None:
            return self.anlegen(v, vorher)
        return self.abschliessen(v, vorher, eigen)

    def geplant(self, v, eigen):
        neu = eigen is None
        zeile = self.zeile(v.kopf, "geplant", beleg_id=v.lexoffice_id,
                           weg="api_neu" if neu else "api_fertiggestellt")
        zeile.update(nutzlast=v.nutzlast if neu else nutzlast_zum_fertigstellen(v.nutzlast, eigen),
                     dateien=[str(p) for p in v.dateien] if neu else [])
        return Ergebnis(zeile, schreiben=False)

    def angehalten(self, v, status, grund, *, beleg_id, weg):
        return Ergebnis(self.zeile(v.kopf, status, beleg_id=beleg_id, begruendung=grund, weg=weg),
                        halt=grund)

    def anlegen(self, v, vorher):
        antwort = self.client.post("/v1/vouchers", json=v.nutzlast)
        if antwort.abgelehnt:
            return Ergebnis(self.zeile(v.kopf, "fehlgeschlagen", weg="api_neu",
                                       begruendung=f"POST /v1/vouchers {antwort.meldung()}"))
        beleg_id = text((antwort.daten() or {}).get("id")) if antwort.ok else None
        if not beleg_id or not KENNUNG.fullmatch(beleg_id):
            return self.angehalten(v, "angehalten", f"POST /v1/vouchers {antwort.meldung()}: Zustand "
                                   f"unklar, nicht wiederholt — Bestand und Beleg {v.kopf['belegnr']} prüfen",
                                   beleg_id=None, weg="api_neu")
        self.neu_angelegt += 1
        hochgeladen, upload_fehler = 0, None
        for pfad in v.dateien:
            antwort = self.client.post(f"/v1/vouchers/{beleg_id}/files", datei=str(pfad))
            if antwort.ok:
                hochgeladen += 1
                continue
            if antwort.abgelehnt:
                upload_fehler = f"{pfad.name} {antwort.meldung()}"
                break
            return self.angehalten(v, "angehalten", f"POST /v1/vouchers/{beleg_id}/files "
                                   f"{antwort.meldung()}: Zustand unklar, nicht wiederholt",
                                   beleg_id=beleg_id, weg="api_neu")
        halt = self.nachher_pruefen(v, beleg_id, vorher, erwartet=1, dateien_mindestens=min(hochgeladen, 1),
                                    weg="api_neu")
        if halt:
            return halt
        if upload_fehler:
            ergebnis = ("Beleg ohne Datei angelegt" if not hochgeladen
                        else f"Beleg mit {hochgeladen} von {len(v.dateien)} Dateien angelegt")
            return Ergebnis(self.zeile(v.kopf, "fehlgeschlagen", beleg_id=beleg_id, weg="api_neu",
                                       begruendung=f"{ergebnis}: {upload_fehler}"))
        return Ergebnis(self.zeile(v.kopf, "angelegt", beleg_id=beleg_id, weg="api_neu"))

    def abschliessen(self, v, vorher, eigen):
        beleg_id = v.lexoffice_id
        antwort = self.client.put(f"/v1/vouchers/{beleg_id}", json=nutzlast_zum_fertigstellen(v.nutzlast, eigen))
        if antwort.status == 409:
            return Ergebnis(self.zeile(v.kopf, "fehlgeschlagen", beleg_id=beleg_id, weg="api_fertiggestellt",
                                       begruendung=f"PUT /v1/vouchers/{beleg_id} {antwort.meldung()}: "
                                                   f"inzwischen von jemand anderem geändert"))
        if antwort.abgelehnt:
            return Ergebnis(self.zeile(v.kopf, "fehlgeschlagen", beleg_id=beleg_id, weg="api_fertiggestellt",
                                       begruendung=f"PUT /v1/vouchers/{beleg_id} {antwort.meldung()}"))
        if not antwort.ok:
            return self.angehalten(v, "angehalten", f"PUT /v1/vouchers/{beleg_id} {antwort.meldung()}: "
                                   f"Zustand unklar, nicht wiederholt", beleg_id=beleg_id,
                                   weg="api_fertiggestellt")
        halt = self.nachher_pruefen(v, beleg_id, vorher, erwartet=0,
                                    dateien_mindestens=len(eigen.get("files") or []), weg="api_fertiggestellt")
        return halt or Ergebnis(self.zeile(v.kopf, "angelegt", beleg_id=beleg_id, weg="api_fertiggestellt"))

    def nachher_pruefen(self, v, beleg_id, vorher, *, erwartet, dateien_mindestens, weg):
        try:
            nachher = bestand(self.client)
        except Lesefehler as fehler:
            return self.angehalten(v, "angehalten", f"Bestand nachher nicht lesbar, Schreiben nicht "
                                   f"geprüft: {fehler}", beleg_id=beleg_id, weg=weg)
        if nachher - vorher != erwartet:
            return self.angehalten(v, "angehalten", f"Bestand vorher {vorher}, nachher {nachher}: "
                                   f"Differenz {nachher - vorher:+d}, erwartet {erwartet:+d}",
                                   beleg_id=beleg_id, weg=weg)
        try:
            gelesen = beleg_lesen(self.client, beleg_id)
        except Lesefehler as fehler:
            return self.angehalten(v, "angehalten", f"Zurücklesen nicht möglich, Schreiben nicht "
                                   f"geprüft: {fehler}", beleg_id=beleg_id, weg=weg)
        gefunden = abweichungen(v.nutzlast, gelesen, dateien_mindestens)
        if gefunden:
            return self.angehalten(v, "abweichung", "Zurückgelesen weicht ab: " + "; ".join(gefunden),
                                   beleg_id=beleg_id, weg=weg)
        return None

    def festhalten(self, ergebnis):
        if ergebnis.schreiben and not self.trocken:
            anhaengen(self.erfassung, ergebnis.zeile)
        ausgeben(ergebnis.zeile)
        self.ergebnisse.append(ergebnis)

    def bestandszeile(self):
        if self.trocken:
            return f"Trockenlauf, nichts geschrieben — Bestand {self.bestand_start}"
        if self.bestand_ende is None:
            return (f"Bestand vorher {self.bestand_start}, nachher nicht lesbar — neu angelegt "
                    f"{self.neu_angelegt}")
        differenz = self.bestand_ende - self.bestand_start
        passt = "" if differenz == self.neu_angelegt else " — passt nicht"
        return (f"Bestand vorher {self.bestand_start}, nachher {self.bestand_ende}, Differenz "
                f"{differenz:+d} — neu angelegt {self.neu_angelegt}{passt}")

    def zusammenfassen(self):
        if self.halt:
            melden(f"ANGEHALTEN bei {self.halt[0]}: {self.halt[1]}")
        melden(self.bestandszeile())
        status = collections.Counter(e.zeile["status"] for e in self.ergebnisse)
        wege = collections.Counter(e.zeile.get("weg") for e in self.ergebnisse
                                   if e.zeile["status"] == "angelegt")
        teile = [f"angelegt {status['angelegt']} (api_neu {wege['api_neu']}, api_fertiggestellt "
                 f"{wege['api_fertiggestellt']})"]
        teile += [f"{s} {status[s]}" for s in ("bereits_vorhanden", "uebersprungen", "fehlgeschlagen")]
        teile += [f"{s} {status[s]}" for s in ("abweichung", "angehalten", "geplant") if status[s]]
        melden(" · ".join(teile))
        wieder = [e.zeile[ERFASSUNG_BELEGNUMMER] for e in self.ergebnisse if e.wiederaufnahme]
        if wieder:
            melden(f"schon erfasst (Wiederaufnahme): {', '.join(map(str, wieder))}")
        for s, titel in (("uebersprungen", "übersprungen"), ("fehlgeschlagen", "fehlgeschlagen"),
                         ("bereits_vorhanden", "bereits vorhanden")):
            liste = [e.zeile for e in self.ergebnisse if e.zeile["status"] == s and not e.wiederaufnahme]
            if liste:
                melden(f"{titel}:")
                for z in liste:
                    melden(f"  {z[ERFASSUNG_BELEGNUMMER]} · {z['lieferant']} — {z['begruendung']}")
        if self.nicht_bearbeitet:
            melden(f"nach dem Haltepunkt nicht bearbeitet: {self.nicht_bearbeitet}")
        if self.ohne_eingang:
            melden(f"nicht betrachtet (richtung nicht eingang): {self.ohne_eingang}")
        if self.nur_ohne_treffer:
            melden(f"--nur ohne Treffer in der Klassifikation: {', '.join(self.nur_ohne_treffer)}")


def erfassen(client, *, zeitraum, klassifikation, belege, erfassung, lexoffice=None, projektwurzel=None,
             zu_pruefen_fertigstellen=False, nur=None, trocken=False):
    try:
        lauf = Erfassung(client, zeitraum=zeitraum, klassifikation=klassifikation, belege=belege,
                         erfassung=erfassung, lexoffice=lexoffice, projektwurzel=projektwurzel,
                         zu_pruefen_fertigstellen=zu_pruefen_fertigstellen, nur=nur, trocken=trocken)
        return lauf.ausfuehren()
    except Aufruffehler as fehler:
        melden(f"Aufruffehler: {fehler}")
        return 1


def namensteil(wert, erlaubt=""):
    roh = unicodedata.normalize("NFC", str(wert or ""))
    return re.sub(r"_+", "_", re.sub(rf"[^A-Za-z0-9äöüÄÖÜ{re.escape(erlaubt)}]", "_", roh)).strip("_")


def dateiname(beleg, nr, endung):
    teile = ["lx", namensteil(beleg["contactName"]) or "ohne_Kontakt",
             datum_in_berlin(beleg["voucherDate"]) or "ohne_Datum",
             namensteil(beleg["voucherNumber"], erlaubt="-") or str(beleg["lexoffice_id"])[:8]]
    return "_".join(teile) + (f"_{nr}" if nr > 1 else "") + f".{endung}"


def fenster(zeitraum, von, bis):
    erster, letzter = monat(zeitraum)

    def gewaehlt(wert, schalter, standard):
        if wert is None:
            return standard
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(wert)) or tag(wert) is None:
            raise Aufruffehler(f"{schalter} {wert!r}: erwartet JJJJ-MM-TT")
        return tag(wert)

    anfang, ende = gewaehlt(von, "--von", erster), gewaehlt(bis, "--bis", letzter)
    if anfang > ende:
        raise Aufruffehler(f"--von {anfang} liegt nach --bis {ende}")
    return anfang, ende


class Ablage:
    def __init__(self, ordner, register_zeilen):
        self.ordner = pathlib.Path(os.path.realpath(ordner))
        self.register = self.ordner / "lexoffice.jsonl"
        self.dateien = {os.path.realpath(z["datei"]) for z in register_zeilen if text(z.get("datei"))}
        self.nach_datei_id = {z["fileId"]: z["datei"] for z in register_zeilen
                              if text(z.get("fileId")) and text(z.get("datei"))}
        self.beleg_der_datei = {os.path.realpath(z["datei"]): z.get("lexoffice_id") for z in register_zeilen
                                if text(z.get("datei"))}

    def bekannt(self, datei_id):
        pfad = self.nach_datei_id.get(datei_id)
        return pfad if pfad and os.path.isfile(pfad) else None

    def frei_fuer(self, pfad, lexoffice_id):
        anderer = self.beleg_der_datei.get(os.path.realpath(pfad))
        if anderer and anderer != lexoffice_id:
            return pfad.with_name(f"{pfad.stem}_{lexoffice_id[:8]}{pfad.suffix}")
        return pfad

    def speichern(self, pfad, inhalt):
        if pfad.exists():
            return False
        teil = pfad.with_name(f".{pfad.name}.{uuid.uuid4().hex[:8]}.teil")
        try:
            with open(teil, "xb") as f:
                f.write(inhalt)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.link(teil, pfad)
            except FileExistsError:
                return False
            return True
        finally:
            with contextlib.suppress(FileNotFoundError):
                teil.unlink()

    def eintragen(self, zeile):
        if os.path.realpath(zeile["datei"]) in self.dateien:
            return
        anhaengen(self.register, zeile)
        self.dateien.add(os.path.realpath(zeile["datei"]))
        self.nach_datei_id[zeile["fileId"]] = zeile["datei"]
        self.beleg_der_datei[os.path.realpath(zeile["datei"])] = zeile["lexoffice_id"]


def registerzeile(eintrag, beleg, pfad, datei_id):
    return dict(datei=str(pfad), lexoffice_id=eintrag["id"],
                voucherStatus=erstes(beleg.get("voucherStatus"), eintrag.get("voucherStatus")),
                voucherNumber=erstes(beleg.get("voucherNumber"), eintrag.get("voucherNumber")),
                voucherDate=erstes(beleg.get("voucherDate"), eintrag.get("voucherDate")),
                contactName=erstes(beleg.get("contactName"), eintrag.get("contactName")),
                totalGrossAmount=erstes(beleg.get("totalGrossAmount"), eintrag.get("totalAmount")),
                fileId=datei_id)


def holen(client, *, zeitraum, ziel, von=None, bis=None, trocken=False):
    try:
        anfang, ende = fenster(zeitraum, von, bis)
        ordner = pathlib.Path(os.path.expanduser(str(ziel)))
        register_zeilen = jsonzeilen(ordner / "lexoffice.jsonl", pflicht=False)
    except Aufruffehler as fehler:
        melden(f"Aufruffehler: {fehler}")
        return 1
    try:
        liste = belegliste(client, voucherStatus="any", voucherDateFrom=anfang.isoformat(),
                           voucherDateTo=ende.isoformat())
    except Lesefehler as fehler:
        melden(f"Aufruffehler: Belegliste nicht lesbar: {fehler} — Schlüssel und Schlüsselbund-Dienst prüfen")
        return 1
    eintraege = [e for e in {text(e.get("id")): e for e in liste}.values()
                 if text(e.get("id")) and KENNUNG.fullmatch(e["id"])]
    kopf = f"holen {zeitraum} ({anfang} bis {ende})"
    if trocken:
        for e in eintraege:
            ausgeben(dict(status="geplant", lexoffice_id=e["id"], voucherStatus=e.get("voucherStatus"),
                          voucherNumber=e.get("voucherNumber"), voucherDate=e.get("voucherDate"),
                          contactName=e.get("contactName"), totalGrossAmount=e.get("totalAmount")))
        melden(f"{kopf}, Trockenlauf: {len(eintraege)} Belege, nichts gespeichert")
        return 0
    ordner.mkdir(parents=True, exist_ok=True)
    ablage = Ablage(ordner, register_zeilen)
    zaehlung, probleme = collections.Counter(), []

    def problem(status, eintrag, grund, **weitere):
        zaehlung[status] += 1
        probleme.append(f"  {status}: {eintrag['id']} {eintrag.get('voucherNumber') or ''} — {grund}")
        ausgeben(dict(status=status, lexoffice_id=eintrag["id"], begruendung=grund, **weitere))

    for e in eintraege:
        try:
            beleg = beleg_lesen(client, e["id"])
        except Lesefehler as fehler:
            problem("fehlgeschlagen", e, str(fehler))
            continue
        datei_ids = [d for d in beleg.get("files") or [] if isinstance(d, str)]
        if not datei_ids:
            problem("ohne_datei", e, "Beleg ohne Datei in lexoffice")
        merkmale = dict(lexoffice_id=e["id"], contactName=erstes(beleg.get("contactName"), e.get("contactName")),
                        voucherDate=erstes(beleg.get("voucherDate"), e.get("voucherDate")),
                        voucherNumber=erstes(beleg.get("voucherNumber"), e.get("voucherNumber")))
        for nr, datei_id in enumerate(datei_ids, 1):
            if not KENNUNG.fullmatch(datei_id):
                problem("fehlgeschlagen", e, f"Datei-ID ungültig: {datei_id!r}", fileId=datei_id)
                continue
            if vorhanden := ablage.bekannt(datei_id):
                zaehlung["vorhanden"] += 1
                ausgeben(dict(registerzeile(e, beleg, vorhanden, datei_id), status="vorhanden"))
                continue
            antwort = client.get(f"/v1/files/{datei_id}", accept="*/*")
            if not antwort.ok:
                problem("fehlgeschlagen", e, f"GET /v1/files/{datei_id} {antwort.meldung()}", fileId=datei_id)
                continue
            endung = ENDUNGEN.get(antwort.inhaltstyp())
            if not endung:
                problem("fehlgeschlagen", e, f"Content-Type {antwort.inhaltstyp() or 'fehlt'} unbekannt",
                        fileId=datei_id)
                continue
            pfad = ablage.frei_fuer(ablage.ordner / dateiname(merkmale, nr, endung), e["id"])
            status = "gespeichert" if ablage.speichern(pfad, antwort.inhalt) else "vorhanden"
            zeile = registerzeile(e, beleg, pfad, datei_id)
            ablage.eintragen(zeile)
            zaehlung[status] += 1
            ausgeben(dict(zeile, status=status))
    melden(f"{kopf}: {len(eintraege)} Belege — gespeichert {zaehlung['gespeichert']}, vorhanden "
           f"{zaehlung['vorhanden']}, fehlgeschlagen {zaehlung['fehlgeschlagen']}, ohne Datei "
           f"{zaehlung['ohne_datei']}")
    for p in probleme:
        melden(p)
    return 0


def schluessel_lesen(dienst):
    try:
        abfrage_ = subprocess.run(["security", "find-generic-password", "-s", dienst, "-w"],
                                  capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as fehler:
        raise Aufruffehler(f"Schlüsselbund nicht erreichbar ({type(fehler).__name__})") from None
    schluessel = abfrage_.stdout.strip() if abfrage_.returncode == 0 else ""
    if not schluessel:
        raise Aufruffehler(f"kein Schlüssel im Schlüsselbund unter Dienst {dienst!r} (security "
                           f"find-generic-password -s {dienst} -w, Exit {abfrage_.returncode})")
    if not re.fullmatch(r"[\x21-\x7e]+", schluessel):
        raise Aufruffehler(f"Schlüssel unter Dienst {dienst!r} enthält Leer- oder Steuerzeichen")
    return schluessel


class Aufrufparser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(1, f"Aufruffehler: {message}\n")


def befehle():
    ap = Aufrufparser(prog="lexoffice.py", description=__doc__,
                      formatter_class=argparse.RawDescriptionHelpFormatter)
    unter = ap.add_subparsers(dest="befehl", required=True)
    h = unter.add_parser("holen", help="Eingangsbelege eines Zeitraums samt Originaldatei holen")
    e = unter.add_parser("erfassen", help="klassifizierte Eingangsbelege anlegen bzw. fertigstellen")
    for p in (h, e):
        p.add_argument("--zeitraum", required=True, help="JJJJ-MM")
        p.add_argument("--api-log", required=True, help="Protokoll der Anfragen, JSON-Zeilen")
        p.add_argument("--trocken", action="store_true", help="nur lesen, nichts schreiben")
        p.add_argument("--schluessel-dienst", default="lexoffice-api",
                       help="Dienstname des Schlüssels im macOS-Schlüsselbund")
    h.add_argument("--ziel", required=True, help="Ordner für die Dateien und lexoffice.jsonl")
    h.add_argument("--von", help="JJJJ-MM-TT, Standard: erster Tag des Zeitraums")
    h.add_argument("--bis", help="JJJJ-MM-TT, Standard: letzter Tag des Zeitraums")
    e.add_argument("--klassifikation", required=True)
    e.add_argument("--belege", required=True)
    e.add_argument("--erfassung", required=True)
    e.add_argument("--lexoffice", help="belege/lexoffice.jsonl aus holen")
    e.add_argument("--projektwurzel", help="für Dateipfade relativ zur Projektwurzel")
    e.add_argument("--zu-pruefen-fertigstellen", action="store_true",
                   help="„zu prüfen“-Belege per PUT abschließen")
    e.add_argument("--nur", nargs="+", metavar="BELEGNR", help="nur diese Belegnummern")
    return ap


def main(argv=None):
    a = befehle().parse_args(argv)
    try:
        monat(a.zeitraum)
        schluessel = schluessel_lesen(a.schluessel_dienst)
    except Aufruffehler as fehler:
        melden(f"Aufruffehler: {fehler}")
        return 1
    client = Client(anfrage=echter_transport(schluessel), api_log=a.api_log)
    try:
        if a.befehl == "holen":
            return holen(client, zeitraum=a.zeitraum, ziel=a.ziel, von=a.von, bis=a.bis, trocken=a.trocken)
        return erfassen(client, zeitraum=a.zeitraum, klassifikation=a.klassifikation, belege=a.belege,
                        erfassung=a.erfassung, lexoffice=a.lexoffice, projektwurzel=a.projektwurzel,
                        zu_pruefen_fertigstellen=a.zu_pruefen_fertigstellen, nur=a.nur, trocken=a.trocken)
    except Exception as fehler:
        melden(f"ANGEHALTEN: unerwarteter Fehler {type(fehler).__name__}: {fehler}")
        traceback.print_exc()
        return 2
    finally:
        client.schliessen()


if __name__ == "__main__":
    sys.exit(main())
