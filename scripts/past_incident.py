"""Looks into a past incident from the files a plant exported. Reads files only: it opens no connection and writes nothing to where they are.

  python scripts/past_incident.py export <folder of the plant> --profile <folder> --out <folder> --keep <folder> [--conclusion <file>]
      At the plant. <profile> holds tables.json (CSVW) and site.json. --out may leave the plant; --keep stays: it can undo the names.
  python scripts/past_incident.py answer <exported folder> --out <folder>
      Anywhere. Writes answers.csv (* stands for every car that a scan shows and that is not listed) and checklist.json (what is missing, and what to record from now on).

Exit code 0: done. 1: the files or their description were refused, with the reason."""

import argparse
import csv
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent / "lib"))
import plantfiles
import warranted


def show(items):
    for i in items:
        print(f"{i['state']:<13} {i['item']}{' (' + i['where'] + ')' if i['where'] else ''}{': ' + i['detail'] if i['detail'] else ''}\n{'':<14}{i['stops']}. Record: {i['record']}")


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
    args = parser.parse_args()
    try:
        if args.command == "export":
            for target in (args.out, args.keep):
                if target.resolve().is_relative_to(args.folder.resolve()):
                    raise plantfiles.Refused(f"{target}: inside the folder of the plant, which is only read")
            plant = plantfiles.Plant(args.folder, plantfiles.load(args.profile / "tables.json"), plantfiles.load(args.profile / "site.json"))
            inquiry = warranted.Inquiry(plant.records())
            inquiry.judge()
            plantfiles.export(plant, args.out, args.keep, args.conclusion)
            (args.keep / "checklist.json").write_text(json.dumps(inquiry.checklist(), indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        else:
            if args.manifest and args.manifest != plantfiles.sha((args.folder / "manifest.json").read_bytes()):
                raise plantfiles.Refused("manifest.json is not the one that the plant exported")
            inquiry = warranted.Inquiry(plantfiles.handed_out(args.folder))
            answers = inquiry.judge()
            args.out.mkdir(parents=True, exist_ok=True)
            with open(args.out / "answers.csv", "w", encoding="utf-8", newline="") as f:
                csv.writer(f, lineterminator="\n").writerows([("incidentId", "unit", "answer", "reason"), *answers])
            (args.out / "checklist.json").write_text(json.dumps(inquiry.checklist(), indent=1) + "\n", encoding="utf-8", newline="\n")
            count = {k: sum(x[2] == k for x in answers) for k in ("affected", "unknown", "not-affected")}
            print(", ".join(f"{k}: {n}" for k, n in count.items()))
    except (plantfiles.Refused, KeyError, OSError, ValueError, TypeError, AttributeError) as why:
        print(f"refused: {type(why).__name__ + ' ' if isinstance(why, KeyError) else ''}{why}", file=sys.stderr)
        return 1
    show(inquiry.checklist())
    return 0


if __name__ == "__main__":
    sys.exit(main())
