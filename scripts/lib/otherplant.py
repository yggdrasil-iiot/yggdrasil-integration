"""Two plants that do not keep their records as ours does. Takes a shift of the test plant of blind2/ and writes it as the export of a Korean or a
German plant: file and column names, encoding, local times, words, corrections, columns nobody asked for, with people and remarks in them."""

import csv
import datetime
import io
import json
import zoneinfo

from blindfeed import ms, rows

STRING, INTEGER = "string", "integer"
PEOPLE = {"ko": ("홍길동", "김철수", "이영희"), "de": ("Jürgen Weiß", "Käthe Müller", "Sören Groß")}
REMARKS = {"ko": '급히 재작업;\n"담당자 확인"', "de": 'Schlüssel gewechselt;\n"bitte prüfen"'}
LOOK = {
    "ko": {"encoding": "cp949", "delimiter": ",", "zone": "Asia/Seoul", "form": ("yyyy.MM.dd HH:mm:ss.SSS", "%Y.%m.%d %H:%M:%S.%f")},
    "de": {"encoding": "utf-8", "delimiter": ";", "zone": "Europe/Berlin", "form": ("dd.MM.yyyy HH:mm:ss.SSS", "%d.%m.%Y %H:%M:%S.%f")},
}
# table: (file, {our column: title}, words, title of a column that stays and what is in it)
FILES = {
    "ko": {
        "equipment": ("설비대장.csv", {"station": "공정", "tool": "공구"}, {}, "비고"),
        "visits": ("차량이력.csv", {"eventId": "이력번호", "unit": "차대번호", "station": "공정", "step": "구분", "scannedAt": "일시", "replaces": "정정대상", "scanNumber": "판독순번"},
                   {"step": {"입고": "arrive", "출고": "depart", "취소": "cancel"}}, "작업자"),
        "scanTotals": ("마감.csv", {"station": "공정", "last": "최종순번"}, {}, "작업자"),
        "tightenings": ("체결실적.csv", {"tool": "공구", "startedAt": "체결시작", "program": "사용프로그램"}, {}, "토크"),
        "signals": ("설비신호.csv", {"tool": "공구", "running": "가동", "readAt": "수집일시", "readNumber": "수집순번", "session": "기동번호", "quality": "품질"},
                    {"running": {"정지": "0", "운전": "1"}, "quality": {"정상": "good", "불량": "bad"}}, "비고"),
        "incidents": ("품질사고.csv", {"incidentId": "사고번호", "kind": "유형", "tool": "공구", "suspectFrom": "직전합격", "suspectTo": "불합격", "revision": "개정", "status": "상태",
                                  "program": "문제프로그램", "noticedAt": "발견일시", "changeId": "변경번호"},
                      {"kind": {"점검불합격": "tool-check", "프로그램오류": "wrong-program"}, "status": {"완료": "closed", "철회": "withdrawn"}}, "작업자"),
        "programs": ("프로그램수집.csv", {"tool": "공구", "program": "선택프로그램", "readAt": "수집일시", "readNumber": "수집순번", "session": "기동번호", "quality": "품질", "selectionCount": "선택횟수"},
                     {"quality": {"정상": "good", "불량": "bad"}}, "비고"),
        "applications": ("변경적용.csv", {"changeId": "변경번호", "tool": "공구", "appliedAt": "적용일시", "program": "적용프로그램"}, {}, "작업자"),
        "scope": ("대상차량.csv", {"incidentId": "사고번호", "unit": "차대번호"}, {}, "비고"),
    },
    "de": {
        "equipment": ("Betriebsmittel.csv", {"station": "Takt", "tool": "Schrauber"}, {}, "Bemerkung"),
        "visits": ("Fahrzeugverfolgung.csv", {"eventId": "Buchung", "unit": "Fahrgestellnummer", "station": "Takt", "step": "Vorgang", "scannedAt": "Zeitpunkt", "replaces": "ersetzt", "scanNumber": "lfd. Nr."},
                   {"step": {"Eingang": "arrive", "Ausgang": "depart", "Storno": "cancel"}}, "Werker"),
        "scanTotals": ("Schichtende.csv", {"station": "Takt", "last": "letzte Nr."}, {}, "Werker"),
        "tightenings": ("Verschraubungen.csv", {"tool": "Schrauber", "startedAt": "Beginn", "program": "benutztes Programm"}, {}, "Moment"),
        "signals": ("Signale.csv", {"tool": "Schrauber", "running": "läuft", "readAt": "gelesen", "readNumber": "Lesung", "session": "Anlauf", "quality": "Güte"},
                    {"running": {"nein": "0", "ja": "1"}, "quality": {"gut": "good", "schlecht": "bad"}}, "Bemerkung"),
        "incidents": ("Störfälle.csv", {"incidentId": "Meldung", "kind": "Art", "tool": "Schrauber", "suspectFrom": "zuletzt i.O.", "suspectTo": "n.i.O.", "revision": "Stand", "status": "Zustand",
                                      "program": "falsches Programm", "noticedAt": "bemerkt", "changeId": "Änderung"},
                      {"kind": {"Prüfung": "tool-check", "Programm": "wrong-program"}, "status": {"fertig": "closed", "zurückgezogen": "withdrawn"}}, "Werker"),
        "programs": ("Programmwahl.csv", {"tool": "Schrauber", "program": "gewähltes Programm", "readAt": "gelesen", "readNumber": "Lesung", "session": "Anlauf", "quality": "Güte", "selectionCount": "Zähler"},
                     {"quality": {"gut": "good", "schlecht": "bad"}}, "Bemerkung"),
        "applications": ("Änderungen.csv", {"changeId": "Änderung", "tool": "Schrauber", "appliedAt": "wirksam", "program": "neues Programm"}, {}, "Werker"),
        "scope": ("Fahrzeuge.csv", {"incidentId": "Meldung", "unit": "Fahrgestellnummer"}, {}, "Bemerkung"),
    },
}
TIMES, NUMBERS = {"scannedAt", "startedAt", "readAt", "suspectFrom", "suspectTo", "noticedAt", "appliedAt"}, {"scanNumber", "last", "readNumber", "revision", "selectionCount"}


BY = {"saidBy": "line engineering", "basis": "specification of the test plant"}


def shift(folder):
    """{table: rows under our column names} of a shift of blind2/SPEC.md, with its own text for times."""
    signals = []
    for r in rows(folder, "signals.csv"):
        if r["signal"] == "Running":
            signals.append({"tool": r["tool"], "running": r["value"], "readAt": r["sourceTime"], "readNumber": r["sequence"], "session": r["session"], "quality": r["quality"]})
    return {"equipment": [{k: r[k] for k in ("station", "tool")} for r in rows(folder, "equipment.csv")],
            "visits": [{k: r[k] for k in ("eventId", "unit", "station", "step", "scannedAt", "replaces", "scanNumber")} for r in rows(folder, "occupancy.csv")],
            "scanTotals": rows(folder, "scan-totals.csv"), "tightenings": [{k: r[k] for k in ("tool", "startedAt")} for r in rows(folder, "tightenings.csv")],
            "signals": signals, "incidents": [{k: r[k] for k in ("incidentId", "kind", "tool", "suspectFrom", "suspectTo", "revision", "status")} for r in rows(folder, "incidents.csv")],
            "scope": rows(folder, "scope.csv")}


def claims(folder, of):
    """What the specification of the test plant guarantees, as its people would say it. Its clocks are good to a second while they are in step."""
    times = [ms(r["scannedAt"]) for r in of["visits"]]
    edge = {"from": stamp(min(times) - 3_600_000), "to": stamp(max(times) + 3_600_000)}
    out = [{"id": "visits-numbered", **edge, **BY}, *({"id": i, **BY} for i in ("visits-corrected", "one-car", "tool-stays", "incident-final", "results-real")),
           {"id": "running-read", "periodSeconds": 1, "minRunSeconds": 2, **BY}, {"id": "clock-error", "of": "incidents", "seconds": 30, **BY}]
    for clock, table, station in (("mes", "visits", None), *((f"{c}-{s.lower()}", t, s) for c, t in (("plc", "signals"), ("tool", "tightenings")) for s in ("S1", "S2"))):
        out += clock_claims(folder, of, clock, table, station)
    return out


def clock_claims(folder, of, clock, table, station=None):
    told = [(at, status) for at, status in sorted((ms(r["at"]), r["status"]) for r in rows(folder, "clock.csv") if r["clock"] == clock)]
    here, end = {"equipment": [station]} if station else {}, max(ms(r["scannedAt"]) for r in of["visits"]) + 3_600_000
    out = [{"id": "clock-error", "of": table, "seconds": 30, **here, **BY}]
    for n, (at, state) in enumerate(told):
        since, until = at + (30_000 if n else -60_000), told[n + 1][0] - 30_000 if n + 1 < len(told) else end
        if state == "synced" and since < until:
            out.append({"id": "clock-error", "of": table, "seconds": 1, "from": stamp(since), "to": stamp(until), **here, **BY})
    return out


def with_programs(folder, of, warranted):
    """The same shift with what its files say of programs, and what the specification guarantees about that."""
    read = {}
    for r in rows(folder, "signals.csv"):
        if r["signal"] in ("Program", "SelectionCount"):
            row = read.setdefault((r["tool"], r["session"], r["sequence"]), {"tool": r["tool"], "program": "", "readAt": r["sourceTime"], "readNumber": r["sequence"], "session": r["session"], "quality": "good", "selectionCount": ""})
            row["program" if r["signal"] == "Program" else "selectionCount"] = r["value"]
            if r["quality"] != "good":
                row["quality"] = "bad"
    with open(folder / "commands.jsonl", encoding="utf-8") as f:
        applied = {json.dumps({"changeId": r["changeId"], "tool": r["tool"], "appliedAt": r["at"], "program": r["program"]}) for r in map(json.loads, f) if r["event"] == "applied"}
    more = [*({"id": i, **BY} for i in ("program-names", "program-read", "selections-counted", "results-program")), {"id": "applied-within", "seconds": 3, **BY},
            *({**c, "of": "programs"} for c in warranted if c.get("of") == "signals")]
    return {**of, "programs": list(read.values()), "applications": [json.loads(r) for r in sorted(applied)], "tightenings": [{k: r[k] for k in ("tool", "startedAt", "program")} for r in rows(folder, "tightenings.csv")],
            "incidents": [{**r, **{k: q[k] for k in ("program", "noticedAt", "changeId")}} for r, q in zip(of["incidents"], rows(folder, "incidents.csv"))]}, [*warranted, *more, *clock_claims(folder, of, "gateway", "applications")]


def stamp(at):
    return datetime.datetime.fromtimestamp(at / 1000, datetime.UTC).isoformat(timespec="milliseconds")


def write(of, warranted, language, folder, profile, files=FILES, times=TIMES, numbers=NUMBERS):
    """Writes the files of the plant and, in profile, how to read them. Tables or columns that `of` lacks are not written."""
    look, tables, known = LOOK[language], [], {}
    zone = zoneinfo.ZoneInfo(look["zone"])
    folder.mkdir(parents=True)
    profile.mkdir(parents=True)
    for table, lines in of.items():
        file, titles, words, extra = files[language][table]
        columns = [c for c in titles if any(c in r for r in lines) or not lines]
        back = {c: {v: k for k, v in w.items()} for c, w in words.items()}
        text = io.StringIO()
        w = csv.writer(text, delimiter=look["delimiter"], lineterminator="\r\n")
        w.writerow([*(titles[c] for c in columns), extra])
        for n, r in enumerate(lines):
            cells = []
            for c in columns:
                v = r[c]
                if v and c in times:
                    v = datetime.datetime.fromtimestamp(ms(v) / 1000, zone).strftime(look["form"][1])[:-3]
                cells.append(back[c].get(v, v) if c in back else v)
            w.writerow([*cells, PEOPLE[language][n % 3] if n % 2 else REMARKS[language]])
        raw = text.getvalue().encode(look["encoding"])
        (folder / file).write_bytes((b"\xef\xbb\xbf" if language == "de" else b"") + raw)
        kind = {c: {"base": "dateTime", "format": look["form"][0]} if c in times else INTEGER if c in numbers else STRING for c in columns}
        tables.append({"url": file, "dialect": {"encoding": look["encoding"], "delimiter": look["delimiter"]},
                       "tableSchema": {"columns": [*({"titles": titles[c], "name": c, "datatype": kind[c]} for c in columns), {"titles": extra, "suppressOutput": True}]}})
        known[table] = {"files": [file], **({"words": {c: w for c, w in words.items() if c in columns}} if words else {})}
    for name, value in (("tables", {"@context": "http://www.w3.org/ns/csvw", "tables": tables}), ("site", {"timezone": look["zone"], "tables": known, "claims": warranted})):
        (profile / f"{name}.json").write_text(json.dumps(value, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
