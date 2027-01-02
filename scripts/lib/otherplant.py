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
        "tightenings": ("체결실적.csv", {"tool": "공구", "startedAt": "체결시작"}, {}, "토크"),
        "signals": ("설비신호.csv", {"tool": "공구", "running": "가동", "readAt": "수집일시", "readNumber": "수집순번", "session": "기동번호", "quality": "품질"},
                    {"running": {"정지": "0", "운전": "1"}, "quality": {"정상": "good", "불량": "bad"}}, "비고"),
        "incidents": ("품질사고.csv", {"incidentId": "사고번호", "kind": "유형", "tool": "공구", "suspectFrom": "직전합격", "suspectTo": "불합격", "revision": "개정", "status": "상태"},
                      {"kind": {"점검불합격": "tool-check", "프로그램오류": "wrong-program"}, "status": {"완료": "closed", "철회": "withdrawn"}}, "작업자"),
        "scope": ("대상차량.csv", {"incidentId": "사고번호", "unit": "차대번호"}, {}, "비고"),
    },
    "de": {
        "equipment": ("Betriebsmittel.csv", {"station": "Takt", "tool": "Schrauber"}, {}, "Bemerkung"),
        "visits": ("Fahrzeugverfolgung.csv", {"eventId": "Buchung", "unit": "Fahrgestellnummer", "station": "Takt", "step": "Vorgang", "scannedAt": "Zeitpunkt", "replaces": "ersetzt", "scanNumber": "lfd. Nr."},
                   {"step": {"Eingang": "arrive", "Ausgang": "depart", "Storno": "cancel"}}, "Werker"),
        "scanTotals": ("Schichtende.csv", {"station": "Takt", "last": "letzte Nr."}, {}, "Werker"),
        "tightenings": ("Verschraubungen.csv", {"tool": "Schrauber", "startedAt": "Beginn"}, {}, "Moment"),
        "signals": ("Signale.csv", {"tool": "Schrauber", "running": "läuft", "readAt": "gelesen", "readNumber": "Lesung", "session": "Anlauf", "quality": "Güte"},
                    {"running": {"nein": "0", "ja": "1"}, "quality": {"gut": "good", "schlecht": "bad"}}, "Bemerkung"),
        "incidents": ("Störfälle.csv", {"incidentId": "Meldung", "kind": "Art", "tool": "Schrauber", "suspectFrom": "zuletzt i.O.", "suspectTo": "n.i.O.", "revision": "Stand", "status": "Zustand"},
                      {"kind": {"Prüfung": "tool-check", "Programm": "wrong-program"}, "status": {"fertig": "closed", "zurückgezogen": "withdrawn"}}, "Werker"),
        "scope": ("Fahrzeuge.csv", {"incidentId": "Meldung", "unit": "Fahrgestellnummer"}, {}, "Bemerkung"),
    },
}
TIMES, NUMBERS = {"scannedAt", "startedAt", "readAt", "suspectFrom", "suspectTo"}, {"scanNumber", "last", "readNumber", "revision"}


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
    states, by = {}, {"saidBy": "line engineering", "basis": "specification of the test plant"}
    for r in sorted(rows(folder, "clock.csv"), key=lambda r: ms(r["at"])):
        states.setdefault(r["clock"], []).append((ms(r["at"]), r["status"]))
    times = [ms(r["scannedAt"]) for r in of["visits"]]
    edge = {"from": stamp(min(times) - 3_600_000), "to": stamp(max(times) + 3_600_000)}
    out = [{"id": "visits-numbered", **edge, **by}, *({"id": i, **by} for i in ("visits-corrected", "one-car", "tool-stays", "incident-final", "results-real")),
           {"id": "running-read", "periodSeconds": 1, "minRunSeconds": 2, **by}, {"id": "clock-error", "of": "incidents", "seconds": 30, **by}]
    for clock, table, station in (("mes", "visits", None), *((f"{c}-{s.lower()}", t, s) for c, t in (("plc", "signals"), ("tool", "tightenings")) for s in ("S1", "S2"))):
        here = {"equipment": [station]} if station else {}
        out.append({"id": "clock-error", "of": table, "seconds": 30, **here, **by})
        told = states.get(clock, [])
        for n, (at, state) in enumerate(told):
            since, until = at + (30_000 if n else -60_000), told[n + 1][0] - 30_000 if n + 1 < len(told) else max(times) + 3_600_000
            if state == "synced" and since < until:
                out.append({"id": "clock-error", "of": table, "seconds": 1, "from": stamp(since), "to": stamp(until), **here, **by})
    return out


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
