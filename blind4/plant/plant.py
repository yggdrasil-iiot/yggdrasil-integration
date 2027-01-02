"""Generate shifts, audit histories, certify labels and publish."""
import argparse
import math
import random
from pathlib import Path
from records import World, Run, Check, Case, TOOLS, SETS, station, render, bundle, encode
from audit import audit, certify_breach, affected, profile, distribution
from possible import labels


def jobs(rng,n,breach):
    def batches(cards):
        count=(len(cards)+11)//12
        for j in range(count):
            yield cards[j*len(cards)//count:(j+1)*len(cards)//count]
    if breach:
        decks=[]
        for tag,size in [("near",n if breach=="vanish" else (n+1)//2),
                         ("far",0 if breach=="vanish" else n//2)]:
            cards=[(tag,("pass" if (j+(tag=="far" and size%2))%2==0 else "fail")
                                  if breach=="order" else "") for j in range(size)]
            rng.shuffle(cards)
            decks.extend(batches(cards))
        rng.shuffle(decks)
        # A shuffle can itself produce the two original solid blocks.
        # Reject either monotone order when both groups can be mixed.
        if breach!="vanish" and len(decks)>=4:
            while sum(a[0][0]!=b[0][0] for a,b in zip(decks,decks[1:]))<2:
                rng.shuffle(decks)
        yield from decks
        return
    cards=[set() for _ in range(n)]
    for k in rng.sample(range(n),round(.30*n)):
        cards[k].add("gap")
    # Allocate independent challenges across the exam, with disjoint
    # positions for incompatible checks and counter interventions.
    quota=max(1,round(.04*n))
    for group in (("asset-swap","failed-between","withdrawn-check"),
                  ("part-swap","break"),("withdrawn",),("restart",),("lost-scan",),
                  ("unsynced",),("no-identity",),("no-count",),("stale-count",),
                  ("late-result",)):
        order=list(range(n))
        rng.shuffle(order)
        for j,tag in enumerate(group):
            for k in order[j*quota:(j+1)*quota]:
                cards[k].add(tag)
    count=2*math.ceil(n*.01)
    # Keep both count samples usable for the exchange population.
    for tag in ("no-count","stale-count","withdrawn"):
        for card in cards:
            conflicts={"part-swap","break"}
            if tag=="withdrawn":
                conflicts={"failed-between","withdrawn-check"}
            if tag in card and card & conflicts:
                dest=[c for c in cards if tag not in c and not c & conflicts]
                if dest:
                    rng.choice(dest).add(tag)
                    card.remove(tag)
    for tag,flag in (("asset-swap","away"),("stale-count","recent")):
        group=[c for c in cards if tag in c]
        for c in rng.sample(group,len(group)//2):
            c.add(flag)
    available=[k for k,c in enumerate(cards) if not c & {
        "unsynced","no-identity","no-count","stale-count","restart","part-swap","break"}]
    rng.shuffle(available)
    # Overlap some challenges so plain incidents remain represented.
    available.sort(key=lambda k:bool(cards[k]))
    for tag in ("same-stamp","clock-flip","split-run","late-original"):
        for j in range(min(count,len(available))):
            card=cards[available.pop()]
            card.add(tag)
            if j%2:
                card.add("reverse")
    yield from batches([("|".join(sorted(card)),"") for card in cards])


def history(rng,index,deck,breach,*,final=True):
    start=index*21600
    w=World(start,start,breach)
    # Fork without consuming a traffic draw. Freeze all names before replay.
    state=repr(rng.getstate())
    ids=random.Random("identifiers:"+state)
    receipts=random.Random("receipts:"+state)
    def token():
        return ids.randbytes(12).hex()
    w.shift="shift-"+token()
    w.assets={t:token() for t in TOOLS}
    alternate={t:token() for t in TOOLS}
    cursor=start+185
    draw=rng.randint
    for j,(card,side) in enumerate(deck):
        tags=set(card.split("|"))
        t=rng.choice(TOOLS)
        s=station(t)
        def visit(a,d=None):
            b=a+(d or draw(20,70))
            rng.getrandbits(52)  # Preserve the seeded traffic schedule.
            u=token()
            for st in ("S1","S2"):
                x=a+72*(int(st[1])-int(s[1]))
                w.visits.append((st,x,x+b-a,u))
                for other in TOOLS:
                    if station(other)==st and other!=t and rng.random()<.55:
                        y=x+draw(2,b-a-6)
                        w.runs.append(Run(other,y,y+4,((y+1,u,True,2),)))
            return a,b,u

        def check(a,ok,asset=None,withdrawn=False,duration=None,tool=t):
            b=a+(duration or draw(10,60))
            cid=token()
            delay=draw(8 if breach else 0,60) or .001
            read=a-delay if ok else b+delay
            c=Check(cid,tool,asset or w.assets[tool],"passed" if ok else "failed",a,b,
                    a+draw(-30,30),b+draw(-30,30),read,read,withdrawn)
            w.checks.append(c)
            n=draw(1,3)
            slack=b-a-(4*n-2)
            for k,offset in enumerate(sorted(draw(0,slack) for _ in range(n))):
                x=a+4*k+offset
                w.runs.append(Run(tool,x,x+2,jig=cid))
            return c

        def work(v):
            a,b,u=v
            count=draw(1,2) if rng.random()<.75 else 0
            idle=rng.random()<.10
            loss=rng.random()<.10 if count else False
            sizes=[draw(1,4) for _ in range(count)]
            if idle:
                sizes.insert(draw(0,count),0)
            # Up to two six-second runs and one two-second idle fit
            # even the shortest stay, including the two stops.
            lengths=[min(6,max(2,2*n-1)) for n in sizes]
            slack=b-a-sum(lengths)-2*max(0,len(sizes)-1)
            offsets=sorted(draw(0,slack) for _ in sizes)
            x=a
            if slack and any(r.tool==t and r.b==a-1 for r in w.runs):
                offsets=[max(1,o) for o in offsets]
            for n,length,offset in zip(sizes,lengths,offsets):
                y=x+offset
                partial=loss and n>1 and rng.random()<.55
                bolts=tuple((y+(1.5 if n==4 else 2)*k,u,not loss or (partial and k>0),2) for k in range(n))
                w.runs.append(Run(t,y,y+length,bolts))
                x+=length+2

        first=check(cursor,True)
        before=[visit(first.b+5)]
        before.append(visit(before[-1][1]+draw(1,15)))
        p=check(before[-1][1]+draw(2,6),True,duration=draw(10,44) if side=="pass" and card=="near" else None)
        if breach:
            # A long lookback across two short visits can include a
            # prior jig start too close to the count to certify.
            p.read=p.sample=max(p.read,first.b)
        z=p.a
        target=""
        if not breach and (rng.random()<.36 or tags & {"late-result","stale-count"}):
            x=before[-1][1]-draw(2,5)
            if rng.random()<.5:
                w.runs.append(Run(t,x-11,x-8))
            w.runs.append(Run(t,x,x+2,((x+1,before[-1][2],True,2),)))
        if not breach and rng.random()<.6:
            x=before[0][0]+draw(2,before[0][1]-before[0][0]-5)
            w.runs.append(Run(t,x,x+3,((x+1,before[0][2],True,2),)))
        a=p.b+draw(2,12)
        if "asset-swap" in tags:
            other=next(u for u in TOOLS if station(u)==s and u!=t)
            inner=(check(a,True,p.asset,tool=other) if "away" in tags
                   else check(a,True,alternate[t]))
            a=inner.b+draw(2,10)
        if breach:
            a=p.b+54+draw(8,15) if side=="pass" else p.b+80
        cars=[]
        total=draw(2,12)
        slot=rng.randrange(total) if breach and not side else -1
        fail_duration=draw(10,44 if card=="near" else 60) if side=="fail" else None
        extra=bool(side and total>=3 and (card=="far" or (fail_duration or p.b-p.a)<=23)
                   and rng.randrange(2))
        for k in range(total-bool(side)-extra):
            if k==slot:
                v=visit(a,draw(28,55))
                target=v[2]
                x=draw(a+5,v[1]-8)
                w.runs.append(Run(t,x,x+4,((x+1,target,False,2),),vanished=breach=="vanish"))
                if breach!="vanish":
                    w.gaps.append((t,a-2,v[1]+2))
                    far=card=="far"
                    if far:
                        w.runs.append(Run(t,a-11,a-7))
                    if breach=="reset":
                        w.changes.append((x+5,t,"",-1-int(far),False))
                    else:
                        w.changes.extend([((a-13 if far else a),t,"temp"+str(z),30,False),(x+5,t,t+"-0",0,False)])
            else:
                v=visit(a)
                cars.append(v)
                work(v)
            a=v[1]+(15 if k+1==slot else draw(5 if breach else 1,15))
        if "lost-scan" in tags:
            k=draw(0,len(cars)-2)
            b=cars[k][1]
            w.missing.add((s,b))
            if cars[k+1][0]-b>=7:
                w.runs.append(Run(t,b+2,b+4))
        if tags & {"failed-between","withdrawn-check"}:
            # A check may overlap a stay, but never the tool's work.
            duration=draw(10,60)
            runs=[r for r in w.runs if r.tool==t and r.a>=p.b]
            slots=[b+2 for _,b,_ in cars if all(r.b<=b or r.a>=b+duration+4 for r in runs)]
            worked=[x for x in slots if any(r.bolts and r.b<x for r in runs)]
            choices=worked or slots
            if len(choices)==1:
                # Fit a shorter check before the next job if possible.
                options=[]
                for _,b,_ in cars[:-1]:
                    if worked and not any(r.bolts and r.b<=b for r in runs):
                        continue
                    room=min((r.a-b-4 for r in runs if r.b>b),default=60)
                    if room>=10:
                        options.append((b+2,room))
                if options:
                    x,room=rng.choice(options)
                    duration=draw(10,min(60,room))
                else:
                    x=choices[0]
            else:
                x=rng.choice(choices[:-1])
            inner=check(x,"withdrawn-check" in tags,withdrawn="withdrawn-check" in tags,duration=duration)
            a=max(a,inner.b+2)
        f=check(max(a,p.b+122,cars[-1][1]+2) if not breach else (a+54 if side=="fail" else a+80),
                False,duration=fail_duration)
        if side:
            passing=side=="pass"
            c=p if passing else f
            sign=1 if passing else -1
            anchor=c.b if passing else c.a
            a=anchor+(2 if passing else -54)
            offset=21 if extra else 0
            if extra:
                cars.append(visit(a if passing else a+32,20))
            target=visit(a+(offset if passing else 0),52-offset)[2]
            anchor+=sign*offset
            x=anchor+(6 if passing else -10)
            w.gaps.append((t,a,a+52))
            w.runs.append(Run(t,x,x+4,((x+1,target,False,2),)))
            y=anchor+(21 if passing else -22)
            w.runs.append(Run(t,y,y+3))
            c.read=c.sample=anchor+15*sign
            shift=sign*(30 if card=="near" else -25)
            c.start,c.end=c.a+shift,c.b+shift
        if "gap" in tags:
            length=draw(20,120)
            l=draw(p.b+1,f.a-length)
            w.gaps.append((t,l,l+length))
        if "part-swap" in tags or "break" in tags:
            swap="part-swap" in tags
            w.changes.append((cars[0][0]-1,t,"new"+str(z) if swap else "",draw(1,3),not swap))
        p.identity="no-identity" not in tags
        if "no-count" in tags:
            p.quality=""
        if "restart" in tags:
            w.splits[t].append(rng.choice(cars)[0])
        if "unsynced" in tags:
            w.drift.append(("plc-"+s.lower(),int(p.read)-5,int(p.read)+95))
        plc="plc-"+s.lower()
        reverse="reverse" in tags
        if "clock-flip" in tags:
            x=int(p.read)-draw(2,6)
            w.drift.append((plc,x,x+15))
            w.overrides[plc,x]=draw(18,30) if reverse else draw(-30,12)
        if "split-run" in tags:
            x=next(r.a for r in w.runs if r.jig==p.id)
            w.splits[t].extend([x-1,x+1])
            w.drift.append((plc,x-2,x+98))
            # Both starts lie within the wide-error window.
            w.overrides[plc,x-1]=draw(4,28)
            w.overrides[plc,x+1]=draw(-28,0)
        if "late-original" in tags:
            w.corrections[s,rng.choice(cars)[0]]=1+int(reverse)
        if "same-stamp" in tags:
            # A short delay leaves room for a pre-jig sample to
            # share the read stamp. Keep the original uniform delay.
            last_jig=max(r.a for r in w.runs if r.jig==f.id)
            if f.read-f.b<=30 and f.read-last_jig+1<=60:
                f.sample=last_jig-1
                w.drift.append((plc,f.a-25,int(f.read)+80))
                stamp=draw(math.ceil(f.read)-30,f.sample+30)
                w.overrides[plc,f.sample]=stamp-f.sample
                w.overrides[plc,f.read]=stamp-f.read
            else:
                p.sample=p.read-2
                w.changes.append((int(p.read)-1,t,"same"+str(z),draw(-6,6),False))
                w.overrides[plc,p.sample]=1
                w.overrides[plc,p.read]=-1
        if "stale-count" in tags:
            work_times=[x for r in w.runs if r.tool==t for x,*_ in r.bolts if p.b<x<f.a]
            f.sample=(draw(p.b+1,math.ceil(max(work_times))-1)
                      if "recent" in tags and work_times else before[-1][0])
        if "late-result" in tags:
            r=next(r for r in w.runs if r.tool==t and r.bolts and r.bolts[0][1]==before[-1][2])
            x,u,_,_=r.bolts[0]
            r.bolts=((x,u,True,f.b-x+10),)
        recovery=check((max(f.b,int(f.read)+3) if breach else f.b)+draw(3,10),True)
        after=[visit(recovery.b+draw(3,15))]
        after.append(visit(after[-1][1]+draw(1,15)))
        if not breach:
            for l,h,u in after:
                if rng.random()<.55:
                    x=draw(l,h-4)
                    if any(r.tool==t and r.b==x-1 for r in w.runs):
                        x+=1
                    w.runs.append(Run(t,x,x+4,((x+1,u,True,2),)))
        cursor=after[-1][1]+155
        scope=[v[2] for v in before+cars+after]+([target] if target else [])
        rng.shuffle(scope)
        i=Case(token(),t,z,p.id,f.id,scope,card,"withdrawn" in tags,target,side)
        w.cases.append(i)
        if not breach:
            i.tags="revision" if "failed-between" in tags or i.withdrawn else ""
    w.end=max(cursor+160,start+7200)
    w.checks.sort(key=lambda c:c.a)
    w.runs.sort(key=lambda r:r.a)
    w.final=final
    instrument(w,rng,token)
    for t in TOOLS:
        for x in w.edges(t)[1:]:
            w.delays["end",t,x]=receipts.randint(0,5)
        w.parts[t+"-0"]=(token(),token())
    for x,t,part,_,report in w.changes:
        if part and part not in w.parts:
            w.parts[part]=(token(),token())
        if report:
            w.reports[t,x]=(token(),x-receipts.randint(0,10),x+receipts.randint(0,10),
                            x+receipts.randint(11,120))
    for st,a,b,u in w.visits:
        for x in (a,b):
            if (st,x) in w.missing:
                continue
            w.events[st,x,0]=token()
            lag=0
            for depth in range(1,w.corrections.get((st,x),0)+1):
                lag+=receipts.randint(1,30)
                w.events[st,x,depth]=(token(),token(),lag)
    # Random linear extension of both tool and asset orders.
    pending=w.checks.copy()
    while pending:
        seen=set()
        ready=[]
        for c in pending:
            if c.tool not in seen and c.asset not in seen:
                ready.append(c)
            seen.update((c.tool,c.asset))
        c=ids.choice(ready)
        pending.remove(c)
        w.numbers[c.id]=len(w.numbers)+1
        if c.withdrawn:
            w.delays["withdraw",c.id]=w.delays[c.id]+receipts.randint(1,60)
    for i in w.cases:
        first=w.delays[i.fail]+receipts.randint(1,60)
        w.delays[i.id]=(first,first+receipts.randint(1,60))
    return w


def instrument(w,rng,token):
    # Separate random tapes make replay (including alternative histories)
    # independent of which samples, scans and results survive.
    n=w.end-w.start+1
    for clock in ("mes","plc-s1","plc-s2","tool-s1","tool-s2"):
        w.initial[clock]=w.start+rng.randint(3,10)
        errors=rng.choices((-1,0,1),k=n)
        for c,a,b in w.drift:
            if c==clock:
                errors[a-w.start:b-w.start]=rng.choices(range(-30,31),k=b-a)
        w.errors[clock]=errors
    for t in TOOLS:
        w.first[t]=w.start+rng.randint(12,21)
        w.last[t]=w.end-rng.randint(8,22)
        # Keep the original scheduling draws independent of the name tape.
        size=len(w.splits[t])+1
        rng.sample(range(size),size)
        w.names[t]=[token() for _ in range(size)]
        for key in (t,"session"+t):
            w.delays[key]=rng.choices(range(6),k=n)
    for s in ("S1","S2"):
        w.delays[s]=rng.choices(range(121),k=n)
    for c in w.checks:
        w.delays[c.id]=math.ceil(max(c.b,c.read))+rng.randint(45 if w.breach else 0,120)
    def result_delay(d):
        if d!=2:  # A scheduled late result has a minimum delay.
            return d+rng.randint(0,90)
        return rng.randint(1,120 if rng.random()<.04 else 8)
    for r in w.runs:
        r.bolts=tuple((x,u,rec,result_delay(d)) for x,u,rec,d in r.bolts)
    if not w.breach:
        for i in w.cases:
            i.tags="|".join(sorted(profile(w,i,"revision" in i.tags)))

def schedule(seed,n,breach=""):
    if n<1:
        raise ValueError("positive incident count required")
    rng=random.Random(f"{seed}:{breach}" if breach else seed)
    decks=list(jobs(rng,n,breach))
    worlds=[history(rng,index,deck,breach,final=index==len(decks)-1)
            for index,deck in enumerate(decks)]
    if not breach:
        # A change is an additive adjustment to the running total.
        # Stratify both populations, including incidental same-stamp swaps.
        for swap in (True,False):
            changes=[(w,k) for w in worlds for k,(_,_,part,_,_) in enumerate(w.changes)
                     if bool(part)==swap]
            rng.shuffle(changes)
            close=round(len(changes)/3)
            down=set(rng.sample(range(close,len(changes)),len(changes)//2))
            for j,(w,k) in enumerate(changes):
                x,t,part,_,report=w.changes[k]
                magnitude=rng.randint(1,3) if j<close else rng.randint(40,80)
                sign=-1 if j in down else 1
                w.changes[k]=(x,t,part,sign*magnitude,report)
        # If every passing car was skipped, an old failure sample
        # cannot move forward. Transfer that draw to another stale case.
        stale=[(w,i) for w in worlds for i in w.cases if "stale-count" in i.tags]
        needed=len(stale)//2
        candidates=[]
        for w,i in stale:
            p,f=(next(c for c in w.checks if c.id==k) for k in (i.good,i.fail))
            if p.b<f.sample<f.a:
                needed-=1
            else:
                times=[x for r in w.runs if r.tool==i.tool for x,*_ in r.bolts if p.b<x<f.a]
                if times:
                    candidates.append((p,f,max(times)))
        for p,f,last in rng.sample(candidates,min(len(candidates),max(0,needed))):
            f.sample=rng.randint(p.b+1,math.ceil(last)-1)
        # Before adding edge cases, leave enough plain neighbors.
        # Only optional work on the two cars outside each end of the
        # question can be omitted. Keep all passing traffic and timing.
        plain=math.ceil(.03*n)-sum(i.tags=="plain" for w in worlds for i in w.cases)
        for w in worlds:
            for i in w.cases:
                if plain<=0 or not set(i.tags.split("|"))<={"between","edge","late-result"}:
                    continue
                p,f=(next(c for c in w.checks if c.id==key) for key in (i.good,i.fail))
                outside=[r for r in w.runs if r.tool==i.tool and r.bolts
                         and r.bolts[0][1] in i.scope and (r.b<=p.a or r.a>f.b)]
                if not outside:
                    continue
                original=w.runs
                w.runs=[r for r in original if r not in outside]
                if profile(w,i,False)=={"plain"}:
                    i.tags="plain"
                    plain-=1
                else:
                    w.runs=original
        # Edge quota uses the neighboring car before the pass only.
        edges=math.ceil(.03*n)-sum("edge" in i.tags for w in worlds for i in w.cases)
        for w in worlds:
            for i in w.cases:
                if edges<=0 or "edge" in i.tags or i.tags=="plain":
                    continue
                p=next(c for c in w.checks if c.id==i.good)
                b,u=max((b,u) for st,a,b,u in w.visits if st==station(i.tool) and b<p.a)
                if p.a-b>2 or any(r.tool==i.tool and b-5<r.b<=b for r in w.runs):
                    continue
                w.runs.append(Run(i.tool,b-2,b,((b-1,u,True,rng.randint(1,120)),)))
                i.tags="|".join(sorted(profile(w,i,"revision" in i.tags)))
                edges-=1
            w.runs.sort(key=lambda r:r.a)
        # Top up only the rare loss difficulty. No gap, skip, run,
        # counter or visit is changed by this intervention.
        short=math.ceil(.03*n)-sum("gap-work" in i.tags for w in worlds for i in w.cases)
        for w in worlds:
            for i in w.cases:
                if short<=0 or "gap" not in i.tags or "gap-work" in i.tags:
                    continue
                f=next(c for c in w.checks if c.id==i.fail)
                l,h=next((l,h) for t,l,h in w.gaps if t==i.tool and i.base<l<f.a)
                options=[(r,k) for r in w.runs if r.tool==i.tool
                         for k,(x,_,rec,_) in enumerate(r.bolts) if l<=x<h and rec]
                if options:
                    r,k=rng.choice(options)
                    x,u,_,d=r.bolts[k]
                    r.bolts=r.bolts[:k]+((x,u,False,d),)+r.bolts[k+1:]
                    i.tags="|".join(sorted(profile(w,i,"revision" in i.tags)))
                    short-=1
    return worlds


def generate(seed,n,out,breach=""):
    worlds=schedule(seed,n,breach)
    truth=[]
    if not breach:
        print(distribution(worlds),flush=True)
    for w in worlds:
        shift=w.shift
        files=render(w)
        public={name:bundle(files,name) for name in SETS}
        audit(w,public)
        witness=certify_breach(w,public) if breach else w
        proofs=labels(w,public,witness)
        for i in w.cases:
            for u in i.scope:
                actual="affected" if affected(w,i,u) else "not-affected"
                truth.append((shift,i.id,u,actual,*proofs[i.id,u],i.tags))
        for name,group in public.items():
            folder=out/"public"/name/shift
            folder.mkdir(parents=True,exist_ok=True)
            for k,buf in group.items():
                (folder/(k+".csv")).write_bytes(buf)
    if not breach and n>=100:
        for j,name in enumerate(SETS,4):
            if sum(row[j]=="unproven" for row in truth)*5>=len(truth):
                raise ValueError(("unproven",name))
    (out/"sealed").mkdir(parents=True,exist_ok=True)
    (out/"sealed"/"truth.csv").write_bytes(encode("truth",truth))
    return truth


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--seed",required=True)
    parser.add_argument("--incidents",type=int,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--breach",choices=["vanish","reset","order","swap-back"],default="")
    args=parser.parse_args()
    generate(args.seed,args.incidents,args.out,args.breach)
