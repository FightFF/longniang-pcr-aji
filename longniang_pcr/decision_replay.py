"""Read-only run snapshots. Reprice recorded shelves and rerank recorded relic offers."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from . import paths

LABEL = dict(normal='普通', extreme='极难', boss='首领', recruit='招募', mark='属性印记',
             poor='余额不足', sold='售罄', attack='攻击', heal='治疗', tank='坦克', buff='增益',
             debuff='减益', support='强化', jam='干扰', **{'break':'破防'},
             role_mark='职能印记', relic='遗物', opening='开局', random='随机印记', choose='选择印记',
             speed='加速', power='强化', guard='守备', weaken='削弱', crit='暴击',
             light='光', fire='火', water='水', dark='暗', wind='风', win='胜', lose='败',
             buy='购买', leave='离店', refresh='刷新', combined='联合模型', rules='规则', journey='行程估值')
WARN = {'halt','model_replan','joint_boss_fallback','shop_plan_fallback','shop_buy_cancel',
        'shop_buy_unresolved','shop_refresh_replan','relic_recognition_failed','retry_team_empty',
        'account_profile_error','combined_reward_skip','shop_restart','survey_failed','error'}


def runs(root):
    folder = paths.tag_scoring_runs_dir(root)
    if not folder.is_dir():
        return {}
    return {p.name:p/'events.jsonl' for p in sorted(folder.iterdir(), reverse=True)
            if p.name[:8].isdigit() and (p/'events.jsonl').is_file()
            and (p/'events.jsonl').resolve().is_relative_to(folder.resolve())}


def name(x):
    return LABEL.get(str(x), str(x)) if x is not None else '未知'


def card(c):
    return str(c.get('name') or c.get('raw') or c.get('series') or name(c.get('role') or c.get('attribute')))


def goods(item):
    kind, stars, series, role, price = item[:5]
    return f"{name(series or role)} {stars or ''}{'星' if stars else ''}{name(kind)} · {price} 金币"


def action(act, slot, items):
    return f"购买第 {slot+1} 格 · {goods(items[slot])}" if act=='buy' else name(act)


def replan(r):
    from .shopplan import choose_shop_plan
    forecast = r.get('forecast')
    act, slot, why, _ = choose_shop_plan(r['items'],r['coins'],r['can_refresh'],r['refreshes'],
        area=r['area'],skip=[tuple(s) for s in r['skip']],factor=r['factor'],
        refresh_max=r['refresh_max'],series_points=r['series'],
        forecast=None if forecast is None else tuple(map(tuple,forecast)))
    return dict(action=action(act,slot,r['items']),reason=why,
                changed=(act,slot)!=(r['act'],r.get('slot')))


def rerank(d, cards, selected):
    from . import journey_policy as policy, relic_shadow
    rows = d.get('decisions') or d.get('offers') or []
    if len(rows)!=3 or not all('route_battles' in r and 'set_progress' in r for r in rows):
        return dict(status='incomplete')
    offers = []
    for r in rows:
        option = d['options'][r['option']]
        item = r.get('id') or (option[2] if isinstance(option,list) and len(option)==3 else None)
        if not item or str(item)!=str(cards[r['option']].get('id')):
            return dict(status='id_mismatch')
        offers.append(dict(r,id=item))
    base = policy.rank_relic_offers(offers,selected)
    test = relic_shadow.observe(dict(decisions=offers,reward_horizon=d.get('reward_horizon')),cards,base)
    return dict(status=test['status'],base_slot=base+1,shadow_slot=test.get('shadow_slot'),
                changed=base!=selected or bool(test.get('changed')),cards=test.get('cards'))


def battle_links(rows):
    """Only compare a recorded verdict with its own named team in the same attempt."""
    proposals, reviews, plans = {}, {}, {}
    for x in rows:
        r=x['event']
        k=r['kind']
        if x['group']!='战斗' or type(r.get('n')) is not int:
            continue
        key=x['game'],x['area'],r['n'],r.get('attempt',0)
        state=key,r.get('opening'),r.get('quest')
        if k=='combined_battle_proposals' and not r.get('relay'):
            proposals[state]=r
            reviews.pop(state,None)
        elif k=='combined_review' and not r.get('relay'):
            for source,result in zip(r.get('tested') or [],r.get('evidence') or []):
                if source=='l1l2' and isinstance(result,dict):
                    reviews[state]=(x['line'],result)
        elif k=='combined_plan':
            plans[key]=(x,state)
        elif k in ('combined_relay_plan','joint_boss_plan'):
            plans.pop(key,None)
        elif k=='battle_end' and key in plans:
            selected,state=plans.pop(key)
            plan=selected['event']
            team=r.get('team')
            if not team or not all(isinstance(n,str) and n for n in team):
                continue
            if sorted(team)!=sorted(map(str,plan.get('team') or [])):
                x['flag']='阵容变化'
                continue
            x['plan_line']=selected['line']
            proposed=proposals.get(state,{}).get('l1l2')
            if (not state[1] or not state[2] or state not in reviews or not proposed
                    or sorted(map(str,proposed))!=sorted(team) or plan.get('source')!='l1l2'):
                continue
            line,verdict=reviews[state]
            if type(verdict.get('win')) is bool and r.get('result') in ('win','lose'):
                x['comparison']=dict(review_line=line,win=verdict['win'],seconds=verdict.get('sec'),
                                     quest=state[2],partial=plan.get('partial_inputs'))
                if verdict['win']!=(r['result']=='win'):
                    x['flag']='模拟与实战不符'


def snapshot(path, recompute=True):
    raw = path.read_bytes()
    rows, issues = [], []
    game, area, pending, shadow = 1, None, None, None
    ended = False
    scans = []
    def emit(group,title,flag='',**extra):
        rows.append(dict(game=game,area=area,line=line,time=r.get('t'),group=group,
                         title=title,flag=flag,event=r,**extra))
    for line,block in enumerate(raw.splitlines(),1):
        try:
            r=json.loads(block)
            k=r['kind']
            if ended and k in ('alpha_snapshot','walk','plan','start_pick','team_plan','journey_decision','done',
                               'reward_choice','shop','shop_buy','shop_refresh','shop_done','shop_plan','combined_plan','battle_end'):
                game+=1
                ended,area=False,None
            if r.get('area') in (1,2,3,4,5):
                area=r['area']
            if k in ('plan','battle_start','shop_plan'):
                pending,shadow=None,None
            if k in ('plan','battle_start','done'):
                scans.clear()
            if k == 'shop' and r.get('items') and r.get('coins') is not None:
                scans.append((line,r))
            if k=='done':
                emit('结算',str(r.get('why') or '本局结束') +
                     (f" · 实得 {r['result_score']} 分" if r.get('result_score') is not None else ''),
                     '重开' if r.get('restart') else '')
                ended,pending,shadow=True,None,None
            elif k=='plan':
                emit('路线',f"路线 · {len(r.get('path',[]))} 格 · 极难 {r.get('extremes','?')} 场")
            elif k=='relic_shadow':
                shadow=(line,r)
            elif k=='journey_decision':
                pending=(line,r)
                if r.get('decision')!='relic':
                    shadow=None
            elif k=='start_pick':
                pool=r.get('names') or []
                picks=r.get('pick') or []
                emit('开局','开局 · '+'、'.join(str(pool[i]) if isinstance(i,int) and 0<=i<len(pool)
                     else str(i) for i in picks),decision=pending[1] if pending else None)
                pending=None
            elif k=='reward_choice':
                reward=r.get('reward')
                slot=r['selected_slot']
                cards=r['options']
                if not 1<=slot<=len(cards):
                    raise ValueError('slot')
                d=pending[1] if pending and pending[1].get('decision')==reward else {}
                extra=dict(decision=d,decision_line=pending[0] if d else None)
                flag=''
                if d and d.get('pick')!=slot-1:
                    flag='选择不符'
                elif reward in ('mark', 'role_mark') and d.get('mark_budget_limited'):
                    flag='印记采样未完成'
                if reward=='relic':
                    if shadow and shadow[1].get('battle_no')==r.get('battle_no') and shadow[1].get('area')==area:
                        extra['recorded_shadow']=shadow[1]
                        if shadow[1].get('changed'):
                            flag='影子分歧'
                    if recompute and d and not flag=='选择不符':
                        try:
                            extra['current']=rerank(d,cards,slot-1)
                            if extra['current'].get('changed'):
                                flag='重算分歧'
                        except Exception as exc:
                            extra['current']=dict(status=type(exc).__name__)
                pending,shadow=None,None
                emit('奖励',f"{name(reward)} · 第 {slot} 项 · {card(cards[slot-1])}",flag,**extra)
            elif k=='shop_plan':
                current={}
                if recompute:
                    try:
                        current=replan(r)
                    except Exception as exc:
                        current=dict(status=type(exc).__name__)
                emit('商店',f"计划 · {action(r['act'],r.get('slot'),r['items'])}",
                     '重算分歧' if current.get('changed') else '', **({'current': current} if recompute else {}))
            elif k=='shop_buy':
                emit('商店',f"已买 · {goods(r['item'])} · 余 {r.get('left','?')}")
            elif k=='shop_refresh':
                emit('商店',f"已刷新 · 花费 {r.get('cost','?')} 金币")
            elif k=='shop_done':
                emit('商店',f"离店 · 花费 {r.get('spent','?')} · 余 {r.get('coins','?')}", scans=scans)
                scans = []
            elif k in ('combined_review','combined_relay_review'):
                emit('战斗',f"MZQ 裁决 · {len(r.get('evidence') or [])} 个结果",'否决' if r.get('veto') else '')
            elif k in ('combined_plan','combined_relay_plan','joint_boss_plan','combined_battle_proposals'):
                stage={'combined_plan':'模型选队','combined_relay_plan':'接力计划',
                       'joint_boss_plan':'首领计划','combined_battle_proposals':'候选提案'}[k]
                emit('战斗',stage+' · '+str(r.get('source') or r.get('quest') or '候选集'))
            elif k=='team_plan':
                area=(r.get('decision_state') or {}).get('area') or area
                emit('战斗',f"第 {r.get('team_no',1)} 队 · "+'、'.join(map(str,r.get('names') or [])))
            elif k=='tag_snapshot':
                emit('战斗','开战快照 · '+str(r.get('enemy') or name(r.get('battle'))))
            elif k in ('battle_end','boss_team_result'):
                title='单队结算' if k=='boss_team_result' else name(r.get('battle'))
                emit('战斗',f"{title} · {r.get('enemy') or ''} · {name(r.get('result'))}"+
                     (f" · {r['game']} 秒" if r.get('game') is not None else ''),
                     '战败' if r.get('result')=='lose' else '')
            elif k=='final_score':
                emit('结算',f"通关估分 {r['score']} · {r.get('chars','?')} 人 · {r.get('relics','?')} 件遗物")
            elif k=='settle':
                emit('结算',f"结算决策 · {r.get('decision')} · 目标 {r.get('want','?')}")
            elif k in WARN:
                emit('异常',k+' · '+str(r.get('why') or r.get('reason') or r.get('error') or '查看记录')[:160],'复查')
        except (ValueError,KeyError,TypeError,IndexError,AttributeError) as exc:
            issues.append(dict(line=line,error=type(exc).__name__))
            scans.clear()
            pending,shadow=None,None
    battle_links(rows)
    from .shop_audit import audit_shops
    audit_shops(rows)
    return dict(run=path.parent.name,sha256=sha256(raw).hexdigest(),issues=issues,rows=rows,
                counts=dict(Counter(x['group'] for x in rows)),recompute=recompute)
