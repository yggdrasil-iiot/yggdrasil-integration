"""E14: Forseti judges the records Sindri wrote as it judges the recording they replace.

    python scripts/lib/e14.py --src work/src --jar <forseti.jar> --python <interpreter with the oracle> --out work/e14

Forseti's scenario stage2 holds both what the machines measured and what the execution system recorded. Here
the measurements come from Forseti's physical scenario and the records from Sindri, which reads its own
order, scan and quality files. Three hand-overs are judged next to stage2:

  same      every scan is received at once, as in stage2
  late      every scan is received 200 ms later
  swapped   cars 1 and 3 are exchanged in the scans of station 1 (negative control)

Event ids are matched by unit, station, step and time before any judgement is read. Every recording is
also compared with Forseti's independent oracle by `recordings compare`.
"""

import argparse
import datetime
import hashlib
import json
import pathlib
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

ROWS, PAIRS, UNITS = 39, 18, ("UNIT0000000000001", "UNIT0000000000003")


def run(*argv, cwd=None):
    done = subprocess.run([str(a) for a in argv], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if done.returncode != 0:
        raise RuntimeError(f"{' '.join(map(str, argv))}: exit {done.returncode}\n{done.stdout[-2000:]}{done.stderr[-2000:]}")
    return done.stdout


def lines(folder):
    return [json.loads(x) for f in sorted(pathlib.Path(folder).glob("*.jsonl")) for x in f.read_text(encoding="utf-8").splitlines()]


def scans(kind, path):
    commands = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
    for c in commands:
        if kind == "late":
            at = datetime.datetime.fromisoformat(c["receivedAt"].replace("Z", "+00:00")) + datetime.timedelta(milliseconds=200)
            c["receivedAt"] = at.strftime("%Y-%m-%dT%H:%M:%S.") + f"{at.microsecond // 1000:03d}Z"
        if kind == "swapped" and c["station"].endswith(":station1") and c["unitId"] in UNITS:
            c["unitId"] = UNITS[1 - UNITS.index(c["unitId"])]
    return "".join(json.dumps(c) + "\n" for c in commands)


def recording(kind, a):
    """Builds the recording, judges it with the core and the oracle, and returns where the results are."""
    here = a.out / kind
    here.mkdir(parents=True)
    forseti, sindri = a.src / "forseti", a.src / "sindri"
    registry, keys = forseti / "fixtures/registry", forseti / "fixtures/trusted-keys.jsonl"
    if kind == "stage2":
        run("java", "-jar", a.jar, "recordings", "build", "--scenario", forseti / "fixtures/scenarios/stage2.json", "--registry", registry,
            "--out", here / "recording")
    else:
        (here / "scans.jsonl").write_text(scans(kind, sindri / "examples/line2/scans.jsonl"), encoding="utf-8", newline="\n")
        release = sindri / "fixtures/line2"
        mes = [sys.executable, "-m", "sindri", "--data", here / "data", "--release", release, "--approval", release / "approval.dsse.json",
               "--trusted-keys", release / "trusted-keys.jsonl"]
        run(*mes, "apply", sindri / "examples/line2/orders.jsonl", here / "scans.jsonl", sindri / "examples/line2/quality.jsonl")
        run(*mes, "export", "--out", here / "records")
        run("java", "-jar", a.jar, "recordings", "assemble", "--physical", forseti / "fixtures/physical/line2.json", "--records", here / "records",
            "--registry", registry, "--out", here / "recording")
    report = json.loads(run("java", "-jar", a.jar, "recordings", "compare", here / "recording", "--registry", registry, "--trusted-keys", keys,
                            "--python", a.python, "--out", here / "judged"))
    return here, report


def event_ids(here):
    found = {}
    for r in lines(here / "recording/mfg.occupancy"):
        v = r["value"]
        if found.setdefault((v["unitId"], v["readPoint"], v["bizStep"], v["eventTime"]), v["eventId"]) != v["eventId"]:
            raise RuntimeError("two events describe the same thing")
    return found


def rows(here, rename):
    """(source, incident, unit) and revision -> the judgement, without what names the run or digests event ids."""
    def renamed(x):
        if isinstance(x, dict):
            return {k: renamed(v) for k, v in x.items()}
        if isinstance(x, list):
            return sorted((renamed(v) for v in x), key=lambda v: json.dumps(v, sort_keys=True))
        return rename.get(x, x) if isinstance(x, str) else x

    found = {}
    for r in lines(here / "judged/core/journals/forseti.affected"):
        value = r["value"]
        if "body" not in value:
            continue
        envelope = {k: v for k, v in value["envelope"].items() if k not in ("supersedesDigest", "pins")}
        pins = {k: v for k, v in value["envelope"]["pins"].items() if k != "job"}
        key = r["key"]["source"], r["key"]["incidentId"], r["key"]["unitId"]
        found[key, value["envelope"]["revision"]] = renamed({"body": value["body"], "envelope": envelope, "pins": pins})
    return found


def last(judged):
    newest = {}
    for (key, revision), row in sorted(judged.items(), key=lambda kv: (kv[0][0], int(kv[0][1]))):
        newest[key] = row["body"]
    return newest


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", type=pathlib.Path, required=True)
    p.add_argument("--jar", type=pathlib.Path, required=True)
    p.add_argument("--python", required=True)
    p.add_argument("--out", type=pathlib.Path, required=True)
    a = p.parse_args()
    a.src, a.jar, a.out = a.src.resolve(), a.jar.resolve(), a.out.resolve()
    kinds = ("stage2", "same", "late", "swapped")
    with ThreadPoolExecutor(len(kinds)) as pool:
        made = dict(zip(kinds, pool.map(lambda k: recording(k, a), kinds)))
    base = event_ids(made["stage2"][0])
    judged = {}
    for kind, (here, _) in made.items():
        ids = event_ids(here)
        judged[kind] = rows(here, {ids[k]: base[k] for k in ids if k in base})
    expected = judged["stage2"]
    cases = {f"oracle-{k}": report["outcome"] == "equal" and report["differences"] == 0 and report["cutsCompared"] == report["cuts"] > 0
             for k, (_, report) in made.items()}
    cases["input-counts"] = all(len(lines(made[k][0] / "recording/mfg.occupancy")) == 32 and len(lines(made[k][0] / "recording/quality.incidents")) == 5
                                for k in kinds)
    cases["ids-are-independent"] = not set(event_ids(made["same"][0]).values()) & set(base.values())
    cases["same-events"] = event_ids(made["same"][0]).keys() == base.keys()
    cases["same-39-rows"] = len(expected) == ROWS and judged["same"] == expected
    cases["late-same-last-judgement"] = len(last(expected)) == PAIRS and last(judged["late"]) == last(expected)
    cases["swapped-is-noticed"] = judged["swapped"] != expected and last(judged["swapped"]) != last(expected)
    report = {"id": "E14", "outcome": "PASS" if all(cases.values()) else "FAIL", "cases": cases, "rows": {k: len(v) for k, v in judged.items()},
              "forsetiJarSha256": hashlib.sha256(a.jar.read_bytes()).hexdigest()}
    text = json.dumps(report, indent=2) + "\n"
    (a.out / "report.json").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if all(cases.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
