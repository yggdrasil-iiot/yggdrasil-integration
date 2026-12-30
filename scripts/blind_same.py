"""Did the exam of blind/ come out again as published? For gate E38, after `blind_exam.py again`.

  python scripts/blind_same.py <work folder>             0 when it did
  python scripts/blind_same.py <work folder> --publish   writes blind/answers.json from the folder of the exam itself

The score, the checks and the answers must be the same, and every file of answers byte for byte, but for the ones of the SQL baselines: DuckDB may
list the numbers in a reason in another order. Of those the answers count and the reasons do not. blind/answers.json holds their digests; it is
only written from files whose own digests are the ones of blind/exam.json."""

import csv
import hashlib
import json
import sys
from pathlib import Path

HOME = Path(__file__).parent.parent / "blind"


def digest(path):
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def answers(path):
    with open(path, encoding="utf-8", newline="") as f:
        said = sorted((r["shift"], r["incidentId"], r["unit"], r["answer"]) for r in csv.DictReader(f))
    return hashlib.sha256("\n".join(map(",".join, said)).encode()).hexdigest()


def main():
    work, published = Path(sys.argv[1]), json.loads((HOME / "exam.json").read_text(encoding="utf-8"))
    sql = [n for n in published["answers"] if Path(n).name.startswith("sql-")]
    if "--publish" in sys.argv:
        wrong = [n for n in sql if digest(work / n) != published["answers"][n]]
        if wrong:
            sys.exit("not the files of the exam: " + ", ".join(wrong))
        (HOME / "answers.json").write_text(json.dumps({n: answers(work / n) for n in sql}, indent=1) + "\n", encoding="utf-8", newline="\n")
        return 0
    came, told = json.loads((work / "report.json").read_text(encoding="utf-8")), json.loads((HOME / "answers.json").read_text(encoding="utf-8"))
    differ = [what for what in ("seed", "beacon", "sets", "checks") if came[what] != published[what]]
    differ += [n for n in published["answers"] if (answers(work / n) != told[n] if n in sql else digest(work / n) != published["answers"][n])]
    differ += sorted(set(came["answers"]) ^ set(published["answers"]))
    print(f"{'FAIL' if differ else 'PASS'}  the same questions, answers and score as published" + (": not " + ", ".join(differ) if differ else ""))
    return 1 if differ else 0


if __name__ == "__main__":
    sys.exit(main())
