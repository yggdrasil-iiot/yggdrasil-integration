"""Makes one syntactically valid change to one file of a signed publication.

    python tamper.py <file> body|manifest|attestation

body         recipe-setpoints.yaml: the first digit of the first setpoint value ("desired: 1500" or a JSON
             "high": 3000.0 range bound) becomes another digit. The file still parses and keeps every field.
manifest     manifest.json: the last hex digit of contentSha256 changes. Still JSON with every field.
attestation  manifest.dsse.json: one Base64 character inside the first signature changes. Still a DSSE
             envelope with every field; the signature no longer verifies.

Exits non-zero when the pattern is missing or the file would not change, so a variant can never be a
silent copy of the positive publication.
"""
import json
import re
import sys


def flip_digit(c):
    return "2" if c == "1" else "1"


def flip_b64(c):
    return "C" if c == "B" else "B"


def main():
    path, mode = sys.argv[1], sys.argv[2]
    text = open(path, "rb").read().decode("utf-8")
    if mode == "body":
        m = re.search(r"\bdesired:\s*(\d)", text) or re.search(r'"high"\s*:\s*(\d)', text)
        if not m:
            sys.exit("no setpoint value in " + path)
        i = m.start(1)
        out = text[:i] + flip_digit(text[i]) + text[i + 1:]
    elif mode == "manifest":
        m = re.search(r'"contentSha256"\s*:\s*"([0-9a-f]{64})"', text)
        if not m:
            sys.exit("no contentSha256 in " + path)
        i = m.end(1) - 1
        out = text[:i] + ("0" if text[i] != "0" else "1") + text[i + 1:]
        json.loads(out)
    elif mode == "attestation":
        m = re.search(r'"sig"\s*:\s*"([A-Za-z0-9+/=_-]{16,})"', text)
        if not m:
            sys.exit("no signature in " + path)
        i = m.start(1) + 8
        out = text[:i] + flip_b64(text[i]) + text[i + 1:]
        env = json.loads(out)
        if not all(k in env for k in ("payloadType", "payload", "signatures")):
            sys.exit("the changed envelope lost a field")
    else:
        sys.exit("unknown mode " + mode)
    if out == text:
        sys.exit("the change left " + path + " as it was")
    if path.endswith(".json") or text.lstrip().startswith("{"):
        json.loads(out)
    open(path, "wb").write(out.encode("utf-8"))


if __name__ == "__main__":
    main()
