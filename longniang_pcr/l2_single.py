"""V8.2 single encounter L2. Uses stage-specific L1 projections frozen with its weights."""
import numpy as np

def shortlist(teams, raw, picks, target):
    order = np.argsort(-raw[:,0], kind="stable").tolist()
    first = list(dict.fromkeys([*map(int,picks),*order]))[:3]
    for present in (True,False):
        i = next((i for i in order if any(u in target for u,p in teams[i])==present),None)
        if i is not None and i not in first:first.append(i)
    return [i for i in first if raw[i,1] >= raw[first[0],1]-.25]

def encode(bank, st, area, kind, teams, raw, first, targets):
    eq = st.get('equipped',{})
    top = set(st.get('exceeded',()))
    def key(u,p):
        k=u+'/'+p
        if u in st.get('unit_versions', {}):return u+'/'+st['unit_versions'][u]
        if u not in targets:return k
        if p not in eq.get(u,{}) and k in bank and k+'/new' not in bank:return k
        stage=eq.get(u,{}).get(p,'new')
        return k+'/'+stage+('/top' if u in top and p=='account' else '')
    keys=[(u,p) for u,p in st['roster']]
    ix={a:i for i,a in enumerate(keys)}
    a=np.array([bank[key(u,p)]for u,p in keys])
    # L2 bank columns are always on the account anchor, not the live growth page.
    for u,(header,_,delta) in st.get('training_projection',{}).items():
        if (u,'account') in ix:
            row=a[ix[u,'account']]
            row[1],row[3],row[4]=header
            row[[5,6,8,7,9]]+=delta
    g=np.array([[ix[tuple(v)]for v in t]for t in teams])
    r=a[g]
    # Last five columns identify the selected target and phase; the older prior never sees them.
    q=r[:,:,:-5]
    front=q[np.arange(len(g)),q[:,:,0].argmin(axis=1)]
    power=q[:,:,12]
    feat=np.column_stack((q.sum(1),q.max(1)[:,[0,3,4,5,6,7,10,11,12,13,14,15,16]],front[:,[0,1,4,5,6,7,8,9,12]],power.max(1)/(1+power.sum(1))))
    leader=set(g[first])
    replace=np.array([sum(u not in leader for u in t) for t in g])
    base=np.column_stack((raw,raw-raw[first],replace,np.tile([area,kind=='boss',len(keys),st['gold'],len(st['relics']),len(st.get('account_growth',{}).get('LabyrinthEnhancedNodeIds',st.get('alpha_activated_node_ids',()))),raw[first,1],raw[first,4]],(len(g),1)),feat,feat-feat[first]))
    tags=r[:,:,-5:]
    active=(q*tags[:,:,:1]).sum(1)
    extra=np.column_stack((tags.sum(1),tags.sum(1)-tags[first].sum(0),active,active-active[first],np.tile(a[:,-5:].sum(0),(len(g),1))))
    return base,extra
def infer(trees, x):
    # Dense per-tree lookup. Leaves point to themselves so trees may have unequal depths.
    feat,threshold,left,right,value=trees
    t=np.arange(len(feat))
    node=np.zeros((len(x),len(t)),dtype=np.int32)
    ids=np.arange(len(x))[:,None]
    for _ in range(6):
        node=np.where(x[ids,feat[t,node]]<=threshold[t,node],left[t,node],right[t,node])
    return 1/(1+np.exp(-value[t,node].sum(1)))

def predict(heads,a,b):
    x=np.column_stack((a,b))
    preds=[]
    if 'B'in heads:preds.append(infer(heads['B'],x))
    if 'P'in heads:
        n=len(x)
        p=infer(heads['P'],(x[:,None,:]-x[None,:,:]).reshape(n*n,-1)).reshape(n,n)
        preds.append((p.sum(1)-p.diagonal())/(n-1) if n>1 else np.array([.5]))
    result=np.mean(preds,axis=0)
    if 'T'in heads:result=(2*result+infer(heads['T'],a))/3
    return .75*result+.25*a[:,1]

def install(model, path, preload):
    from zipfile import ZipFile
    from io import BytesIO
    import json
    targets=set(preload['cards'])
    with ZipFile(path) as archive:
        bank=json.loads(archive.read('l1_projection.json'))
        # Use the original sparse values. Runtime float32 arrays use NaN for
        # missing measurements and cannot reproduce the frozen L2 columns.
        measured=json.loads(archive.read('forecast/measured-cards.json'))
        with np.load(BytesIO(archive.read('rank82.npz')),allow_pickle=False) as data:
            heads={h:tuple(data[h+str(i)]for i in range(5))for h in sorted(set(n[0]for n in data.files))}
    for uid in model.owned_references:
        key = uid + "/account"
        panel = model.forecast.baseline.data["units"][uid]["profiles"]["account"]
        row = measured["cards"][uid + "/reference"]
        bank[key] = project(panel, model.forecast.cards.book[key],
                            [row.get(k) for k in measured["columns"]], [0] * 5)
    from .unit_preload import cards
    for u, rule in cards().items():
        for key, row in rule["variants"].items():
            profile, stage = key.split("@")[0].split("/")
            flags = [1, rule["slot"], int(stage=="after"), int(profile=="npc"), int(key.endswith("+10"))]
            bank[u+"/"+key] = project(row["panel"],row["card"],row["measured"],flags)
    pool=model.pool
    def evaluate(state,teams=None,*,eligible=None):
        p=pool(state,teams,eligible=eligible)
        first=int(p['picks'][0])
        if (teams is not None or p['kind']=='road' or len(p['teams'])<3 or len(p['teams'][first])!=5
            or p['win'][first]>=.90 or state.get('road_quests')):
            return p
        st=model.eligible_state(state,eligible)
        focus={str(u)for u,k in st['roster'] if str(u) in targets or str(u) in st.get('unit_versions', {})}
        if not focus:return p
        raw=np.column_stack((p['score'],p['win'],p['seconds'],p['risk'],p['risk'].timeout))
        ix=shortlist(p['teams'],raw,p['picks'],focus)
        if len(ix)<2:return p
        area=model.tasks[st['quest_id']]['area']
        a,b=encode(bank,st,area,p['kind'],[p['teams'][i]for i in ix],raw[ix],0,focus)
        score=predict(heads,a,b)
        ids=[ix[i]for i in np.argsort(-score,kind='stable')]
        # Keep legacy order for non-finalists, strictly below all finalists.
        picks=list(dict.fromkeys([*ids,*map(int,p['picks']),*np.argsort(-raw[:,0],kind='stable').tolist()]))
        result=dict(p,compat_score=p['score'],compat_picks=p['picks'],picks=picks[:3],l2_indices=ix)
        result['score']=raw[:,0]-raw[:,0].max()-1.
        result['score'][ix]=score
        return result
    model.pool=evaluate


def project(panel, card, measured, flags):
    """Use the same column order as the V8.2 training pipeline."""
    row = panel["account"][0]
    out = [row[i] or 0 for i in (0,1,3,4,5,10,11,12,13,14,15,19)]
    windows = card["windows"]
    for layout in ("single", "three_independent", "three_parts", "three_parts_and_one", "solo_zero"):
        out.append(sum(x or 0 for x in windows.get(layout, {}).get("values") or []))
    single = windows.get("single", {}).get("values") or []
    out.extend(sum(v or 0 for v in single[:i]) for i in (1,3))
    for name in ("p-break","m-break","charge-tp","heal-hp","shield-hp","p-attack-up",
                 "m-attack-up","speed-pct","control-frames"):
        out.append(sum(e["base"] or 0 for e in card["effects"] if e["metric"] == name))
    out.extend(measured[i] or 0 for i in (0,12,17,36,64,80,96,116))
    return out + flags
