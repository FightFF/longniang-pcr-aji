"""Frozen and versioned CN L1 variants bound to one serialized inference worker."""
import numpy as np


def capture(data, uid, profile, player, source, equipped, exceeded, error):
    entry = data["cards"][str(uid)]
    if not player or source.get("ownership") != ("owned" if profile == "account" else "npc"):
        raise error(f"{uid} lacks a confirmed profile")
    slot = entry["slot"]
    if slot:
        if profile == "account" and any(str(n) in source.get("reference_unique_slots", ()) for n in range(1,slot+1)):
            raise error(f"{uid} requires explicit unique equipment evidence")
        stage = "after" if player["uniqueEqLv" if slot==1 else "uniqueEq2Lv"]>0 else "before"
        equipped[str(uid)] = {profile:stage}
    else:
        stage = "new"
    top = player["level"] == 374 and profile == "account"
    if top:
        exceeded.append(str(uid))
    key = profile+"/"+stage+("/top" if top else "")
    option = entry["variants"].get(key)
    if not option:
        raise error(f"{uid} has no supported {key} panel")
    row = option["panel"]["account"][0]
    if [player[k] for k in ("level","rank","rarity","uniqueEqLv","uniqueEq2Lv")] != row[1:6]:
        raise error(f"{uid} level, rank, star or unique equipment differs from the selected template")
    if player["equipLevel"] != ([-1,5,-1,5,5,5] if profile=="account" else [5]*6):
        raise error(f"{uid} gear differs from the supported December panel")
    if player["exEquip"] != option["ex"] or player["exEquipLevel"] != ([5]*3 if profile=="account" else [0]*3):
        raise error(f"{uid} requires default EX")
    if any(v != -1 for values in player["exEquipSubs"].values() for v in values):
        raise error(f"{uid} has non-default EX substats")


def bind_pair(pair, data, error):
    """Attach the same version selector to the frozen two-team worker on first use."""
    if hasattr(pair, "activate_versions"):
        return
    # In the SHA-pinned pair runtime, collect wraps augmented, which owns the
    # frontline table. Mutate that table, not a detached copy from the archive.
    from inspect import getclosurevars
    try:
        augmented = getclosurevars(pair.forecast.v5.arrays).nonlocals["original"]
        front = getclosurevars(augmented).nonlocals["features"].profiles
    except (KeyError, AttributeError, TypeError) as exc:
        raise error("双队接力模型的前排资料接口不匹配") from exc
    bind(pair, data, error, pair_front=front)


def bind(model, data, error, *, pair_front=None):
    cards=data["cards"]
    from .unit_preload import cards as future_cards
    future = future_cards()
    blocked=set(data["blocked"])
    base=model.forecast.baseline.data
    front = model._front.profiles if pair_front is None else pair_front
    active={}
    bank={}
    for u,item in {**cards, **future}.items():
        for key,row in item["variants"].items():
            p=key.split("/")[0]
            mkey=u+("/reference" if p=="account" else "/npc320")
            row = dict(row)
            row["measured"]=np.asarray([np.nan if v is None else v for v in row["measured"]],dtype=np.float32)
            bank[u,key]=row
            if u in model.growth.actors and p in model.growth.actors[u][3]:
                raw=model.growth.actors[u]
                dest=u+"/"+p
                bank[u,p+"/original"]=dict(actor=raw[:3]+[raw[3][p]],panel=base["units"][u]["profiles"][p],
                    front=front[dest],card=model.forecast.cards.book[dest],
                    measured=model.forecast.v5.measured.get(mkey,model.forecast.v5.missing))
    opening=model.opening
    def activate(st):
        eq=st.get("equipped",{})
        if not isinstance(eq,dict):raise error("Invalid equipment mapping")
        top={str(v) for v in st.get("exceeded",())}
        if top-cards.keys():raise error("Unsupported breakthrough")
        if any(str(u)not in cards or not isinstance(row,dict) or not row or
               any(p not in ("account","npc") or s not in ("before","after") or (str(u),p+"/"+s) not in bank for p,s in row.items())
               for u,row in eq.items()):
            raise error("Invalid equipment selection")
        for uid,p in st["roster"]:
            u=str(uid)
            if u in ("112401","112501","112601") and p=="npc":raise error("No CN loan template")
            if u in future:
                rule = future[u]
                key = st.get("unit_versions", {}).get(u)
                if key is None:
                    if u in blocked or not rule["slot"]:
                        raise error("Unit not available in CN")
                    if (u,p) not in active:
                        continue
                    key = p+"/original"
                elif key not in rule["variants"] or not key.startswith(p+"/"):
                    raise error("Invalid CN profile")
            else:
                if u in blocked:raise error("Unit not available in CN")
                if u not in cards:continue
                rule=cards[u]
                stage=eq.get(u,eq.get(int(u),{})).get(p,"original" if rule["slot"] else "new")
                key=p+"/"+stage+("/top" if u in top and p=="account" else "")
            if active.get((u,p))==key:continue
            row=bank.get((u,key))
            if row is None:raise error(f"{u} requires an explicit compatible profile")
            dest=u+"/"+p
            info=base["units"].setdefault(u,dict(name=rule["name"],active="account",profiles={}))
            base["names"][info["name"]]=u
            info["profiles"][p]=row["panel"]
            model.growth.actors.setdefault(u,row["actor"][:3]+[{}])[3][p]=row["actor"][3]
            model.forecast.cards.book[dest]=row["card"]
            front[dest]=row["front"]
            if pair_front is None:
                model._single_profiles[dest]=row["front"]
            model.forecast.v5.measured[u+("/reference" if p=="account" else "/npc320")]=row["measured"]
            active[u,p]=key
            if pair_front is None:
                model._last.clear()
            model.growth.change.cache_clear()
            model.forecast.cards.profile.cache_clear()
    def select(st,quest):
        activate(st)
        return opening(st,quest)
    model.activate_versions = activate
    model.opening=select
    model.single_stage=active
