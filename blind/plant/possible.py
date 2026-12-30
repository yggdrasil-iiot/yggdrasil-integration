"""One-sided exclusion proofs and constructive two-sided certificates."""
import csv
from collections import defaultdict
from bisect import bisect_left, bisect_right
from records import ms, read, commands


def latest(path):
    final = {}
    for r in read(path, "incidents"):
        key = r["incidentId"]
        if key not in final or int(r["revision"]) > int(final[key]["revision"]):
            final[key] = r
    return final


def surviving(rows):
    events = {r["eventId"]: r for r in rows}
    replaced = {r["replaces"] for r in events.values()}
    return [r for k, r in events.items() if k not in replaced and r["step"] != "cancel"]


def scan_tracks(path, error):
    events = {r["eventId"]:r for r in read(path,"occupancy")}
    replaced = {r["replaces"] for r in events.values()}
    final = {(r["station"],int(r["scanNumber"])):r
             for eid,r in events.items() if eid not in replaced}
    tracks = {}
    for r in read(path,"scan-totals"):
        s = r["station"]
        track = tracks[s] = []
        for n in range(1,int(r["last"])+1):
            row = final.get((s,n))
            if not row:
                track.append(None)
            elif row["step"]!="cancel":
                track.append((*bounds(row["scannedAt"],error,row["receivedAt"]),
                              row["step"],row["unit"],n))
    return tracks


def occupants(track, low, high):
    # Bound the whole interval by observed edges. A hole in that slice
    # may hide any unit. A departure before the slice leaves an empty bay.
    left = max((j for j,r in enumerate(track) if r and r[1]<low),default=-1)
    right = next((j for j,r in enumerate(track) if r and r[0]>high),len(track))
    if left<0 or right>=len(track) or None in track[left:right+1]:
        return None
    return {r[3] for r in track[left:right] if r[2]=="arrive"}


def bounds(t, error, receipt=None):
    a = ms(t)
    return a-error, min(a+error, ms(receipt)) if receipt else a+error


class Evidence:
    def __init__(self, path):
        self.error = defaultdict(lambda: 30000)
        for r in read(path, "clock"):
            c = r["clock"]
            self.error[c] = max(self.error.get(c, 0), 1000 if r["status"]=="synced" else 30000)
        eq = {r["tool"]: r for r in read(path, "equipment")}
        self.tracks = scan_tracks(path,self.error["mes"])
        self.stations = {t:r["station"] for t,r in eq.items()}
        self.results = defaultdict(list)
        for r in read(path, "tightenings"):
            t = r["tool"]
            lo, hi = bounds(r["startedAt"], self.error[eq[t]["resultClock"]], r["receivedAt"])
            self.results[t].append((lo, hi, r["program"], r["session"], int(r["sequence"])))
        self.orders = defaultdict(dict)
        uncertain = []
        transitions = [r for r in read(path,"clock") if r["clock"]=="gateway"]
        for j,r in enumerate(transitions):
            if r["status"]=="unsynced":
                end = ms(transitions[j+1]["at"])+30000 if j+1<len(transitions) else 10**18
                uncertain.append((ms(r["at"])-30000,end))
        for r in commands(path):
            stamp = ms(r["at"])
            error = 30000 if any(a-30000<=stamp<=b+30000 for a,b in uncertain) else 1000
            self.orders[r["tool"], r["changeId"]][r["event"]] = bounds(
                r["at"], error, r["receivedAt"])
        self.samples = defaultdict(list)
        self.polls = defaultdict(dict)
        with (path/"signals.csv").open(encoding="utf8", newline="") as f:
            reader = csv.reader(f)
            next(reader)
            groups = {}
            for t, signal, value, src, recv, quality, sid, n in reader:
                key = (t,sid,int(n))
                if signal=="Running":
                    self.polls[t][sid,key[2]] = (ms(recv),quality)
                if quality != "good" or signal == "Torque":
                    continue
                if key not in groups:
                    lo, hi = bounds(src, self.error[eq[t]["signalClock"]], recv)
                    groups[key] = (lo, hi, sid, int(n), {})
                groups[key][-1][signal] = value
            for (t, _, _), sample in groups.items():
                self.samples[t].append(sample)
        self.times = {}
        for t, rows in self.samples.items():
            rows.sort()
            self.times[t] = [r[0] for r in rows]

    def classify(self, i, unit):
        if i["status"] == "withdrawn":
            return "not-affected", "highest revision withdrawn"
        tool, p = i["tool"], i["program"]
        err = self.error["qms"]
        check = i["kind"] == "tool-check"
        change = i["changeId"]
        if check:
            left, right = bounds(i["suspectFrom"], err), bounds(i["suspectTo"], err)
        elif change:
            order = self.orders[tool, change]
            if "applied" not in order:
                return "unproven", "no confirmation bound"
            a, b = order["applied"]
            left = right = (max(a-3000, order.get("approved", (a-3000,))[0]), b)
        else:
            left = right = bounds(i["noticedAt"], err)
        times = self.times.get(tool, [])
        rows = self.samples[tool][bisect_left(times, left[0]-120000):
                                  bisect_right(times, right[1]+120000)]
        if check:
            low, high = left[0], right[1]
        else:
            # Different program samples on either side bound the entire epoch.
            other = [(a,b) for a,b,_,_,v in rows if v.get("Program") not in (None,p)]
            low = max((a for a,b in other if b < left[0]), default=-10**18)
            if change:
                low = left[0]
            high = min((b for a,b in other if a > right[1]), default=10**18)
            # A later counter increment ends even a same-program selection.
            seen = {}
            for a,b,s,n,v in rows:
                if a <= right[1] or "SelectionCount" not in v:
                    continue
                count = int(v["SelectionCount"])
                if s in seen and seen[s][0] < n and seen[s][1] < count:
                    high = min(high,b)
                seen.setdefault(s,(n,count))
        track = self.tracks[self.stations[tool]]
        candidates = occupants(track,low,high)
        if candidates is not None and unit not in candidates:
            return "not-affected", f"numbered scans exclude unit throughout {low}..{high}"
        results = self.results[tool]
        prior = {(s,n+1) for _,b,_,s,n in results if b < low}
        for a, _, _, s, n in results:
            if a > high and (s,n) in prior:
                return "not-affected", f"empty start interval between {s}/{n-1} and {s}/{n}"
        if idle(rows, low, high):
            return "not-affected", "continuous stopped samples cover outer bounds"
        for a,b,program,s,n in results:
            if b < low or a > high:
                continue
            if check:
                hit = left[1] <= a and b <= right[0]
            else:
                hit = program == p and plateau(rows, left, a, b, bool(change))
            if hit and occupants(track,a,b)=={unit}:
                return "affected", f"{tool}/{s}/{n} inside epoch and continuous numbered visit"
        # If two recorded starts fence the window, enumerate every intervening
        # sequence number. Missing or ambiguous starts defeat this proof.
        by_session = defaultdict(dict)
        for a,b,program,s,n in results:
            by_session[s][n] = a,b,program
        for s,seq in by_session.items():
            first = max((n for n,(_,b,_) in seq.items() if b<low),default=None)
            last = min((n for n,(a,_,_) in seq.items() if a>high),default=None)
            if first is None or last is None or first>=last:
                continue
            for n in range(first+1,last):
                if n not in seq:
                    break
                a,b,program = seq[n]
                if not check and p!=program:
                    continue
                cars = occupants(track,max(a,low),min(b,high))
                if cars is None or unit in cars:
                    break
            else:
                return "not-affected", f"{tool}/{s}/{first}..{last} complete, no eligible start for unit"
        return "unproven", "no exclusion or paired witness"


def idle(rows, low, high):
    last = {}
    for a,b,s,n,v in sorted(rows, key=lambda r: (r[2],r[3])):
        if v.get("Running") != "0":
            continue
        if b <= low or last.get(s) == n-1:
            last[s] = n
            if a >= high:
                return True
    return False


def plateau(rows, anchor, a, b, command):
    # Enclose both instants with two reads in one session. For a named
    # change the sole increment is consumed by its mandatory application.
    if command and a <= anchor[1]:
        return False
    before = {}
    for lo,hi,s,n,v in rows:
        if "SelectionCount" not in v:
            continue
        count = int(v["SelectionCount"])
        if hi < min(anchor[0], a):
            before[s,count] = n
        if lo > max(anchor[1], b) and before.get((s,count-int(command)), n) < n:
            return True
    return False


def solve(path):
    evidence = Evidence(path)
    reports = latest(path)
    labels = {(r["incidentId"],r["unit"]): evidence.classify(reports[r["incidentId"]],r["unit"])
              for r in read(path,"scope")}
    if any(v[0]=="unproven" for v in labels.values()):
        from witness import certificates
        seen = {}
        for offset, outcomes in certificates(path,evidence):
            for key,hit in outcomes.items():
                if labels[key][0]!="unproven":
                    continue
                if key in seen and seen[key]!=hit:
                    labels[key] = "either", "verified full replays at QMS -1000 and +1000 ms"
                seen[key] = hit
    return labels
