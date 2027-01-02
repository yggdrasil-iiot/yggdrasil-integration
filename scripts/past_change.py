"""Looks into a change a plant once made, from the files it exported. Reads files only: it opens no connection and writes nothing to where they are.

  python scripts/past_change.py export <folder of the plant> --profile <folder> --out <folder> --keep <folder> [--conclusion <file>]
      At the plant. <profile> holds tables.json (CSVW) and site.json. --out may leave the plant; --keep stays: it holds the reasons and can undo the names.
  python scripts/past_change.py answer <exported folder> --out <folder>
      Anywhere. Writes answers.json, cars.csv (which cars came before and after the change) and checklist.json (what is missing, and what to record from now on).
  python scripts/past_change.py report <kept folder> <folder with the answers> --out <file>
      At the plant. Writes the answers with the names, the times and the words of the plant.

Exit code 0: done. 1: the files or their description were refused, with the reason."""

import argparse
import collections
import csv
import datetime
import json
import math
import pathlib
import sys
import zoneinfo

sys.path.insert(0, str(pathlib.Path(__file__).parent / "lib"))
import pastchange
import plantfiles

REASONS = {
    "overlap": "another registered change was applied between the start of the first window and the end of the second", "not-applied": "the change was not applied between the two windows",
    "untracked": "a setting was changed that no registered change explains", "mix": "the shares of the models differ by more than 10 points",
    "calendar": "the line stood by plan in one of the windows", "down": "a station was down for more than 60 s longer in one window than in the other",
    "short": f"fewer than {pastchange.CARS} cars left the line in one of the windows", "gaps": "a number of the reader has no scan in one of the windows",
    "meaning": "a state code changed its meaning between the start of the first window and the end of the second"}
FIGURES = {"input": ("cars that came to the line", 1, ""), "output": ("cars that left the line", 1, ""), "stay": ("mean time at the station", 1000, " s"), "work": ("mean time from start to finish of the work", 1000, " s")}
COMPARABLE = "The plant chose the two windows. None of the nine reasons against comparing them holds:"
NOT_LOOKED_AT = "The models of the cars were looked at; people, material and when the cars were ordered were not."
MEASURED = "A range is what the clocks leave open about one value. It is not the spread of the cars. These are differences that were measured. That the change caused them is not shown. Whether a difference is as large as was hoped is not judged, only whether it goes the same way."
PAIRS = "To see what differs without a change, two windows as long and as far apart as these were moved over the records {} s at a time. A pair counts when none of the nine reasons stands against it and the figure could be measured in both. One pair shares cars with the next."


def show(items):
    for i in items:
        print(f"{i['state']:<13} {i['item']}{' (' + i['where'] + ')' if i['where'] else ''}{': ' + i['detail'] if i['detail'] else ''}\n{'':<14}{i['stops']}. Record: {i['record']}")


def save(path, value, ascii_=True):
    path.write_text(json.dumps(value, indent=1, ensure_ascii=ascii_) + "\n", encoding="utf-8", newline="\n")


def answer(folder):
    """(answers, cars, checklist) of an exported folder."""
    inquiry = pastchange.PastChange(plantfiles.handed_out(folder, pastchange.CHANGE))
    answers, cars = inquiry.judge(), []
    for a in answers:
        mine = a.pop("cars")
        cars += [(a["change"], what, row, unit or "", said) for what, row, unit, said in mine]
        a["cars"] = {what: dict(sorted(collections.Counter(c[3] for c in mine if c[0] == what).items())) for what in sorted({c[0] for c in mine})}
    return answers, cars, inquiry.checklist()


class Words:
    """The names, the times and the texts of the plant, from the folder that stayed there."""

    def __init__(self, keep):
        self.kept = plantfiles.load(keep / "export.json")
        self.zone = zoneinfo.ZoneInfo(self.kept["timezone"]) if self.kept["timezone"] else datetime.UTC
        with open(keep / "names.csv", encoding="utf-8", newline="") as f:
            self.names = {r["name"]: r["original"] for r in csv.DictReader(f)}
        with open(keep / "texts.csv", encoding="utf-8", newline="") as f:
            self.texts = {(r["of"], int(r["row"]), r["column"]): r["text"] for r in csv.DictReader(f)}

    def name(self, other):
        return self.names[other]

    def time(self, at, up=False):
        """To the second, away from the middle of a range."""
        at = (at - self.kept["shiftMs"] + (999 if up else 0)) // 1000
        return datetime.datetime.fromtimestamp(at, self.zone).strftime("%Y-%m-%d %H:%M:%S")

    def window(self, window):
        """As it was chosen: nothing is rounded."""
        return f"from {self.exact(window[0])} until just before {self.exact(window[1])}"

    def exact(self, at):
        ms = (at - self.kept["shiftMs"]) % 1000
        return self.time(at) + (f".{ms:03}" if ms else "")

    def span(self, span):
        a, b = self.time(span[0]), self.time(span[1], True)
        return f"{a} to {b[11:] if a[:10] == b[:10] else b}"


def figure(measure, f, when):
    """A line of the table. when: whether the expectation was written before the change was applied."""
    title, unit, sign = FIGURES[measure]

    def span(low, high, plus=""):
        if unit == 1:
            return f"{low:{plus}}" if low == high else f"{low:{plus}} to {high:{plus}}"
        low, high = (f"{x / 100:{plus}.2f}" for x in (math.floor(low / 10), math.ceil(high / 10)))  # outwards: a range is never made smaller
        return f"{low}{'' if low == high else f' to {high}'}{sign}"

    two = [f"not measured ({x['why']})" if "why" in x else span(x["low"], x["high"]) for x in (f["before"], f["after"])]
    said = f"| {title} | {two[0]} | {two[1]} | "
    if not f["difference"]:
        return said + f"not measured{' (' + f['why'] + ')' if 'why' in f else ''} | |"
    words = {"more": "more", "less": "less", "same": "the same", "open": "the direction is open"}[f["direction"]]
    pairs = f["pairsWithoutChange"]
    sure, may = f["pairsThatDifferAsMuch"]
    other = f"{sure if sure == may else f'{sure} to {may}'} of {pairs} pairs without a change differ as much" if pairs else "no such pair found"
    hoped = {"before": "the change was expected to", "after": "was written down, after the change, as expected", "unknown": "was written down as expected (before or after the change is not known)"}[when or "unknown"]
    expected = {"yes": f"; the way that {hoped}", "no": f"; not the way that {hoped}", "open": f"; so is whether it went the way that {hoped}"}.get(f.get("asExpected"), "")
    return said + f"{span(*f['difference'], '+')}, {words}{expected} | {other} |"


def report(words, given):
    """The answers as text, for people of the plant."""
    def written(a, column, title):
        row = a["row"]
        if a[title]["answer"] != "written":
            return {"empty": "Nothing is written there.", "not-recorded": "Not recorded."}[a[title]["answer"]]
        when = {"before": "Written before the change was applied.", "after": "Written after the change was applied.", "unknown": "Whether it was written before the change is not known."}[a[title]["when"]]
        text = words.texts.get((a["change"], row, column))
        if text is None and a[title].get("measure") is None:
            raise plantfiles.Refused(f"row {row} of the changes has no such text: the answers are not about these changes")
        return "\n".join(f"> {line}" for line in (text or "").splitlines()) + f"\n\n{when}".lstrip("\n" if text is None else "")

    out = ["# Past changes", ""]
    for a in given["answers"]:
        applied = a["applied"]
        out += [f"## {words.name(a['change'])} at {words.name(a['station'])}", ""]
        if text := words.texts.get((a["change"], a["row"], "what")):
            out += ["**What was changed**", "", *(f"> {line}" for line in text.splitlines()), ""]
        out += ["**Why**", "", written(a, "why", "why"), "", "**What was expected**", ""]
        expected = a["expected"]
        if expected.get("measure"):
            what = "something that is not measured here" if expected["measure"] == "other" else f"{FIGURES[expected['measure']][0]}: {expected['direction'] or 'no direction given'}"
            out += [f"{what[0].upper()}{what[1:]}.", ""]
        out += [written(a, "expected", "expected"), "", "**Was it applied, and when**", ""]
        out += [{"applied": lambda: f"Applied at one moment between {' and '.join(words.span(applied['at']).split(' to '))}.", "not-seen": lambda: f"No application is recorded {' and '.join(f'from {words.exact(x)} to {words.exact(y)}' for x, y in applied['covers'])}.",
                 "unknown": lambda: f"Not known: {applied['why']}."}[applied["answer"]](), "", "**Which cars**", ""]
        for what, title in (("visit", "visits to the station"), ("work", "pieces of work")):
            if of := a["cars"].get(what):
                out.append(f"- {title}: {of.get('before', 0)} surely before it, {of.get('after', 0)} surely after it, {of.get('astride', 0)} surely under way at that moment, {of.get('unknown', 0)} that may have been any of these")
        out += [] if a["cars"] else ["Not recorded."]
        for c in a["comparisons"]:
            out += ["", f"**Comparison {words.name(c['comparison'])}**: {words.window(c['before'])}, and {words.window(c['after'])}", ""]
            if c["answer"] == "comparable":
                out += [COMPARABLE, "", *(f"- not so: {r}" for r in REASONS.values()), "", NOT_LOOKED_AT, "", "| | before | after | difference | pairs without a change |", "|---|---|---|---|---|", *(figure(m, f, expected.get("when")) for m, f in c["figures"].items()), "", MEASURED]
                if tried := next((f["pairsEveryMs"] for f in c["figures"].values() if "pairsEveryMs" in f), None):
                    out += ["", PAIRS.format(f"{tried / 1000:.3f}".rstrip("0").rstrip("."))]
                continue
            out.append("Not to be compared:" if c["reasons"] else "It cannot be said whether they may be compared:")
            out += [f"- {REASONS[r]}" for r in c["reasons"]] + [f"- not known: whether {REASONS[r]}" for r in c["open"]] + ([f"- {c['why']}"] if "why" in c else [])
        out.append("")
    return "\n".join(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    e = commands.add_parser("export")
    e.add_argument("folder", type=pathlib.Path)
    for name in ("--profile", "--out", "--keep"):
        e.add_argument(name, type=pathlib.Path, required=True)
    e.add_argument("--conclusion", type=pathlib.Path)
    a = commands.add_parser("answer")
    a.add_argument("folder", type=pathlib.Path)
    a.add_argument("--out", type=pathlib.Path, required=True)
    a.add_argument("--manifest", help="the SHA-256 of manifest.json that the plant kept in export.json")
    r = commands.add_parser("report")
    r.add_argument("keep", type=pathlib.Path)
    r.add_argument("answers", type=pathlib.Path)
    r.add_argument("--out", type=pathlib.Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "export":
            for target in (args.out, args.keep):
                if target.resolve().is_relative_to(args.folder.resolve()):
                    raise plantfiles.Refused(f"{target}: inside the folder of the plant, which is only read")
            plant = plantfiles.Plant(args.folder, plantfiles.load(args.profile / "tables.json"), plantfiles.load(args.profile / "site.json"), pastchange.CHANGE)
            inquiry = pastchange.PastChange(plant.records())
            inquiry.judge()
            plantfiles.export(plant, args.out, args.keep, args.conclusion)
            save(args.keep / "checklist.json", inquiry.checklist(), False)
            show(inquiry.checklist())
        elif args.command == "answer":
            manifest = plantfiles.sha((args.folder / "manifest.json").read_bytes())
            if args.manifest and args.manifest != manifest:
                raise plantfiles.Refused("manifest.json is not the one that the plant exported")
            answers, cars, checklist = answer(args.folder)
            args.out.mkdir(parents=True, exist_ok=True)
            save(args.out / "answers.json", {"manifest": manifest, "answers": answers})
            save(args.out / "checklist.json", checklist)
            with open(args.out / "cars.csv", "w", encoding="utf-8", newline="") as f:
                csv.writer(f, lineterminator="\n").writerows([("change", "of", "row", "unit", "answer"), *cars])
            for x in answers:
                print(f"{x['change']}: {x['applied']['answer']}; " + ("; ".join(f"{c['answer']} {' '.join(c['reasons'] or c['open'])}".strip() for c in x["comparisons"]) or "no comparison asked"))
            show(checklist)
        else:
            given = plantfiles.load(args.answers / "answers.json")
            if args.out.suffix != ".md" or any((p / "manifest.json").exists() for p in args.out.resolve().parents):
                raise plantfiles.Refused(f"{args.out}: the report holds the names and the words of the plant; give an .md file that is not in the folder that leaves")
            words = Words(args.keep)
            if given["manifest"] != words.kept["manifest"]:
                raise plantfiles.Refused("the answers are not about the folder that was exported with this one")
            args.out.write_text(report(words, given), encoding="utf-8", newline="\n")
    except (plantfiles.Refused, KeyError, OSError, ValueError, TypeError, AttributeError) as why:
        print(f"refused: {type(why).__name__ + ' ' if isinstance(why, KeyError) else ''}{why}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
