"""Counterfactual future deployments for opening trios only. No battle simulation."""
from concurrent.futures import CancelledError
from math import isfinite
from random import Random
from time import monotonic

from . import unit_preload, journey_training, relics, journey_policy, alpha, abilities


def snapshot(flow, options, state, encounters, boss_bonus):
    if (state.get("partial_inputs") or state.get("l1_unavailable") or len(state["options"]) < 2
            or len(state["encounters"]) != 2 or not all(options) or len(set(options)) != len(options)):
        return None
    catalog = relics.catalog()
    expected = catalog["guilds"].get(getattr(flow,"guild_name",None), ())
    known = {str(v) for v in state["relics"]}
    # Extra starter/random relic, non-boss revival and altered starting income
    # require different state transitions. The original opening path owns these.
    if (set(expected) | known) & {"40005","50005","50002","40009"}:
        return dict(skip="special_rules")
    if not known or (expected and not known.issubset(set(expected))):
        return dict(skip="uncertain_start")
    policy = flow.combined_policy
    # Deterministic hypothetical draws, separate from any saved or future route.
    live = unit_preload.releases()
    visible = {str(unit_preload.resolve(flow.advisor.inputs, name, live)) for name in options}
    if len(visible) != len(options):
        return None
    book = flow.chars
    catalog = (book.owned() | set(book.attrs)) - book.mark_excluded - set(options)
    labels, _ = policy.reward_labels(flow.advisor, book.owns, catalog)
    by_id = {u: name for name, (u, _) in labels.items() if u not in visible}
    gold,source=early_gold(flow,expected,known,state["gold"])
    visible_route=flow.area_map and flow.area_map.complete and flow.plan
    visible_tiles=([flow.area_map.rows.get(i,{}).get(j) for i,j in flow.plan.path if i>flow.col]
                   if visible_route else [])
    mapped=bool(len(visible_tiles)==5 and all(visible_tiles))
    probes1=[] if (mapped and "extreme" not in visible_tiles) or (not mapped and flow.tier.extreme=="avoid") else (
        journey_policy.model()["extreme_representatives"].get("1",()))
    required=[e for e in encounters if e.kind=="boss" and e.area==3 and str(e.quest) in policy.reference["quests"]]
    if not required or source=="unknown":
        return None
    snap=getattr(flow,"alpha_snapshot",None) or flow._mods(options,roster=options).get("alpha_snapshot",{})
    active=set(snap.get("active_ids",()))
    perks={n["feature"]:n["effect_value_1"] for n in alpha.catalog()["nodes"]
           if n["node_id"] in active and n["consumer"]=="journey"}
    factor=100-perks.get("shop_discount",0)-(10 if "40003" in known else 0)
    # Exogenous stage budgets. Neither the live shop policy nor the opening
    # objective depends on what could be bought with a particular trio.
    from types import SimpleNamespace
    advisor = SimpleNamespace(inputs=flow.advisor.inputs, portraits=flow.advisor.portraits,
                              account_growth=flow.advisor.account_growth, _player_cache={})
    worlds = []
    ordered = sorted(by_id)
    for world in range(2):
        rng=Random(6201701+world)
        ids=ordered.copy()
        rng.shuffle(ids)
        names=list(options)+[by_id[u] for u in ids[:64-len(options)]]
        index={unit_preload.resolve(flow.advisor.inputs, n, live):n for n in names}
        borrowed={n for n in names if book.owns(n)is False}
        worlds.append((rng.getstate(), ids, names, borrowed, flow._mods(names,roster=names), index))
    return dict(worlds=worlds, advisor=advisor, labels=labels, by_id=by_id,
                attrs={u:book.attrs.get(n) for u,n in by_id.items()}, shop_buy=flow.shop_buy,
                relics=list(state["relics"]), factor=factor, boss=required[0].quest,
                probes1=probes1, visible_tiles=visible_tiles, encounters=encounters,
                mapped=mapped, gold=gold, gold_source=source)


def build(policy, plan, check):
    from . import economy
    from collections import Counter
    advisor = plan["advisor"]
    data = relics.catalog()["items"]
    public = [int(u) for u in sorted(data) if u[0] in "123" and int(u)%1000!=6
              and int(u) in advisor.inputs.cn["relics"]]
    labels, by_id, attrs = plan["labels"], plan["by_id"], plan["attrs"]
    mapped, visible_tiles, probes1 = plan["mapped"], plan["visible_tiles"], plan["probes1"]
    gold, factor = plan["gold"], plan["factor"]
    paths, traces, powers, profiles = [], [], {}, {}
    panels=dict(equipped={},exceeded=[],training_observed={},unit_versions={})
    for world, (rng_state, ids, names, borrowed, mods, index) in enumerate(plan["worlds"]):
        check()
        rng = Random(0)
        rng.setstate(rng_state)
        panel=policy._l1_opening(advisor,names,borrowed,mods,index)
        if panel["panel_sources"]["growth"]!="observed":
            return None
        for u,p in panel["roster"]:
            if u in profiles and profiles[u]!=p:
                return None
            profiles[u]=p
        for field in ("equipped","training_observed","unit_versions"):
            panels[field].update(panel.get(field,{}))
        panels["exceeded"]=sorted(set(panels["exceeded"])|set(panel.get("exceeded",())))
        valid=dict(panel["roster"])
        pool=[u for u in ids if u in valid and valid[u]==labels[by_id[u]][1]]
        if len(pool)<38:
            return None
        draw=[]
        tasks=[]
        trace=[]
        bag=list(plan["relics"])
        money=gold
        deck=public[:]
        rng.shuffle(deck)
        def marks():
            props=[attrs[u] for u in pool]
            allowed=[k for k,n in sorted(Counter(v for v in props if v).items()) if n>=3]
            if not allowed:
                raise ValueError("no complete mark")
            attr=rng.choice(allowed)
            for u in [v for v in pool if attrs[v]==attr][:3]:
                draw.append((u,valid[u]))
                pool.remove(u)
        def recruit():
            def power(u):
                if u in powers:
                    return powers[u]
                row=abilities.profile(by_id[u],valid[u]=="npc") or {}
                powers[u] = sum(sorted((row.get(t) or 0 for t in ("d1","d3","heal","ptank","tpopen","pbreak","mbreak")),reverse=True)[:3])
                return powers[u]
            u=max(pool[:3],key=power)
            draw.append((u,valid[u]))
            pool.remove(u)
        def battle(area,kind,quest):
            if quest and str(quest) in policy.reference["quests"]:
                tasks.append((quest,kind,area,3+len(draw),list(bag),money))
        def add(kind):
            nonlocal money
            if kind in ("normal","extreme"):
                recruit()
                money+=int(economy.victory_gold(kind,(12,19)[world] if kind=="normal" else (28,40)[world]))
            if kind in ("extreme","relic"):
                bag.append(deck.pop())
            if kind=="mark":
                marks()
            if kind=="shop" and plan["shop_buy"]:
                for offer in ("relic","random","relic","random","relic"):
                    relic=deck.pop() if offer=="relic" else None
                    price=(({1:1800,2:2800,3:3800}[data[str(relic)]["stars"]]) if relic else 1200)*factor//100
                    if money>=price:
                        money-=price
                        if relic:
                            bag.append(relic)
                        else:
                            recruit()
            trace.append((kind,3+len(draw),len(bag),money))
        first=visible_tiles if mapped else ["normal","mark","extreme" if probes1 else "relic","mark","relic"]
        first_hard=False
        for tile in first:
            if tile=="extreme" and not first_hard:
                if len(draw)<2:
                    return None
                for q in probes1:
                    battle(1,"extreme",q)
                first_hard=True
            add(tile)
        add("normal")
        add("mark")
        add("shop")
        ex=journey_policy.model()["extreme_representatives"]
        battle(2,"extreme",ex["2"][world%len(ex["2"])])
        for tile in ("extreme","relic","extreme" if world==0 else "relic"):
            add(tile)
        for tile in ("normal","mark","extreme","relic","shop"):
            add(tile)
        battle(3,"boss",plan["boss"])
        battle(4,"normal",journey_policy.model()["representatives"]["4"]["normal"])
        add("normal")
        add("mark")
        battle(4,"extreme",ex["4"][world%len(ex["4"])])
        paths.append((draw,tasks))
        traces.append(trace)

    threats=[]
    for e in plan["encounters"]:
        if e.kind=="boss":
            guide=e.guide or {}
            threats.append(dict(area=e.area,hits=guide.get("hits") or {},side=guide.get("side"),
                                need=list(guide.get("need") or []),want=list(guide.get("want") or []),
                                multi=guide.get("targets")=="multi" or guide.get("need_hit")=="aoe"))
    return dict(paths=paths, traces=traces, profiles=profiles, threats=threats,mapped=mapped,
                gold=gold, gold_source=plan["gold_source"],
                panels={k:panels[k] for k in ("equipped","exceeded","training_observed","unit_versions") if k in panels})


def early_gold(flow, expected, known, original):
    hud = flow.hud | getattr(flow,"reward_counts",{})
    if type(hud.get("coins")) is int and hud["coins"] >= 0:
        return original,"observed"
    snapshot = getattr(flow,"alpha_snapshot",None)
    if (hud.get("coins") is not None or not expected or set(expected)!=known or len(known)!=2 or flow.moves or flow.col or flow.area not in (0,1)
            or snapshot is None or snapshot.get("status")!="complete" or snapshot.get("unknown_ids")
            or getattr(flow,"took_over",False) or getattr(flow,"battles",0)):
        return original,"unknown"
    # CN labyrinth_enter_reward, reward_type=28/id=99012, all ten groups.
    extra = sum(n["effect_value_1"] for n in alpha.catalog()["nodes"]
                if n["feature"]=="start_coins" and n["node_id"] in snapshot["active_ids"])
    return 1000+extra,"guild_and_alpha"


def expand(flow,names,state,roles=None):
    from itertools import combinations
    if not all(names) or len(set(names))!=len(names) or len(names)>20:
        return state
    labels,_ = flow.combined_policy.reward_labels(flow.advisor,flow.chars.owns,names)
    known=[i for i,n in enumerate(names) if n in labels]
    old={tuple(sorted(k)) for k,v in state["options"]}
    if roles is None:
        roles=abilities_by_slot(flow,names)
    def kind(i):
        r=roles[i]
        return int(r["can_heal"])+2*int(r["can_tank"])
    def rank(i):
        r=roles[i]
        return r["damage"]+.25*r["heal"]+.20*r["tank"]
    order=sorted(known,key=rank,reverse=True)
    kept={}
    for i in order:
        pure=[j for j in order if i!=j and not kind(j)]
        h=[j for j in order if kind(j)==1 and j!=i]
        t=[j for j in order if kind(j)==2 and j!=i]
        if not kind(i) and roles[i]["can_damage"] and len(pure)>=2 and h and t:
            for j in (pure[0],h[0]):
                for l in (pure[1],t[0]):
                    kept[tuple(sorted((i,j,l)))]=True
    def strong(k):
        r=sorted([roles[i]["damage"] for i in k],reverse=True)
        return r[0]+.65*r[1]+.15*r[2]+.15*max(roles[i]["heal"] for i in k)+.1*max(roles[i]["tank"] for i in k)
    all_groups=sorted(combinations(known,3),key=strong,reverse=True)
    by_slot={}
    for k in all_groups:
        c=coverage(k,roles)
        for i in k:
            group=(i,c["both"],c["heal"],c["tank"])
            number=by_slot.get(group,0)
            if number<2:
                kept[k]=True
                by_slot[group]=number+1
    extra=[(k,[tuple(sorted(labels[names[i]] for i in k))])
           for k in kept if k not in old]
    return dict(state,options=state["options"]+extra)


def abilities_by_slot(flow,names):
    roles=[]
    for name in names:
        p=abilities.profile(name,flow.chars.owns(name) is False) or {}
        def score(k):
            return float(p.get(k) or 0.)
        heal=score("heal")
        tank=min(score("ptank"),score("mtank"))
        damage=max(map(score,("d1","d3","opening_aoe","short_d3")))
        roles.append(dict(name=name,heal=heal,tank=tank,damage=damage,
                          pos=flow.chars.pos(name) or 999,side=flow.chars.atk(name),
                          burst=score("d1"),aoe=max(score("d3"),score("opening_aoe")),
                          shield=score("shield"),pbreak=score("pbreak"),mbreak=score("mbreak"),
                          patkdown=score("patkdown"),matkdown=score("matkdown"),
                          ptank=score("ptank"),mtank=score("mtank"),can_heal=heal>=65,
                          can_tank=tank>=80,can_damage=damage>=75))
    return roles


def coverage(k,roles):
    h=[i for i in k if roles[i]["can_heal"]]
    t=[i for i in k if roles[i]["can_tank"]]
    pair=any(i!=j for i in h for j in t)
    # Dual-role members occupy one slot. Duplicate duties earn no further credit.
    count=int(bool(h or t))+int(pair)
    return dict(heal=bool(h),tank=bool(t),both=pair,count=count,
                damage=max(roles[i]["damage"] for i in k))


def finalists(rows,info,pick):
    # The frozen reward scorer can omit unsafe teams. Recompute the same
    # boss reference peak only on surviving original rows.
    matches={tuple(k):v for k,v in info["matches"]}
    peaks={}
    for r in rows[:info["original_count"]]:
        for b in matches[tuple(r["option"])]:
            peaks[b["area"]]=max(peaks.get(b["area"],float("-inf")), b["raw"])
    bonus={}
    for k,bosses in matches.items():
        total=0.
        for b in bosses:
            peak=peaks[b["area"]]
            fit=min(1.,max(0.,1.-(peak-b["raw"])/max(50.,abs(peak)*.5)))
            if b["needs"]:
                total+=info["boss_cap"]*len(b["matched"])/len(b["needs"])*(.65+.35*fit)
        bonus[k]=total
    roles=info["roles"]
    group=lambda r:tuple(r["option"])
    leader=max(rows[:info["original_count"]],key=lambda r:(r["points"]+bonus[group(r)],group(r)==tuple(pick)))
    base=group(leader)
    def safe(row):
        if len(row["battles"])!=2:
            return False
        for i,(a,b) in enumerate(zip(row["battles"],leader["battles"])):
            if (a["quest"]!=b["quest"] or a["win"]<max(.95,b["win"]-(.002 if not i else .005))
                or a["seconds"]>b["seconds"]+max(5.,.30*b["seconds"])):
                return False
        return True
    threat=next((x for x in info["threats"] if x["area"]==3),{})
    hits=threat.get("hits",{})
    side=threat.get("side")
    tank={"phys":"ptank","magic":"mtank"}.get(hits.get("type"),"tank")
    def features(k):
        team=sorted((roles[i] for i in k),key=lambda r:r["pos"])
        n=max(1,min(3,int(hits.get("n") or 1)))
        armor=sum(r[tank] for r in team[:n])/n
        cover=max(max(r["heal"],r["shield"]) for r in team)
        pressure={"ptank":"patkdown","mtank":"matkdown"}.get(tank)
        guard=armor+.5*cover+.20*max(r.get(pressure,0.) for r in team)
        damage=sorted((max(r["burst"],r["aoe"] if threat.get("multi") else .68*r["aoe"])
                        *(.8 if side in ("magic","phys") and r["side"]!=side else 1.)
                        for r in team),reverse=True)
        pierce=max((max(b["pbreak" if d["side"]=="phys" else "mbreak"] for b in team)
                    for d in team if d["damage"]>=75 and d["side"] in ("phys","magic")),default=0.)
        output=damage[0]+.65*damage[1]+.20*pierce
        return dict(guard=guard,output=output,second=damage[1],front=armor)
    stats={group(r):features(group(r)) for r in rows}
    viable=[]
    for r in rows:
        k=group(r)
        if k==base or not safe(r) or coverage(k,roles)["damage"]<75:
            continue
        if stats[k]["second"]<max(35.,.60*stats[base]["second"]):
            continue
        if stats[k]["output"]<.78*stats[base]["output"]:
            continue
        viable.append(r)
    def merit(r,kind):
        k=group(r)
        early=sum(500*b["win"]-.5*b["seconds"] for b in r["battles"])
        strength=stats[k]
        guard=kind=="wipe"
        return (early+.5*bonus[k]+strength["guard"]*(.32 if guard else .07)
                +strength["output"]*(.08 if guard else .30))
    diagnostics=dict(base=base)
    for mode in ("wipe","timeout"):
        ordered=sorted(viable,key=lambda r:merit(r,mode),reverse=True)
        diagnostics[mode]=next((group(r) for r in ordered if group(r) not in diagnostics.values()),None)
    keys=[k for k in diagnostics.values() if k is not None] if safe(leader) else [base]
    return keys,dict(baseline=base,diagnostics=diagnostics,eligible=len(viable),threats=info["threats"],
                     features=[dict(option=k,**stats[k]) for k in keys])


def choose(keys,probes):
    # Both auxiliary heads estimate fractions over all trials. Neither is the
    # complement of the other nor a calibrated distribution over outcomes.
    from functools import lru_cache
    @lru_cache(None)
    def means(k,world=None):
        rows=[(p["weight"],next(q for q in p["candidates"] if tuple(q["option"])==k))
              for p in probes if world is None or p["world"]==world]
        return {key:sum(w*r[key] for w,r in rows)/sum(w for w,_ in rows)
                for key in ("win","wipe","timeout")}
    leader=keys[0]
    old=means(leader)
    worst=max(old["wipe"],old["timeout"])
    kind=("low" if worst<.05 else "mixed" if abs(old["wipe"]-old["timeout"])<.015 else
          "wipe" if old["wipe"]>old["timeout"] else "timeout")
    winner=leader
    best=0.
    trigger="keep"
    adjustments=[]
    for k in keys:
        avg=means(k)
        du={h:old[h]-avg[h] for h in ("wipe","timeout")}
        mode=max(du,key=du.get)
        other="wipe" if mode=="timeout" else "timeout"
        gains=[]
        for world in (0,1):
            a=means(leader,world)
            b=means(k,world)
            gains.append(dict(win=b["win"]-a["win"],drop=a[mode]-b[mode]))
        blocked=[]
        appearances=[0,0,0]
        used=0
        corroborated=0
        for p in probes:
            c=p["control"]
            r=next(q for q in p["candidates"] if tuple(q["option"])==k)
            if p["area"]>=2:
                for j,on in enumerate(r["seats"]):
                    appearances[j]+=int(on)
                used+=int(r["used"])
                if r["used"] and r["win"]>c["win"]+.01 and c[mode]>r[mode]+.02:
                    corroborated+=1
            if p["area"]<=3:
                if r["win"]<c["win"]-.02 or (r["win"]<.95<=c["win"]):
                    blocked.append("early_or_boss")
                if (any(r[h]>c[h]+.10 for h in du) or
                        (r["win"]<c["win"]+.01 and any(r[h]>c[h]+.04 for h in du))):
                    blocked.append("transferred_risk")
        if k!=leader:
            if old[mode]<.03 or du[mode]<.012 or avg["win"]-old["win"]<.008:
                blocked.append("weak_signal")
            if (du[other]<-.01 or min(g["win"] for g in gains)<=0.
                    or min(g["drop"] for g in gains)<=0.):
                blocked.append("unstable")
            if du[other]<0. and (du[mode]<.03 or avg["win"]-old["win"]<.02):
                blocked.append("failure_shift")
            if not corroborated or used<2 or not sorted(appearances)[1]:
                blocked.append("no_late_support")
        score=avg["win"]-old["win"]+.5*du[mode]+.25*min(g["win"]for g in gains)
        if k!=leader and not blocked and score>best:
            winner,best,trigger=k,score,mode
        adjustments.append(dict(option=k,risks=avg,mode=mode,score=score,drop=du,gains=gains,
                                blocked=sorted(set(blocked)),appearances=appearances,uses=used,
                                corroborated=corroborated))
    return winner,adjustments,dict(kind=kind,old=old,new=means(winner),trigger=trigger)


def forecast(model, inputs, info, pick, rows, check, deadline):
    if info.get("skip"):
        return dict(status=info["skip"])
    keys, meta = finalists(rows, info, pick)

    trios = {tuple(k):list(map(tuple, samples[0])) for k,samples in inputs["options"]}
    if any(len(trios[k]) != 3 or any(info["profiles"].get(u)!=p for u,p in trios[k]) for k in keys):
        return dict(status="panel_mismatch")
    base = {k:inputs[k] for k in ("growth","account_growth","gold","relics","alpha_vector","alpha_combat")
            if k in inputs}
    base.update(info["panels"])
    base["gold"]=info["gold"]
    def run(roster, quest,items,coins):
        check()
        if monotonic() >= deadline:
            raise TimeoutError
        s = dict(base, relics=items, gold=coins,quest_id=quest, roster=sorted(roster), owned_count=len(roster), difficulty=5)
        if s.get("training_observed"):
            journey_training.prepare(model,s)
        pool=model.pool(s)
        i=pool["picks"][0]
        a=model.nomination(pool,i)
        timeout=float(pool["risk"].timeout[i])
        if (len(a["team"])!=5 or not all(isfinite(a[k]) for k in ("win","seconds","risk"))
                or not 0.<timeout<1. or not 0.<=a["risk"]<=1.):
            raise ValueError("invalid single-quest head")
        return dict(team=[u for u,p in a["team"]], win=a["win"], seconds=a["seconds"],
                    risk=a["risk"],wipe=a["risk"],timeout=timeout,index=int(i),pool_size=len(pool["teams"]))
    probes=[]
    leader=keys[0]
    for world,(draws,tasks) in enumerate(info["paths"]):
        for quest,kind,area,size,items,coins in tasks:
            records=[]
            for k in keys:
                result=run(trios[k]+draws[:size-3],quest,items,coins)
                if k==leader:
                    control=result
                active=sorted(set(dict(trios[k])).intersection(result["team"]))
                displaced=sorted(set(control["team"])-set(result["team"]))
                used=bool((set(dict(trios[k]))-set(dict(trios[leader]))).intersection(active))
                records.append(dict(result,option=k,active=active,used=used,displaced=displaced,
                                    seats=[info["by_slot"][i] in active for i in k]))
            if records:
                weight={1:.4,2:1.,3:1.6,4:(.5 if kind=="normal" else 1.)}[area]
                probes.append(dict(world=world,quest=quest,area=area,kind=kind,size=size,weight=weight,
                                   control=control,candidates=records,relics=items,gold=coins))
    if monotonic()>=deadline:
        raise TimeoutError
    selected,adjustments,overview=choose(keys,probes)
    return dict(status="complete",selected=selected,adjustments=adjustments,probes=probes,overview=overview,
                draws=[d for d,_ in info["paths"]],gold_basis=info["gold"],gold_source=info["gold_source"],
                mapped=info["mapped"],relics=inputs["relics"],traces=info["traces"],roster_projection="stages",**meta)


def evaluate(model, inputs, info, pick, rows, check, queued):
    started = monotonic()
    try:
        report = forecast(model,inputs,info,pick,rows,check,queued+11.)
    except CancelledError:
        raise
    except TimeoutError:
        report = dict(status="budget")
    except Exception as exc:
        report = dict(status="unsupported",reason=type(exc).__name__)
    if "original_count" in info:
        report.update(roles=info["roles"],original_count=info["original_count"])
    report.setdefault("overview",dict(kind="unknown",trigger="keep",old=None,new=None))
    return dict(report,ms=round((monotonic()-started)*1000))
