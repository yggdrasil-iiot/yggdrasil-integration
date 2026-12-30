"""Make a hidden-bottleneck exam: truth first, then records and questions."""
import argparse
import csv
import random
import shutil
from bisect import bisect_right
from collections import Counter
from datetime import datetime, timedelta, timezone
from multiprocessing import Pool
from pathlib import Path
from physics import END, MIN, NAMES, SEC, WINDOW, shift_truth, stopped, window_truth
from plan import Plan, breached_deck, deck
from possible import Evidence, Twins, judge
from records import BUNDLES, Shift

HEAD = ("shift,question,kind,truth,from,to,after,before,codes,"
        "possible_scans,possible_work,possible_context,difficulty").split(",")
ANSWERS = ["empty", "working", "waiting-out", "down"]
EDGE = 5*SEC+1


def events(shift, k):
    """Every true event time at station k."""
    w = shift.world
    times = {t for part in (w.arrive, w.done, w.leave) for t in map(w.real, part[k])}
    times |= {x for d in w.down_real(k) for x in d} | {x for s in w.stops for x in s}
    times |= {row[0] for row in shift.codes[k]}
    return sorted(times)


def dim(shift, k):
    """(from, to, why): stretches where the records are thin."""
    found = []
    for name, rows in (("lost-scan", [(e[0], kept) for e, kept in shift.scan[k]]),
                       ("lost-work", [(e[0], kept) for e, kept in shift.job[k]]),
                       ("lost-state", [(x[0], x[3]) for x in shift.codes[k]])):
        i = 0
        while i < len(rows):
            if rows[i][1]:
                i += 1
                continue
            j = i
            while j < len(rows) and not rows[j][1]:
                j += 1
            found.append((rows[max(0, i-1)][0], rows[j][0] if j < len(rows) else END, name))
            i = j
    rows = shift.codes[k]
    for x, y in zip(rows, rows[1:]+[[END]]):
        if x[2] == "bad":
            found.append((x[0], y[0], "bad-quality"))
    for name, clock in shift.clocks.items():
        if name != "gateway":
            found += [(u, v, "loose-"+name) for u, v in clock.loose]
    return found


def moments(shift, rng):
    w = shift.world
    marks = [events(shift, k) for k in range(5)]
    dark = [dim(shift, k) for k in range(5)]
    pool = {a: [] for a in ANSWERS}
    for k in range(5):
        for a, b in zip(marks[k], marks[k][1:]):
            a, b = max(a+EDGE, 2*MIN), min(b-EDGE, END-2*MIN)
            if a < b and not any(x < b and y > a for x, y in w.stops):
                pool[w.answer(k, a)].append((k, a, b))
    picked = {}
    def tags(k, t):
        found = {why for a, b, why in dark[k] if a < t < b}
        q = w.p(t)
        if w.answer(k, t) == "empty" and any(a <= t < b for a, b in w.down_real(k)):
            found.add("idle-failure")
        if w.answer(k, t) == "working" and shift.hands[k]:
            found.add("by-hand")
        if any(k == s and a < q and t < b for s, a, b in getattr(shift.plan, "pair", [])):
            found.add("pair")
        return "|".join(sorted(found)) or "plain"
    if shift.plan.card["twin"]:
        same = random.Random(shift.plan.key+"|pair")
        for _ in range(12):
            s, a, b = same.choice(shift.plan.pair)
            t = same.randrange(a+EDGE, b-EDGE)
            i = bisect_right(marks[s], t)
            if (t-marks[s][i-1] > EDGE and marks[s][i]-t > EDGE and len(picked) < 4
                    and w.answer(s, t) in ("working", "down")):
                picked[t] = s
    while len(picked) < 20:
        want = rng.choices(ANSWERS, [20, 28, 24, 28])[0]
        if not pool[want]:
            continue
        k, a, b = rng.choice(pool[want])
        t = rng.randrange(a, b+1)
        if rng.random() < .25:     # look where the records are thin
            why = rng.choice(sorted({x[2] for d in dark for x in d}))
            thin = [(k, a, b) for k in range(5) for a, b, x in dark[k] if x == why]
            for _ in range(40):
                j, x, y = rng.choice(thin)
                u = rng.randrange(x, y)
                if any(j == s and a <= u <= b for s, a, b in pool[want]):
                    k, t = j, u
                    break
        if t not in picked:
            picked[t] = k
    return [(k, t, w.answer(k, t), tags(k, t)) for t, k in picked.items()]


def make(job):
    seed, index, card, ident, start, root = job
    root = Path(root)
    breach = card.get("breach", False)
    shift = Shift(Plan(seed, card), seed, index, ident, start)
    w, plan = shift.world, shift.plan
    rng = random.Random(f"{seed}|questions|{index}")
    names = set()
    def name(letter):
        while True:
            x = letter+"".join(rng.choices("0123456789abcdef", k=8))
            if x not in names:
                names.add(x)
                return x
    text = shift.epoch.text
    truth, extra, asked = [], [], shift.rows
    spots = []
    if not breach:
        for k, t, answer, tag in moments(shift, rng):
            q = name("M")
            asked["moments"].append((q, NAMES[k], ("t", t)))
            spots.append((k, t))
            truth.append(dict(question=q, kind="moment", truth=answer, difficulty=tag))
        labels = []
        for i in range(1, 17):
            a = i*WINDOW
            if stopped(w, a):
                labels.append((a, None))
                extra.append((ident, "", text(a), "planned-stop", "", "", "", "", ""))
                continue
            found, gain = window_truth(w, a)
            labels.append((a, found[15]))
            values = [" ".join(str(round(v/1000)) for v in g) for g in gain]
            if not found[15]:
                extra.append((ident, "", text(a), "speeds-disagree", "", "", "", *values))
                continue
            q = name("W")
            other = [found[h] or "disagree" for h in (5, 30)]
            extra.append((ident, q, text(a), "", found[15], *other, *values))
            asked["windows"].append((q, ("t", a), ("t", a+WINDOW)))
            tag = [plan.card["kind"]]
            if any(x < a+WINDOW and y > a and y-x > MIN for k in range(5) for x, y in w.down_real(k)):
                tag.append("failure")
            thin = getattr(plan, "thin", None)
            if thin and thin[0] < a+WINDOW and thin[1] > a:
                tag.append("few-orders")
            truth.append(dict(question=q, kind="window", truth=found[15], difficulty="|".join(tag)))
        whole = shift_truth(labels)
        if whole:
            asked["shifts"].append((ident,))
            for key in ("after", "before"):
                if key in whole:
                    whole[key] = text(whole[key])
            truth.append(dict(question=ident, kind="shift", difficulty=plan.card["kind"], **whole))
    for c in plan.comps:
        q = name("K")
        asked["comparisons"].append((q, c["change"]["id"], *(("t", x) for x in c["bounds"])))
        c["question"] = q
        truth.append(dict(question=q, kind="comparison", truth="refused" if c["reasons"] else "comparable",
                          codes=" ".join(c["reasons"]),
                          difficulty="|".join(filter(None, [c["veil"], "breach" if breach else ""])) or "plain"))
    for table in ("moments", "windows", "comparisons"):
        asked[table].sort()
    shift.write(root)
    for g in BUNDLES:
        e = Evidence(root/"public"/g/ident, g)
        twins = Twins(shift, e) if spots else None
        for row, (k, t) in zip(truth, spots):
            row["possible_"+g] = judge(shift, e, twins, k, t)
        for row in truth:
            if row["kind"] == "comparison":
                c = next(c for c in plan.comps if c["question"] == row["question"])
                row["possible_"+g] = " ".join(e.comparison(c["change"]["id"], c["bounds"]))
    for row in truth:
        row["shift"] = ident
    note = (ident, card["key"], card["kind"], card["twin"], plan.attempt)
    return truth, extra, note


def write(path, head, rows):
    with path.open("w", encoding="utf8", newline="") as f:
        out = csv.writer(f, lineterminator="\n")
        out.writerow(head)
        out.writerows(rows)


def schedule(seed, cards, root):
    rng = random.Random(f"{seed}|names")
    idents = [f"{x:06x}" for x in rng.sample(range(16**6), len(cards))]
    days = rng.sample(range(700), len(cards))
    first = datetime(2025, 1, 1, tzinfo=timezone.utc)
    return [(seed, i, card, idents[i], first+timedelta(days=days[i], hours=rng.choice([6, 14, 22])),
             str(root)) for i, card in enumerate(cards)]


def build(seed, cards, root, jobs):
    root = Path(root)
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    work = schedule(seed, cards, root)
    if jobs > 1:
        with Pool(jobs) as pool:
            done = pool.map(make, work, chunksize=1)
    else:
        done = [make(x) for x in work]
    sealed = root/"sealed"
    sealed.mkdir()
    rows = [r for truth, _, _ in done for r in truth]
    rows.sort(key=lambda r: (r["shift"], r["kind"], r["question"]))
    write(sealed/"truth.csv", HEAD, [[r.get(h, "") for h in HEAD] for r in rows])
    write(sealed/"windows.csv", ["shift", "question", "from", "left_out", "truth", "truth_5",
                                 "truth_30", "gains_5pct", "gains_10pct"],
          sorted(x for _, extra, _ in done for x in extra))
    write(sealed/"shifts.csv", ["shift", "day", "kind", "twin", "attempt"], sorted(n for *_, n in done))
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", required=True)
    parser.add_argument("--shifts", type=int, required=True)
    parser.add_argument("--breached", type=int, default=0)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=1)
    args = parser.parse_args()
    if args.out.exists() and any(args.out.iterdir()) and not (args.out/"sealed").is_dir():
        parser.error(f"{args.out} holds something else")
    rows = build(args.seed, deck(args.seed, args.shifts), args.out, args.jobs)
    print(sorted(Counter((r["kind"], r["truth"]) for r in rows).items()))
    if args.breached:
        cards = breached_deck(args.seed, args.breached)
        rows = build(args.seed+"|breached", cards, args.out/"breached", args.jobs)
        print("breached", sorted(Counter(r["truth"] for r in rows).items()))
