"""Two plants that do not keep their records of changes as ours does: a shift of the test plant of blind3/ as the export of a Korean or a German plant."""

from blindfeed import ms, rows
from otherplant import stamp

WORDS = {
    "ko": {"step": {"입고": "arrive", "출고": "depart", "취소": "cancel"}, "series": {"판독": "visits", "적용": "applications", "상태": "states", "작업": "work"},
           "log": {"적용": "applied", "등록": "registered"}, "job": {"시작": "start", "종료": "finish"}, "quality": {"정상": "good", "불량": "bad"},
           "state": {"정지": "OutOfService", "대기": "NotExecuting", "가동": "Executing", "비가동": "NotAvailable"}, "expects": {"생산대수": "output", "체류시간": "stay", "작업시간": "work", "기타": "other"},
           "direction": {"증가": "more", "감소": "less"}},
    "de": {"step": {"Eingang": "arrive", "Ausgang": "depart", "Storno": "cancel"}, "series": {"Buchungen": "visits", "Umsetzungen": "applications", "Zustände": "states", "Arbeit": "work"},
           "log": {"umgesetzt": "applied", "erfasst": "registered"}, "job": {"Beginn": "start", "Ende": "finish"}, "quality": {"gut": "good", "schlecht": "bad"},
           "state": {"außer Betrieb": "OutOfService", "wartet": "NotExecuting", "läuft": "Executing", "nicht verfügbar": "NotAvailable"},
           "expects": {"Stückzahl": "output", "Verweilzeit": "stay", "Arbeitszeit": "work", "anderes": "other"}, "direction": {"mehr": "more", "weniger": "less"}},
}
# table: (file, {our column: title}, {column: words}, title of a column that stays)
NAMES = {
    "ko": {
        "stations": ("라인.csv", {"station": "공정", "position": "순서"}, {}, "비고"),
        "visits": ("차량이력.csv", {"eventId": "이력번호", "unit": "차대번호", "station": "공정", "step": "구분", "scannedAt": "일시", "replaces": "정정대상", "scanNumber": "판독순번"}, {"step": "step"}, "작업자"),
        "totals": ("마감.csv", {"series": "계열", "station": "공정", "first": "첫순번", "last": "최종순번"}, {"series": "series"}, "작업자"),
        "orders": ("생산지시.csv", {"unit": "차대번호", "model": "차종"}, {}, "비고"),
        "changes": ("변경요청.csv", {"changeId": "변경번호", "station": "공정", "what": "변경내용", "why": "변경사유", "whyAt": "사유작성일시", "expected": "기대효과", "expects": "기대항목", "direction": "기대방향",
                                 "expectedAt": "기대작성일시"}, {"expects": "expects", "direction": "direction"}, "요청자"),
        "applications": ("변경이력.csv", {"changeId": "변경번호", "appliedAt": "일시", "applicationNumber": "이력순번", "step": "구분"}, {"step": "log"}, "작업자"),
        "settings": ("설정횟수.csv", {"station": "공정", "count": "횟수", "readAt": "수집일시"}, {}, "비고"),
        "states": ("설비상태.csv", {"station": "공정", "code": "상태코드", "at": "일시", "stateNumber": "상태순번", "quality": "품질"}, {"quality": "quality"}, "비고"),
        "codes": ("상태코드.csv", {"code": "상태코드", "state": "의미", "from": "적용일시"}, {"state": "state"}, "비고"),
        "calendar": ("계획정지.csv", {"from": "시작", "to": "종료"}, {}, "비고"),
        "work": ("작업실적.csv", {"station": "공정", "unit": "차대번호", "step": "구분", "at": "일시", "workNumber": "작업순번"}, {"step": "job"}, "작업자"),
        "comparisons": ("비교구간.csv", {"comparisonId": "비교번호", "changeId": "변경번호", "beforeFrom": "전시작", "beforeTo": "전종료", "afterFrom": "후시작", "afterTo": "후종료"}, {}, "비고"),
    },
    "de": {
        "stations": ("Linie.csv", {"station": "Takt", "position": "Folge"}, {}, "Bemerkung"),
        "visits": ("Fahrzeugverfolgung.csv", {"eventId": "Buchung", "unit": "Fahrgestellnummer", "station": "Takt", "step": "Vorgang", "scannedAt": "Zeitpunkt", "replaces": "ersetzt", "scanNumber": "lfd. Nr."}, {"step": "step"}, "Werker"),
        "totals": ("Schichtende.csv", {"series": "Reihe", "station": "Takt", "first": "erste Nr.", "last": "letzte Nr."}, {"series": "series"}, "Werker"),
        "orders": ("Aufträge.csv", {"unit": "Fahrgestellnummer", "model": "Baureihe"}, {}, "Bemerkung"),
        "changes": ("Änderungsanträge.csv", {"changeId": "Antrag", "station": "Takt", "what": "Änderung", "why": "Grund", "whyAt": "Grund vom", "expected": "erwartet", "expects": "Kenngröße", "direction": "Richtung",
                                            "expectedAt": "erwartet vom"}, {"expects": "expects", "direction": "direction"}, "Antragsteller"),
        "applications": ("Umsetzung.csv", {"changeId": "Antrag", "appliedAt": "Zeitpunkt", "applicationNumber": "lfd. Nr.", "step": "Vorgang"}, {"step": "log"}, "Werker"),
        "settings": ("Einstellungen.csv", {"station": "Takt", "count": "Zähler", "readAt": "gelesen"}, {}, "Bemerkung"),
        "states": ("Zustände.csv", {"station": "Takt", "code": "Code", "at": "Zeitpunkt", "stateNumber": "lfd. Nr.", "quality": "Güte"}, {"quality": "quality"}, "Bemerkung"),
        "codes": ("Codes.csv", {"code": "Code", "state": "Bedeutung", "from": "gültig ab"}, {"state": "state"}, "Bemerkung"),
        "calendar": ("Stillstand.csv", {"from": "von", "to": "bis"}, {}, "Bemerkung"),
        "work": ("Arbeit.csv", {"station": "Takt", "unit": "Fahrgestellnummer", "step": "Vorgang", "at": "Zeitpunkt", "workNumber": "lfd. Nr."}, {"step": "job"}, "Werker"),
        "comparisons": ("Vergleiche.csv", {"comparisonId": "Vergleich", "changeId": "Antrag", "beforeFrom": "vorher von", "beforeTo": "vorher bis", "afterFrom": "nachher von", "afterTo": "nachher bis"}, {}, "Bemerkung"),
    },
}
FILES = {l: {t: (file, titles, {c: WORDS[l][w] for c, w in words.items()}, extra) for t, (file, titles, words, extra) in of.items()} for l, of in NAMES.items()}
TIMES = {"scannedAt", "whyAt", "expectedAt", "appliedAt", "readAt", "at", "from", "to", "beforeFrom", "beforeTo", "afterFrom", "afterTo"}
NUMBERS = {"position", "scanNumber", "first", "last", "applicationNumber", "count", "stateNumber", "workNumber"}
TEXTS = {"ko": ('출고 대기가 길어 체류 시간이 늘어남,\n"3번 공정" 앞이 자주 막힘. 담당 홍길동', "체류 시간 5초 감소; 2026-03-02 확인 예정"),
         "de": ('Zu lange Wartezeit am Ausgang,\n"Takt 3" ist oft blockiert. Jürgen Weiß', "5 s weniger Verweilzeit; Prüfung am 02.03.2026")}


def shift(folder, language):
    """{table: rows under our column names} of a shift of blind3/SPEC.md, with its own text for times."""
    log, scans = rows(folder, "changes.csv"), rows(folder, "scans.csv")
    totals = [{"series": s, "station": r.get("station", ""), "last": r["last"]} for s, f in (("visits", "scan"), ("applications", "change"), ("states", "state"), ("work", "work")) for r in rows(folder, f"{f}-totals.csv")]
    why, expected = TEXTS[language]
    changes = []
    for n, r in enumerate(r for r in log if r["event"] == "registered"):
        # the reason with the request, a minute later what is expected of it; in every third change only when it was over
        late = n % 3 == 2
        changes.append({"changeId": r["changeId"], "station": r["station"], "what": f"{n + 1}", "why": f"{n + 1}. {why}  ", "whyAt": r["at"], "expected": f"{n + 1}. {expected}",
                        "expects": ("stay", "output", "work")[n % 3], "direction": ("less", "more", "less")[n % 3], "expectedAt": stamp(ms(r["at"]) + (14_400_000 if late else 60_000))})
    return {"stations": [{k: r[k] for k in ("station", "position")} for r in rows(folder, "line.csv")],
            "visits": [{"eventId": f"{r['station']}-{r['scanNumber']}", "replaces": "", **r} for r in scans], "totals": totals,
            "orders": [{k: r[k] for k in ("unit", "model")} for r in rows(folder, "orders.csv")], "changes": changes,
            "applications": [{"changeId": r["changeId"], "appliedAt": r["at"], "applicationNumber": r["changeNumber"], "step": r["event"]} for r in log],
            "settings": [{"station": r["station"], "count": r["count"], "readAt": r["at"]} for r in rows(folder, "settings.csv")],
            # a row without a code says that the connection is lost: under a code that means nothing
            "states": [{**r, "code": r["code"] or "-"} for r in rows(folder, "states.csv")],
            "codes": [{k: r[k] for k in ("code", "state", "from")} for r in rows(folder, "codes.csv")],
            "calendar": [{k: r[k] for k in ("from", "to")} for r in rows(folder, "calendar.csv")],
            "work": rows(folder, "work.csv"), "comparisons": rows(folder, "comparisons.csv")}


def claims(folder, of):
    """What the specification of the test plant guarantees, as its people would say it. An application is written down within 3 s."""
    told, by = {}, {"saidBy": "line engineering", "basis": "specification of the test plant"}
    for r in sorted(rows(folder, "clock.csv"), key=lambda r: ms(r["at"])):
        told.setdefault(r["clock"], []).append((ms(r["at"]), r["status"]))
    first = min(ms(r["from"]) for r in of["codes"])
    edge = {"from": stamp(first - 60_000), "to": stamp(first + 6 * 3_600_000 + 60_000)}
    out = [{"id": i, **edge, **by} for i in ("visits-numbered", "applications-numbered", "settings-counted", "states-numbered", "work-numbered")]
    out += [{"id": i, **by} for i in ("visits-corrected", "line-complete", "models-right", "applied-once", "changes-listed", "down-told", "codes-complete", "calendar-kept", "written-then")]
    out += [{"id": "clock-error", "of": t, "seconds": .001, **by} for t in ("codes", "calendar")]
    for clock, of_ in (("mes", ("visits",)), ("plc", ("work", "states", "settings")), ("gateway", ("applications", "changes"))):
        for table in of_:
            more = 3 if table == "applications" else 60 if table == "changes" else 0
            out.append({"id": "clock-error", "of": table, "seconds": 30 + more, **by})
            marks = told[clock]
            for n, (at, state) in enumerate(marks):
                since, until = at if n else at - 60_000, marks[n + 1][0] if n + 1 < len(marks) else first + 7 * 3_600_000
                if state == "synced" and since < until:
                    out.append({"id": "clock-error", "of": table, "seconds": 1 + more, "from": stamp(since), "to": stamp(until), **by})
    return out
