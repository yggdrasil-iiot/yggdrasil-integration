"""Conservative public-only certificates. Leave undecided pairs unproven."""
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
        with (path/"signals.csv").open(encoding="utf8", newline="") as f:
            reader = csv.reader(f)
            next(reader)
            groups = {}
            for t, signal, value, src, recv, quality, sid, n in reader:
                key = (t,sid,int(n))
                if quality != "good":
                    continue
                if key not in groups:
                    lo, hi = bounds(src, self.error[eq[t]["signalClock"]], recv)
                    groups[key] = (lo, hi, sid, int(n), {})
                groups[key][-1][signal] = value
            for (t, _, _), sample in groups.items():
                self.samples[t].append(sample)
        self.ptr = {r["incidentId"]:r for r in read(path,"pointers")} if (path/"pointers.csv").exists() else {}
        if (path/"pulls.csv").exists():
            for r in read(path,"pulls"):
                key = r["tool"],r["session"],int(r["sequence"])
                if key in groups and r["quality"]=="good":
                    groups[key][-1]["pull"] = int(r["count"])
        self.times = {}
        for t, rows in self.samples.items():
            rows.sort()
            self.times[t] = [r[0] for r in rows]

    def classify(self, i, unit):
        if i["status"] == "withdrawn":
            return "not-affected", "highest revision withdrawn"
        tool, p = i["tool"], i["program"]
        err = 30000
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
            low, high = left[0]+1, right[1]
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
        ptr = self.ptr.get(i["incidentId"])
        if ptr and not check:
            count = int(ptr["selectionCount"])
            for a,b,s,n,v in rows:
                if s==ptr["session"] and "SelectionCount" in v:
                    k = int(v["SelectionCount"])
                    if k<count:
                        low = max(low,a)
                    if k>count:
                        high = min(high,b)
        if check and ptr:
            # In one session the pull difference counts even unnumbered work.
            if (ptr["fromSession"]==ptr["toSession"] and ptr["fromPulls"]
                    and ptr["fromPulls"]==ptr["toPulls"]
                    and ptr["fromSequence"]==ptr["toSequence"]):
                return "not-affected","no starts between check snapshots"
            for a,b,_,sid,n in self.results[tool]:
                if sid==ptr["fromSession"] and n<=int(ptr["fromSequence"]):
                    low = max(low,a+1)
                if sid==ptr["toSession"] and n>int(ptr["toSequence"]):
                    high = min(high,b)
        if not check and not change and not ptr:
            # Bound the selection at discovery by counts bracketing its
            # entire uncertainty interval. A different value rules out
            # that particular count, including between samples.
            counts = [(a,b,s,int(v["SelectionCount"]),v.get("Program"))
                      for a,b,s,n,v in rows if "SelectionCount" in v]
            before = [r for r in counts if r[1]<left[0]]
            after = [r for r in counts if r[0]>right[1]]
            if before and after and before[-1][2]==after[0][2]:
                sid = before[-1][2]
                invalid = {k for a,b,s,k,q in counts if s==sid and q and q!=p}
                options = set(range(before[-1][3],after[0][3]+1))-invalid
                if options:
                    for a,b,s,k,q in counts:
                        if s==sid and k<min(options):
                            low = max(low,a)
                        if s==sid and k>max(options):
                            high = min(high,b)
                    if len(options)==1:
                        ptr = dict(session=sid,selectionCount=str(min(options)))
        if low>high:
            return "unproven","inconsistent bounds"
        track = self.tracks[self.stations[tool]]
        candidates = occupants(track,low,high)
        if candidates is not None and unit not in candidates:
            return "not-affected", f"numbered scans exclude unit throughout {low}..{high}"
        # Between consecutive stopped polls no two-second run fits.
        # Subtract only the guaranteed interior of each stopped stretch.
        gaps = []
        for sid in {r[2] for r in rows}:
            first = last = None
            for a,b,s,n,v in sorted(rows,key=lambda r:r[3]):
                if s!=sid or v.get("Running")!="0":
                    continue
                if last is None or n!=last+1:
                    first = b
                elif first<a:
                    gaps.append((first,a))
                last = n
        cursor = low
        windows = []
        for a,b in sorted(gaps):
            if cursor<a:
                windows.append((cursor,min(a,high)))
            cursor = max(cursor,b)
            if cursor>high:
                break
        if cursor<=high:
            windows.append((cursor,high))
        if all((cars:=occupants(track,a,b)) is not None and unit not in cars
               for a,b in windows if a<=b):
            return "not-affected","no possible run during visit"
        results = self.results[tool]
        # Every possible start inside the window is between two of
        # these readings. Skip intervals with no increment.
        readings = [(a,b,s,v["pull"]) for a,b,s,n,v in sorted(rows,key=lambda r:(r[2],r[3])) if "pull" in v]
        if readings and readings[0][1]<low and readings[-1][0]>high and readings[0][2]==readings[-1][2]:
            for (a,_,_,k),(_,b,_,m) in zip(readings,readings[1:]):
                if m==k or b<low or a>high:
                    continue
                cars = occupants(track,max(a,low),min(b,high))
                if cars is None or unit in cars:
                    break
            else:
                return "not-affected","no pull can belong to this unit"
        counts = set()
        for a,b,s,n,v in rows:
            if "pull" in v:
                key = s,v["pull"]
                if b<low:
                    counts.add(key)
                if a>high and key in counts:
                    return "not-affected","constant pull count"
        if idle(rows, low, high):
            return "not-affected", "continuous stopped samples cover outer bounds"
        for a,b,program,s,n in results:
            if b < low or a > high:
                continue
            if check:
                hit = left[1] < a and b <= right[0]
                if ptr and s==ptr["fromSession"]==ptr["toSession"]:
                    hit |= int(ptr["fromSequence"])<n<=int(ptr["toSequence"])
            else:
                hit = program == p and plateau(rows, left, a, b, bool(change))
            if ptr and not check and program==p and s==ptr["session"]:
                epoch = [r for r in rows if r[2]==s and r[4].get("SelectionCount")==ptr["selectionCount"]]
                hit |= any(r[1]<a for r in epoch) and any(r[0]>b for r in epoch)
            if hit and occupants(track,a,b)=={unit}:
                return "affected", f"{tool}/{s}/{n} inside epoch and continuous numbered visit"
        if check and ptr and ptr["fromPulls"] and ptr["fromSession"]==ptr["toSession"]:
            # Eligible pull indices are first+1 through last.
            first,last = int(ptr["fromPulls"]),int(ptr["toPulls"])
            for a,b,s,n,v in rows:
                if s!=ptr["fromSession"] or "pull" not in v:
                    continue
                if v["pull"]<=first:
                    low = max(low,a+1)
                if v["pull"]>last:
                    high = min(high,b)
            cars = occupants(track,low,high) if low<=high else None
            if cars is not None and unit not in cars:
                return "not-affected","pull range excludes visit"
        # A rising pull counter proves at least one start in this interval.
        previous = {}
        for a,b,s,n,v in rows:
            if "pull" not in v:
                continue
            if s in previous:
                lo,k = previous[s]
                # A rise after the earlier poll excludes the poll instant.
                inside = check and left[1]<=lo and b<=right[0]
                if check and ptr and ptr["fromPulls"] and s==ptr["fromSession"]==ptr["toSession"]:
                    inside |= int(ptr["fromPulls"])<=k and v["pull"]<=int(ptr["toPulls"])
                if not check and k<v["pull"]:
                    inside = plateau(rows,left,lo,b,bool(change))
                    if ptr and s==ptr["session"]:
                        epoch = [r for r in rows if r[2]==s and r[4].get("SelectionCount")==ptr["selectionCount"]]
                        inside |= any(r[1]<lo for r in epoch) and any(r[0]>b for r in epoch)
                if k<v["pull"] and inside and occupants(track,lo,b)=={unit}:
                    return "affected","pull increase inside check"
            previous[s] = a,v["pull"]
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
    return labels
