#!/usr/bin/env bash
# Checks out every repository named in stack-lock.json at its locked commit, as a black box for the
# scenario scripts. Each checkout is a shallow fetch of exactly that commit into WORK_DIR/src/<repo>.
#
#   bash scripts/checkout-locked.sh [repo ...]     # default: every repo in the lock
#
# A lock entry whose commit is not a full 40-character lowercase SHA is refused (exit 2) before anything
# is fetched. A checkout that already exists is reused only when its HEAD is the locked commit and its
# tree is clean; otherwise it is removed and fetched again. Prints one line per repo and exits non-zero
# on the first failure.
#
# Environment: STACK_LOCK (default stack-lock.json), WORK_DIR (default work).
set -euo pipefail
cd "$(dirname "$0")/.."

LOCK="${STACK_LOCK:-stack-lock.json}"
WORK_DIR="${WORK_DIR:-work}"
PY=""
for c in python3 python; do "$c" -c "import sys" >/dev/null 2>&1 && { PY="$c"; break; }; done
[ -n "$PY" ] || { echo "[checkout] FAIL: python not found on PATH"; exit 2; }
[ -f "$LOCK" ] || { echo "[checkout] FAIL: no lock file $LOCK"; exit 2; }

# repo<TAB>url<TAB>commit for every lock entry; refuses the whole lock if any commit is not a full SHA.
ENTRIES="$("$PY" - "$LOCK" <<'PY'
import json, re, sys
lock = json.load(open(sys.argv[1], encoding="utf-8"))
bad = []
for name, r in sorted(lock.get("repos", {}).items()):
    c = r.get("commit", "")
    if not re.fullmatch(r"[0-9a-f]{40}", c or ""):
        bad.append("%s commit '%s' is not a full 40-character SHA" % (name, c))
    if not r.get("url"):
        bad.append("%s has no url" % name)
for name, ref in sorted(lock.get("images", {}).items()):
    if not re.fullmatch(r"[^@\s]+@sha256:[0-9a-f]{64}", ref or ""):
        bad.append("image %s '%s' is not pinned by digest" % (name, ref))
if bad:
    print("\n".join(bad), file=sys.stderr)
    sys.exit(2)
for name, r in sorted(lock["repos"].items()):
    print("%s\t%s\t%s" % (name, r["url"], r["commit"]))
PY
)" || { echo "[checkout] FAIL: $LOCK refused"; exit 2; }
ENTRIES="${ENTRIES//$'\r'/}"

want=("$@")
mkdir -p "$WORK_DIR/src"
n=0
while IFS=$'\t' read -r name url commit; do
  [ -n "$name" ] || continue
  if [ "${#want[@]}" -gt 0 ]; then
    hit=0; for w in "${want[@]}"; do [ "$w" = "$name" ] && hit=1; done
    [ "$hit" = 1 ] || continue
  fi
  dir="$WORK_DIR/src/$name"
  if [ -d "$dir/.git" ] && [ "$(git -C "$dir" rev-parse HEAD 2>/dev/null)" = "$commit" ] \
     && [ -z "$(git -C "$dir" status --porcelain --untracked-files=no 2>/dev/null)" ]; then
    echo "[checkout] $name at $commit (reused)"
    n=$((n + 1)); continue
  fi
  rm -rf "$dir"
  git init -q "$dir"
  # Byte-for-byte checkouts: the scenarios hash files, so no line-ending conversion.
  git -C "$dir" config core.autocrlf false
  git -C "$dir" remote add origin "$url"
  git -C "$dir" fetch -q --depth 1 origin "$commit" || { echo "[checkout] FAIL: cannot fetch $name $commit from $url"; exit 1; }
  git -C "$dir" checkout -q --detach FETCH_HEAD
  got="$(git -C "$dir" rev-parse HEAD)"
  [ "$got" = "$commit" ] || { echo "[checkout] FAIL: $name checked out $got, locked $commit"; exit 1; }
  echo "[checkout] $name at $commit"
  n=$((n + 1))
done <<<"$ENTRIES"

if [ "${#want[@]}" -gt 0 ] && [ "$n" -ne "${#want[@]}" ]; then
  echo "[checkout] FAIL: asked for ${want[*]}, checked out $n (a name is not in $LOCK)"; exit 2
fi
[ "$n" -gt 0 ] || { echo "[checkout] FAIL: no repository checked out"; exit 2; }
echo "[checkout] $n repositories at their locked commits under $WORK_DIR/src"
