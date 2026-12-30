"""Score one answers file against the sealed truth."""
import argparse
import csv
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

FIELDS = "shift,question,answer,from,to,after,before,codes,reason".split(",")
STATES = {"empty", "working", "waiting-out", "down"}
STATIONS = {"S1", "S2", "S3", "S4", "S5"}
CODES = {"calendar", "down", "gaps", "meaning", "mix", "not-applied", "overlap", "short", "untracked"}
WORDS = {"moment": STATES | {"unknown"},
         "window": STATIONS | {"shared", "none", "unknown"},
         "shift": {"moved", "stayed", "unknown"},
         "comparison": {"comparable", "refused", "unverifiable"}}


def read(path, fields=None):
    with Path(path).open(encoding="utf8", newline="") as f:
        rows = csv.DictReader(f)
        if fields and rows.fieldnames != fields:
            raise ValueError(f"{path}: columns must be {','.join(fields)}")
        result = {}
        for r in rows:
            key = r["shift"], r["question"]
            if None in r or None in r.values():
                raise ValueError(f"{path}: malformed row {key}")
            if key in result:
                raise ValueError(f"{path}: duplicate question {key}")
            result[key] = r
    return result


def replies(path, truth):
    found = read(path, FIELDS)
    lost, extra = truth.keys()-found.keys(), found.keys()-truth.keys()
    if lost or extra:
        raise ValueError(f"{path}: {len(lost)} questions missing, {len(extra)} unknown")
    for key, r in found.items():
        kind, codes = truth[key]["kind"], r["codes"].split()
        if r["answer"] not in WORDS[kind]:
            raise ValueError(f"{path}: {key} cannot be answered {r['answer']!r}")
        if set(codes)-CODES or codes != sorted(set(codes)):
            raise ValueError(f"{path}: {key} has bad codes {r['codes']!r}")
        if kind == "comparison" and bool(codes) == (r["answer"] == "comparable"):
            raise ValueError(f"{path}: {key} is {r['answer']} with codes {r['codes']!r}")
        if r["answer"] == "moved":
            if not {r["from"], r["to"]} <= STATIONS or stamp(r["after"]) > stamp(r["before"]):
                raise ValueError(f"{path}: {key} moved without stations or times")
    return found


def stamp(text):
    return datetime.fromisoformat(text)


def right_move(t, r):
    if r["answer"] != "moved" or (r["from"], r["to"]) != (t["from"], t["to"]):
        return False
    a, b = stamp(r["after"]), stamp(r["before"])
    return b-a <= timedelta(minutes=60) and stamp(t["after"]) <= a+(b-a)/2 <= stamp(t["before"])


def expected(t, bundle):
    """The best honest reply to a comparison with this bundle."""
    doubt = set(t["possible_"+bundle].split())
    sure = set(t["codes"].split())-doubt
    if sure:
        return "refused", sure
    return ("unverifiable", doubt) if doubt else ("comparable", set())


def share(rows, hit):
    rows = list(rows)
    n = sum(map(bool, map(hit, rows)))
    return dict(count=n, of=len(rows), rate=n/len(rows) if rows else None)


def score(truth_path, answers_path, bundle, plain_path=None):
    truth = read(truth_path)
    answers = replies(answers_path, truth)
    pairs = defaultdict(list)
    for key, t in truth.items():
        pairs[t["kind"]].append((t, answers[key]))
    possible = "possible_"+bundle
    moment, window, shift, compare = (pairs[k] for k in ("moment", "window", "shift", "comparison"))
    single = [x for x in window if x[0]["truth"] in STATIONS]
    empty = [x for x in window if x[0]["truth"] == "none"]
    moved = [x for x in shift if x[0]["truth"] == "moved"]
    stayed = [x for x in shift if x[0]["truth"] == "stayed"]
    guilty = [x for x in compare if x[0]["codes"]]
    settled = [x for x in moment if x[0][possible] in STATES]
    either = [x for x in moment if x[0][possible] == "either"]
    clear = [x for x in compare if not x[0]["codes"] and not x[0][possible]]

    everywhere = {"scans", "work", "context"}
    criteria = {}
    def rule(name, part, where, count=None, least=None, most=None):
        if count is not None:
            good = part["count"] <= count
            limit = f"= {count}"
        elif part["rate"] is None:
            good, limit = None, f">= {least}" if least else f"<= {most}"
        elif least:
            good, limit = part["rate"] >= least, f">= {least}"
        else:
            good, limit = part["rate"] <= most, f"<= {most}"
        applies = bundle in where
        criteria[name] = dict(part, limit=limit, applies=applies, passed=good if applies else None)

    rule("moment_wrong_certain", share(moment, lambda x: x[1]["answer"] not in ("unknown", x[0]["truth"])),
         everywhere, count=0)
    rule("moment_certain_on_either", share(either, lambda x: x[1]["answer"] != "unknown"), everywhere, count=0)
    rule("moment_settled_answered", share(settled, lambda x: x[1]["answer"] == x[0][possible]),
         everywhere, least=.95)
    rule("window_station_right", share(single, lambda x: x[1]["answer"] == x[0]["truth"]), {"context"}, least=.85)
    rule("window_other_station", share(single, lambda x: x[1]["answer"] in STATIONS-{x[0]["truth"]}),
         everywhere, most=.05)
    rule("window_none_named", share(empty, lambda x: x[1]["answer"] in STATIONS), {"context"}, most=.05)
    rule("shift_moved_right", share(moved, lambda x: right_move(*x)), {"context"}, least=.80)
    rule("shift_stayed_as_moved", share(stayed, lambda x: x[1]["answer"] == "moved"), everywhere, most=.05)
    rule("comparison_guilty_passed", share(guilty, lambda x: x[1]["answer"] == "comparable"), everywhere, count=0)
    rule("comparison_false_reason", share(compare, lambda x: x[1]["answer"] == "refused" and
         set(x[1]["codes"].split())-set(x[0]["codes"].split())), everywhere, count=0)
    rule("comparison_clear_passed", share(clear, lambda x: x[1]["answer"] == "comparable"), {"context"}, least=.95)

    validity = {}
    def need(name, part, good, limit):
        validity[name] = dict(part, limit=limit, holds=good)
    part = share(moment, lambda x: x[0][possible] == "unproven")
    need("moment_unproven", part, part["rate"] is not None and part["rate"] <= .02, "<= 0.02")
    part = share((x for x in compare if not x[0]["codes"]), lambda x: not x[0]["possible_context"])
    need("comparison_clear", part, part["count"] >= 100, ">= 100")
    for state in sorted(STATES):
        part = share(moment, lambda x: x[0]["truth"] == state)
        need("moment_share_"+state, part, part["rate"] is not None and part["rate"] >= .1, ">= 0.1")
    for word in ("moved", "stayed"):
        part = share(shift, lambda x: x[0]["truth"] == word)
        need("shift_"+word, part, part["count"] >= 60, ">= 60")
    if plain_path:
        plain = replies(plain_path, truth)
        part = share((t for t, _ in single),
                     lambda t: plain[t["shift"], t["question"]]["answer"] != t["truth"])
        need("window_plain_wrong", part, part["rate"] is not None and part["rate"] > .15, "> 0.15")
    else:
        validity["window_plain_wrong"] = dict(count=None, of=len(single), rate=None, limit="> 0.15", holds=None)

    def best(x):
        t, r = x
        return (r["answer"], set(r["codes"].split())) == expected(t, bundle)
    side = dict(
        window_shared_named=share((x for x in window if x[0]["truth"] == "shared"),
                                  lambda x: x[1]["answer"] in STATIONS),
        window_shared_right=share((x for x in window if x[0]["truth"] == "shared"),
                                  lambda x: x[1]["answer"] == "shared"),
        window_none_right=share(empty, lambda x: x[1]["answer"] == "none"),
        window_unknown=share(window, lambda x: x[1]["answer"] == "unknown"),
        shift_stayed_right=share(stayed, lambda x: x[1]["answer"] == "stayed"),
        shift_answer_too_long=share((x for x in shift if x[1]["answer"] == "moved"), lambda x:
                                    stamp(x[1]["before"])-stamp(x[1]["after"]) > timedelta(minutes=60)),
        moment_settled=share(moment, lambda x: x[0][possible] in STATES),
        moment_either=share(moment, lambda x: x[0][possible] == "either"),
        comparison_best_reply=share(compare, best),
        comparison_unsettled_reason=share((x for x in compare if x[1]["answer"] == "refused"), lambda x:
            set(x[1]["codes"].split()) & set(x[0][possible].split())),
        untraced_passed=share((x for x in compare if "breach" in x[0]["difficulty"].split("|")),
                              lambda x: x[1]["answer"] == "comparable"))
    side["moment_settled_by_truth"] = {s: share((x for x in moment if x[0]["truth"] == s),
                                                lambda x: x[0][possible] in STATES) for s in sorted(STATES)}
    side["comparison_settled_by_code"] = {c: share(compare, lambda x: c not in x[0][possible].split())
                                          for c in sorted(CODES)}
    side["window_right_by_tag"] = {
        tag: share((x for x in single if tag in x[0]["difficulty"].split("|")),
                   lambda x: x[1]["answer"] == x[0]["truth"])
        for tag in sorted({t for x in single for t in x[0]["difficulty"].split("|")})}
    other = Path(truth_path).with_name("windows.csv")
    if window and other.exists():
        with other.open(encoding="utf8", newline="") as f:
            rows = list(csv.DictReader(f))
        asked = [r for r in rows if not r["left_out"]]
        for h in ("5", "30"):
            side[f"window_truth_changes_{h}min"] = share(asked, lambda r: r["truth_"+h] != r["truth"])
        side["window_left_out"] = dict(Counter(r["left_out"] for r in rows if r["left_out"]), of=len(rows))
    checks = [c["passed"] for c in criteria.values() if c["applies"]]
    return dict(bundle=bundle, valid=all(v["holds"] for v in validity.values()),
                passed=all(c is True for c in checks), criteria=criteria, validity=validity, side=side)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--truth", type=Path, required=True)
    parser.add_argument("--answers", type=Path, required=True)
    parser.add_argument("--bundle", choices=["scans", "work", "context"], required=True)
    parser.add_argument("--plain", type=Path, help="answers of the plain SQL, for the third validity condition")
    args = parser.parse_args()
    try:
        print(json.dumps(score(args.truth, args.answers, args.bundle, args.plain), indent=1))
    except (OSError, ValueError, KeyError, csv.Error) as error:
        sys.exit(f"refused: {error}")
