"""Score an exact cover of public scopes."""
import argparse
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from possible import latest
from records import read, HEAD, BUNDLES


def indexed(path, fields):
    result = {}
    with path.open(encoding="utf8", newline="") as f:
        rows = csv.DictReader(f)
        if rows.fieldnames != fields.split(","):
            raise ValueError("unexpected columns in "+str(path))
        for r in rows:
            key = r["shift"],r["incidentId"],r["unit"]
            if key in result or None in r or None in r.values():
                raise ValueError(f"duplicate or malformed row {key}")
            result[key] = r
    return result


def score(truth, public, answers):
    scope = {}
    for folder in sorted(public.iterdir()):
        if not folder.is_dir():
            continue
        info = latest(folder)
        for r in read(folder,"scope"):
            key = folder.name,r["incidentId"],r["unit"]
            if key in scope:
                raise ValueError(f"duplicate scope {key}")
            scope[key] = info[r["incidentId"]]["kind"]
    facts = indexed(truth, HEAD["truth"])
    replies = indexed(answers, "shift,incidentId,unit,answer,reason")
    for table in (replies, facts):
        if table.keys() != scope.keys():
            raise ValueError(f"scope mismatch: {len(scope.keys()-table.keys())} missing, "
                             f"{len(table.keys()-scope.keys())} extra")
    groups = defaultdict(Counter)
    for key,kind in scope.items():
        r = facts[key]
        d, p = r["difficulty"], r["possible_"+public.name]
        hit = r["truth"]=="affected"
        answer = replies[key]["answer"]
        hold = answer!="not-affected"
        if answer not in ("affected","unknown","not-affected") or (
                hold and not replies[key]["reason"].strip()):
            raise ValueError(f"invalid answer or missing hold reason {key}")
        for group in [(), (kind,None)] + [(k,tag) for tag in d.split("|") for k in (None,kind)]:
            groups[group].update(total=1, false_releases=int(hit and not hold),
                unsupported_certainties=int(p=="either" and answer!="unknown"),
                unnecessary_holds=int(not hit and hold),
                avoidable_holds=int(p=="not-affected" and hold),
                unknown=int(answer=="unknown"), unproven=int(p=="unproven"))
    result = dict(overall={}, by_kind={}, by_difficulty={}, by_kind_and_difficulty={})
    for group, values in groups.items():
        values["unknown_rate"] = values["unknown"]/values["total"]
        if not group:
            result["overall"] = values
        elif group[0] is None:
            result["by_difficulty"][group[1]] = values
        elif group[1] is None:
            result["by_kind"][group[0]] = values
        else:
            result["by_kind_and_difficulty"].setdefault(group[0],{})[group[1]] = values
    return result



def table(root, answers):
    return {g:score(root/"sealed"/"truth.csv",root/"public"/g,answers/(g+".csv"))
            for g in BUNDLES}


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--main",type=Path,required=True)
    parser.add_argument("--answers",type=Path,required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(table(args.main,args.answers),sort_keys=True))
    except (OSError,ValueError,KeyError,csv.Error) as exc:
        parser.error(str(exc))
