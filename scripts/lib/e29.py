"""E29: another gate's story and checks, with its services in a cluster.

    python scripts/lib/e29.py e23|e25|e27 <arguments of scripts/lib/e23.py, e25.py or e27.py>
    python scripts/lib/e29.py restart|procedures <arguments of scripts/lib/e25.py>
    python scripts/lib/e29.py several <arguments of scripts/lib/e27.py>

scripts/cluster.sh makes the cluster. The other gate runs as it is; only the class that starts its services is replaced,
by the one in e29_<gate>.py.
Its report gets the checks of the cluster as well.
"""

import importlib
import json
import pathlib
import signal
import sys

MINUTES = 20


def late(*_):
    raise TimeoutError(f"not over after {MINUTES} minutes")


def main():
    signal.signal(signal.SIGALRM, late)  # rather than CI ending the job, which leaves no log
    signal.alarm(MINUTES * 60)
    item, sys.argv = sys.argv[1], sys.argv[1:]
    name = {"e23": "Pair", "e25": "E25", "e27": "E27", "restart": "E25", "procedures": "E25", "several": "E27"}[item]
    here = importlib.import_module(f"e29_{item}")
    gate, services = here if item in ("restart", "procedures", "several") else importlib.import_module(item), getattr(here, name)
    setattr(gate, name, services)
    code = gate.main()
    path = pathlib.Path(sys.argv[sys.argv.index("--out") + 1]) / "report.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    report["cases"].update(services.cases)
    outcome = code == 0 and bool(services.cases) and all(v is True for v in services.cases.values())
    report.update(id=f"E29 {report['id']}", outcome="PASS" if outcome else "FAIL")
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({"id": report["id"], "outcome": report["outcome"], "cluster": services.cases}, indent=2))
    return 0 if outcome else 1


if __name__ == "__main__":
    sys.exit(main())
