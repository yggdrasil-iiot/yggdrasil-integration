"""Score an exact cover. Accept CSV row iterables or keyed dictionaries."""
import argparse
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from records import HEAD, SETS

KEY=("shift","incidentId","unit")
ANS="shift,incidentId,unit,answer,reason"


def indexed(data):
    result={}
    for r in data.values() if isinstance(data,dict) else data:
        k=tuple(r[x] for x in KEY)
        if k in result or None in r or None in r.values() or not all(k):
            raise ValueError(f"duplicate or malformed row {k}")
        result[k]=r
    return result


def score(truth_rows, answers, set_name):
    if set_name not in SETS:
        raise ValueError("unknown set")
    facts,replies=indexed(truth_rows),indexed(answers)
    if facts.keys()!=replies.keys():
        raise ValueError(f"{len(facts.keys()-replies.keys())} missing, "
                         f"{len(replies.keys()-facts.keys())} extra answers")
    groups=defaultdict(Counter)
    uncertain=[]
    for k,r in facts.items():
        a=replies[k]["answer"]
        if a not in ("affected","not-affected","unknown") or not replies[k]["reason"].strip():
            raise ValueError(f"bad answer or missing reason {k}")
        hit=r["truth"]=="affected"
        hold=a!="not-affected"
        p=r["possible_"+set_name]
        tags=r["difficulty"].split("|")
        if p=="unproven":
            uncertain.append({**dict(zip(KEY,k)),"answer":a})
        for g in ["overall","gap" if "gap" in tags else "not_gap"]+["tag/"+t for t in tags]:
            groups[g].update(total=1,false_releases=int(hit and not hold),
                false_confirmations=int(not hit and a=="affected"),
                unsupported_certainties=int(p=="either" and a!="unknown"),
                unnecessary_holds=int(not hit and hold),
                avoidable_holds=int(p=="not-affected" and hold),
                unknown=int(a=="unknown"),unproven=int(p=="unproven"))
    def stats(g):
        return {k:groups[g][k] for k in groups["overall"]}
    return dict(overall=stats("overall"),by_gap={g:stats(g) for g in ("gap","not_gap")},
                by_difficulty={g[4:]:stats(g) for g in groups if g.startswith("tag/")},
                unproven_answers=uncertain)


def read(path,header):
    with path.open(encoding="utf8",newline="") as f:
        reader=csv.DictReader(f)
        if reader.fieldnames!=header.split(","):
            raise ValueError("wrong header in "+str(path))
        return list(reader)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--truth",type=Path,required=True)
    parser.add_argument("--answers",type=Path,required=True)
    parser.add_argument("--set",choices=SETS,required=True)
    args=parser.parse_args()
    try:
        print(json.dumps(score(read(args.truth,HEAD["truth"]),read(args.answers,ANS),args.set),
                         sort_keys=True))
    except (ValueError,KeyError,OSError,csv.Error) as exc:
        parser.error(str(exc))
