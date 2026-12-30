"""Plans one shift: what physically happens and where the comparisons sit."""
import random
from bisect import bisect_left, bisect_right
from collections import Counter
from physics import (END, MIN, SEC, World, progress)

REASONS = ["calendar", "down", "gaps", "meaning", "mix", "not-applied",
           "overlap", "short", "untracked"]
MODELS = "ABC"
GUARD = 200*SEC


class Retry(Exception):
    pass


def deck(seed, count):
    """What every shift is meant to hold. The truth is found later."""
    rng = random.Random(f"{seed}|deck")
    pairs = count//20
    units = count-pairs
    half = units//2
    moves = ["slow-change", "slow-wear", "slow-adjust", "fast-change", "mix",
             "fast-adjust", "slow-change", "mix"]
    stays = ["failure", "plain", "supply", "plain", "swing", "equal",
             "supply", "blocked", "plain", "plain"]
    kinds = [moves[i % 8] for i in range(units-half)]+[stays[i % 10] for i in range(half)]
    rng.shuffle(kinds)
    total = 2*units
    refused = total//2
    order = REASONS[:]
    rng.shuffle(order)
    used = Counter()
    targets = [()]*(total-refused)
    for i in range(refused):
        one = [order[i % 9]]
        used[one[0]] += 1
        if i % 4 == 0:
            other = min((r for r in order if r != one[0]), key=lambda r: used[r])
            used[other] += 1
            one.append(other)
        targets.append(tuple(sorted(one)))
    veils = {}
    for group in ([i for i, t in enumerate(targets) if not t],
                  [i for i, t in enumerate(targets) if t]):
        rng.shuffle(group)
        for j, i in enumerate(group):
            veils[i] = {0: "bad", 1: "same-station", 2: "lost-row", 3: "lost-row"}.get(j % 12, "")
    spots = list(range(total))
    rng.shuffle(spots)
    def swap(i, fits):
        while True:
            j = rng.randrange(2*pairs, total)
            if fits(targets[spots[j]]):
                spots[i], spots[j] = spots[j], spots[i]
                return
    for i in range(2*pairs):   # a pair counts twice: one to compare, one to refuse
        if bool(targets[spots[i]]) != i % 2:
            swap(i, lambda t: bool(t) == i % 2)
    for u in range(units):     # the codes change meaning once in a shift at most
        while all("meaning" in targets[i] for i in spots[2*u:2*u+2]):
            j = rng.randrange(2*pairs, total)
            if "meaning" not in targets[spots[j]] and "meaning" not in targets[spots[j ^ 1]]:
                spots[2*u], spots[j] = spots[j], spots[2*u]
    result = []
    for u in range(units):
        wish = [(targets[i], veils[i]) for i in spots[2*u:2*u+2]]
        if u < pairs:
            result.append(dict(key=u, kind=kinds[u], wish=wish, twin="fault"))
            result.append(dict(key=u, kind=kinds[u], wish=wish, twin="slow"))
        else:
            result.append(dict(key=u, kind=kinds[u], wish=wish, twin=""))
    rng.shuffle(result)
    return result


def breached_deck(seed, count):
    result = []
    for u in range((count+1)//2):
        wish = [(("untracked",), "")]*(2 if 2*u+1 < count else 1)
        result.append(dict(key=u, kind=["plain", "blocked", "equal", "slow-wear"][u % 4],
                           wish=wish, twin="", breach=True))
    return result


def shares(rng, count, mixes):
    """Models by the largest shortfall, so that any stretch is balanced.
    mixes: [(first car, {model: share})]."""
    out, owed, j = [], dict.fromkeys(MODELS, 0.0), 0
    for n in range(count):
        while j+1 < len(mixes) and mixes[j+1][0] <= n:
            j += 1
        for m in MODELS:
            owed[m] += mixes[j][1][m]
        pick = max(MODELS, key=lambda m: owed[m]+rng.uniform(-.35, .35))
        owed[pick] -= 1
        out.append(pick)
    return out


class Plan:
    def __init__(self, seed, card):
        for attempt in range(400):
            self.rng = random.Random(f"{seed}|plan|{card['key']}|{attempt}")
            self.key = f"{seed}|{card['key']}|{attempt}"
            try:
                self.build(card)
                self.attempt = attempt
                return
            except Retry:
                pass
        raise RuntimeError(f"cannot plan {card}")

    # Places in time -----------------------------------------------------
    def clear(self, a, b, inside=None):
        """Is [a, b] away from all comparison bounds and planned stops?"""
        if a < 3*MIN or b > END-3*MIN:
            return False
        if any(a-GUARD < x < b+GUARD for x in self.bounds):
            return False
        if any(a-90*SEC < y and x < b+90*SEC for x, y in self.stops):
            return False
        within = any(x < b and a < y for x, y in self.spans)
        return inside is None or within == inside

    def spot(self, width, inside=None, low=0, high=END, extra=lambda a, b: True):
        for _ in range(300):
            a = self.rng.randrange(int(low), max(int(low)+1, int(high-width)))
            if self.clear(a, a+width, inside) and extra(a, a+width):
                return a
        raise Retry

    def layout(self, card):
        r = self.rng
        sizes = []
        for wish, _ in card["wish"]:
            length = r.randrange(12*MIN, 19*MIN) if "short" in wish else r.randrange(42*MIN, 56*MIN)
            inner = r.randrange(5*MIN, 10*MIN)
            gap = r.randrange(9*MIN, 16*MIN)
            stop = 0
            if "calendar" not in wish and r.random() < .15:
                stop = r.randrange(5*MIN, 10*MIN)
                gap = stop+r.randrange(17*MIN, 20*MIN)
            if "calendar" in wish:
                length = max(length, inner+(16 if "short" in wish else 45)*MIN)
            sizes.append((length, gap, stop, inner))
        free = END-6*MIN-sum(2*a+b for a, b, *_ in sizes)
        if free < 20*MIN:
            raise Retry
        x = 3*MIN+int(r.uniform(.05, .45)*free)
        self.comps, self.bounds, self.spans, self.stops = [], [], [], []
        for i, ((length, gap, stop, inner), (wish, veil)) in enumerate(zip(sizes, card["wish"])):
            b0, b1, a0 = x, x+length, x+length+gap
            c = dict(wish=wish, veil=veil, bounds=[b0, b1, a0, a0+length],
                     stop=stop, inner=inner)
            self.comps.append(c)
            self.bounds += c["bounds"]
            self.spans += [(b0, b1), (a0, a0+length)]
            x = a0+length+int(r.uniform(.3, .55)*free)
        if self.comps[-1]["bounds"][-1] > END-3*MIN:
            raise Retry
        for c in self.comps:
            b0, b1, a0, a1 = c["bounds"]
            if c["stop"]:
                c["at"] = b1+GUARD+r.randrange(20*SEC, 60*SEC)
                a = c["at"]+100*SEC
                self.stops.append((a, a+c["stop"]))
            else:
                c["at"] = r.randrange(b1+GUARD, a0-GUARD)
            if "calendar" in c["wish"]:
                lo, hi = r.choice([(b0, b1), (a0, a1)])
                a = self.spot(c["inner"], True, lo, hi)
                self.stops.append((a, a+c["inner"]))
        self.edges = (0, self.comps[0]["bounds"][0], self.comps[0]["bounds"][-1],
                      self.comps[-1]["bounds"][0], self.comps[-1]["bounds"][-1], END)
        if r.random() < .25:
            d = r.randrange(5*MIN, 14*MIN)
            a = self.spot(d, False, extra=self.outside)
            self.stops.append((a, a+d))
        self.stops.sort()

    def outside(self, a, b):
        """Outside every comparison from first to last bound."""
        return not any(c["bounds"][0]-GUARD < b and a < c["bounds"][3]+GUARD for c in self.comps)

    def span(self, c):
        return c["bounds"][0], c["bounds"][3]

    # What happens -------------------------------------------------------
    def change(self, station, at, factor, shown=True):
        reg = max(1*MIN, (at or self.rng.randrange(20*MIN, END-40*MIN))
                  - self.rng.randrange(4*MIN, 40*MIN))
        c = dict(id=f"C{self.rng.randrange(16**6):06x}", station=station, registered=reg,
                 applied=at, shown=shown, factor=factor)
        self.changes.append(c)
        return c

    def build(self, card):
        r = self.rng
        kind = card["kind"]
        self.card, self.changes, self.adjust = card, [], []
        self.versions = []
        self.breach = card.get("breach", False)
        self.layout(card)
        move = kind.startswith(("slow", "fast", "mix"))

        # The two stations that matter.
        if kind == "blocked":
            x = r.choice([1, 3, 4])
        else:
            x = r.randrange(5)
        y = r.choice([k for k in range(5) if k != x])
        if kind == "equal" and r.random() < .6:
            y = [1, 0, 3, 2, 3][x]
        self.x, self.y = x, y
        base = [r.uniform(37, 45)*SEC for _ in range(5)]
        base[x] = r.uniform(49, 53)*SEC
        effects = [[] for _ in range(5)]

        # When it moves, and why.
        when = station = None
        factor = 1.0
        if move:
            if kind.startswith("slow"):
                station, factor = y, base[x]*r.uniform(1.1, 1.3)
                factor = base[y]/factor
            elif kind.startswith("fast"):
                base[y] = base[x]*r.uniform(.88, .93)
                station, factor = x, r.uniform(1.28, 1.38)
            wants = {"adjust": "untracked", "mix": "mix"}.get(kind.split("-")[-1])
            fits = []
            if kind.endswith("change"):
                fits = [c["at"] for c in self.comps if "not-applied" not in c["wish"]]
            elif wants:
                fits = [c["at"] for c in self.comps if wants in c["wish"]]
            fits = [t for t in fits if 95*MIN < t < 265*MIN]
            if fits:
                when = r.choice(fits)
            elif kind.endswith("wear"):
                when = self.spot(1, None, 105*MIN, 255*MIN)
            else:
                when = self.spot(1, False, 95*MIN, 265*MIN, self.outside)
        cause = kind.split("-")[-1]
        if kind == "equal":
            base[y] = base[x]*r.uniform(.985, 1.0)

        # Subjects of the comparisons.
        for c in self.comps:
            at, s = c["at"], r.randrange(5)
            b0, b1, a0, a1 = c["bounds"]
            f = r.uniform(.98, 1.05)
            if at == when and cause == "change":
                s, f = station, factor
            if "not-applied" in c["wish"]:
                s, f = r.randrange(5), r.uniform(.99, 1.03)
                at = None
                if r.random() < .4:
                    at = self.spot(1, None, *r.choice([(3*MIN, max(b1, 4*MIN)), (a0, END-3*MIN)]))
            subject = self.change(s, at, f)
            if at is None:
                subject["registered"] = r.randrange(1*MIN, max(b0, 2*MIN))
            c["change"] = subject
            if "not-applied" not in c["wish"] and c["veil"] in ("lost-row", "same-station"):
                subject["shown"] = False
                subject["registered"] = max(1*MIN, b0-r.randrange(4*MIN, 15*MIN))
                if c["veil"] == "same-station":
                    other = self.change(s, None, 1.0)
                    other["registered"] = max(1*MIN+7, subject["registered"]+r.randrange(1*MIN, 3*MIN))
        if cause == "change" and not any(c["applied"] == when for c in self.changes):
            self.change(station, when, factor)
        if cause == "adjust":
            self.adjust.append(dict(station=station, at=when, factor=factor, counted=True))

        # The wished reasons.
        self.mixes = []
        downs = [[] for _ in range(5)]
        self.fail_spots = []
        for c in self.comps:
            b0, b1, a0, a1 = c["bounds"]
            for wish in c["wish"]:
                if wish == "overlap":
                    self.change(r.randrange(5), self.spot(1, None, b0, a1), r.uniform(.98, 1.03),
                                r.random() < .8)
                elif wish == "untracked" and not (cause == "adjust" and b0 < when < a1):
                    self.adjust.append(dict(station=r.randrange(5), at=self.spot(1, None, b0, a1),
                                            factor=r.uniform(.98, 1.03), counted=not self.breach))
                elif wish == "mix":
                    self.mixes.append(c["at"])
                elif wish == "meaning":
                    if self.versions:
                        raise Retry
                    self.versions.append((self.spot(1, None, b0, a1), True))
                elif wish == "down":
                    lo, hi = r.choice([(b0, b1), (a0, a1)])
                    d = r.randrange(150*SEC, 420*SEC)
                    self.fail(downs, r.randrange(5), self.spot(d+30*SEC, True, lo, hi), d)
            if "down" not in c["wish"]:
                s = r.randrange(5)
                if r.random() < .15 and "short" not in c["wish"]:
                    d = r.randrange(70*SEC, 130*SEC)
                    for lo, hi in ((b0, b1), (a0, a1)):
                        self.fail(downs, s, self.spot(d+30*SEC, True, lo, hi), d+r.randrange(8*SEC))
                else:
                    for lo, hi in ((b0, b1), (a0, a1)):
                        if r.random() < .5:
                            self.fail(downs, r.randrange(5), self.spot(60*SEC, True, lo, hi),
                                      r.randrange(12*SEC, 19*SEC))
        if not self.versions and r.random() < .3:
            self.versions.append((r.randrange(20*MIN, END-20*MIN), False))
        elif not self.versions and r.random() < .2:
            self.versions.append((self.spot(1, False, extra=self.outside), True))
        if r.random() < .5:
            self.change(r.randrange(5), None, 1.0)
        if r.random() < .3:
            try:
                self.change(r.randrange(5), self.spot(1, False, extra=self.outside), r.uniform(.98, 1.03),
                            r.random() < .75)
            except Retry:
                pass

        # Failures outside the compared intervals.
        long = kind == "failure"
        for i in range(r.randrange(3, 6)):
            d = r.randrange(45*SEC, 170*SEC)
            s = r.randrange(5)
            if long and i < 2:
                d, s = r.randrange(240*SEC, 480*SEC), y
            try:
                self.fail(downs, s, self.spot(d+20*SEC, False), d)
            except Retry:
                pass
        if card["twin"]:
            self.pair = []
            for _ in range(5):
                d = r.randrange(40*SEC, 200*SEC)
                try:
                    a = self.spot(d+20*SEC, False)
                    s = r.randrange(5)
                    if self.fail(downs, s, a, d, "pair"):
                        self.pair.append((s, a, a+d))
                except Retry:
                    pass
            if len(self.pair) < 2:
                raise Retry

        self.log = self.change_rows()
        for c in self.changes:
            if c["applied"]:
                effects[c["station"]].append((c["applied"], c["factor"]))
        for a in self.adjust:
            effects[a["station"]].append((a["at"], a["factor"]))
        if cause == "wear":
            effects[station].append((when, factor))
        self.simulate(kind, base, effects, downs, when, cause)
        for c in self.comps:
            c["reasons"] = self.judge(c, card)

    def change_rows(self):
        """Rows of the change register in true order: (time, change, event, kept)."""
        rows = []
        for c in self.changes:
            rows.append((c["registered"], c["id"], "registered", True))
            if c["applied"]:
                late = c["applied"]+self.rng.randrange(100, 2900)
                rows.append((late, c["id"], "applied", c["shown"]))
        rows.sort()
        if any(c["applied"] and c["applied"] < c["registered"]+MIN for c in self.changes):
            raise Retry
        if len({t for t, *_ in rows}) < len(rows):
            raise Retry
        for i, row in enumerate(rows):
            near = rows[max(0, i-1):i+2] if not row[3] else [row] if row[2] == "applied" else []
            if any(abs(t-x) <= 185*SEC for t, *_ in near for x in self.bounds):
                raise Retry
        return rows

    def fail(self, downs, s, a, d, kind=None):
        if any(a < y+90*SEC and x < a+d+90*SEC for x, y, _ in downs[s]):
            return False
        downs[s].append((a, a+d, kind or self.rng.choice(["fault", "fault", "maintenance"])))
        return True

    def simulate(self, kind, base, effects, downs, when, cause):
        r = self.rng
        count = 540
        clock = World(self.stops, [], [], [], [[(0, 1.0)]]*5, [[]]*5)
        noise, moves, taste = [], [], []
        spread = r.uniform(.04, .12)
        for k in range(5):
            # One stream per (car, station).
            streams = [random.Random(f"{self.key}|{n}|{k}") for n in range(count)]
            noise.append([min(1.35, max(.75, g.gauss(1, spread))) for g in streams])
            moves.append([g.randrange(2000, 6001) for g in streams])
            taste.append({m: r.uniform(.96, 1.04) for m in MODELS})
        heavy, light, plain = r.sample(MODELS, 3)
        share = {heavy: .4, light: .32, plain: .28}
        if kind == "mix":
            x, y = self.x, self.y
            taste[x] = {heavy: 1.16, light: .82, plain: .86}
            taste[y] = {heavy: .84, light: 1.2, plain: .86}
            base[x] = base[y] = 50*SEC
            share = {heavy: .68, light: .12, plain: .2}
        rates = []
        for k in range(5):
            speed, line = 1.0, [(0, 1.0)]
            for t, f in sorted(effects[k]):
                speed *= f
                line.append((clock.p(t), speed))
            rates.append(line)
        if kind == "swing":
            k = r.choice([k for k in range(1, 5) if k != self.x])
            t = r.randrange(4*MIN, 9*MIN)
            line, slow = [(0, 1.0)], True
            old = rates[k]
            while t < END:
                f = r.uniform(.7, .76) if slow else r.uniform(1.15, 1.3)
                line.append((t, f*old[bisect_right([a for a, _ in old], t)-1][1]))
                t += r.randrange(3*MIN, 5*MIN) if slow else r.randrange(5*MIN, 9*MIN)
                slow = not slow
            rates[k] = line
        repairs = [[(clock.p(a), b-a, what) for a, b, what in sorted(ds)] for ds in downs]
        pace_ = r.randrange(44*SEC, 48*SEC)
        release, t = [], 0
        for n in range(count):
            release.append(int(max(n+1, t-12*pace_)))
            t += pace_+r.randrange(-8*SEC, 8*SEC)

        def make(models):
            work = [[int(base[k]*taste[k][models[n]]*noise[k][n]) for n in range(count)]
                    for k in range(5)]
            return World(self.stops, release, work, moves, rates, repairs).run()

        mixes = [(0, share)]
        w = make(shares(random.Random(self.key+"|models"), count, mixes))
        if kind == "supply" or r.random() < .15:
            length = r.randrange(60*MIN, 100*MIN)
            a = r.randrange(20*MIN, END-30*MIN-length)
            n = bisect_left(w.arrive[0], w.p(a))
            t, n0 = w.p(a), n
            thin = r.randrange(70*SEC, 88*SEC)
            while n < count:
                t += (thin if t < a+length else 41*SEC)+r.randrange(-9*SEC, 9*SEC)
                release[n] = max(t, release[n])
                n += 1
            for n in range(1, count):
                release[n] = max(release[n], release[n-1]+1)
            self.thin = a, a+length
            w = make(shares(random.Random(self.key+"|models"), count, mixes))
        times = sorted(set(self.mixes+([when] if cause == "mix" else [])))
        for i, t in enumerate(times):
            n = bisect_left(w.leave[4], w.p(t))
            now = mixes[-1][1]
            if kind == "mix" and t == when:
                new = {heavy: .12, light: .68, plain: .2}
            else:
                # Trade the plain model with a random other one.
                other = r.choice([m for m in MODELS if m != plain])
                new = dict(now)
                shift = r.uniform(.2, .27)*(1 if now[plain] < .4 else -1)
                new[plain] += shift
                new[other] -= shift
                if min(new.values()) < .03:
                    raise Retry
            mixes.append((n, new))
            w = make(shares(random.Random(self.key+"|models"), count, mixes))
        self.models = shares(random.Random(self.key+"|models"), count, mixes)
        if self.card["twin"] == "slow":
            w = slower(w)
        self.world = w

    # The truth of the comparisons ----------------------------------------
    def judge(self, c, card):
        w, (b0, b1, a0, a1) = self.world, c["bounds"]
        found, sides = set(), ((b0, b1), (a0, a1))
        for o in self.changes:
            if o["applied"] and o is not c["change"] and b0 <= o["applied"] < a1:
                found.add("overlap")
        at = c["change"]["applied"]
        if not (at and b1 <= at < a0):
            found.add("not-applied")
        if any(b0 <= a["at"] < a1 for a in self.adjust):
            found.add("untracked")
        if any(x < y1 and y > y0 for x, y in self.stops for y0, y1 in sides):
            found.add("calendar")
        if any(real and b0 <= t < a1 for t, real in self.versions):
            found.add("meaning")
        ends = [w.real(d) for d in w.leave[4]]
        cars = [self.models[bisect_left(ends, x):bisect_left(ends, y)] for x, y in sides]
        if any(25 <= len(m) <= 35 for m in cars):
            raise Retry
        if min(map(len, cars)) < 30:
            found.add("short")
        gap = max(abs(cars[0].count(m)/max(1, len(cars[0]))-cars[1].count(m)/max(1, len(cars[1])))
                  for m in MODELS)
        if .055 < gap < .145:
            raise Retry
        if gap > .1:
            found.add("mix")
        for clock in (lambda t: t, w.p):
            gap = 0
            for k in range(5):
                sums = [sum(max(0, clock(min(y, b))-clock(max(x, a))) for a, b in w.down_real(k)
                            if a < y and b > x) for x, y in sides]
                gap = max(gap, abs(sums[0]-sums[1]))
                for a, b in w.down_real(k):
                    if any(abs(t-x) <= 185*SEC for t in (a, b) for x in c["bounds"]):
                        raise Retry
            if 19*SEC < gap < 121*SEC:
                raise Retry
            if (gap > 60*SEC) != ("down" in c["wish"]):
                raise Retry
        if gap > 60*SEC:
            found.add("down")
        if "gaps" in c["wish"]:
            found.add("gaps")   # The records are cut to match.
        if found != set(c["wish"]):
            raise Retry
        return sorted(found)


def slower(w):
    """The same arrivals and departures, with slow work where a failure
    of kind "pair" had stopped the station."""
    downs = [[d for d in ds if d[2] != "pair"] for ds in w.downs]
    new = World(w.stops, w.release, w.work, w.move, w.rates, downs)
    new.work = [[progress(new.lines[k], a, f)-1e-3 for a, f in zip(w.arrive[k], w.done[k])]
                for k in range(5)]
    new.run()
    assert (new.arrive, new.done, new.leave) == (w.arrive, w.done, w.leave)
    return new
