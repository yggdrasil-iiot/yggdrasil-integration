"""Reads the files a plant exported from its own systems and writes what an inquiry needs of them, under other names and at other times.

tables.json describes the files in CSVW (W3C CSV on the Web), the part of it listed in CSVW below; anything else is refused, not skipped. Every
column of a file is listed there. One that stays at the plant has suppressOutput. site.json says which file holds which table, what the words of
the plant mean, its time zone, and what the plant warrants about its records."""

import collections
import csv
import datetime
import hashlib
import hmac
import io
import json
import re
import secrets
import zoneinfo

# table -> column -> (kind, whether it must be there). A kind of capital letters is an id that gets another name.
TABLES = {
    "equipment": {"station": ("STATION", True), "tool": ("TOOL", True)},
    "visits": {"eventId": ("EVENT", True), "station": ("STATION", True), "unit": ("UNIT", True), "step": (("arrive", "depart", "cancel"), True),
               "scannedAt": ("time", True), "replaces": ("EVENT", False), "scanNumber": ("number", False)},
    "scanTotals": {"station": ("STATION", True), "first": ("number", False), "last": ("number", True)},
    "tightenings": {"tool": ("TOOL", True), "startedAt": ("time", True), "program": ("PROGRAM", False)},
    "signals": {"tool": ("TOOL", True), "running": (("0", "1"), True), "readAt": ("time", True), "readNumber": ("number", False), "session": ("SESSION", False),
                "quality": (("good", "bad"), False)},
    "programs": {"tool": ("TOOL", True), "program": ("PROGRAM", True), "readAt": ("time", True), "readNumber": ("number", False), "session": ("SESSION", False),
                 "quality": (("good", "bad"), False), "selectionCount": ("number", False)},
    "applications": {"changeId": ("CHANGE", True), "tool": ("TOOL", True), "appliedAt": ("time", True), "program": ("PROGRAM", False)},
    "incidents": {"incidentId": ("INCIDENT", True), "kind": (("tool-check", "wrong-program"), True), "tool": ("TOOL", True), "suspectFrom": ("time", False),
                  "suspectTo": ("time", False), "revision": ("number", False), "status": (("closed", "withdrawn"), False),
                  "program": ("PROGRAM", False), "noticedAt": ("time", False), "changeId": ("CHANGE", False)},
    "scope": {"incidentId": ("INCIDENT", True), "unit": ("UNIT", True)},
}
NEVER_EMPTY = {"station", "tool", "incidentId", "eventId", "step", "kind", "last", "revision", "status"}  # without them a row speaks of nothing
STAYS = {"status"}  # read at the plant, never handed out: part of what the plant concluded
CLAIMS = {"clock-error": {"of", "seconds"}, "visits-numbered": set(), "visits-corrected": set(), "one-car": set(), "tool-stays": set(), "incident-final": set(),
          "results-real": set(), "running-read": {"periodSeconds", "minRunSeconds"}, "program-read": set(), "selections-counted": set(), "results-program": set(), "program-names": set(), "applied-within": {"seconds"}}
CLOCKS = ("visits", "tightenings", "signals", "incidents", "programs", "applications")
# What an inquiry reads: a name for the exported format, its tables, the columns that are never empty and those that stay, the claims with what each
# needs, the tables with a clock, the tables it cannot do without, the one that lists the equipment, and the claims that need from and to.
# A column of kind "text" stays too: only whether there is one leaves. never_empty holds columns, or one column of one table as table.column.
Form = collections.namedtuple("Form", "name tables never_empty stays claims clocks needs equipment dated")
INCIDENT = Form("past-incident/1", TABLES, NEVER_EMPTY, STAYS, CLAIMS, CLOCKS, ("equipment", "visits", "incidents"), "equipment", {"visits-numbered"})
CSVW = {"group": {"@context", "tables"}, "table": {"url", "dialect", "tableSchema"}, "dialect": {"delimiter", "encoding", "header", "quoteChar"},
        "schema": {"columns"}, "column": {"titles", "name", "datatype", "suppressOutput", "null"}, "datatype": {"base", "format"}}
UNITS = {"yyyy": (r"(?P<Y>\d{4})", None), "MM": (r"(?P<m>\d\d)", None), "dd": (r"(?P<d>\d\d)", None), "HH": (r"(?P<H>\d\d)", 3_600_000), "mm": (r"(?P<M>\d\d)", 60_000),
         "ss": (r"(?P<S>\d\d)", 1000), "SSS": (r"(?P<f>\d{3})", 1), "XXX": (r"(?P<z>Z|[+-]\d\d:\d\d)", None)}


class Refused(Exception):
    """The files or their description cannot be read without guessing."""


def only(what, given, allowed):
    if not isinstance(given, dict) or set(given) - allowed:
        raise Refused(f"{what}: not supported: {', '.join(sorted(set(given) - allowed)) if isinstance(given, dict) else repr(given)}")
    return given


def pattern(form):
    """(regular expression of a CSVW date format, its resolution in ms)"""
    out, fine, at = "", 86_400_000, 0
    while at < len(form):
        for unit in sorted(UNITS, key=len, reverse=True):
            if form.startswith(unit, at):
                if UNITS[unit][0] in out:
                    raise Refused(f"date format {form!r}: {unit} twice")
                out, fine, at = out + UNITS[unit][0], min(fine, UNITS[unit][1] or fine), at + len(unit)
                break
        else:
            if form[at].isalpha() and form[at] != "T":
                raise Refused(f"date format {form!r}: not supported: {form[at]}")
            out, at = out + re.escape(form[at]), at + 1
    there = [f"(?P<{g}>" in out for g in "YmdHMSf"]
    if not all(there[:3]) or there != sorted(there, reverse=True):
        raise Refused(f"date format {form!r}: a day is needed, and nothing between them and the finest part may be left out")
    return re.compile(out), fine


def instant(text, form, zone):
    """ms of a time of the plant. An hour that a clock change skips or repeats is refused: which one it was is not in the text."""
    found = form.fullmatch(text)
    if not found:
        raise ValueError(f"{text!r} does not have the format said")
    of = found.groupdict()
    at = datetime.datetime(int(of["Y"]), int(of["m"]), int(of["d"]), int(of.get("H") or 0), int(of.get("M") or 0), int(of.get("S") or 0), int(of.get("f") or 0) * 1000)
    if of.get("z"):
        at = datetime.datetime.fromisoformat(at.isoformat() + of["z"].replace("Z", "+00:00"))
    else:
        if zone is None:
            raise ValueError("neither the time nor site.json says the time zone")
        first, second = (at.replace(tzinfo=zone, fold=f).utcoffset() for f in (0, 1))
        if first != second:
            raise ValueError(f"{text!r} happened twice or never when the clocks changed")
        at = at.replace(tzinfo=zone)
    return round(at.timestamp() * 1000)


def iso(ms):
    return (datetime.datetime(1970, 1, 1) + datetime.timedelta(milliseconds=ms)).isoformat(timespec="milliseconds") + "Z"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def load(path):
    def once(pairs):
        if len(dict(pairs)) != len(pairs):
            raise Refused(f"{path.name}: a name occurs twice in one object")
        return dict(pairs)
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=once)


def inside(folder, url):
    path = (folder / url).resolve()
    if "://" in url or not path.is_relative_to(folder.resolve()) or not path.is_file():
        raise Refused(f"{url}: not a file of the folder")
    return path


class Plant:
    """tables: {table: [{column: value, "row": its number}]}; absent columns are in no row. Times are ms, empty cells None."""

    def __init__(self, folder, tables, site, form=INCIDENT):
        self.form = form
        self.folder, self.site = folder, only("site.json", site, {"timezone", "tables", "sameWhen", "claims"})
        self.zone = zoneinfo.ZoneInfo(site["timezone"]) if site.get("timezone") else None
        self.same = only("sameWhen", site.get("sameWhen", {}), {k for of in form.tables.values() for k, (kind, _) in of.items() if str(kind).isupper()})
        only("tables.json", tables, CSVW["group"])
        if tables.get("@context") != "http://www.w3.org/ns/csvw":
            raise Refused("tables.json: @context is not http://www.w3.org/ns/csvw")
        described = {only("table", t, CSVW["table"])["url"]: t for t in tables["tables"]}
        if len(described) != len(tables["tables"]):
            raise Refused("tables.json: a file is described twice")
        self.tables, self.columns, self.resolution, self.report, self.lines = {}, {}, {}, [], []
        for table, of in only("site.json tables", site["tables"], set(form.tables)).items():
            only(table, of, {"files", "words", "where"})
            only(f"words of {table}", of.get("words", {}), {c for c, (kind, _) in form.tables[table].items() if isinstance(kind, tuple)})
            if any(not isinstance(v, list) for v in (of["files"], *of.get("where", {}).values())):
                raise Refused(f"{table}: files and every where are lists")
            self.tables[table], self.columns[table], self.resolution[table] = [], set(), 1
            for url in of["files"]:
                if url not in described:
                    raise Refused(f"{url}: not described in tables.json")
                self.read(table, described.pop(url), of)
        if described:
            raise Refused(f"described but of no table: {', '.join(described)}")
        for needed in form.needs:
            if not self.tables.get(needed):
                raise Refused(f"without {needed} there is no question to ask")
        self.alike()
        self.withdrawn = []
        if "incidents" in form.tables:
            self.withdraw()
        self.claims = self.read_claims(site.get("claims", []))

    def read(self, table, described, of):
        url, dialect = described["url"], only("dialect", described.get("dialect", {}), CSVW["dialect"])
        if dialect.get("header", True) is not True:
            raise Refused(f"{url}: a file needs a header")
        raw = inside(self.folder, url).read_bytes()
        encoding = dialect.get("encoding", "utf-8").lower()
        try:
            text = raw.decode("utf-8-sig" if encoding == "utf-8" else encoding)
        except (UnicodeDecodeError, LookupError) as why:
            raise Refused(f"{url}: {why}") from None
        lines = csv.reader(io.StringIO(text, newline=""), delimiter=dialect.get("delimiter", ","), quotechar=dialect.get("quoteChar", '"'), strict=True)
        columns = [only("column", c, CSVW["column"]) for c in only("tableSchema", described["tableSchema"], CSVW["schema"])["columns"]]
        if any(c.get("suppressOutput", False) not in (True, False) or not isinstance(c.get("null", ""), str) or not isinstance(c["titles"], str) for c in columns):
            raise Refused(f"{url}: suppressOutput is true or false, null and titles are one text")
        header = next(lines, [])
        titles = [c["titles"] for c in columns]
        if header != titles or len(set(titles)) != len(titles):
            raise Refused(f"{url}: its columns are {header}, described are {titles}")
        known, names = self.form.tables[table], [c.get("name") for c in columns if not c.get("suppressOutput")]
        where = of.get("where", {})
        if len(set(names)) != len(names) or set(names) - set(known) or any(k not in titles for k in where):
            raise Refused(f"{url}: columns are named twice or unknown: {names}")
        if missing := [k for k, (_, must) in known.items() if must and k not in names]:
            raise Refused(f"{url}: {table} needs {', '.join(missing)}")
        if self.columns[table] and self.columns[table] != set(names):
            raise Refused(f"{url}: not the columns of the other files of {table}")
        self.columns[table] = set(names)
        forms = {}
        for c in columns:
            kind = known[c["name"]][0] if c.get("name") in names else None
            of_type = c.get("datatype", "string")
            base = of_type if isinstance(of_type, str) else only("datatype", of_type, CSVW["datatype"])["base"]
            if kind and base != {"time": "dateTime", "number": "integer"}.get(kind, "string"):
                raise Refused(f"{url}: {c['name']} cannot be a {base}")
            if base != "dateTime" and not isinstance(of_type, str) and "format" in of_type:
                raise Refused(f"{url}, {c['titles']}: not supported: a format of a {base}")
            if kind == "time":
                forms[c["name"]], fine = pattern("yyyy-MM-ddTHH:mm:ssXXX" if isinstance(of_type, str) else of_type["format"])
                self.resolution[table] = max(self.resolution[table], fine)
        kept = left = 0
        while True:
            try:
                cells = next(lines)
            except StopIteration:
                break
            except csv.Error as why:
                raise Refused(f"{url}, line {lines.line_num}: {why}") from None
            if not cells:
                continue
            if len(cells) != len(columns):
                raise Refused(f"{url}, line {lines.line_num}: {len(cells)} cells, {len(columns)} columns")
            if any(cells[titles.index(k)] not in wanted for k, wanted in where.items()):
                left += 1
                continue
            row = {"row": len(self.tables[table]) + 1}
            self.lines.append((table, row["row"], url, lines.line_num))
            for c, cell in zip(columns, cells):
                if c.get("name") in names and not c.get("suppressOutput"):
                    try:
                        row[c["name"]] = self.value(table, c["name"], known[c["name"]][0], None if cell == c.get("null", "") else cell, of.get("words", {}), forms)
                    except ValueError as why:
                        raise Refused(f"{url}, line {lines.line_num}, {c['name']}: {why}") from None
            self.tables[table].append(row)
            kept += 1
        self.report.append({"file": url, "sha256": sha(raw), "table": table, "rows": kept, "rowsNotAsked": left, "staysHere": [c["titles"] for c in columns if c.get("suppressOutput")]})

    def value(self, table, name, kind, cell, words, forms):
        if cell is not None and name in words:
            if cell not in words[name]:
                raise ValueError(f"{cell!r} is not among the words of site.json")
            cell = words[name][cell]
        if isinstance(kind, tuple):
            if cell is not None and cell not in kind:
                raise ValueError(f"{cell!r} is none of {', '.join(kind)}")
        elif kind.isupper():
            for how in self.same.get(name, []):
                cell = cell if cell is None else {"trim": str.strip, "upper": str.upper}[how](cell)
            cell = cell or None
        elif kind == "text":
            cell = cell if (cell or "").strip() else None  # as it was written
        elif cell is not None:
            if kind == "number" and not re.fullmatch(r"\d{1,15}", cell):
                raise ValueError(f"{cell!r} is not a whole number")
            cell = int(cell) if kind == "number" else instant(cell, forms[name], self.zone)
        if cell is None and self.form.never_empty & {name, f"{table}.{name}"}:
            raise ValueError("is empty")
        return cell

    def alike(self):
        """Under another name nobody can see any more that two spellings are one car."""
        for kind in {k for of in self.form.tables.values() for k, _ in of.values() if str(k).isupper()}:
            seen = {}
            for table, of in self.tables.items():
                for name in self.columns[table]:
                    if self.form.tables[table][name][0] == kind:
                        for r in of:
                            if r[name] is not None:
                                seen.setdefault("".join(r[name].split()).casefold(), set()).add(r[name])
            if twice := next((v for v in seen.values() if len(v) > 1), None):
                raise Refused(f"{' and '.join(map(repr, sorted(twice)))} may be one {kind.lower()}: say so in sameWhen or correct the files")

    def withdraw(self):
        """Keeps the last revision of an incident. Withdrawn ones are not asked about: what the plant decided is not a record."""
        last, known = {}, set()
        for r in self.tables["incidents"]:
            n, had = r.get("revision") or 0, last.get(r["incidentId"])
            if (r["incidentId"], n) in known:
                raise Refused(f"incident {r['incidentId']!r}: two rows, and no revision tells which one stands")
            known.add((r["incidentId"], n))
            if not had or n > (had.get("revision") or 0):
                last[r["incidentId"]] = r
        gone = {k for k, r in last.items() if r.get("status") == "withdrawn"}
        self.withdrawn = sorted(gone)
        self.tables["incidents"] = [r for k, r in last.items() if k not in gone]
        if "scope" in self.tables:
            self.tables["scope"] = [r for r in self.tables["scope"] if r["incidentId"] not in gone]

    def read_claims(self, given):
        listed = self.tables[self.form.equipment]
        ids, out = {v for r in listed for v in (r["station"], r.get("tool")) if v}, []
        if both := {r["station"] for r in listed} & {r.get("tool") for r in listed}:
            raise Refused(f"{sorted(both)[0]!r} is a station and a tool")
        for n, c in enumerate(given, 1):
            if c.get("id") not in self.form.claims:
                raise Refused(f"claim {n}: unknown: {c.get('id')!r}")
            of = self.form.claims[c["id"]]
            only(f"claim {n}", c, {"id", "saidBy", "basis", "from", "to", "equipment"} | of)
            if not c.get("saidBy") or not c.get("basis") or of - set(c):
                raise Refused(f"claim {n} ({c['id']}): needs {', '.join(sorted({'saidBy', 'basis'} | of))}")
            if any(type(c[k]) not in (int, float) or not 0 < c[k] < 1e9 for k in of - {"of"}) or "of" in of and c["of"] not in self.form.clocks:
                raise Refused(f"claim {n} ({c['id']}): a number above 0 is needed, and `of` is one of {', '.join(self.form.clocks)}")
            if c["id"] in self.form.dated and not ("from" in c and "to" in c):
                raise Refused(f"claim {n} ({c['id']}): say from when to when the file reaches")
            if not isinstance(c.get("equipment", []), list) or set(c.get("equipment", [])) - ids:
                raise Refused(f"claim {n} ({c['id']}): equipment is a list of stations and tools that the files know")
            limits = {k: round(datetime.datetime.fromisoformat(c[k]).timestamp() * 1000) for k in ("from", "to") if k in c and datetime.datetime.fromisoformat(c[k]).tzinfo}
            if len(limits) != len({"from", "to"} & set(c)):
                raise Refused(f"claim {n} ({c['id']}): from and to need a time zone")
            if "from" in limits and "to" in limits and limits["from"] >= limits["to"]:
                raise Refused(f"claim {n} ({c['id']}): ends before it begins")
            out.append({"number": n, **{k: c[k] for k in ("id", "equipment", *sorted(of)) if k in c}, **limits})
        return out

    def records(self):
        return {"tables": self.tables, "columns": {t: sorted(c - self.form.stays) for t, c in self.columns.items()}, "resolution": self.resolution, "claims": self.claims}


def export(plant, out, keep, conclusion=None):
    """Writes the folder that may leave the plant and the one that stays: the names, the shift of the times, the claims with who made them."""
    for folder in (out, keep):
        if folder.exists() and any(folder.iterdir()):
            raise Refused(f"{folder}: not empty")
    if out.resolve() == keep.resolve() or out.resolve().is_relative_to(keep.resolve()) or keep.resolve().is_relative_to(out.resolve()):
        raise Refused("the folder that stays cannot be part of the one that leaves")
    for folder in (out, keep):
        folder.mkdir(parents=True, exist_ok=True)
    # one to ten years off, so that no day stays what it was
    key, shift, names = secrets.token_bytes(32), secrets.choice((-1000, 1000)) * (31_536_000 + secrets.randbelow(283_824_000)), {}

    def name(kind, value):
        if value is None:
            return None
        other = f"{kind.lower()}-{hmac.new(key, f'{kind}|{value}'.encode(), hashlib.sha256).hexdigest()[:20]}"
        if names.setdefault(other, (kind, value)) != (kind, value):
            raise Refused("two ids got one name: export again")
        return other

    files, records, form, texts = {}, plant.records(), plant.form, []
    for table, of in records["tables"].items():
        columns = ["row", *(c for c in form.tables[table] if c in records["columns"][table])]
        text = io.StringIO()
        w = csv.writer(text, lineterminator="\n")
        w.writerow(columns)
        for r in of:
            line = [r["row"]]
            for c in columns[1:]:
                kind, v = form.tables[table][c][0], r[c]
                if kind == "text" and v is not None:
                    texts.append((table, r["row"], line[1], c, v))
                    v = "written"
                line.append("" if v is None else name(kind, v) if str(kind).isupper() else iso(v + shift) if kind == "time" else v)
            w.writerow(line)
        files[f"{table}.csv"] = text.getvalue().encode()
    kinds = {r[c]: k for r in records["tables"][form.equipment] for c, k in (("station", "STATION"), ("tool", "TOOL")) if r.get(c)}
    claims = [{**c, **{k: iso(c[k] + shift) for k in ("from", "to") if k in c}, **({"equipment": [name(kinds[e], e) for e in c["equipment"]]} if "equipment" in c else {})}
              for c in records["claims"]]
    files["claims.json"] = (json.dumps(claims, indent=1) + "\n").encode()
    sealed = None
    if conclusion:
        salt = secrets.token_bytes(32)
        sealed = sha(salt + conclusion.read_bytes())
        (keep / "seal.json").write_text(json.dumps({"salt": salt.hex(), "file": conclusion.name, "sealed": sealed}, indent=1) + "\n", encoding="utf-8", newline="\n")
    files["manifest.json"] = (json.dumps({"format": form.name, "resolutionMs": records["resolution"], "sealedConclusion": sealed,
                                          "sha256": {f: sha(b) for f, b in files.items()}}, indent=1) + "\n").encode()
    for file, raw in files.items():
        (out / file).write_bytes(raw)
    with open(keep / "names.csv", "w", encoding="utf-8", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows([("name", "kind", "original"), *((k, kind, v) for k, (kind, v) in sorted(names.items()))])
    with open(keep / "rows.csv", "w", encoding="utf-8", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows([("table", "row", "file", "line"), *plant.lines])
    if any(kind == "text" for of in form.tables.values() for kind, _ in of.values()):
        with open(keep / "texts.csv", "w", encoding="utf-8", newline="") as f:
            csv.writer(f, lineterminator="\n").writerows([("table", "row", "of", "column", "text"), *texts])
    (keep / "export.json").write_text(json.dumps({"key": key.hex(), "shiftMs": shift, "files": plant.report, "withdrawn": plant.withdrawn, "timezone": plant.site.get("timezone"), "claims": plant.site.get("claims", []),
                                                  "manifest": sha(files["manifest.json"])}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def handed_out(folder, of=INCIDENT):
    """The records of an exported folder, as Plant.records() gives them."""
    manifest = load(folder / "manifest.json")
    if manifest.get("format") != of.name:
        raise Refused("manifest.json: another format")
    if {p.name for p in folder.iterdir()} != {*manifest["sha256"], "manifest.json"}:
        raise Refused("the folder does not hold the files that were exported")
    for file, digest in manifest["sha256"].items():
        if sha((folder / file).read_bytes()) != digest:
            raise Refused(f"{file}: changed after the export")
    form, tables, columns = pattern("yyyy-MM-ddTHH:mm:ss.SSSXXX")[0], {}, {}
    for file in manifest["sha256"]:
        table = file.removesuffix(".csv")
        if table in of.tables:
            with open(folder / file, encoding="utf-8", newline="") as f:
                lines = csv.DictReader(f)
                columns[table] = [c for c in lines.fieldnames if c != "row"]
                kinds = {c: of.tables[table][c][0] for c in columns[table]}
                tables[table] = [{"row": int(r["row"]), **{c: None if r[c] == "" else int(r[c]) if k == "number" else instant(r[c], form, None) if k == "time" else r[c] for c, k in kinds.items()}}
                                 for r in lines]
    claims = [{**c, **{k: instant(c[k], form, None) for k in ("from", "to") if k in c}} for c in load(folder / "claims.json")]
    return {"tables": tables, "columns": columns, "resolution": manifest["resolutionMs"], "claims": claims}
