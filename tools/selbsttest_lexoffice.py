#!/usr/bin/env python3
"""Selbsttest des lexoffice-Werkzeugs (S1): `erfassen` und `holen` gegen eine Attrappe.

Kein Netz, kein Schlüsselbund, kein echtes Konto, kein echtes Schlafen. Lieferanten,
Nummern, Beträge und IDs sind erfunden; die Kategorienamen sind die von lexoffice.

    python3 tools/selbsttest_lexoffice.py
"""
import collections, contextlib, copy, datetime, email, http.client, io, json, os, pathlib, re
import socket, subprocess, sys, tempfile, time, types, unicodedata, zoneinfo
import urllib.error, urllib.parse, urllib.response

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
try:
    import lexoffice
except Exception as e:
    sys.exit(f"tools/lexoffice.py fehlt oder lässt sich nicht laden ({type(e).__name__}: {e}).\n"
             f"Die Fälle prüfen das Werkzeug aus S1 und laufen, sobald es importierbar ist.")

ZEITRAUM = "2026-11"
SCHLUESSEL = "lx-test-schluessel-7f3a-geheim"
LATENZ = 0.125
ANGELEGT_AM = "2026-11-01T10:00:00.000+01:00"
KATEGORIEN = [
    ("6a1c0001-0000-4000-8000-00000000c001", "Lizenzen und Konzessionen §13b Drittland", False),
    ("6a1c0002-0000-4000-8000-00000000c002", "Lizenzen und Konzessionen §13b", False),
    ("6a1c0003-0000-4000-8000-00000000c003", "Innergemeinschaftlicher Erwerb", False),
    ("6a1c0004-0000-4000-8000-00000000c004", "Lizenzen und Konzessionen", True),
    ("6a1c0005-0000-4000-8000-00000000c005", "Bewirtungskosten (mit Geschäftspartnern)", True),
    ("6a1c0006-0000-4000-8000-00000000c006", "Nebenkosten des Geldverkehrs", True),
    ("6a1c0007-0000-4000-8000-00000000c007", "Bürobedarf", True),
]
KAT = {name: kid for kid, name, _ in KATEGORIEN}
TEILBAR = {kid: teilbar for kid, _, teilbar in KATEGORIEN}
BERLIN = zoneinfo.ZoneInfo("Europe/Berlin")


class Abbruch(BaseException):
    pass


class Uhr:
    def __init__(self):
        self.jetzt, self.schlaefe = 1000.0, []

    def zeit(self):
        return self.jetzt

    def schlafen(self, sekunden):
        self.schlaefe.append(sekunden)
        self.jetzt += max(0.0, sekunden)


def lx_datum(tag):
    tag = datetime.date.fromisoformat(str(tag)[:10])
    return datetime.datetime(tag.year, tag.month, tag.day, tzinfo=BERLIN).isoformat(
        timespec="milliseconds")


def antwort(status, inhalt, typ="application/json"):
    kopf = http.client.HTTPMessage()
    kopf["Content-Type"] = typ
    return status, kopf, inhalt if isinstance(inhalt, bytes) else json.dumps(inhalt).encode()


def zahl(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def jsonzeilen(pfad):
    pfad = pathlib.Path(pfad)
    if not pfad.exists():
        return []
    return [json.loads(z) for z in pfad.read_text(encoding="utf-8").splitlines() if z.strip()]


class Lexoffice:
    def __init__(self):
        self.uhr = Uhr()
        self.belege, self.dateien, self.aufrufe, self.zaehler = {}, {}, [], 0
        self.zu_viele, self.schreibfehler = {}, {}
        self.zurueck_veraendert, self.doppelt_anlegen, self.upload_fehler = set(), set(), set()
        self.fremd_geaendert, self.utc_nummern, self.dateien_verlieren = set(), set(), set()
        self.abbruch_bei = self.abbruch_erfassung = self.zeilen_beim_abbruch = None
        for tag in range(10, 14):
            self.beleg(nummer=f"ALT-{tag:04d}", datum=f"2026-10-{tag}", brutto=float(tag), steuer=0.0)

    def neue_id(self):
        self.zaehler += 1
        return f"{self.zaehler:08x}-7e57-4000-8000-{self.zaehler:012x}"

    def beleg(self, nummer=None, datum="2026-11-05", brutto=23.80, steuer=3.80, status="open",
              belegtyp="purchaseinvoice", kontakt="Beispiel Software GmbH", version=1,
              beleg_id=None, dateien=(("application/pdf", b"%PDF-1.4 vorhanden\n"),)):
        bid = beleg_id or self.neue_id()
        posten = [] if status == "unchecked" else [dict(
            amount=brutto, taxAmount=steuer, taxRatePercent=19,
            categoryId=KAT["Lizenzen und Konzessionen"])]
        self.belege[bid] = dict(
            id=bid, type=belegtyp, voucherStatus=status, voucherNumber=nummer,
            voucherDate=lx_datum(datum), dueDate=lx_datum(datum), totalGrossAmount=brutto,
            totalTaxAmount=steuer, taxType="gross", useCollectiveContact=status != "unchecked",
            contactName=kontakt, remark=None,
            voucherItems=posten, files=[], version=version,
            createdDate=ANGELEGT_AM, updatedDate=ANGELEGT_AM)
        for typ, inhalt in dateien:
            self.datei_ablegen(bid, typ, inhalt)
        return bid

    def datei_ablegen(self, bid, typ, inhalt, name=None):
        fid = self.neue_id()
        self.dateien[fid] = dict(typ=typ, inhalt=inhalt, name=name)
        self.belege[bid]["files"].append(fid)
        return fid

    def ids(self, nummer):
        return [b["id"] for b in self.belege.values() if b["voucherNumber"] == nummer]

    def schreibend(self, ab=0):
        return [x for x in self.aufrufe[ab:] if x["methode"] in ("POST", "PUT", "PATCH", "DELETE")]

    def angelegt(self, ab=0):
        return [x for x in self.aufrufe[ab:] if (x["methode"], x["pfad"]) == ("POST", "/v1/vouchers")]

    def anfrage(self, methode, pfad, query=None, json=None, datei=None, accept=None):
        name = inhalt = None
        if datei is not None:
            name, inhalt = pathlib.Path(datei).name, pathlib.Path(datei).read_bytes()
        return self.behandeln(methode, pfad, query, json, name, inhalt, accept)

    def behandeln(self, methode, pfad, query, nutzlast, dateiname, dateiinhalt, accept):
        pfad, _, roh = str(pfad).partition("?")
        q = dict(urllib.parse.parse_qsl(roh))
        for k, v in dict(query or {}).items():
            if v is not None:
                q[k] = ",".join(map(str, v)) if isinstance(v, (list, tuple)) else str(v)
        aufruf = dict(methode=methode.upper(), pfad=pfad, query=q, json=copy.deepcopy(nutzlast),
                      datei=dateiname, accept=accept, zeit=self.uhr.zeit(), status=None, antwort=None)
        self.aufrufe.append(aufruf)
        self.uhr.jetzt += LATENZ
        status, kopf, inhalt = self.verteilen(aufruf, dateiinhalt)
        aufruf["status"], aufruf["antwort"] = status, inhalt
        return status, kopf, inhalt

    def verteilen(self, x, dateiinhalt):
        m, p = x["methode"], x["pfad"]
        if self.zu_viele.get((m, p), 0) > 0:
            self.zu_viele[(m, p)] -= 1
            return antwort(429, {"message": "Too Many Requests"})
        teile = p.strip("/").split("/")
        if teile[0] != "v1":
            return antwort(404, {"message": f"unbekannter Pfad {p}"})
        r = teile[1:]
        if (m, r) == ("GET", ["posting-categories"]):
            return antwort(200, [dict(id=k, name=n, type="outgo", contactRequired=False,
                                      splitAllowed=s) for k, n, s in KATEGORIEN])
        if (m, r) == ("GET", ["voucherlist"]):
            return self.liste(x["query"])
        if (m, r) == ("POST", ["vouchers"]):
            return self.anlegen(x["json"])
        if len(r) == 2 and r[0] == "vouchers" and m in ("GET", "PUT"):
            return self.lesen(r[1]) if m == "GET" else self.aendern(r[1], x["json"])
        if m == "POST" and len(r) == 3 and (r[0], r[2]) == ("vouchers", "files"):
            return self.hochladen(r[1], x["datei"], dateiinhalt)
        if m == "GET" and len(r) == 2 and r[0] == "files":
            return self.herunterladen(r[1], x["accept"])
        return antwort(404, {"message": f"unbekannter Pfad {m} {p}"})

    def liste(self, q):
        if not q.get("voucherType") or not q.get("voucherStatus"):
            return antwort(400, {"message": "voucherType und voucherStatus sind Pflicht"})
        groesse, seite = int(q.get("size", 25)), int(q.get("page", 0))
        if not 1 <= groesse <= 250:
            return antwort(400, {"message": "size zwischen 1 und 250"})
        typen, stati = set(q["voucherType"].split(",")), set(q["voucherStatus"].split(","))
        von, bis = q.get("voucherDateFrom", "")[:10], q.get("voucherDateTo", "")[:10]
        treffer = sorted((b for b in self.belege.values()
                          if b["type"] in typen and ("any" in stati or b["voucherStatus"] in stati)
                          and q.get("voucherNumber", "") in (b["voucherNumber"] or "")
                          and von <= b["voucherDate"][:10]
                          and (not bis or b["voucherDate"][:10] <= bis)),
                         key=lambda b: (b["voucherDate"], b["id"]))
        stueck = treffer[seite * groesse:(seite + 1) * groesse]
        return antwort(200, dict(
            content=[dict(id=b["id"], voucherType=b["type"], voucherStatus=b["voucherStatus"],
                          voucherNumber=b["voucherNumber"], voucherDate=self.datum_aus(b),
                          contactName=b["contactName"], totalAmount=b["totalGrossAmount"],
                          openAmount=b["totalGrossAmount"], currency="EUR", archived=False)
                     for b in stueck],
            first=seite == 0, last=(seite + 1) * groesse >= len(treffer),
            totalPages=max(1, -(-len(treffer) // groesse)), totalElements=len(treffer),
            numberOfElements=len(stueck), size=groesse, number=seite))

    def datum_aus(self, b):
        if b["voucherNumber"] not in self.utc_nummern:
            return b["voucherDate"]
        return datetime.datetime.fromisoformat(b["voucherDate"]).astimezone(
            datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    def mangel(self, j):
        if not isinstance(j, dict):
            return "Nutzlast fehlt"
        posten = j.get("voucherItems") or []
        if j.get("type") not in ("purchaseinvoice", "purchasecreditnote"):
            return "type ungültig"
        if not j.get("voucherNumber") or not re.match(r"\d{4}-\d{2}-\d{2}", str(j.get("voucherDate"))):
            return "voucherNumber oder voucherDate fehlt"
        if not posten or not all(isinstance(x, dict) and x.get("categoryId") in TEILBAR for x in posten):
            return "voucherItems fehlen oder categoryId unbekannt"
        if not all(zahl(x.get(f)) for x in posten for f in ("amount", "taxAmount", "taxRatePercent")):
            return "Positionsbeträge fehlen"
        if len(posten) > 1 and not all(TEILBAR[x["categoryId"]] for x in posten):
            return "Aufteilung bei dieser Kategorie nicht möglich"
        if not zahl(j.get("totalGrossAmount")) or not zahl(j.get("totalTaxAmount")):
            return "Summen fehlen"
        if j.get("taxType") == "gross" and (
                abs(sum(x["amount"] for x in posten) - j["totalGrossAmount"]) >= 0.005
                or abs(sum(x["taxAmount"] for x in posten) - j["totalTaxAmount"]) >= 0.005):
            return "Summen passen nicht zu den Positionen"
        return None

    def uebernehmen(self, b, j):
        b.update({f: copy.deepcopy(j.get(f)) for f in (
            "type", "voucherStatus", "voucherNumber", "totalGrossAmount", "totalTaxAmount",
            "taxType", "useCollectiveContact", "contactName", "remark", "voucherItems")})
        b["voucherDate"] = lx_datum(j["voucherDate"])
        b["dueDate"] = lx_datum(j["dueDate"]) if j.get("dueDate") else None
        if b["voucherNumber"] in self.zurueck_veraendert:
            b["voucherItems"][0]["amount"] = round(b["voucherItems"][0]["amount"] + 0.01, 2)

    def bestaetigt(self, bid, status=200):
        b = self.belege[bid]
        return antwort(status, dict(id=bid, resourceUri=f"https://api.lexware.io/v1/vouchers/{bid}",
                                    createdDate=b["createdDate"], updatedDate=b["updatedDate"],
                                    version=b["version"]))

    def anlegen(self, j):
        nummer = j.get("voucherNumber") if isinstance(j, dict) else None
        if nummer is not None and nummer == self.abbruch_bei:
            self.zeilen_beim_abbruch = jsonzeilen(self.abbruch_erfassung)
            raise Abbruch(nummer)
        if fehler := self.mangel(j):
            return antwort(400, {"message": fehler})
        bid = self.neue_id()
        self.belege[bid] = dict(id=bid, files=[], version=1,
                                createdDate=ANGELEGT_AM, updatedDate=ANGELEGT_AM)
        self.uebernehmen(self.belege[bid], j)
        if nummer in self.doppelt_anlegen:
            self.beleg(status="unchecked", kontakt="Beispiel Import", datum="2026-11-30",
                       brutto=1.0, steuer=0.0)
        if self.schreibfehler.get(nummer) == "netz":
            raise TimeoutError("Zeitüberschreitung beim Lesen der Antwort")
        if self.schreibfehler.get(nummer):
            return antwort(504, {"message": "Gateway Timeout"})
        return self.bestaetigt(bid)

    def aendern(self, bid, j):
        b = self.belege.get(bid)
        if b is None:
            return antwort(404, {"message": "Beleg nicht gefunden"})
        if not isinstance(j, dict) or j.get("version") != b["version"]:
            return antwort(409, {"message": "Beleg wurde inzwischen geändert (version)"})
        if b["voucherStatus"] == "unchecked" and j.get("voucherStatus") != "open":
            return antwort(400, {"message": "unchecked nur zu open"})
        if any(f not in b["files"] for f in j.get("files") or []):
            return antwort(406, {"IssueList": [{"i18nKey": "invalid_file_ids", "source": "files",
                                                "type": "validation_failure"}]})
        if fehler := self.mangel(j):
            return antwort(400, {"message": fehler})
        self.uebernehmen(b, j)
        b["files"] = [] if bid in self.dateien_verlieren else list(j.get("files") or [])
        b["version"] += 1
        return self.bestaetigt(bid)

    def lesen(self, bid):
        if bid not in self.belege:
            return antwort(404, {"message": "Beleg nicht gefunden"})
        inhalt = copy.deepcopy(self.belege[bid])
        inhalt["voucherDate"] = self.datum_aus(self.belege[bid])
        if bid in self.fremd_geaendert:
            self.belege[bid]["version"] += 1
        return antwort(200, inhalt)

    def hochladen(self, bid, name, inhalt):
        b = self.belege.get(bid)
        if b is None:
            return antwort(404, {"message": "Beleg nicht gefunden"})
        if inhalt is None:
            return antwort(400, {"message": "Feld file fehlt"})
        if b["voucherNumber"] in self.upload_fehler:
            return antwort(400, {"message": "Datei konnte nicht verarbeitet werden"})
        return antwort(202, {"id": self.datei_ablegen(bid, "application/pdf", inhalt, name)})

    def herunterladen(self, fid, accept):
        d = self.dateien.get(fid)
        if d is None:
            return antwort(404, {"message": "Datei nicht gefunden"})
        if not accept or "json" in accept:
            return antwort(406, {"message": "Not Acceptable"})
        return antwort(200, d["inhalt"], d["typ"])


class Antwort(urllib.response.addinfourl):
    reason = "OK"

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def getheaders(self):
        return list(self.headers.items())


def dateifeld(art, daten):
    nachricht = email.message_from_bytes(b"Content-Type: " + art.encode() + b"\r\n\r\n" + daten)
    for teil in nachricht.get_payload() if nachricht.is_multipart() else []:
        if teil.get_param("name", header="content-disposition") == "file":
            return teil.get_filename() or "datei", teil.get_payload(decode=True)
    return None, None


class Oeffner:
    def __init__(self, attrappe):
        self.attrappe, self.anfragen = attrappe, []

    def __call__(self, req, *_, **__):
        kopf = {k.lower(): v for k, v in req.header_items()}
        self.anfragen.append((req.get_method(), req.full_url, kopf))
        teile = urllib.parse.urlsplit(req.full_url)
        daten = req.data.read() if hasattr(req.data, "read") else (req.data or b"")
        art = kopf.get("content-type", "")
        nutzlast = name = inhalt = None
        if art.startswith("application/json") and daten:
            nutzlast = json.loads(daten)
        elif art.startswith("multipart/form-data"):
            name, inhalt = dateifeld(art, daten)
        status, antwortkopf, koerper = self.attrappe.behandeln(
            req.get_method(), teile.path, dict(urllib.parse.parse_qsl(teile.query)),
            nutzlast, name, inhalt, kopf.get("accept"))
        if status >= 400:
            raise urllib.error.HTTPError(req.full_url, status, "Fehler", antwortkopf,
                                         io.BytesIO(koerper))
        return Antwort(io.BytesIO(koerper), antwortkopf, req.full_url, status)


AUSGANG = (
    dict(belegnr="TEST-A001", lieferant="Beispiel Kunde GmbH", richtung="ausgang",
         behandlung="ausgang", regel="A-01", netto_eur=1000.00, steuer_eur=190.00,
         konfidenz="sicher", datei="belege/TEST-A001.pdf"),
    dict(belegnr="TEST-A001", lieferant="Beispiel Kunde GmbH", datei="belege/TEST-A001.pdf",
         belegdatum="2026-11-10", waehrung="EUR", brutto=1190.00,
         saetze=[dict(satz=19, netto=1000.00, steuer=190.00)]),
)


def eingang(nr, *, lieferant="Beispiel Software GmbH", behandlung="inland_19", regel="E-01",
            kategorie="Lizenzen und Konzessionen", belegdatum="2026-11-05", waehrung="EUR",
            brutto=23.80, saetze=((19, 20.00, 3.80),), netto_eur=20.00, steuer_eur=3.80,
            betrag_erfassung=None, konfidenz="sicher", datei=None, **weitere):
    datei = datei or f"belege/{nr}.pdf"
    k = dict(belegnr=nr, lieferant=lieferant, richtung="eingang", behandlung=behandlung,
             regel=regel, netto_eur=netto_eur, steuer_eur=steuer_eur, konfidenz=konfidenz,
             kategorie=kategorie, betrag_erfassung=betrag_erfassung, datei=datei, **weitere)
    b = dict(belegnr=nr, lieferant=lieferant, datei=datei, belegdatum=belegdatum,
             waehrung=waehrung, brutto=brutto,
             saetze=[dict(satz=s, netto=n, steuer=t) for s, n, t in saetze])
    return {f: w for f, w in k.items() if w is not None}, b


def zeilen_schreiben(pfad, zeilen):
    pathlib.Path(pfad).write_text(
        "".join(json.dumps(z, ensure_ascii=False) + "\n" for z in zeilen), encoding="utf-8")


def lauf_anlegen(tmp, *eingaenge, erfassung_zeilen=()):
    lauf = pathlib.Path(os.path.realpath(tmp)) / ZEITRAUM
    (lauf / "belege").mkdir(parents=True)
    alle = [AUSGANG, *eingaenge]
    for k, b in alle:
        if datei := (b or k).get("datei"):
            (lauf / datei).write_bytes(f"%PDF-1.4\n% Testbeleg {k['belegnr']}\n%%EOF\n".encode())
    zeilen_schreiben(lauf / "30-klassifikation.jsonl", [k for k, _ in alle])
    zeilen_schreiben(lauf / "20-belege.jsonl", [b for _, b in alle if b is not None])
    if erfassung_zeilen:
        zeilen_schreiben(lauf / "40-erfassung.jsonl", erfassung_zeilen)
    return lauf


def jsonobjekte(text):
    objekte = []
    for z in text.splitlines():
        with contextlib.suppress(ValueError):
            if isinstance(o := json.loads(z), dict):
                objekte.append(o)
    return objekte


def client(a, lauf, anfrage=None):
    return lexoffice.Client(anfrage=anfrage or a.anfrage, api_log=str(lauf / "42-api.jsonl"),
                            uhr=a.uhr.zeit, schlafen=a.uhr.schlafen)


def erfassen(a, lauf, anfrage=None, **schalter):
    c = client(a, lauf, anfrage)
    aus, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(aus), contextlib.redirect_stderr(err):
        rc = lexoffice.erfassen(c, zeitraum=ZEITRAUM,
                                klassifikation=str(lauf / "30-klassifikation.jsonl"),
                                belege=str(lauf / "20-belege.jsonl"),
                                erfassung=str(lauf / "40-erfassung.jsonl"), **schalter)
    return types.SimpleNamespace(rc=rc, aus_text=aus.getvalue(), aus=jsonobjekte(aus.getvalue()),
                                 err=err.getvalue(), zeilen=jsonzeilen(lauf / "40-erfassung.jsonl"))


def einmal(a, *eingaenge, **schalter):
    with tempfile.TemporaryDirectory() as tmp:
        return erfassen(a, lauf_anlegen(tmp, *eingaenge), **schalter)


def kurz(aufrufe):
    return "; ".join(f"{x['methode']} {x['pfad']} {x['status']}" for x in aufrufe)[:500]


def letzte(e, nr):
    passend = [z for z in e.zeilen if z.get("belegnummer") == nr]
    return passend[-1] if passend else {}


def zeile(e, nr):
    if not (z := letzte(e, nr)):
        raise AssertionError(
            f"S1 40-erfassung.jsonl: keine Zeile mit belegnummer {nr} (rc={e.rc}, "
            f"{len(e.zeilen)} Zeilen, Felder {sorted(e.zeilen[0]) if e.zeilen else []}; "
            f"stderr {e.err.strip()[:160]!r})")
    return z


def ergebnis(e, nr):
    z = letzte(e, nr)
    return z.get("status"), z.get("beleg_id"), z.get("begruendung")


def einziger(a, nr):
    if len(ids := a.ids(nr)) != 1:
        raise AssertionError(f"S1/P-04: {len(ids)} Belege {nr} in lexoffice statt 1; "
                             f"Aufrufe {kurz(a.aufrufe)}")
    return ids[0]


def gesendet(a, nr):
    posts = [x["json"] for x in a.angelegt() if (x["json"] or {}).get("voucherNumber") == nr]
    if not posts:
        raise AssertionError(f"S1 Schreiben: kein POST /v1/vouchers für {nr}; "
                             f"Aufrufe {kurz(a.aufrufe)}")
    return posts[-1]


def nummern(a, ab=0):
    return [(x["json"] or {}).get("voucherNumber") for x in a.angelegt(ab)]


def cent(x):
    return round(x * 100) if zahl(x) else x


def posten(j):
    return sorted(((x.get("categoryId"), cent(x.get("amount")), cent(x.get("taxAmount")),
                    x.get("taxRatePercent")) for x in j.get("voucherItems") or []), key=repr)


def soll(*positionen):
    return sorted(positionen, key=repr)


def nutzlast_in(o):
    if isinstance(o, dict):
        if "voucherItems" in o:
            return o
        o = list(o.values())
    for x in o if isinstance(o, list) else []:
        if (n := nutzlast_in(x)) is not None:
            return n
    return None


FAELLE = []
def fall(name):
    def deko(f): FAELLE.append((name, f)); return f
    return deko


@fall("S1-01 E-04 §13b Drittland: eine Position, Euro-Betrag, Steuer 0, Satz 19, Kategorie")
def _():
    a = Lexoffice()
    e = einmal(a, eingang(
        "TEST-0001", lieferant="Beispiel Cloud Inc.", behandlung="§13b_drittland", regel="E-04",
        kategorie="Lizenzen und Konzessionen §13b Drittland", brutto=180.00,
        saetze=((0, 180.00, 0.00),), netto_eur=180.00, steuer_eur=34.20))
    j = gesendet(a, "TEST-0001")
    assert posten(j) == [(KAT["Lizenzen und Konzessionen §13b Drittland"], 18000, 0, 19)], \
        f"S1 Positionen §13b: {j.get('voucherItems')}"
    kopf = {f: j.get(f) for f in ("type", "voucherStatus", "voucherNumber", "taxType",
                                  "useCollectiveContact", "contactName", "remark")}
    assert kopf == dict(type="purchaseinvoice", voucherStatus="open", voucherNumber="TEST-0001",
                        taxType="gross", useCollectiveContact=True,
                        contactName="Beispiel Cloud Inc.",
                        remark="bookkeeping-kit 2026-11, Regel E-04"), f"S1 Schreiben, Kopf: {kopf}"
    assert (cent(j.get("totalGrossAmount")), cent(j.get("totalTaxAmount"))) == (18000, 0), \
        f"S1 Summen: {j.get('totalGrossAmount')}, {j.get('totalTaxAmount')}"
    bid = einziger(a, "TEST-0001")
    z = zeile(e, "TEST-0001")
    assert (z.get("status"), z.get("weg"), z.get("beleg_id"), z.get("zuordnung")) == (
        "angelegt", "api_neu", bid, "offen"), f"S1 Zeile in 40-erfassung.jsonl: {z}"
    assert len(a.belege[bid]["files"]) == 1, "S1 Schreiben: Datei am neuen Beleg"
    assert e.rc == 0, f"S1 Exit-Code durchgelaufen: {e.rc}"

@fall("S1-02 E-05 Erwerb 7 %: Satz aus steuersatz, sonst Endung _7, sonst steuer_eur / netto_eur")
def _():
    a = Lexoffice()
    erwerb = dict(lieferant="Beispiel Verlag B.V.", regel="E-05",
                  kategorie="Innergemeinschaftlicher Erwerb", brutto=85.60,
                  saetze=((0, 85.60, 0.00),), netto_eur=85.60)
    einmal(a, eingang("TEST-0021", behandlung="ig_erwerb", steuer_eur=5.99, **erwerb),
           eingang("TEST-0022", behandlung="ig_erwerb_7", steuer_eur=16.26,
                   belegdatum="2026-11-06", **erwerb),
           eingang("TEST-0023", behandlung="ig_erwerb", steuersatz=7, steuer_eur=16.26,
                   belegdatum="2026-11-07", **erwerb))
    ist = {nr: posten(gesendet(a, nr)) for nr in ("TEST-0021", "TEST-0022", "TEST-0023")}
    erwartet = [(KAT["Innergemeinschaftlicher Erwerb"], 8560, 0, 7)]
    assert ist == {nr: erwartet for nr in ist}, f"S1 Positionen Erwerb (Kategorie, Cent, Steuer, Satz): {ist}"

@fall("S1-03 E-02 Inland 7 % und 19 %: zwei Positionen netto + steuer, Summen, zwei Nachkommastellen")
def _():
    a = Lexoffice()
    e = einmal(a, eingang(
        "TEST-0003", lieferant="Muster Fachhandel GmbH", behandlung="inland_7+inland_19",
        regel="E-02", kategorie="Bürobedarf", brutto=17.95,
        saetze=((7, 12.10, 0.85), (19, 4.20, 0.80)), netto_eur=16.30, steuer_eur=1.65))
    j = gesendet(a, "TEST-0003")
    assert posten(j) == soll((KAT["Bürobedarf"], 1295, 85, 7), (KAT["Bürobedarf"], 500, 80, 19)), \
        f"S1 Positionen Inland: {j.get('voucherItems')}"
    assert (cent(j.get("totalGrossAmount")), cent(j.get("totalTaxAmount"))) == (1795, 165), \
        f"S1 Summen: {j.get('totalGrossAmount')}, {j.get('totalTaxAmount')}"
    betraege = [j.get("totalGrossAmount"), j.get("totalTaxAmount")] + [
        x.get(f) for x in j["voucherItems"] for f in ("amount", "taxAmount")]
    assert all(zahl(b) and round(b, 2) == b for b in betraege), \
        f"S1 Positionen: Beträge mit zwei Nachkommastellen, gesendet {betraege}"
    assert ergebnis(e, "TEST-0003")[0] == "angelegt", f"S1: {letzte(e, 'TEST-0003')}"

@fall("S1-04 F-01 Fremdwährung §13b: betrag_erfassung schlägt netto_eur; ohne beides übersprungen")
def _():
    a = Lexoffice()
    usd = dict(lieferant="Beispiel Cloud Inc.", behandlung="§13b_drittland", regel="E-04",
               kategorie="Lizenzen und Konzessionen §13b Drittland", waehrung="USD")
    e = einmal(a, eingang("TEST-0041", brutto=100.00, saetze=((0, 100.00, 0.00),), netto_eur=92.00,
                          steuer_eur=17.48, betrag_erfassung=93.41, **usd),
               eingang("TEST-0042", brutto=50.00, saetze=((0, 50.00, 0.00),), netto_eur=None,
                       steuer_eur=None, belegdatum="2026-11-06", **usd))
    j = gesendet(a, "TEST-0041")
    assert posten(j) == [(KAT["Lizenzen und Konzessionen §13b Drittland"], 9341, 0, 19)], \
        f"S1/F-01 Positionen: {j.get('voucherItems')}"
    status, _, grund = ergebnis(e, "TEST-0042")
    assert (status, bool(grund)) == ("uebersprungen", True), \
        f"S1 Fremdwährung ohne Euro-Betrag: {letzte(e, 'TEST-0042')}"
    assert nummern(a) == ["TEST-0041"], f"S1 kein Schreibaufruf für TEST-0042: {nummern(a)}"

@fall("S1-05 P-04 exakte Dublette: bereits_vorhanden mit deren ID, kein Schreibaufruf")
def _():
    a = Lexoffice()
    vorhanden = a.beleg(nummer="TEST-0005")
    e = einmal(a, eingang("TEST-0005"))
    assert ergebnis(e, "TEST-0005")[:2] == ("bereits_vorhanden", vorhanden), \
        f"S1/P-04: {letzte(e, 'TEST-0005')}"
    assert not a.schreibend(), f"S1/P-04 kein Schreibaufruf: {kurz(a.schreibend())}"

@fall("S1-06 P-04 Teiltreffer gleiche Nummer, anderer Betrag: übersprungen, kein Schreibaufruf")
def _():
    a = Lexoffice()
    fremd = a.beleg(nummer="TEST-0006", brutto=25.00, steuer=3.99)
    e = einmal(a, eingang("TEST-0006"))
    status, _, grund = ergebnis(e, "TEST-0006")
    assert status == "uebersprungen" and str(grund).startswith(f"Teiltreffer {fremd}"), \
        f"S1/P-04 Teiltreffer: {letzte(e, 'TEST-0006')}"
    assert not a.schreibend(), f"S1/P-04 kein Schreibaufruf: {kurz(a.schreibend())}"

@fall("S1-07 P-04 'zu prüfen' ohne Nummer, gleicher Betrag, ±10 Tage: übersprungen; außerhalb angelegt")
def _():
    a = Lexoffice()
    offen = a.beleg(status="unchecked", kontakt=None, datum="2026-11-11")
    a.beleg(status="unchecked", kontakt=None, datum="2026-12-01", brutto=47.60, steuer=7.60)
    e = einmal(a, eingang("TEST-0007"),
               eingang("TEST-0071", belegdatum="2026-11-20", brutto=47.60,
                       saetze=((19, 40.00, 7.60),), netto_eur=40.00, steuer_eur=7.60))
    status, _, grund = ergebnis(e, "TEST-0007")
    assert status == "uebersprungen" and str(grund).startswith(
        f"liegt evtl. schon als zu prüfen vor: {offen}"), f"S1/P-04 zu prüfen: {letzte(e, 'TEST-0007')}"
    assert nummern(a) == ["TEST-0071"], \
        f"S1/P-04 Fenster ±10 Tage: angelegt {nummern(a)}, erwartet nur TEST-0071"

@fall("S1-08 Bewirtung, Gutschrift, Kategorie fehlt/unbekannt, Entscheidung offen: übersprungen mit Grund")
def _():
    a = Lexoffice()
    e = einmal(
        a, eingang("TEST-0080"),
        eingang("TEST-0081", lieferant="Beispiel Gasthaus GmbH", behandlung="inland_7+inland_19",
                regel="E-09", kategorie="Bewirtungskosten (mit Geschäftspartnern)", brutto=44.00,
                saetze=((7, 30.00, 2.10), (19, 10.00, 1.90)), netto_eur=40.00, steuer_eur=4.00),
        eingang("TEST-0082", brutto=-23.80, saetze=((19, -20.00, -3.80),), netto_eur=-20.00,
                steuer_eur=-3.80),
        eingang("TEST-0083", lieferant="Beispiel Cloud Inc.", behandlung="§13b_drittland",
                regel="E-04", kategorie="Lizenzen und Konzessionen §13b Dritt", brutto=180.00,
                saetze=((0, 180.00, 0.00),), netto_eur=180.00, steuer_eur=34.20),
        eingang("TEST-0084", kategorie=None),
        eingang("TEST-0085", konfidenz="entscheidung_noetig"),
        eingang("TEST-0086", konfidenz="unsicher", vorlage=dict(
            sachverhalt="Nutzung betrieblich oder privat",
            optionen=["inland_19", "kein_vorsteuerabzug"])))
    ueber = [f"TEST-008{i}" for i in range(1, 7)]
    ist = {nr: (ergebnis(e, nr)[0], bool(ergebnis(e, nr)[2])) for nr in ueber}
    assert ist == {nr: ("uebersprungen", True) for nr in ueber}, \
        f"S1 nicht per API (Status, Grund vorhanden): {ist}"
    bid = einziger(a, "TEST-0080")
    assert [(x["methode"], x["pfad"]) for x in a.schreibend()] == [
        ("POST", "/v1/vouchers"), ("POST", f"/v1/vouchers/{bid}/files")], \
        f"S1 Schreibaufrufe nur für TEST-0080: {kurz(a.schreibend())}"

@fall("S1-09 §13b mit zwei Positionen (splitAllowed false): übersprungen, kein Schreibaufruf")
def _():
    a = Lexoffice()
    e = einmal(a, eingang(
        "TEST-0009", lieferant="Beispiel Hosting Inc.", behandlung="§13b_drittland", regel="E-04",
        kategorie="Lizenzen und Konzessionen §13b Drittland", brutto=209.50,
        saetze=((0, 150.00, 0.00), (19, 50.00, 9.50)), netto_eur=200.00, steuer_eur=38.00))
    status, _, grund = ergebnis(e, "TEST-0009")
    assert (status, bool(grund)) == ("uebersprungen", True), f"S1 §13b aufgeteilt: {letzte(e, 'TEST-0009')}"
    assert not a.schreibend(), f"S1 kein Schreibaufruf: {kurz(a.schreibend())}"


def zu_pruefen_lauf(fertigstellen):
    a = Lexoffice()
    offen = a.beleg(status="unchecked", kontakt=None, version=3)
    datei = f"belege/lx_Beispiel_Software_GmbH_2026-11-05_{offen[:8]}.pdf"
    with tempfile.TemporaryDirectory() as tmp:
        lauf = lauf_anlegen(tmp, eingang("TEST-0010", datei=datei))
        zeilen_schreiben(lauf / "belege" / "lexoffice.jsonl", [dict(
            datei=str(lauf / datei), lexoffice_id=offen, voucherStatus="unchecked",
            voucherNumber=None, voucherDate=lx_datum("2026-11-05"), contactName=None,
            totalGrossAmount=23.80, fileId=a.belege[offen]["files"][0])])
        e = erfassen(a, lauf, lexoffice=str(lauf / "belege" / "lexoffice.jsonl"),
                     zu_pruefen_fertigstellen=fertigstellen)
    return a, e, offen


@fall("S1-10 'zu prüfen' mit --zu-pruefen-fertigstellen: PUT mit version, open, Kontakt; ohne übersprungen")
def _():
    a, e, offen = zu_pruefen_lauf(True)
    assert [(x["methode"], x["pfad"]) for x in a.schreibend()] == [("PUT", f"/v1/vouchers/{offen}")], \
        f"S1 Fertigstellen: genau ein PUT, kein POST, keine Datei: {kurz(a.schreibend())}; " \
        f"Zeile {letzte(e, 'TEST-0010')}"
    j = a.schreibend()[0]["json"] or {}
    kopf = {f: j.get(f) for f in ("version", "voucherStatus", "type", "voucherNumber",
                                  "useCollectiveContact", "contactName")}
    assert kopf == dict(version=3, voucherStatus="open", type="purchaseinvoice",
                        voucherNumber="TEST-0010", useCollectiveContact=True,
                        contactName="Beispiel Software GmbH"), f"S1 PUT, Kopf: {kopf}"
    assert posten(j) == [(KAT["Lizenzen und Konzessionen"], 2380, 380, 19)], \
        f"S1 PUT mit vollem Beleg: {j.get('voucherItems')}"
    z = zeile(e, "TEST-0010")
    assert (z.get("status"), z.get("weg"), z.get("beleg_id")) == (
        "angelegt", "api_fertiggestellt", offen), f"S1 Zeile: {z}"
    assert (a.belege[offen]["voucherStatus"], len(a.belege[offen]["files"])) == ("open", 1), \
        "S1 Fertigstellen: Dateien bleiben unberührt"
    a, e, offen = zu_pruefen_lauf(False)
    assert ergebnis(e, "TEST-0010")[0] == "uebersprungen" and not a.schreibend(), \
        f"S1 ohne Schalter: {letzte(e, 'TEST-0010')}; {kurz(a.schreibend())}"

@fall("S1-11 vorhandener Beleg nicht mehr 'zu prüfen': bereits_vorhanden, kein PUT")
def _():
    a = Lexoffice()
    da = a.beleg(nummer="TEST-0011", version=2)
    e = einmal(a, eingang("TEST-0011", lexoffice_id=da), zu_pruefen_fertigstellen=True)
    assert ergebnis(e, "TEST-0011")[:2] == ("bereits_vorhanden", da), f"S1: {letzte(e, 'TEST-0011')}"
    assert not a.schreibend(), f"S1 kein Schreibaufruf: {kurz(a.schreibend())}"

@fall("S1-12 409 beim PUT: fehlgeschlagen, kein zweiter PUT, nächster Beleg läuft")
def _():
    a = Lexoffice()
    offen = a.beleg(status="unchecked", kontakt=None, version=5, datum="2026-11-06",
                    brutto=59.50, steuer=9.50)
    a.fremd_geaendert.add(offen)
    e = einmal(a, eingang("TEST-0121", lexoffice_id=offen, belegdatum="2026-11-06", brutto=59.50,
                          saetze=((19, 50.00, 9.50),), netto_eur=50.00, steuer_eur=9.50),
               eingang("TEST-0122"), zu_pruefen_fertigstellen=True)
    puts = [(x["pfad"], x["status"]) for x in a.schreibend() if x["methode"] == "PUT"]
    assert puts == [(f"/v1/vouchers/{offen}", 409)], f"S1 409: genau ein PUT, keine Wiederholung: {puts}"
    ist = (ergebnis(e, "TEST-0121")[0], ergebnis(e, "TEST-0122")[0], nummern(a), e.rc)
    assert ist == ("fehlgeschlagen", "angelegt", ["TEST-0122"], 0), \
        f"S1 409 (Status 0121, Status 0122, angelegt, Exit): {ist}"

@fall("S1-13 Abweichung beim Zurücklesen: abweichung, keine weiteren Schreibaufrufe, Exit 2")
def _():
    a = Lexoffice()
    a.zurueck_veraendert.add("TEST-0131")
    e = einmal(a, eingang("TEST-0131"), eingang("TEST-0132", belegdatum="2026-11-07"))
    bid = einziger(a, "TEST-0131")
    assert ergebnis(e, "TEST-0131")[:2] == ("abweichung", bid), f"S1 Zurücklesen: {letzte(e, 'TEST-0131')}"
    assert nummern(a) == ["TEST-0131"] and {x["pfad"] for x in a.schreibend()} <= {
        "/v1/vouchers", f"/v1/vouchers/{bid}/files"}, \
        f"S1 Haltepunkt: keine weiteren Schreibaufrufe: {kurz(a.schreibend())}"
    assert e.rc == 2, f"S1 Haltepunkt Exit 2: {e.rc}"

@fall("S1-14 Bestand +2 nach einem POST: angehalten, keine weiteren Schreibaufrufe, Exit 2")
def _():
    a = Lexoffice()
    a.doppelt_anlegen.add("TEST-0141")
    e = einmal(a, eingang("TEST-0141"), eingang("TEST-0142", belegdatum="2026-11-07"))
    assert ergebnis(e, "TEST-0141")[0] == "angehalten", f"S1 Bestand nachher: {letzte(e, 'TEST-0141')}"
    assert (nummern(a), e.rc) == (["TEST-0141"], 2), \
        f"S1 Haltepunkt (angelegt, Exit): {nummern(a)}, {e.rc}"

@fall("S1-15 504 bzw. Netzfehler beim POST: kein zweiter POST, angehalten, Exit 2")
def _():
    ist = {}
    for fehler in ("504", "netz"):
        a = Lexoffice()
        a.schreibfehler["TEST-0151"] = fehler
        e = einmal(a, eingang("TEST-0151"), eingang("TEST-0152", belegdatum="2026-11-07"))
        ist[fehler] = ([(x["methode"], x["pfad"]) for x in a.schreibend()],
                       ergebnis(e, "TEST-0151")[0], e.rc)
    erwartet = ([("POST", "/v1/vouchers")], "angehalten", 2)
    assert ist == {"504": erwartet, "netz": erwartet}, \
        f"S1 Haltepunkt (Schreibaufrufe, Status, Exit): {ist}"

@fall("S1-16 429: dieselbe Anfrage nach 1 s erneut, dann Erfolg; Anfragen ≥ 0,5 s auseinander")
def _():
    a = Lexoffice()
    a.zu_viele[("POST", "/v1/vouchers")] = 1
    e = einmal(a, eingang("TEST-0161"), eingang("TEST-0162", belegdatum="2026-11-07"))
    versuche = [x for x in a.angelegt() if (x["json"] or {}).get("voucherNumber") == "TEST-0161"]
    assert [x["status"] for x in versuche] == [429, 200], \
        f"S1 429 (Status je Versuch): {[x['status'] for x in versuche]}"
    pause = versuche[1]["zeit"] - versuche[0]["zeit"]
    assert versuche[1]["json"] == versuche[0]["json"] and pause >= 1.0 - 1e-9, \
        f"S1 429: dieselbe Anfrage nach 1 s, Abstand {pause} s"
    zeiten = [x["zeit"] for x in a.aufrufe]
    abstand = min((b - v for v, b in zip(zeiten, zeiten[1:])), default=None)
    assert abstand is not None and abstand >= 0.5 - 1e-9, \
        f"S1 höchstens 2 Anfragen/s: kleinster Abstand {abstand} s"
    ist = (ergebnis(e, "TEST-0161")[0], ergebnis(e, "TEST-0162")[0], len(a.ids("TEST-0161")), e.rc)
    assert ist == ("angelegt", "angelegt", 1, 0), f"S1 429 (Status, Status, Belege 0161, Exit): {ist}"

@fall("S1-17 sofort mitschreiben: Abbruch nach Beleg 2 von 3 → zwei Zeilen; zweiter Lauf nur der dritte")
def _():
    a = Lexoffice()
    with tempfile.TemporaryDirectory() as tmp:
        lauf = lauf_anlegen(tmp, eingang("TEST-0171"), eingang("TEST-0172", belegdatum="2026-11-06"),
                            eingang("TEST-0173", belegdatum="2026-11-07"))
        a.abbruch_bei, a.abbruch_erfassung = "TEST-0173", lauf / "40-erfassung.jsonl"
        with contextlib.suppress(Abbruch):
            erfassen(a, lauf)
        a.abbruch_bei, start = None, len(a.aufrufe)
        e = erfassen(a, lauf)
    beim_abbruch = [(z.get("belegnummer"), z.get("status")) for z in a.zeilen_beim_abbruch or []]
    assert beim_abbruch == [("TEST-0171", "angelegt"), ("TEST-0172", "angelegt")], \
        f"S1 Mitschreiben vor dem nächsten Beleg, auf der Platte beim Abbruch: {beim_abbruch}" + (
            "" if a.zeilen_beim_abbruch is not None else " (POST für TEST-0173 nie erreicht)")
    assert nummern(a, start) == ["TEST-0173"], \
        f"S1 Wiederaufnahme: im zweiten Lauf angelegt {nummern(a, start)}"
    ist = ([len(a.ids(nr)) for nr in ("TEST-0171", "TEST-0172", "TEST-0173")],
           ergebnis(e, "TEST-0173")[0])
    assert ist == ([1, 1, 1], "angelegt"), f"S1 Wiederaufnahme (Belege je Nummer, Status 0173): {ist}"

@fall("S1-18 --trocken: alle GETs, kein POST/PUT, Zeilen 'geplant' mit Payload, 40-erfassung unverändert")
def _():
    a = Lexoffice()
    frueher = dict(datei="belege/TEST-0099.pdf", lieferant="Beispiel Software GmbH",
                   belegnummer="TEST-0099", belegdatum="2026-11-02", betrag=23.80, waehrung="EUR",
                   behandlung="inland_19", kategorie="Lizenzen und Konzessionen", regel="E-01",
                   status="angelegt", zuordnung="offen",
                   beleg_id="00000099-7e57-4000-8000-000000000099",
                   zeitpunkt="2026-12-01T09:00:00", begruendung=None, weg="api_neu")
    with tempfile.TemporaryDirectory() as tmp:
        lauf = lauf_anlegen(tmp, eingang("TEST-0181"), eingang("TEST-0182", belegdatum="2026-11-06"),
                            erfassung_zeilen=[frueher])
        vorher = (lauf / "40-erfassung.jsonl").read_bytes()
        e = erfassen(a, lauf, trocken=True)
        nachher = (lauf / "40-erfassung.jsonl").read_bytes()
    assert not a.schreibend(), f"S1 --trocken: kein POST/PUT: {kurz(a.schreibend())}"
    assert nachher == vorher, "S1 --trocken: 40-erfassung.jsonl bleibt unberührt"
    geplant = sorted(str((nutzlast_in(z) or {}).get("voucherNumber"))
                     for z in e.aus if z.get("status") == "geplant")
    assert geplant == ["TEST-0181", "TEST-0182"], \
        f"S1 --trocken: je Beleg eine Zeile 'geplant' mit Payload: {geplant}; stdout {e.aus_text[:300]!r}"
    gets = [x for x in a.aufrufe if x["methode"] == "GET"]
    gelesen = dict(
        kategorien=any(x["pfad"] == "/v1/posting-categories" for x in gets),
        dubletten=sorted({x["query"].get("voucherNumber") for x in gets
                          if x["pfad"] == "/v1/voucherlist" and x["query"].get("voucherNumber")}),
        bestand=any(x["pfad"] == "/v1/voucherlist" and x["query"].get("size") == "1"
                    and "voucherNumber" not in x["query"] for x in gets))
    assert gelesen == dict(kategorien=True, dubletten=["TEST-0181", "TEST-0182"], bestand=True), \
        f"S1 --trocken: alle GETs laufen: {gelesen}"

@fall("S1-19 API-Protokoll: eine Zeile je Anfrage, ohne Schlüssel und ohne Authorization")
def _():
    a = Lexoffice()
    oeffner = Oeffner(a)
    with tempfile.TemporaryDirectory() as tmp:
        lauf = lauf_anlegen(tmp, eingang("TEST-0191"))
        e = erfassen(a, lauf, anfrage=lexoffice.echter_transport(SCHLUESSEL, oeffnen=oeffner))
        log = lauf / "42-api.jsonl"
        protokoll = log.read_text(encoding="utf-8") if log.exists() else ""
    kopf = [(m, url.startswith("https://api.lexware.io/v1/"),
             k.get("authorization") == f"Bearer {SCHLUESSEL}", k.get("accept"))
            for m, url, k in oeffner.anfragen]
    assert kopf and all(basis and bearer and acc == "application/json"
                        for _, basis, bearer, acc in kopf), \
        f"S1 Gemeinsam (Methode, Basis, Bearer, Accept) je Anfrage: {kopf}"
    zeilen = jsonobjekte(protokoll)
    felder = {"zeitpunkt", "methode", "pfad", "status", "dauer_ms", "antwort"}
    assert len(zeilen) == len(oeffner.anfragen) and all(felder <= set(z) for z in zeilen), \
        f"S1 API-Protokoll: {len(zeilen)} Zeilen für {len(oeffner.anfragen)} Anfragen, " \
        f"Felder {sorted(zeilen[0]) if zeilen else []}"
    funde = [w for w in (SCHLUESSEL, "authorization") if w.lower() in protokoll.lower()]
    assert not funde, f"S1 API-Protokoll enthält {funde}"
    assert SCHLUESSEL not in e.aus_text + e.err + json.dumps(e.zeilen), \
        "S1: Schlüssel in Ausgabe oder 40-erfassung.jsonl"
    assert ergebnis(e, "TEST-0191")[0] == "angelegt", \
        f"S1 echter Transport, multipart-Feld file: {letzte(e, 'TEST-0191')}"


def holen(a, ziel):
    c = client(a, ziel.parent)
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        rc = lexoffice.holen(c, zeitraum=ZEITRAUM, ziel=str(ziel))
    dateien = {unicodedata.normalize("NFC", p.name): p.read_bytes()
               for p in ziel.iterdir() if p.name != "lexoffice.jsonl"}
    return rc, dateien, jsonzeilen(ziel / "lexoffice.jsonl")


def eintraege(zeilen, ziel):
    def ort(datei):
        d = str(datei or "")
        if os.path.isabs(d) and os.path.realpath(os.path.dirname(d)) == str(ziel):
            return unicodedata.normalize("NFC", os.path.basename(d))
        return d
    return collections.Counter(
        (ort(z.get("datei")), z.get("lexoffice_id"), z.get("voucherStatus"), z.get("voucherNumber"),
         str(z.get("voucherDate"))[:10], z.get("contactName"), cent(z.get("totalGrossAmount")),
         z.get("fileId")) for z in zeilen)


@fall("S1-20 holen: Endung aus Content-Type, Namen nach Schema, lexoffice.jsonl; zweiter Lauf ändert nichts")
def _():
    a = Lexoffice()
    ids = {k: f"5e1f000{i}-2b3c-4d5e-8f60-00000000000{i}" for i, k in enumerate("abcd", 1)}
    a.beleg(beleg_id=ids["a"], nummer="TEST0201", datum="2026-11-03",
            dateien=[("application/pdf", b"%PDF-1.4 TEST0201")])
    a.beleg(beleg_id=ids["b"], status="unchecked", datum="2026-11-12",
            kontakt="Müller Bürobedarf GmbH", brutto=35.70, steuer=5.70,
            dateien=[("image/jpeg", b"\xff\xd8\xff Beleg"), ("image/png", b"\x89PNG Beleg")])
    a.beleg(beleg_id=ids["c"], nummer="TEST0203", datum="2026-11-20", kontakt="Beispiel Energie AG",
            brutto=119.00, steuer=19.00, dateien=[("application/xml", b"<?xml version='1.0'?><Invoice/>")])
    a.beleg(beleg_id=ids["d"], nummer="GS0204", belegtyp="purchasecreditnote", datum="2026-11-25",
            kontakt="Beispiel Cloud GmbH", brutto=11.90, steuer=1.90)
    a.beleg(nummer="TEST0205", datum="2026-10-31")
    a.beleg(nummer="TEST0206", belegtyp="salesinvoice", datum="2026-11-15", kontakt="Beispiel Kunde GmbH")
    namen = {("a", 0): "lx_Beispiel_Software_GmbH_2026-11-03_TEST0201.pdf",
             ("b", 0): "lx_Müller_Bürobedarf_GmbH_2026-11-12_5e1f0002.jpg",
             ("b", 1): "lx_Müller_Bürobedarf_GmbH_2026-11-12_5e1f0002_2.png",
             ("c", 0): "lx_Beispiel_Energie_AG_2026-11-20_TEST0203.xml",
             ("d", 0): "lx_Beispiel_Cloud_GmbH_2026-11-25_GS0204.pdf"}
    belege = {k: a.belege[bid] for k, bid in ids.items()}
    soll_dateien = {n: a.dateien[belege[k]["files"][i]]["inhalt"] for (k, i), n in namen.items()}
    soll_zeilen = collections.Counter(
        (n, ids[k], belege[k]["voucherStatus"], belege[k]["voucherNumber"],
         belege[k]["voucherDate"][:10], belege[k]["contactName"],
         cent(belege[k]["totalGrossAmount"]), belege[k]["files"][i]) for (k, i), n in namen.items())
    with tempfile.TemporaryDirectory() as tmp:
        ziel = pathlib.Path(os.path.realpath(tmp)) / ZEITRAUM / "belege"
        ziel.mkdir(parents=True)
        rc1, erste, zeilen1 = holen(a, ziel)
        geaendert = ziel / namen[("a", 0)]
        if geaendert.exists():
            geaendert.write_bytes(b"lokal geaendert")
        rc2, zweite, zeilen2 = holen(a, ziel)
        eintraege1, eintraege2 = eintraege(zeilen1, ziel), eintraege(zeilen2, ziel)
    abrufe = [x for x in a.aufrufe if x["pfad"].startswith("/v1/files")]
    assert erste == soll_dateien, \
        f"S1 holen, Dateien: {sorted(erste)}; Datei-Abrufe {kurz(abrufe)}"
    assert eintraege1 == soll_zeilen, f"S1 holen, lexoffice.jsonl: {sorted(eintraege1, key=repr)}"
    assert (rc1, rc2) == (0, 0), f"S1 holen Exit: {rc1}, {rc2}"
    assert zweite == {**soll_dateien, geaendert.name: b"lokal geaendert"}, \
        f"S1 holen, zweiter Lauf überschreibt nichts und legt nichts neu an: {sorted(zweite)}"
    assert eintraege2 == soll_zeilen, \
        f"S1 holen, zweiter Lauf doppelt keine Zeile: {len(zeilen2)} statt {len(zeilen1)} Zeilen"

@fall("S1-21 Datei-Upload scheitert nach dem Anlegen: fehlgeschlagen mit beleg_id, nächster Beleg läuft")
def _():
    a = Lexoffice()
    a.upload_fehler.add("TEST-0211")
    e = einmal(a, eingang("TEST-0211"), eingang("TEST-0212", belegdatum="2026-11-07"))
    bid = einziger(a, "TEST-0211")
    status, beleg_id, grund = ergebnis(e, "TEST-0211")
    assert (status, beleg_id, "Beleg ohne Datei angelegt" in str(grund)) == (
        "fehlgeschlagen", bid, True), f"S1 Upload gescheitert: {letzte(e, 'TEST-0211')}"
    ist = (ergebnis(e, "TEST-0212")[0], nummern(a), e.rc)
    assert ist == ("angelegt", ["TEST-0211", "TEST-0212"], 0), \
        f"S1 nächster Beleg läuft (Status, angelegt, Exit): {ist}"

@fall("S1-22 E-05 ig_erwerb_satz_offen: übersprungen, kein Schreibaufruf")
def _():
    a = Lexoffice()
    e = einmal(a, eingang(
        "TEST-0220", lieferant="Beispiel Verlag B.V.", behandlung="ig_erwerb_satz_offen", regel="E-05",
        kategorie="Innergemeinschaftlicher Erwerb", brutto=85.60, saetze=((0, 85.60, 0.00),),
        netto_eur=85.60, steuer_eur=16.26))
    status, _, grund = ergebnis(e, "TEST-0220")
    assert (status, bool(grund)) == ("uebersprungen", True), f"S1/E-05: {letzte(e, 'TEST-0220')}"
    assert not a.schreibend(), f"S1/E-05 kein Schreibaufruf: {kurz(a.schreibend())}"

@fall("S1-23 P-04 Beleg doppelt als 'zu prüfen' im System: übersprungen mit beiden IDs, kein PUT")
def _():
    a = Lexoffice()
    eigen = a.beleg(nummer="TEST-0230", status="unchecked", kontakt=None)
    zweit = a.beleg(nummer="TEST-0230", status="unchecked", kontakt=None)
    e = einmal(a, eingang("TEST-0230", lexoffice_id=eigen), zu_pruefen_fertigstellen=True)
    status, _, grund = ergebnis(e, "TEST-0230")
    assert status == "uebersprungen" and str(grund).startswith("Dublette im System: ") and \
        eigen in str(grund) and zweit in str(grund), \
        f"S1/P-04 Dublette im System: {letzte(e, 'TEST-0230')}"
    assert not a.schreibend(), f"S1/P-03 kein Schreibaufruf: {kurz(a.schreibend())}"

@fall("S1-24 voucherDate mit Versatz Europe/Berlin (Winter +01:00, Sommer +02:00), dueDate gleich")
def _():
    a = Lexoffice()
    e = einmal(a, eingang("TEST-0241"), eingang("TEST-0242", belegdatum="2026-10-20"))
    ist = {nr: (gesendet(a, nr).get("voucherDate"), gesendet(a, nr).get("dueDate"))
           for nr in ("TEST-0241", "TEST-0242")}
    assert ist == {"TEST-0241": ("2026-11-05T00:00:00.000+01:00",) * 2,
                   "TEST-0242": ("2026-10-20T00:00:00.000+02:00",) * 2}, \
        f"S1 Datumsformat (voucherDate, dueDate): {ist}"
    ist = (ergebnis(e, "TEST-0241")[0], ergebnis(e, "TEST-0242")[0])
    assert ist == ("angelegt", "angelegt"), f"S1 Zurücklesen vergleicht den Datumsteil: {ist}"

@fall("S1-25 P-04 Lieferant normalisiert: 'Beispiel Cloud, Inc.' = 'Beispiel Cloud Inc', leer gleich, anderer Teiltreffer")
def _():
    a = Lexoffice()
    gleich = a.beleg(nummer="TEST-0251", kontakt="Beispiel Cloud, Inc.")
    leer = a.beleg(nummer="TEST-0252", kontakt=None)
    anders = a.beleg(nummer="TEST-0253", kontakt="Muster Hosting Ltd")
    e = einmal(a, *(eingang(nr, lieferant="Beispiel Cloud Inc")
                    for nr in ("TEST-0251", "TEST-0252", "TEST-0253")))
    ist = {nr: ergebnis(e, nr)[:2] for nr in ("TEST-0251", "TEST-0252")}
    assert ist == {"TEST-0251": ("bereits_vorhanden", gleich), "TEST-0252": ("bereits_vorhanden", leer)}, \
        f"S1/P-04 Lieferant gleich oder leer: {ist}"
    status, _, grund = ergebnis(e, "TEST-0253")
    assert status == "uebersprungen" and str(grund).startswith(f"Teiltreffer {anders}"), \
        f"S1/P-04 anderer Lieferant: {letzte(e, 'TEST-0253')}"
    assert not a.schreibend(), f"S1/P-04 nie neu anlegen: {kurz(a.schreibend())}"

@fall("S1-26 specs-1 Belegzeile fehlt in 20-belege.jsonl: übersprungen mit Grund, kein Schreibaufruf")
def _():
    a = Lexoffice()
    ohne_belegzeile, _ = eingang("TEST-0261")
    e = einmal(a, (ohne_belegzeile, None), eingang("TEST-0262", belegdatum="2026-11-06"))
    status, _, grund = ergebnis(e, "TEST-0261")
    assert status == "uebersprungen" and str(grund).startswith("Belegzeile fehlt in 20-belege.jsonl"), \
        f"S1 Eingabe je Beleg: {letzte(e, 'TEST-0261')}"
    assert nummern(a) == ["TEST-0262"], f"S1 kein Schreibaufruf für TEST-0261: angelegt {nummern(a)}"

@fall("S1-27 specs-1 Aliasse der Belegzeile werden gelesen; datum mit nur JJJJ-MM ist kein belegdatum")
def _():
    a = Lexoffice()

    def ohne_datei(nr, **felder):
        k, _ = eingang(nr, **felder)
        k.pop("datei")
        return k
    ohne_vorsteuer = dict(behandlung="kein_vorsteuerabzug", regel="E-09",
                          kategorie="Nebenkosten des Geldverkehrs")
    e = einmal(
        a,
        (ohne_datei("TEST-0271"), dict(
            rechnungsnummer="TEST-0271", lieferant_name="Beispiel Software GmbH",
            rechnungsdatum="2026-11-05", waehrung="EUR", gesamtbetrag=23.80,
            summen=[dict(satz=19, netto=20.00, steuer=3.80, brutto=23.80)],
            datei="belege/TEST-0271.pdf")),
        (ohne_datei("TEST-0272", netto_eur=5.00, steuer_eur=0.95, **ohne_vorsteuer), dict(
            belegnummer="TEST-0272", lieferant="Beispiel Software GmbH", belegdatum="2026-11-06",
            waehrung="EUR", betrag=5.95, saetze=[dict(satz=19, netto=5.00, steuer=0.95)],
            datei="belege/TEST-0272.pdf")),
        (ohne_datei("TEST-0273", netto_eur=10.00, steuer_eur=1.90, **ohne_vorsteuer), dict(
            belegnr="TEST-0273", lieferant="Beispiel Software GmbH", belegdatum="2026-11-07",
            waehrung="EUR", gesamtbetrag=11.90, saetze=[dict(satz=19, netto=10.00, steuer=1.90)],
            datei="belege/TEST-0273.pdf")),
        (ohne_datei("TEST-0274"), dict(
            belegnr="TEST-0274", lieferant="Beispiel Software GmbH", datum="2026-11",
            waehrung="EUR", brutto=23.80, saetze=[dict(satz=19, netto=20.00, steuer=3.80)],
            datei="belege/TEST-0274.pdf")))
    ist = {nr: (str(j.get("voucherDate"))[:10], posten(j))
           for nr in ("TEST-0271", "TEST-0272", "TEST-0273") for j in [gesendet(a, nr)]}
    assert ist == {
        "TEST-0271": ("2026-11-05", [(KAT["Lizenzen und Konzessionen"], 2380, 380, 19)]),
        "TEST-0272": ("2026-11-06", [(KAT["Nebenkosten des Geldverkehrs"], 595, 0, 0)]),
        "TEST-0273": ("2026-11-07", [(KAT["Nebenkosten des Geldverkehrs"], 1190, 0, 0)])}, \
        f"S1 Belegzeile mit Aliassen (Datum, Positionen): {ist}"
    status, _, grund = ergebnis(e, "TEST-0274")
    assert (status, bool(grund), "TEST-0274" in nummern(a)) == ("uebersprungen", True, False), \
        f"S1 datum JJJJ-MM ist kein belegdatum: {letzte(e, 'TEST-0274')}"

@fall("S1-28 Entscheidung offen: entscheidung_noetig mit Feld entscheidung wird erfasst, ohne übersprungen")
def _():
    a = Lexoffice()
    vorlage = dict(sachverhalt="Nutzung betrieblich oder privat",
                   optionen=["inland_19", "kein_vorsteuerabzug"])
    e = einmal(a, eingang("TEST-0281", konfidenz="entscheidung_noetig", vorlage=vorlage,
                          entscheidung="inland_19"),
               eingang("TEST-0282", konfidenz="entscheidung_noetig", vorlage=vorlage,
                       belegdatum="2026-11-06"))
    ist = (ergebnis(e, "TEST-0281")[0], ergebnis(e, "TEST-0282")[0],
           bool(ergebnis(e, "TEST-0282")[2]), nummern(a))
    assert ist == ("angelegt", "uebersprungen", True, ["TEST-0281"]), \
        f"S1 Entscheidung offen (Status 0281, Status 0282, Grund 0282, angelegt): {ist}"

@fall("S1-29 Summenprüfung Inland: netto + steuer der saetze ≠ brutto um mehr als 1 Cent → übersprungen; 1 Cent und Nicht-Inland angelegt")
def _():
    a = Lexoffice()
    e = einmal(
        a, eingang("TEST-0291", brutto=23.80, saetze=((19, 20.00, 3.70),), netto_eur=20.00,
                   steuer_eur=3.70),
        eingang("TEST-0292", brutto=23.81, belegdatum="2026-11-06"),
        eingang("TEST-0293", lieferant="Beispiel Cloud Inc.", behandlung="§13b_drittland",
                regel="E-04", kategorie="Lizenzen und Konzessionen §13b Drittland", brutto=180.00,
                saetze=((0, 150.00, 0.00),), netto_eur=180.00, steuer_eur=34.20),
        eingang("TEST-0294", lieferant="Beispiel Verlag B.V.", behandlung="ig_erwerb_19",
                regel="E-05", kategorie="Innergemeinschaftlicher Erwerb", brutto=85.60,
                saetze=((0, 80.00, 0.00),), netto_eur=85.60, steuer_eur=16.26),
        eingang("TEST-0295", behandlung="kein_vorsteuerabzug", regel="E-09",
                kategorie="Nebenkosten des Geldverkehrs", brutto=5.95, saetze=((19, 5.00, 0.90),),
                netto_eur=5.00, steuer_eur=0.95, belegdatum="2026-11-07"))
    status, _, grund = ergebnis(e, "TEST-0291")
    assert status == "uebersprungen" and "Summen gehen nicht auf" in str(grund), \
        f"S1 Summenprüfung Inland: {letzte(e, 'TEST-0291')}"
    assert nummern(a) == ["TEST-0292", "TEST-0293", "TEST-0294", "TEST-0295"], \
        f"S1 Summenprüfung: 1 Cent Rundung und Nicht-Inland werden angelegt, angelegt {nummern(a)}"

@fall("S1-30 holen: zwei Belege mit gleicher Nummer, Datum und Kontakt → zweite Datei mit _<id8>, zwei Zeilen; zweiter Lauf ändert nichts")
def _():
    a = Lexoffice()
    ids = ["7a3b0001-2b3c-4d5e-8f60-0000000000e1", "7a3b0002-2b3c-4d5e-8f60-0000000000e2"]
    for bid, inhalt in zip(ids, (b"%PDF-1.4 erster Beleg", b"%PDF-1.4 zweiter Beleg")):
        a.beleg(beleg_id=bid, nummer="TEST0301", status="unchecked", datum="2026-11-14",
                kontakt="Beispiel Software GmbH", dateien=[("application/pdf", inhalt)])
    stamm = "lx_Beispiel_Software_GmbH_2026-11-14_TEST0301"
    inhalt = {bid: a.dateien[a.belege[bid]["files"][0]]["inhalt"] for bid in ids}
    with tempfile.TemporaryDirectory() as tmp:
        ziel = pathlib.Path(os.path.realpath(tmp)) / ZEITRAUM / "belege"
        ziel.mkdir(parents=True)
        rc1, erste, zeilen1 = holen(a, ziel)
        rc2, zweite, zeilen2 = holen(a, ziel)
        eintraege1, eintraege2 = eintraege(zeilen1, ziel), eintraege(zeilen2, ziel)
    moeglich = [{f"{stamm}.pdf": inhalt[vorn], f"{stamm}_{hinten[:8]}.pdf": inhalt[hinten]}
                for vorn, hinten in (ids, ids[::-1])]
    assert erste in moeglich, f"S1 holen, gleiche Nummer: Dateien {sorted(erste)}"
    zuordnung = {name: next(bid for bid in ids if inhalt[bid] == daten) for name, daten in erste.items()}
    soll_zeilen = collections.Counter(
        (name, bid, b["voucherStatus"], b["voucherNumber"], b["voucherDate"][:10], b["contactName"],
         cent(b["totalGrossAmount"]), b["files"][0]) for name, bid in zuordnung.items()
        for b in [a.belege[bid]])
    assert eintraege1 == soll_zeilen, \
        f"S1 holen, gleiche Nummer: lexoffice.jsonl {sorted(eintraege1, key=repr)}"
    assert (rc1, rc2, zweite, eintraege2) == (0, 0, erste, soll_zeilen), \
        f"S1 holen, zweiter Lauf: Exit {rc1}, {rc2}; Dateien {sorted(zweite)}; {len(zeilen2)} Zeilen"


def ausgegeben(e, nr):
    passend = [z for z in e.aus if z.get("belegnummer") == nr]
    return passend[-1] if passend else {}


@fall("S1-31 code-1 frühere Zeile angehalten/abweichung/fehlgeschlagen mit beleg_id: Dublette → übersprungen 'früherer Halt'; angelegt bleibt Wiederaufnahme")
def _():
    a = Lexoffice()
    stati = {"TEST-0311": "angehalten", "TEST-0312": "abweichung", "TEST-0313": "fehlgeschlagen",
             "TEST-0314": "angelegt"}
    ids = {nr: a.beleg(nummer=nr, dateien=() if s == "fehlgeschlagen"
                       else (("application/pdf", b"%PDF-1.4 vorhanden\n"),)) for nr, s in stati.items()}
    fruehere = [dict(datei=f"belege/{nr}.pdf", lieferant="Beispiel Software GmbH", belegnummer=nr,
                     belegdatum="2026-11-05", betrag=23.80, waehrung="EUR", behandlung="inland_19",
                     kategorie="Lizenzen und Konzessionen", regel="E-01", status=s, zuordnung="offen",
                     beleg_id=ids[nr], zeitpunkt="2026-12-01T09:00:00",
                     begruendung="Beleg ohne Datei angelegt" if s == "fehlgeschlagen" else None,
                     weg="api_neu") for nr, s in stati.items()]
    with tempfile.TemporaryDirectory() as tmp:
        e = erfassen(a, lauf_anlegen(tmp, *(eingang(nr) for nr in stati), erfassung_zeilen=fruehere))
    halt = ("TEST-0311", "TEST-0312", "TEST-0313")
    ist = {nr: (z.get("status"), str(z.get("begruendung") or "").startswith("früherer Halt"),
                ids[nr] in str(z.get("begruendung")), stati[nr] in str(z.get("begruendung")))
           for nr in halt for z in [ausgegeben(e, nr)]}
    assert ist == {nr: ("uebersprungen", True, True, True) for nr in halt}, \
        f"S1 code-1 früherer Halt (Status, Anfang, Beleg-ID, alter Status): {ist}"
    gruen = [z.get("belegnummer") for z in e.zeilen
             if z.get("belegnummer") in halt and z.get("status") in ("angelegt", "bereits_vorhanden")]
    assert not gruen, f"S1 code-1 keine grüne Zeile nach früherem Halt: {gruen}"
    wieder = ausgegeben(e, "TEST-0314")
    assert wieder.get("status") == "uebersprungen" and not str(
        wieder.get("begruendung") or "").startswith("früherer Halt"), f"S1 Wiederaufnahme: {wieder}"
    assert not a.schreibend(), f"S1 code-1 kein Schreibaufruf: {kurz(a.schreibend())}"

@fall("S1-32 code-3 voucherDate als UTC (2026-11-04T23:00:00.000Z = 05.11. Berlin): Dublette erkannt, Zurücklesen ohne Halt")
def _():
    a = Lexoffice()
    vorhanden = a.beleg(nummer="TEST-0321")
    a.utc_nummern.update({"TEST-0321", "TEST-0322"})
    e = einmal(a, eingang("TEST-0321"),
               eingang("TEST-0322", brutto=47.60, saetze=((19, 40.00, 7.60),), netto_eur=40.00,
                       steuer_eur=7.60))
    ist = (ergebnis(e, "TEST-0321")[:2], ergebnis(e, "TEST-0322")[0], nummern(a), e.rc)
    assert ist == (("bereits_vorhanden", vorhanden), "angelegt", ["TEST-0322"], 0), \
        f"S1 code-3 Datum aus UTC nach Europe/Berlin (Dublette, Zurücklesen, angelegt, Exit): {ist}"

@fall("S1-33 aufteilung auf mehrere Kategorien: übersprungen, Grund 'Aufteilung …' mit Oberfläche; leer oder fehlend erfasst")
def _():
    a = Lexoffice()
    teile = [dict(kategorie="Lizenzen und Konzessionen", betrag_erfassung=15.00, steuersatz=19),
             dict(kategorie="Bürobedarf", betrag_erfassung=8.80, steuersatz=19)]
    e = einmal(a, eingang("TEST-0331", aufteilung=teile),
               eingang("TEST-0332", aufteilung=[], belegdatum="2026-11-06"),
               eingang("TEST-0333", belegdatum="2026-11-07"))
    status, _, grund = ergebnis(e, "TEST-0331")
    assert status == "uebersprungen" and str(grund).startswith("Aufteilung") and \
        "Oberfläche" in str(grund), f"S1 aufteilung: {letzte(e, 'TEST-0331')}"
    assert nummern(a) == ["TEST-0332", "TEST-0333"], \
        f"S1 aufteilung leer oder fehlend wird erfasst: angelegt {nummern(a)}"

@fall("S1-34 LIVE-1 Fertigstellen: PUT schickt files aus dem GET mit, die Datei bleibt am Beleg")
def _():
    a = Lexoffice()
    offen = a.beleg(status="unchecked", kontakt=None, version=4)
    datei_ids = list(a.belege[offen]["files"])
    e = einmal(a, eingang("TEST-0341", lexoffice_id=offen), zu_pruefen_fertigstellen=True)
    gesendet_files = [(x["json"] or {}).get("files") for x in a.schreibend() if x["methode"] == "PUT"]
    assert gesendet_files == [datei_ids], \
        f"S1 LIVE-1: genau ein PUT mit files aus dem GET {datei_ids}, gesendet {gesendet_files}"
    z = letzte(e, "TEST-0341")
    ist = (a.belege[offen]["files"], z.get("status"), z.get("weg"), e.rc)
    assert ist == (datei_ids, "angelegt", "api_fertiggestellt", 0), \
        f"S1 LIVE-1 (Dateien danach, Status, Weg, Exit): {ist}"

@fall("S1-35 LIVE-1 Sicherung: Datei nach dem PUT nicht mehr am Beleg → abweichung, keine weiteren Schreibaufrufe, Exit 2")
def _():
    a = Lexoffice()
    offen = a.beleg(status="unchecked", kontakt=None, version=4)
    a.dateien_verlieren.add(offen)
    e = einmal(a, eingang("TEST-0351", lexoffice_id=offen),
               eingang("TEST-0352", belegdatum="2026-11-07", brutto=47.60,
                       saetze=((19, 40.00, 7.60),), netto_eur=40.00, steuer_eur=7.60),
               zu_pruefen_fertigstellen=True)
    ist = (ergebnis(e, "TEST-0351")[:2], nummern(a), e.rc)
    assert ist == (("abweichung", offen), [], 2), \
        f"S1 LIVE-1 Sicherung (Status und Beleg, danach angelegt, Exit): {ist}"


UMSATZ_VORGEBUCHT = {"TEST-0361": "f1a70361-7e57-4000-8000-00000000b361",
                     "TEST-0362": "f1a70362-7e57-4000-8000-00000000b362"}


def vorgebucht_lauf(trocken):
    a = Lexoffice()
    offen = a.beleg(status="unchecked", kontakt=None, version=2, datum="2026-11-06", brutto=59.50,
                    steuer=9.50)
    entschieden = dict(konfidenz="entscheidung_noetig", entscheidung="inland_19", vorlage=dict(
        sachverhalt="Nutzung betrieblich oder privat", optionen=["inland_19", "kein_vorsteuerabzug"]))
    mit_null, belegzeile_null = eingang("TEST-0364", belegdatum="2026-11-08")
    e = einmal(a, eingang("TEST-0361", lexoffice_id=offen, belegdatum="2026-11-06", brutto=59.50,
                          saetze=((19, 50.00, 9.50),), netto_eur=50.00, steuer_eur=9.50,
                          umsatz_vorgebucht=UMSATZ_VORGEBUCHT["TEST-0361"]),
               eingang("TEST-0362", umsatz_vorgebucht=UMSATZ_VORGEBUCHT["TEST-0362"], **entschieden),
               eingang("TEST-0363", belegdatum="2026-11-07", umsatz_vorgebucht=""),
               (dict(mit_null, umsatz_vorgebucht=None), belegzeile_null),
               zu_pruefen_fertigstellen=True, trocken=trocken)
    return a, e, offen


def umsatz_gemeldet(z, nr):
    grund = str(z.get("begruendung") or "")
    return (z.get("status"), grund.startswith("Umsatz schon per Kategorie gebucht"),
            UMSATZ_VORGEBUCHT[nr] in grund)


@fall("S1-36 Q-1 umsatz_vorgebucht, auch mit lexoffice_id oder entscheidung: übersprungen 'Umsatz schon per Kategorie gebucht …' mit Umsatz-ID, kein Schreibaufruf, im Trockenlauf nicht geplant; Q-2 leer oder null unverändert")
def _():
    a, e, offen = vorgebucht_lauf(trocken=False)
    _, t, _ = vorgebucht_lauf(trocken=True)
    ist = {nr: (umsatz_gemeldet(letzte(e, nr), nr), umsatz_gemeldet(ausgegeben(t, nr), nr))
           for nr in UMSATZ_VORGEBUCHT}
    gruende = {nr: letzte(e, nr).get("begruendung") for nr in UMSATZ_VORGEBUCHT}
    assert ist == {nr: (("uebersprungen", True, True),) * 2 for nr in UMSATZ_VORGEBUCHT}, \
        f"S1/Q-1 umsatz_vorgebucht (Status, Grund beginnt mit 'Umsatz schon per Kategorie gebucht', " \
        f"nennt Umsatz-ID; erfassen, Trockenlauf): {ist}; Gründe {gruende}"
    puts = [x["pfad"] for x in a.schreibend() if x["methode"] == "PUT"]
    ist = (nummern(a), puts, a.belege[offen]["voucherStatus"])
    assert ist == (["TEST-0363", "TEST-0364"], [], "unchecked"), \
        f"S1/Q-1 kein Schreibaufruf für TEST-0361 und TEST-0362 (angelegt, PUT, Status des " \
        f"'zu prüfen'-Belegs): {ist}"
    ist = {nr: (letzte(e, nr).get("status"), ausgegeben(t, nr).get("status"))
           for nr in ("TEST-0363", "TEST-0364")}
    assert ist == {nr: ("angelegt", "geplant") for nr in ist}, \
        f"S1/Q-2 umsatz_vorgebucht leer oder null läuft unverändert (Status erfassen, Trockenlauf): {ist}"


def gelistet(a, nr):
    abfragen = [x for x in a.aufrufe if x["pfad"] == "/v1/voucherlist" and x["status"] == 200
                and x["query"].get("voucherNumber") == nr]
    return sorted({e.get("voucherNumber") for x in abfragen for e in json.loads(x["antwort"])["content"]})


@fall("S1-37 Q-3 voucherNumber-Filter liefert Teilstrings: 'TEST-0100-1' (anderes Datum, anderer Betrag) ist kein Teiltreffer für 'TEST-0100', der Beleg wird angelegt")
def _():
    a = Lexoffice()
    laenger = a.beleg(nummer="TEST-0100-1", datum="2026-11-20", brutto=47.60, steuer=7.60)
    e = einmal(a, eingang("TEST-0100"))
    assert gelistet(a, "TEST-0100") == ["TEST-0100-1"], \
        f"S1/Q-3 Attrappe wie die echte API, Filter voucherNumber=TEST-0100 liefert: " \
        f"{gelistet(a, 'TEST-0100')}"
    status, beleg_id, _ = ergebnis(e, "TEST-0100")
    ist = (status, nummern(a), a.ids("TEST-0100") == [beleg_id], a.ids("TEST-0100-1"), e.rc)
    assert ist == ("angelegt", ["TEST-0100"], True, [laenger], 0), \
        f"S1/Q-3 nur exakt gleiche Nummer ist Dublette oder Teiltreffer (Status, angelegt, Beleg-ID der " \
        f"Zeile, TEST-0100-1 bleibt, Exit): {ist}; Zeile {letzte(e, 'TEST-0100')}"


VERSTOESSE = []


def gesperrt(was):
    def sperre(*_, **__):
        VERSTOESSE.append(was)
        raise AssertionError(was)
    return sperre


@contextlib.contextmanager
def abgeschirmt():
    alt = time.sleep, subprocess.Popen, socket.create_connection
    time.sleep = gesperrt("echtes Schlafen statt der Uhr des Tests")
    subprocess.Popen = gesperrt("Prozessaufruf (Schlüsselbund) im Test")
    socket.create_connection = gesperrt("Netzverbindung im Test")
    try:
        yield
    finally:
        time.sleep, subprocess.Popen, socket.create_connection = alt


def main():
    breite = max(len(n) for n, _ in FAELLE)
    fehler = 0
    for name, f in FAELLE:
        VERSTOESSE.clear()
        meldung = None
        try:
            with abgeschirmt():
                f()
        except AssertionError as e:
            meldung = f"[FEHL] {name:{breite}}  {e}"
        except (Exception, SystemExit) as e:
            meldung = f"[KAPUTT] {name:{breite}}  {type(e).__name__}: {e}"
        if VERSTOESSE:
            meldung = f"[FEHL] {name:{breite}}  S1 Transport und Uhr austauschbar: " \
                      + ", ".join(dict.fromkeys(VERSTOESSE))
        fehler += meldung is not None
        print(f"  {meldung or '[OK  ] ' + name}")
    print(f"\n{len(FAELLE)} Fälle, " + ("alle grün" if not fehler else f"{fehler} fehlgeschlagen"))
    return 1 if fehler else 0


if __name__ == "__main__":
    sys.exit(main())
