"""Checks the trust and profile settings of the E12 environment against plan section 10, E12 step 2.

    python e12_policy.py check <profile.tsv> <case-id>            # prints policy.tsv lines; exit 1 on a violation
    python e12_policy.py control <profile.tsv> <case-id>          # negative controls; exit 0 only if each is caught

<profile.tsv> is what scripts/run-e12.sh passed to each process, one setting per line:
    process <TAB> env|arg|prop <TAB> name <TAB> value
'env' lines are the exact environment a process was started with (plus the run's own shell, process 'shell'),
'arg' lines its command-line arguments in order (name = index), 'prop' lines Spring properties given as --name=value.

Rules (each a policy.tsv line: case, setting, expected, observed, verdict, source):
  heimdall  REQUIRE_SIGNED_COMMAND and REQUIRE_SIGNED_ACTIVATION are not set at all (the default, on since Bifrost
            3fa8c5f, is kept); no process and not the run's shell sets either one to an off value; ENFORCEMENT_LOG_ONLY
            off; REQUIRE_PUBLISHED_ACTIVATION on (signed publication required); REQUIRE_MATCHING_RULE on;
            ACTIVATION_TARGET and COMMAND_LEDGER_PATH set.
  worker    HERMOD_APPLY_MODE=ncmd, HERMOD_REQUIRE_SIGNED_COMMANDS=true, HERMOD_COMMAND_PRINCIPAL and _KEY_FILE set.
  api       HERMOD_REQUIRE_ATTESTATION=1, HERMOD_EMIT_MODE=1, HERMOD_EMIT_MQTT_URL, _GROUP, _EDGE set,
            HERMOD_RECIPE_SETPOINTS set, HERMOD_STREAM_REGISTRY set.
  twin      hermod.subscribe.enabled=true, pbs.drift.recipe.enabled=true, pbs.drift.recipe.canonical-path equals the
            api's HERMOD_RECIPE_SETPOINTS (the signed setpoint file), hermod.subscribe.group/edge equal
            HERMOD_EMIT_GROUP/EDGE, hermod.subscribe.mqtt-url names the same broker as HERMOD_EMIT_MQTT_URL.
  muninn*   no --allow-unsigned-recipe and no --allow-unsigned-hierarchy; a process with --hierarchy also has
            --hierarchy-floor.
  gate:*    a product gate run counted by E12 is not given --unsigned-exception, and the Vor gate gets --all-signed.
"""
import copy
import re
import sys

OFF = {"off", "false", "0", "no", "n", "disabled"}
ON = {"on", "true", "1", "yes", "y", "enabled"}
UNSIGNED_SWITCHES = ("--allow-unsigned-recipe", "--allow-unsigned-hierarchy")


def load(path):
    procs = {}
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.rstrip("\r\n")
            if not line:
                continue
            p, kind, name, value = (line.split("\t") + ["", "", ""])[:4]
            d = procs.setdefault(p, {"env": {}, "arg": [], "prop": {}})
            if kind == "env":
                d["env"][name] = value
            elif kind == "arg":
                d["arg"].append(value)
            elif kind == "prop":
                d["prop"][name] = value
    return procs


def broker(url):
    m = re.match(r"^(?:tcp|mqtt)://([^:/]+):(\d+)", url or "")
    if not m:
        return None
    host = m.group(1).lower()
    return ("localhost" if host in ("127.0.0.1", "localhost", "::1") else host, m.group(2))


def norm_path(p):
    return (p or "").replace("\\", "/").rstrip("/").lower()


def evaluate(procs):
    """Yields (setting, expected, observed, ok, source)."""
    h = procs.get("heimdall")
    if h is None:
        yield ("heimdall", "the Heimdall launch is recorded", "absent", False, "profile")
    else:
        env = h["env"]
        for k in ("REQUIRE_SIGNED_COMMAND", "REQUIRE_SIGNED_ACTIVATION"):
            v = env.get(k)
            yield ("heimdall " + k, "not set (Bifrost default on)", "unset" if v is None else v, v is None, "heimdall env")
        v = env.get("ENFORCEMENT_LOG_ONLY")
        yield ("heimdall ENFORCEMENT_LOG_ONLY", "off", v or "unset (default off)", v is None or v.lower() in OFF, "heimdall env")
        for k in ("REQUIRE_PUBLISHED_ACTIVATION", "REQUIRE_MATCHING_RULE"):
            v = env.get(k)
            yield ("heimdall " + k, "on", v or "unset", (v or "").lower() in ON, "heimdall env")
        for k in ("ACTIVATION_TARGET", "ACTIVATION_PATH", "COMMAND_LEDGER_PATH"):
            v = env.get(k)
            yield ("heimdall " + k, "set", v or "unset", bool(v), "heimdall env")
    for p, d in sorted(procs.items()):
        for k in ("REQUIRE_SIGNED_COMMAND", "REQUIRE_SIGNED_ACTIVATION"):
            v = d["env"].get(k)
            if v is not None and v.strip().lower() in OFF:
                yield ("%s %s" % (p, k), "no off value anywhere in the E12 environment", v, False, p + " env")
    w = procs.get("worker")
    if w is None:
        yield ("worker", "the Hermod worker launch is recorded", "absent", False, "profile")
    else:
        env = w["env"]
        yield ("worker HERMOD_APPLY_MODE", "ncmd", env.get("HERMOD_APPLY_MODE", "unset"), env.get("HERMOD_APPLY_MODE") == "ncmd", "worker env")
        v = env.get("HERMOD_REQUIRE_SIGNED_COMMANDS", "unset")
        yield ("worker HERMOD_REQUIRE_SIGNED_COMMANDS", "true", v, v.lower() in ON, "worker env")
        for k in ("HERMOD_COMMAND_PRINCIPAL", "HERMOD_COMMAND_KEY_FILE"):
            yield ("worker " + k, "set", "set" if env.get(k) else "unset", bool(env.get(k)), "worker env")
    a = procs.get("api")
    emit = {}
    if a is None:
        yield ("api", "the Hermod authoring API launch is recorded", "absent", False, "profile")
    else:
        env = a["env"]
        emit = env
        yield ("api HERMOD_REQUIRE_ATTESTATION", "1", env.get("HERMOD_REQUIRE_ATTESTATION", "unset"),
               env.get("HERMOD_REQUIRE_ATTESTATION") == "1", "api env")
        yield ("api HERMOD_EMIT_MODE", "1", env.get("HERMOD_EMIT_MODE", "unset"), env.get("HERMOD_EMIT_MODE") == "1", "api env")
        for k in ("HERMOD_EMIT_MQTT_URL", "HERMOD_EMIT_GROUP", "HERMOD_EMIT_EDGE", "HERMOD_RECIPE_SETPOINTS",
                  "HERMOD_STREAM_REGISTRY"):
            yield ("api " + k, "set", env.get(k) or "unset", bool(env.get(k)), "api env")
    t = procs.get("twin")
    if t is None:
        yield ("twin", "the twin launch is recorded", "absent", False, "profile")
    else:
        pr = t["prop"]
        for k in ("hermod.subscribe.enabled", "pbs.drift.recipe.enabled"):
            yield ("twin " + k, "true", pr.get(k, "unset"), pr.get(k) == "true", "twin properties")
        cp, sp = pr.get("pbs.drift.recipe.canonical-path"), emit.get("HERMOD_RECIPE_SETPOINTS")
        yield ("twin pbs.drift.recipe.canonical-path", "the signed setpoint file Hermod reads (%s)" % sp, cp or "unset",
               bool(cp) and norm_path(cp) == norm_path(sp), "twin properties")
        for tk, hk in (("hermod.subscribe.group", "HERMOD_EMIT_GROUP"), ("hermod.subscribe.edge", "HERMOD_EMIT_EDGE")):
            yield ("twin " + tk, "%s=%s" % (hk, emit.get(hk)), pr.get(tk, "unset"),
                   bool(pr.get(tk)) and pr.get(tk) == emit.get(hk), "twin properties")
        tb, hb = broker(pr.get("hermod.subscribe.mqtt-url")), broker(emit.get("HERMOD_EMIT_MQTT_URL"))
        yield ("twin hermod.subscribe.mqtt-url", "the broker of HERMOD_EMIT_MQTT_URL (%s)" % emit.get("HERMOD_EMIT_MQTT_URL"),
               pr.get("hermod.subscribe.mqtt-url", "unset"), tb is not None and tb == hb, "twin properties")
    muninns = [p for p in procs if p.startswith("muninn")]
    if not muninns:
        yield ("muninn", "at least one Muninn launch is recorded", "absent", False, "profile")
    for p in sorted(muninns):
        args = procs[p]["arg"]
        for s in UNSIGNED_SWITCHES:
            yield ("%s %s" % (p, s), "absent", "present" if s in args else "absent", s not in args, p + " args")
        if "--hierarchy" in args:
            yield ("%s --hierarchy-floor" % p, "present with --hierarchy", "present" if "--hierarchy-floor" in args else "absent",
                   "--hierarchy-floor" in args, p + " args")
    for p in sorted(x for x in procs if x.startswith("gate:")):
        args = procs[p]["arg"]
        yield ("%s --unsigned-exception" % p, "absent", "present" if "--unsigned-exception" in args else "absent",
               "--unsigned-exception" not in args, p + " args")
        for s in UNSIGNED_SWITCHES:
            yield ("%s %s" % (p, s), "absent", "present" if s in args else "absent", s not in args, p + " args")
        if p.startswith("gate:vor"):
            yield ("%s --all-signed" % p, "present", "present" if "--all-signed" in args else "absent",
                   "--all-signed" in args, p + " args")


def check(procs, case, out=sys.stdout):
    bad = []
    for setting, expected, observed, ok, source in evaluate(procs):
        out.write("\t".join([case, setting, expected, str(observed), "ok" if ok else "VIOLATION", source]) + "\n")
        if not ok:
            bad.append(setting)
    return bad


# Each control makes one change a careless deployment could make; the checker must refuse it for that setting.
CONTROLS = [
    ("activation-signing-off", lambda p: p["heimdall"]["env"].__setitem__("REQUIRE_SIGNED_ACTIVATION", "off"),
     "heimdall REQUIRE_SIGNED_ACTIVATION"),
    ("command-signing-off", lambda p: p["heimdall"]["env"].__setitem__("REQUIRE_SIGNED_COMMAND", "off"),
     "heimdall REQUIRE_SIGNED_COMMAND"),
    ("off-in-shell", lambda p: p.setdefault("shell", {"env": {}, "arg": [], "prop": {}})["env"].__setitem__(
        "REQUIRE_SIGNED_COMMAND", "off"), "shell REQUIRE_SIGNED_COMMAND"),
    ("log-only-on", lambda p: p["heimdall"]["env"].__setitem__("ENFORCEMENT_LOG_ONLY", "on"), "heimdall ENFORCEMENT_LOG_ONLY"),
    ("attestation-off", lambda p: p["api"]["env"].__setitem__("HERMOD_REQUIRE_ATTESTATION", "0"),
     "api HERMOD_REQUIRE_ATTESTATION"),
    ("direct-apply", lambda p: p["worker"]["env"].__setitem__("HERMOD_APPLY_MODE", "direct"), "worker HERMOD_APPLY_MODE"),
    ("muninn-allow-unsigned-recipe", lambda p: p[sorted(x for x in p if x.startswith("muninn"))[0]]["arg"].append(
        "--allow-unsigned-recipe"), "--allow-unsigned-recipe"),
    ("twin-other-edge", lambda p: p["twin"]["prop"].__setitem__("hermod.subscribe.edge", "Other"),
     "twin hermod.subscribe.edge"),
    ("twin-other-broker", lambda p: p["twin"]["prop"].__setitem__("hermod.subscribe.mqtt-url", "tcp://localhost:1"),
     "twin hermod.subscribe.mqtt-url"),
    ("twin-unsigned-canonical", lambda p: p["twin"]["prop"].__setitem__("pbs.drift.recipe.canonical-path", "model/recipe-setpoints.yaml"),
     "twin pbs.drift.recipe.canonical-path"),
]


def main():
    cmd, path, case = sys.argv[1:4]
    procs = load(path)
    if cmd == "check":
        bad = check(procs, case)
        sys.stderr.write("violations: %s\n" % (", ".join(bad) if bad else "none"))
        sys.exit(1 if bad else 0)
    if cmd == "control":
        if check(procs, case, out=open(__import__("os").devnull, "w")):
            print("the unchanged profile already has a violation; the controls would prove nothing")
            sys.exit(2)
        missed = []
        for name, mutate, setting in CONTROLS:
            p = copy.deepcopy(procs)
            mutate(p)
            bad = check(p, case, out=open(__import__("os").devnull, "w"))
            caught = any(setting in b for b in bad)
            print("%s: %s (violations: %s)" % (name, "refused for " + setting if caught else "NOT refused for " + setting,
                                               ", ".join(bad) or "none"))
            if not caught:
                missed.append(name)
        sys.exit(1 if missed else 0)
    sys.exit(2)


if __name__ == "__main__":
    main()
