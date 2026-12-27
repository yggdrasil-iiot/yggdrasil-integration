"""E22: a write to approved equipment from a peer nobody declared, found on the wire.

    python scripts/lib/e22.py --src work/src --out work/e22

Bifrost's gates jar and Huginn's jar must be built under <src>. Nothing runs live: scenarios/e22/traffic.json says what
three peers ask the controller of nutrunner 1 over Modbus/TCP, and this gate writes that as a capture. The addresses are
made up too. The rest is real: a line 2 release, approved and published by Bifrost, `gates conduit-project` that makes
the communication policy from it, and Huginn that decodes the capture and compares it with the policy.

The capture stays the same and the policy changes three times: the edge may write (declared), the laptop may write
instead of the edge (sender-swapped), nobody may (nothing-allowed). The findings have to follow the policy and equal
scenarios/e22/answers.json. Huginn's report names no equipment and no time of a request, so the gate reads the capture
once more by itself, checks that both readings agree, and writes them together as traffic.json for the 3D scene.
"""

import argparse
import collections
import concurrent.futures
import datetime
import hashlib
import json
import os
import pathlib
import re
import shutil
import struct
import subprocess
import sys

SCENARIO = pathlib.Path(__file__).parents[2] / "scenarios/e22"
TRAFFIC, ANSWERS = (json.loads((SCENARIO / f"{n}.json").read_text(encoding="utf-8")) for n in ("traffic", "answers"))
TARGET, PEERS = TRAFFIC["equipment"], TRAFFIC["peers"]
START = datetime.datetime.fromisoformat(TRAFFIC["startedAt"].replace("Z", "+00:00"))
BY_ADDRESS = {p["address"]: name for name, p in PEERS.items()}
FUNCTIONS = {"read-holding": 3, "write-single": 6, "write-multiple": 16}
ACCESS = {3: "READ", 6: "WRITE", 16: "WRITE"}
SYN, ACK, PUSH = 0x02, 0x10, 0x08


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(*argv, ok=(0,), cwd=None):
    done = subprocess.run([str(x) for x in argv], capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=cwd,
                          env={**os.environ, "PYTHONUTF8": "1"})
    if done.returncode not in ok:
        raise RuntimeError(f"{' '.join(map(str, argv))}: exit {done.returncode}\n{done.stdout[-2000:]}{done.stderr[-2000:]}")
    return done


# -- the capture: written from the scenario, read back without it ---------------------------------------------


def ones(data):
    data += b"\0" * (len(data) % 2)
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def packet(source, target, seq, ack, flags, payload):
    a, b = (bytes(map(int, x["address"].split("."))) for x in (source, target))
    tcp = struct.pack("!HHIIBBHHH", source["port"], target["port"], seq, ack, 5 << 4, flags, 8192, 0, 0) + payload
    tcp = tcp[:16] + struct.pack("!H", ones(a + b + struct.pack("!HH", 6, len(tcp)) + tcp)) + tcp[18:]
    ip = struct.pack("!BBHHHBBH", 0x45, 0, 20 + len(tcp), 0, 0x4000, 64, 6, 0) + a + b
    ip = ip[:10] + struct.pack("!H", ones(ip)) + ip[12:]
    mac = lambda address: b"\x02\0\0" + address[1:]  # locally administered
    return mac(b) + mac(a) + b"\x08\0" + ip + tcp


def pdu(function, register, value):
    """A Modbus request and what the controller answers."""
    code = FUNCTIONS[function]
    if code == 3:
        return struct.pack("!BHH", code, register, value), struct.pack("!BB", code, 2 * value) + b"\0\1" * value
    if code == 6:
        return (struct.pack("!BHH", code, register, value),) * 2
    return struct.pack("!BHHBH", code, register, 1, 2, value), struct.pack("!BHH", code, register, 1)


def capture(requests):
    """Each peer opens one connection half a second before its first request."""
    out, open_ = [], {}
    for at, peer, function, register, value in requests:
        me = PEERS[peer]
        if peer not in open_:
            open_[peer] = [1001, 5001, 0]
            for i, (a, b, seq, ack, flags) in enumerate(((me, TARGET, 1000, 0, SYN), (TARGET, me, 5000, 1001, SYN | ACK), (me, TARGET, 1001, 5001, ACK))):
                out.append((at - 500 + i, packet(a, b, seq, ack, flags, b"")))
        c = open_[peer]
        c[2] += 1
        asked, answered = (struct.pack("!HHHB", c[2], 0, len(x) + 1, 1) + x for x in pdu(function, register, value))
        out.append((at, packet(me, TARGET, c[0], c[1], ACK | PUSH, asked)))
        c[0] += len(asked)
        out.append((at + 5, packet(TARGET, me, c[1], c[0], ACK | PUSH, answered)))
        c[1] += len(answered)
    return sorted(out, key=lambda x: x[0])


def pcap(packets):
    out = bytearray(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
    begin = round(START.timestamp() * 1000)
    for ms, data in packets:
        out += struct.pack("<IIII", (begin + ms) // 1000, (begin + ms) % 1000 * 1000, len(data), len(data)) + data
    return bytes(out)


def requests_in(path):
    """[time, source, target, access, object] of every Modbus request, read from the bytes of the capture alone."""
    data, at, found = path.read_bytes(), 24, []
    while at < len(data):
        seconds, micros, size, _ = struct.unpack_from("<IIII", data, at)
        p = data[at + 16:at + 16 + size]
        at += 16 + size
        ip, tcp = p[14:], p[34:]
        body = tcp[(tcp[12] >> 4) * 4:]
        source, target = (".".join(map(str, ip[i:i + 4])) for i in (12, 16))
        sport, dport = struct.unpack_from("!HH", tcp)
        if dport == 502 and body:
            code, register = struct.unpack_from("!BH", body, 7)
            when = datetime.datetime.fromtimestamp(seconds, datetime.UTC).replace(microsecond=micros)
            found.append([when.isoformat(timespec="milliseconds").replace("+00:00", "Z"), f"{source}:{sport}", f"{target}:{dport}",
                          ACCESS[code], f"holding:{40001 + register}"])
    return found


# -- Bifrost: the release and the policy ----------------------------------------------------------------------


class Registry:
    """A registry with one approved, published release of line 2."""

    def __init__(self, bifrost, out):
        self.jar, self.out = bifrost / "gates/target/bifrost-gates.jar", out
        keys, registry = out / "keys", out / "registry"
        (registry / "identity").mkdir(parents=True)
        lines = [run("java", "-cp", self.jar, "yggdrasil.bifrost.gates.IdentityGate", "keygen", who, "--out", keys).stdout.splitlines()[0] for who in ("proposer", "approver")]
        (registry / "identity/authorized-keys.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        (registry / "identity/activation-policy.json").write_text(json.dumps({"version": "1.0.0", "default": "deny", "rules": [
            {"id": who, "principal": who, "action": action, "target": "mapping-publication", "kind": "mapping-release", "ref": "line2"}
            for who, action in (("proposer", "publish"), ("approver", "approve"))]}), encoding="utf-8")
        certificate = bifrost / "core/src/test/resources/mapping-fixtures/vor-read/data/server-certificate-sim.der"
        run(sys.executable, bifrost / "scripts/line2-joining-bundle.py", out / "bundle", certificate)
        signers = ("--by", "proposer", "--by-key", keys / "proposer.key", "--approved-by", "approver", "--approved-by-key", keys / "approver.key")
        run("java", "-jar", self.jar, "mapping", "approve", registry, out / "bundle", "approval-e22", *signers)
        run("java", "-jar", self.jar, "mapping", "publish", registry, out / "bundle", "line2-joining", "1.0.0", "--approval", "approval-e22", *signers)
        shutil.rmtree(keys)  # private keys live until the release is published
        release = registry / "mappings/releases/line2-joining/1.0.0/release.json"
        self.release = {"streamId": "line2", "id": "line2-joining", "version": "1.0.0", "sha256": digest(release)}

    def project(self, name, writer, equipment=TARGET["ref"], address=TARGET["address"], registry="registry", ok=(0,)):
        return run("java", "-jar", self.jar, "conduit-project", registry, "--stream", "line2", "--edge", writer, "--bind", f"{equipment}={address}",
                   "--out", name, ok=ok, cwd=self.out)


def with_site(fragment):
    """The fragment says who may write. The site adds its own peers, which Bifrost does not know."""
    peers = "".join(f"  - id: {name}\n    address: {PEERS[x['peer']]['address']}\n" for name, x in TRAFFIC["site"].items())
    rules = "".join(f"  - from: {name}\n    to: {TARGET['ref']}\n    protocol: MODBUS_TCP\n    access: [{', '.join(x['access'])}]\n" for name, x in TRAFFIC["site"].items())
    for heading, lines in (("\npeers:\n", peers), ("\nallowed:\n", rules)):
        if fragment.count(heading) != 1:
            raise RuntimeError(f"the policy has no single {heading.strip()}")
        fragment = fragment.replace(heading, heading + lines)
    return fragment


# Declares two peers that are not in the capture. conduit-project writes no policy that allows nothing.
NOTHING = """version: 1
peers:
  - id: unrelated-a
    address: 10.20.2.98
  - id: unrelated-b
    address: 10.20.2.99
allowed:
  - from: unrelated-a
    to: unrelated-b
    protocol: MODBUS_TCP
    access: [READ]
"""


# -- Huginn ---------------------------------------------------------------------------------------------------

FINDING = re.compile(r"  \[([A-Z]+)\] ([0-9.]+:[0-9]+) \S ([0-9.]+:[0-9]+)  ([A-Z0-9_]+) ([A-Z]+)  (\S+)")


class Report:
    """Huginn's text, read strictly: its first line, six counts in their order, the Modbus row and every finding."""

    def __init__(self, text, code):
        lines = text.splitlines()
        if code not in (0, 1) or not lines or not lines[0].startswith("Huginn"):
            raise ValueError(f"no report (exit {code})")
        counts = [re.fullmatch(r"  \S.*?\s([0-9,]+)", x) for x in lines[1:7]]
        rows = [x.split() for x in lines if x.startswith("  MODBUS_TCP ")]
        if not all(counts) or len(rows) != 1:
            raise ValueError("the counts of the report could not be read")
        self.packets, _, self.conversations, _, _, self.undecidable = (int(c[1].replace(",", "")) for c in counts)
        self.observations = int(rows[0][3].replace(",", ""))
        listed = [x for x in lines if x.startswith("  [")]
        matched = [FINDING.fullmatch(x) for x in listed]
        if not all(matched):
            raise ValueError("a finding of the report could not be read")
        if bool(listed) != (code == 1):
            raise ValueError(f"exit {code} with {len(listed)} findings")
        self.findings = [dict(zip(("severity", "source", "target", "protocol", "access", "object"), m.groups(), strict=True)) for m in matched]

    def told(self):
        """The findings the way answers.json writes them. All have to be at the equipment's address, over Modbus."""
        if any(f["target"] != f"{TARGET['address']}:{TARGET['port']}" or f["protocol"] != "MODBUS_TCP" for f in self.findings):
            raise ValueError("a finding elsewhere")
        return sorted([f["severity"], BY_ADDRESS[f["source"].split(":")[0]], f["access"], f["object"]] for f in self.findings)

    def seen(self):
        return {"packets": self.packets, "conversations": self.conversations, "observations": self.observations, "undecidable": self.undecidable}


def compare(jar, traffic, policy, keep=None):
    done = run("java", "-Dstdout.encoding=UTF-8", "-Dfile.encoding=UTF-8", "-jar", jar, traffic, policy, ok=(0, 1, 2))
    if keep:
        keep.write_text(done.stdout, encoding="utf-8", newline="\n")
    return Report(done.stdout, done.returncode)


def requests_with_findings(requests, report, names):
    """Every request of the capture, with the finding Huginn has for it. Both readings have to name the same requests."""
    left = collections.Counter((f["source"], f["target"], f["access"], f["object"], f["severity"]) for f in report.findings)
    out = []
    for at, source, target, access, object_ in requests:
        severity = next((k[4] for k in left if left[k] and k[:4] == (source, target, access, object_)), None)
        if severity:
            left[source, target, access, object_, severity] -= 1
        out.append({"at": at, "from": source, "declaredAs": names.get(source.split(":")[0]), "to": target, "protocol": "MODBUS_TCP", "access": access, "object": object_,
                    "declared": severity is None, **({"severity": severity} if severity else {})})
    if +left:
        raise ValueError(f"Huginn reports requests that are not in the capture: {dict(+left)}")
    return out


# -- the checks -----------------------------------------------------------------------------------------------


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", type=pathlib.Path, required=True)
    p.add_argument("--out", type=pathlib.Path, required=True)
    a = p.parse_args()
    src, out = a.src.resolve(), a.out.resolve()
    here, recording = out / "run", out / "recording"
    for d in (here, recording):
        d.mkdir(parents=True)
    huginn = src / "huginn/cli/target/huginn.jar"
    bifrost = Registry(src / "bifrost", here)

    traffic = recording / "traffic.pcap"
    packets = capture(TRAFFIC["requests"])
    traffic.write_bytes(pcap(packets))
    edge, laptop = PEERS["edge"]["address"], PEERS["laptop"]["address"]
    policies = {}
    for name, writer in (("declared", edge), ("sender-swapped", laptop)):
        bifrost.project(f"{name}.yaml", writer)
        policies[name] = with_site((here / f"{name}.yaml").read_text(encoding="utf-8"))
    policies["nothing-allowed"] = NOTHING
    for name, text in policies.items():
        (recording / f"policy-{name}.yaml").write_text(text, encoding="utf-8", newline="\n")
    policy = {name: recording / f"policy-{name}.yaml" for name in policies}

    def variant(name, change):
        path = here / f"{name}.pcap"
        path.write_bytes(pcap(change(packets)))
        return path

    def moved():
        """The equipment is declared at the address next to its own."""
        bifrost.project("moved.yaml", edge, address="10.20.2.12")
        (here / "moved-site.yaml").write_text(with_site((here / "moved.yaml").read_text(encoding="utf-8")), encoding="utf-8", newline="\n")
        return compare(huginn, traffic, here / "moved-site.yaml")

    def refused(name, **how):
        done = bifrost.project(f"{name}.yaml", edge, ok=(2,), **how)
        return not (here / f"{name}.yaml").exists() and done.stdout + done.stderr

    def tampered():
        shutil.copytree(here / "registry", here / "registry-tampered")
        path = here / "registry-tampered/mappings/releases/line2-joining/1.0.0/payload/proposal.json"
        path.write_bytes(path.read_bytes() + b"\n")
        return refused("tampered", registry="registry-tampered")

    laptop_out = lambda ps: [x for x in ps if bytes(map(int, laptop.split("."))) not in x[1][26:34]]
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        jobs = {n: pool.submit(compare, huginn, traffic, policy[n], recording / f"huginn-{n}.txt") for n in policy}
        jobs |= {
            "without-laptop": pool.submit(compare, huginn, variant("without-laptop", laptop_out), policy["declared"]),
            "sent-twice": pool.submit(compare, huginn, variant("sent-twice", lambda ps: [x for x in ps for _ in (0, 1)]), policy["declared"]),
            "empty": pool.submit(compare, huginn, variant("empty", lambda ps: []), policy["declared"]),
            "without-site": pool.submit(compare, huginn, traffic, here / "declared.yaml"),
            "moved": pool.submit(moved), "tampered": pool.submit(tampered),
            "line": pool.submit(refused, "line", equipment="line2"), "unknown": pool.submit(refused, "unknown", equipment="nutrunner9"),
        }
        r = {n: j.result() for n, j in jobs.items()}

    requests = requests_in(traffic)
    joined = requests_with_findings(requests, r["declared"], {edge: "heimdall-edge", **{PEERS[x["peer"]]["address"]: n for n, x in TRAFFIC["site"].items()}})
    seen, expected = {k: ANSWERS[k] for k in ("packets", "conversations", "observations", "undecidable")}, {k: sorted(v) for k, v in ANSWERS["findings"].items()}

    def unreadable(change):
        text = (recording / "huginn-declared.txt").read_text(encoding="utf-8")
        assert change(text) != text
        try:
            Report(change(text), 1)
        except ValueError:
            return True
        return False

    asked = [[(START + datetime.timedelta(milliseconds=ms)).isoformat(timespec="milliseconds").replace("+00:00", "Z"), f"{PEERS[who]['address']}:{PEERS[who]['port']}",
              ACCESS[FUNCTIONS[f]], f"holding:{40001 + reg}"] for ms, who, f, reg, _ in TRAFFIC["requests"]]
    cases = {
        "the-capture-holds-the-scenario": [[x[0], x[1], x[3], x[4]] for x in requests] == asked and len(packets) == seen["packets"],
        **{f"{n}-as-answered": r[n].told() == expected[n] for n in policy},
        "all-of-it-was-decoded-under-every-policy": all(r[n].seen() == seen for n in policy),
        "only-the-laptops-requests-are-undeclared": [x["declaredAs"] is None for x in joined] == [not x["declared"] for x in joined] and sum(not x["declared"] for x in joined) == 3,
        "the-policy-names-the-release": f"release line2-joining 1.0.0, sha256 {bifrost.release['sha256']}" in policies["declared"],
        "without-the-laptop-nothing-is-found": not r["without-laptop"].findings and r["without-laptop"].observations == 9,
        "a-packet-sent-twice-is-one-request": r["sent-twice"].told() == expected["declared"] and r["sent-twice"].observations == seen["observations"],
        "without-the-sites-part-the-historian-is-found": sum(x[1] == "historian" for x in r["without-site"].told()) == 6,
        "control-equipment-declared-elsewhere": r["moved"].told() == expected["nothing-allowed"],
        "control-an-empty-capture-proves-nothing": r["empty"].seen() != seen and r["empty"].packets == 0,
        "control-a-changed-release-gives-no-policy": "mapping.release-file" in (r["tampered"] or ""),
        "control-a-line-is-not-equipment": "conduit.equipment.ungoverned" in (r["line"] or ""),
        "control-unknown-equipment": "conduit.equipment.ungoverned" in (r["unknown"] or ""),
        "control-a-finding-that-cannot-be-read": unreadable(lambda t: t.replace("  WRITE", " WRITE").replace("MODBUS_TCP WRITE", "MODBUS_TCP  WRITE")),
        "control-a-finding-was-left-out": unreadable(lambda t: "\n".join(x for x in t.splitlines() if not x.startswith("  ["))),
    }
    (recording / "traffic.json").write_text(json.dumps({
        "id": "E22", "synthetic": "The capture and every address in it are made up. The release, the policy and the comparison are real.",
        "release": bifrost.release, "equipment": TARGET, "captureSha256": digest(traffic), "policySha256": digest(policy["declared"]),
        "reportSha256": digest(recording / "huginn-declared.txt"), "from": TRAFFIC["startedAt"], "seen": r["declared"].seen(), "requests": joined}, indent=2) + "\n",
        encoding="utf-8", newline="\n")
    files = {f.name: digest(f) for f in sorted(recording.iterdir())}
    (recording / "recording.json").write_text(json.dumps({"id": "E22", "files": files}, indent=2) + "\n", encoding="utf-8", newline="\n")
    outcome = r["declared"].packets > 0 and all(v is True for v in cases.values())
    text = json.dumps({"id": "E22", "outcome": "PASS" if outcome else "FAIL", "cases": cases, "seen": r["declared"].seen(),
                       "findings": {n: len(r[n].findings) for n in policy}, "jarSha256": {"gates": digest(bifrost.jar), "huginn": digest(huginn)}}, indent=2) + "\n"
    (out / "report.json").write_text(text, encoding="utf-8", newline="\n")
    print(text)
    return 0 if outcome else 1


if __name__ == "__main__":
    sys.exit(main())
