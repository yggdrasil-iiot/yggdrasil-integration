"""What a run of E25 says while it runs: a folder that only grows, for a reader that looks on.

The lines are those of the sources, unchanged: the visits, the incidents and the tool's samples as Kafka has them, Heimdall's
ledger, the signed commands, and what Sindri exported. The history of the tool's tags is what `gates tag-history` makes of
them, again and again; an entry is written here once it can no longer change. What the history says of a change is left out:
it is Bifrost's word on the whole run, and the run is not over. For the same reason nothing that Forseti judged is here.

    live/stack-lock.json, steps.json            the versions, and when each command was sent
    live/ledger/, commands/, sindri/            as in the recording
    live/capture/<topic>/<partition>.jsonl      the visits and the incidents, as in the recording
    live/samples/, samples-torque/              the messages of the tool, as in the recording
    live/joining/results.jsonl                  the tightening results, as the recording's capture has them
    live/history/, history-torque/              history.jsonl, without the verdicts on the changes
"""

import json
import shutil
import subprocess
import threading
import time

import e21

VERDICT = ("verdict", "cmdId", "reason")
#: What still moves while a value is being read: how often it was read, and when last.
MOVING = ("last", "samples", "sourceTimestamp")
RECORDS = ("permits.jsonl", "genealogy.jsonl")
MARK = "\x1f"


def entry(line):
    """An entry of the history as the live folder has it, or None while its command is not answered."""
    e = json.loads(line)
    kind = e["type"].rsplit(".", 1)[1]
    if kind == "command" and e["data"]["outcome"] == "reserved":
        return None
    e["data"] = {k: v for k, v in e["data"].items() if k not in MOVING and not (kind == "change" and k in VERDICT)}
    del e["id"]
    return json.dumps(e, sort_keys=True)


class Live:
    def __init__(self, stack, topics, samples, devices):
        """topics: kept whole. samples: the topic of the joining process. devices: whose machine values are kept, and in which file."""
        self.stack, self.folder, self.devices = stack, stack.a.out / "live", devices
        self.topics, self.samples = topics, samples
        self.over, self.told, self.errors, self.threads = threading.Event(), set(), [], []

    def start(self, lock):
        for name in ("ledger", "commands", "sindri", "samples", "samples-torque", "joining", "history", "history-torque", *(f"capture/{t}" for t in self.topics)):
            (self.folder / name).mkdir(parents=True)
        shutil.copyfile(lock, self.folder / "stack-lock.json")
        for topic in (*self.topics, self.samples, "ot.messages"):
            self.thread(self.follow, topic)
        self.thread(self.mirror)
        self.thread(self.history)

    def thread(self, work, *argv):
        def guarded():
            try:
                work(*argv)
            except Exception as e:  # The run goes on; the check of the live folder says what is missing.
                self.errors.append(f"{work.__name__}: {e!r}")
        t = threading.Thread(target=guarded, daemon=True)
        t.start()
        self.threads.append(t)

    def finish(self):
        """Once nothing more is sent: the last lines, and the history of all of them."""
        time.sleep(3)
        self.over.set()
        for t in self.threads[-2:]:
            t.join(60)

    def count(self):
        """How many lines each file has."""
        return {p.relative_to(self.folder).as_posix(): p.read_bytes().count(b"\n") for p in sorted(self.folder.rglob("*.jsonl"))}

    # -- the topics ------------------------------------------------------------------------------------

    def follow(self, topic):
        """Every message of a topic from the first one on, as the recorder writes it."""
        shown = [x for p in ("print.timestamp=true", "print.partition=true", "print.offset=true", "print.key=true", f"key.separator={MARK}") for x in ("--formatter-property", p)]
        reader = subprocess.Popen(self.stack.container_exec(self.stack.kafka, "/opt/kafka/bin/kafka-console-consumer.sh", "--bootstrap-server",
                                   f"localhost:{self.stack.a.kafka_port}", "--topic", topic, "--from-beginning", *shown), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        for line in reader.stdout:
            stamp, partition, offset, key, value = line.decode("utf-8").rstrip("\r\n").split(MARK, 4)
            if topic == "ot.messages":
                if key not in self.devices:
                    continue
                path, text = self.folder / self.devices[key], value
            elif topic == self.samples:
                path, text = self.folder / f"samples/{topic}.jsonl", value
            else:
                path = self.folder / f"capture/{topic}/{partition.partition(':')[2]}.jsonl"
                text = json.dumps({"offset": int(offset.partition(":")[2]), "timestamp": int(stamp.partition(":")[2]), "key": key, "value": json.loads(value)})
            self.add(path, text + "\n")

    @staticmethod
    def add(path, text):
        with path.open("ab") as f:
            f.write(text.encode("utf-8"))

    # -- the files of the products ---------------------------------------------------------------------

    def mirror(self):
        while True:
            last = self.over.is_set()
            work, steps = self.stack.work, self.stack.steps
            for path in self.stack.ledger():
                self.grow(path, self.folder / path.relative_to(work))
            for name in RECORDS:
                self.grow(work / "records" / name, self.folder / "sindri" / name)
            sent = {k: v for k, v in list(steps.items()) if k.endswith("Sent") or k in ("begun", "driven")}
            for name in (k.removesuffix("Sent") for k in sent if k.endswith("Sent")):
                if not (self.folder / f"commands/{name}.json").exists():
                    shutil.copyfile(work / f"{name}.signed.json", self.folder / f"commands/{name}.json")
            self.replace(self.folder / "steps.json", json.dumps(sent, indent=2) + "\n")
            if last:
                return
            time.sleep(0.2)

    @staticmethod
    def grow(source, target):
        """Adds the whole lines that the source has and the target has not."""
        if not source.exists():
            return
        text = source.read_bytes()
        text = text[: text.rfind(b"\n") + 1]
        have = target.read_bytes() if target.exists() else b""
        if len(text) > len(have) and text.startswith(have):
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("ab") as f:
                f.write(text[len(have):])

    @staticmethod
    def replace(path, text):
        if path.exists() and path.read_text(encoding="utf-8") == text:
            return
        new = path.with_suffix(".new")
        new.write_text(text, encoding="utf-8", newline="\n")
        for _ in range(20):
            try:
                return new.replace(path)
            except PermissionError:  # Windows does not replace a file that somebody reads.
                time.sleep(0.05)

    # -- the history -----------------------------------------------------------------------------------

    def history(self):
        while True:
            last = self.over.is_set()
            both = [threading.Thread(target=self.round, args=x) for x in (("history", "samples"), ("history-torque", "samples-torque", "torque"))]
            for t in both:
                t.start()
            for t in both:
                t.join()
            if last:
                return
            self.over.wait(1)

    def round(self, name, samples, *tags):
        """One run of `gates tag-history` over what is here. A refusal, such as before the first message, is followed by the next round."""
        if not any((self.folder / samples).iterdir()):
            return
        out = self.stack.work / f"live-{name}"
        shutil.rmtree(out, ignore_errors=True)
        h = e21.History(self.stack.jar["gates"], self.folder, out, *tags, samples=self.folder / samples, registry=self.stack.registry)
        for e in h.events:
            text = entry(json.dumps(e))
            if text and (name, text) not in self.told:
                self.told.add((name, text))
                self.add(self.folder / name / "history.jsonl", text + "\n")


# -- the check: what the live folder has against the recording ---------------------------------------------


def check(live, recording, steps):
    read = lambda path: path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    held = lambda folder, pattern: {f: (folder / f).read_bytes() for f in files(folder, pattern)}
    rows = lambda path, *keys: [{k: x[k] for k in keys} for x in map(json.loads, read(path))]
    files = lambda folder, pattern: sorted(p.relative_to(folder).as_posix() for p in folder.glob(pattern))
    topics = [p.name for p in (live / "capture").iterdir()]
    results = [json.loads(x) for x in read(live / "joining/results.jsonl")]
    same = {
        "topics": len(topics) == 2 and all(files(live, f"capture/{t}/*.jsonl") == [f for f in files(recording, f"capture/{t}/*.jsonl") if read(recording / f)] != [] for t in topics)
            and all(rows(live / f, "offset", "timestamp", "key", "value") == rows(recording / f, "offset", "timestamp", "key", "value")
                    for t in topics for f in files(live, f"capture/{t}/*.jsonl")),
        **{name: held(live, pattern) == held(recording, pattern) != {} for name, pattern in (("samples", "samples/*.jsonl"), ("ledger", "ledger/**/*.jsonl"), ("commands", "commands/*"))},
        "joining": bool(results) and results == [x["value"] for f in files(recording, "capture/ot.messages/*.jsonl") for x in map(json.loads, read(recording / f)) if x["key"] == results[0]["device"]],
        "sindri": all(read(live / f"sindri/{n}") and read(recording / f"sindri/{n}")[: len(read(live / f"sindri/{n}"))] == read(live / f"sindri/{n}") for n in RECORDS),
        "history": all(sorted(read(live / f"{n}/history.jsonl")) == sorted(filter(None, map(entry, read(recording / f"{n}/history.jsonl")))) != []
                       for n in ("history", "history-torque")),
    }
    # When the first car left, both refusals, the applied command, the change it made and most of the results were there.
    early = steps["liveAtFirstDeparture"]
    kept_up = sum(n for f, n in early.items() if f.startswith("ledger/")) == 4 and any(f.startswith("capture/mfg.occupancy/") for f in early) and early.get("history/history.jsonl", 0) >= 12 and early.get("joining/results.jsonl", 0) >= 5
    judged = [f for f in files(live, "**/*") if "forseti" in f or "judged" in f] + [x for n in ("history", "history-torque") for x in read(live / f"{n}/history.jsonl")
                                                                                 if "verdict" in json.loads(x)["data"]]
    return {
        "the-live-folder-says-what-the-recording-says": True if all(same.values()) else {k: v for k, v in same.items() if not v},
        "the-live-folder-kept-up": True if kept_up else early,
        "nothing-in-the-live-folder-is-a-verdict": not judged,
    }
