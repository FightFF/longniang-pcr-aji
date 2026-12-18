import json
import sqlite3
import sys
from contextlib import ExitStack, closing
from dataclasses import asdict
from pathlib import Path
from statistics import mean
from time import perf_counter

import argparse
import gzip
import hashlib
import tempfile
parser = argparse.ArgumentParser(description="Generate account ability profiles and replay optional local decision logs.")
parser.add_argument("--scan", type=Path, help="JSON with a roster array of name/training records")
parser.add_argument("--owned", type=Path, help="Optional portrait catalogue")
parser.add_argument("--account", type=Path, help="Separate account-wide growth scan")
parser.add_argument("--ex", type=Path, help="Optional observed_ex JSON mapping from full character scan")
parser.add_argument("--output", required=True, type=Path)
parser.add_argument("--audit-all", action="store_true", help="Independently time all candidate simulations")
parser.add_argument("--live-settings", action="store_true", help="Use the running installation's growth settings")
parser.add_argument("logs", nargs="*", type=Path)
parser.add_argument("--build-loans", action="store_true", help="Generate the distributable CN NPC score table")
args = parser.parse_args()
if not args.build_loans and not args.scan:
    parser.error("--scan is required for account profiles")
repo = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(repo))
runtime = Path(__file__).resolve().parent / "runtime"
sys.path.insert(0, str(runtime))
from longniang_pcr import abilities, ability_preview, chars, recruit, relic_combat, knight
from longniang_pcr import alpha, config, recruit_policy
if args.live_settings:
    from functools import partial
    config.load = partial(config.load, repo)
from snapshot import snapshot, merge_equipment
from skill_metrics import extract
from cn_actions import skills
from panel import account_panel, load_panels, training_deltas

def load(file):
    return json.loads(file.read_text(encoding='utf-8-sig'))

panel_only = args.live_settings and not args.logs and not args.build_loans
if panel_only:
    data = load_panels(repo / "data")
    reference_data = load_panels(repo / "data")
else:
    from longniang_pcr import battle

    data = battle.Data(repo / "data/battle.json")
    reference_data = battle.Data(repo / "data/battle.json")
guidebook = load(repo/'data/counters.json')['enemies']
book = chars.CharBook(args.owned,chars.load_table(repo/'data'))
out = args.output
out.mkdir(parents=True,exist_ok=True)
sources = args.logs
preview = {}
decisions = []
teams = []
bench = []
evidence = []
stage = next(iter(data.stages))

def player(name, loan, mods, cache):
    key = name,loan
    if key not in cache:
        personal = {k:mods[k] for k in ('observed_ex','observed_training','mastery_slots','knight') if k in mods}
        if loan:
            personal = {"knight": {}}
        source = reference_data if loan else data
        if panel_only:
            actor = account_panel(source, name, loan, personal, stage)
            reference = None if loan else account_panel(reference_data, name, False, {
                "mastery_slots": personal.get("mastery_slots")}, stage).st
        else:
            actor = battle.Battle(source, [name], stage, {**personal, 'unlisted': [name] if loan else []}).ours[0]
            reference = None if loan else battle.Battle(reference_data, [name], stage, {
                'knight': {}, 'mastery_slots': personal.get('mastery_slots')}).ours[0].st
        u = source.units[name]
        ev = ability_preview.rotation(actor,u,data.timing.get(str(u['id']),{}))
        unit = recruit.unit(book,None,{},name,abilities.official_role(name),data.attrs.get(name))
        unit.unlisted = loan
        unit.abilities = ability_preview.scores(name,loan,ev,personal.get('mastery_slots'),actor.st,reference)
        if not loan:
            ability_preview.apply_skill_change(unit.abilities, u.get('support_change', {}))
        cache[key] = unit,ev
    return cache[key]

def value(names, mods, outside, cache, road, guide, *, legacy=False):
    units = [player(n,n in outside,mods,cache)[0] for n in names]
    if legacy:
        from dataclasses import replace
        units = [replace(u,abilities=abilities.profile(u.name,u.unlisted)) for u in units]
    return abilities.team_value(units,'multi' if road else guide.get('targets','single'),
                                {**guide,'road_opening':road,'boss':not road,'relic_mods':mods})

if args.build_loans:
    table = {}
    cache = {}
    for name in abilities._dataset()['profiles']:
        if not data.units[name].get('loan'):
            raise ValueError(f"Missing CN labyrinth NPC template for {name}")
        table[name] = player(name, True, {}, cache)[0].abilities
    (out/'ability_loan_scores.json').write_text(json.dumps(table, ensure_ascii=False, indent=1), encoding='utf8')
    sys.exit(0)

# Account snapshot is exported separately; do not use today's equipment to explain old choices.
scan = load(args.scan)
progress, equipment = snapshot(scan, load(args.ex) if args.ex else None)
if not progress:
    parser.error("scan roster is empty")
growth_scan = load(args.account) if args.account else scan.get('account') or scan.get('scan') or {}
account, slots = knight.merge_settings(growth_scan, knight.profile(knight.settings() if args.live_settings else {}))
if panel_only:
    # Match the live journey's confirmed nodes and its default for unscanned accounts.
    snapshot_alpha = alpha.for_run(growth_scan)
    if snapshot_alpha['status'] != 'complete':
        raise ValueError('阿尔法记录冲突，请核对强化前置和三路合流')
    account = {**account, 'alpha_activated_node_ids': snapshot_alpha['active_ids']}
account_mods = {'observed_training':progress, 'observed_ex':equipment, 'knight':account, 'mastery_slots':slots}
original = data.units.copy()
start = perf_counter()
with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
    db_file=Path(tmp)/'master.db'
    # The account label tables and the current battle simulator can use different CN snapshots.
    digest = load(repo/'data/battle.json')['player_database_sha256']
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
        raise ValueError("Invalid battle projection digest")
    ref = repo / 'reference-data'
    linked = ref / f'ability-cn-{digest[:12]}.db.gz'
    selected = linked if linked.is_file() else ref / 'lab-mark-cn.db.gz'
    raw = gzip.decompress(selected.read_bytes())
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("CN database and battle projection do not match")
    db_file.write_bytes(raw)
    db = stack.enter_context(closing(sqlite3.connect(db_file.as_uri()+'?mode=ro',uri=True)))
    db.row_factory = sqlite3.Row
    for name,unit in original.items():
        training = progress.get(name,{})
        if training.get('rank')==unit['st']['rank']:
            adjusted=training_deltas(db,unit,training)
            unit={**unit,'st':adjusted['st']}
            data.units[name]=unit
        slots = training.get('unique',{})
        if not slots and 'star' not in training and 'level' not in training:
            continue
        row = db.execute('select * from unit_skill_data where unit_id=?',(unit['id'],)).fetchone()
        if row:
            stats = {**unit['st'], 'star': training.get('star',unit['st']['star']),
                     'lv': training.get('level',unit['st']['lv'])}
            template = {r[0] for r in db.execute('select equip_slot from unit_unique_equipment where unit_id=?',(unit['id'],))}
            flags = [slots.get(str(i),{}).get('equipped', i in template) for i in (1,2)]
            data.units[name] = {**unit,'sk':skills(db,row,stats,flags)}
            selected = data.units[name]['sk']
            template_skills = original[name]['sk']
            if selected != template_skills:
                def support(skill_map):
                    ids = {0 if k == 'ub' else int(k): v['id'] for k,v in skill_map.items() if v}
                    return extract(db, unit['id'], stats['lv'], {}, {
                        'patk': stats.get('atk', 0), 'matk': stats.get('matk', 0)}, skills=ids)[0]
                before, after = support(template_skills), support(selected)
                data.units[name]['support_change'] = {
                    tag: (old, after[tag]) for tag,old in before.items()
                    if tag not in ('d1','d3') and old is not None and after[tag] is not None and old != after[tag]}
cache = {}
loan_table = load(repo/'data/ability_loan_scores.json') if args.live_settings and not sources else None
for n in abilities._dataset()['profiles']:
    if loan_table is not None and n not in progress:
        preview[n] = {'borrowed':True,'scores':loan_table[n],'rotation':None}
        continue
    unit,ev = player(n,n not in progress,account_mods,cache)
    preview[n] = {'borrowed':unit.unlisted,'scores':unit.abilities,'rotation':asdict(ev) if ev else None}
build = perf_counter()-start
data.units = original
for src in sources:
    es = [json.loads(line) for line in src.read_text(encoding='utf8').splitlines() if line.strip()]
    outside = set()
    known_equipment = {}
    mods = {}
    items = {}
    points = {}
    hud = {}
    for i,e in enumerate(es):
        k = e['kind']
        if k=='hud':
            hud=e
        if k in ('relic_gain', 'relic_identified'):
            if e.get('id'):
                rid=e['id']
                items[rid]=items.get(rid,0)+e.get('quantity',1)
            if e.get('series') and e.get('points') is not None:
                points[e['series']]=e['points']
        if k=='relic_summary':
            points.update({series: row['points'] for series,row in e['series'].items()})
        if k=='estimate':
            merge_equipment(known_equipment, e['mods'].get('observed_ex', {}))
            mods={**e['mods'], 'observed_ex':known_equipment}
            outside.update(mods.get('unlisted',[]))
        if k == 'recruit' and e.get('reward_policy') == 'account-v1':
            trial = e.get('team_trial') or {}
            selected = e['original_pick']
            if 'road' in trial and 'boss' in trial:
                if e['roster_trial']:
                    selected = recruit_policy.select_reward(selected, e['trial_indices'], trial, e['known_boss'])
                else:
                    selected = recruit_policy.confirmed_team_reward(selected, trial)
            names = e['names']
            decisions.append(dict(run=src.stem,t=e['t'],offers=names,actual=names[e['pick']],
                                  new=names[selected],source='recorded_pre_click_trials'))
            continue
        if k=='recruit' and e.get('team_trial'):
            names=e['names']
            if len(set(names))!=3 or not all(n in data.units for n in names):continue
            # Old independent-roster logs saved the preliminary filter only.
            # A fielded lineup for each offer below proves it was available.
            indices = list(range(len(names)))
            eligible = names
            if not eligible or 'original_pick' not in e:continue
            initial = names[e['original_pick']]
            if initial not in eligible:
                initial = eligible[0]
            current = {key:mods[key] for key in ('observed_ex','observed_training','knight','mastery_slots') if key in mods}
            current.update(relic_combat._effects(tuple(items.items()),tuple(points.items()),hud.get('chars') or 0,hud.get('coins') or 0))
            cache={}
            models = [{}, {}]
            scenes=[s for s in ('road','boss','later_boss') if s in e['team_trial']]
            for scene in scenes:
                trial=e['team_trial'].get(scene,{})
                rows=trial.get('rows',[])
                if len(rows)!=3 or not all(row.get('fielded_lineups') for row in rows): break
                outside.update(row['name'] for row in rows if row.get('outside'))
                guide=guidebook.get(e.get('later_boss_guide' if scene=='later_boss' else 'boss_guide'),{}) if scene!='road' else {}
                rank=[]
                base_rank=[]
                for row in rows:
                    lineups=row['fielded_lineups']
                    if any(n not in data.units for team in lineups for n in team):break
                    if len(lineups)!=len(trial['team_rows']):break
                    for legacy, ranking in ((False, rank), (True, base_rank)):
                        from dataclasses import replace
                        gains = []
                        baselines = []
                        gain = 0
                        for team,meta in zip(lineups,trial['team_rows']):
                            before = meta['lineup']
                            context = {**guide,'side':meta.get('side'),'targets':meta.get('targets'),
                                       'boss':scene!='road','road_opening':scene=='road'}
                            units = {n:player(n,n in outside,current,cache)[0] for n in set(before+team)}
                            if legacy:
                                units = {n:replace(u,abilities=abilities.profile(n,u.unlisted)) for n,u in units.items()}
                            evaluator = recruit._TrialRow(meta['team'],meta['side'],meta['targets'],meta['profile'],context,units)
                            before_gap, before_score = evaluator.evaluate(before)
                            baselines.append((before_gap,before_score))
                            after_gap, after_score = evaluator.evaluate(team)
                            gains.append(tuple(a-b for a,b in zip(before_gap,after_gap)))
                            gain += after_score - before_score
                        gain = round(gain, 3)
                        zero = (0,)*len(trial['gap_fields'])
                        neutral = ((zero,)*len(gains),0)
                        ordered = tuple(gains[j] for j in recruit.weakest_first(baselines))
                        result = max(neutral,(ordered,gain)) if min(gains)>=zero else neutral
                        ranking.append((result, dict(gap_gain=next((v for v in ordered if v > zero), None)
                                                     if result > neutral else None,
                                                     gain=result[1], fielded_delta=gain if min(gains)>=zero else None)))
                if len(rank)!=3:break
                for model, options in zip(models, (rank, base_rank)):
                    highest = max(options[j][0] for j in indices)
                    model[scene] = dict(rows=[row for _,row in options],
                                        best=[j for j in indices if options[j][0]==highest])
            if all(len(model)==len(scenes) and 'boss' in model and 'road' in model for model in models):
                new, control = [names[recruit_policy.select_reward(names.index(initial), indices, model,
                                      bool(e.get('boss_guide')))] for model in models]
                old=names[e['pick']]
                observed=next((event for event in es[i+1:] if event['kind'] in ('joined','recruit','battle_start')),None)
                if not observed or observed['kind']!='joined' or [old,'known'] not in observed['names']:continue
                decisions.append(dict(run=src.stem,t=e['t'],offers=names,actual=old,new=new,old_tags=control,source="archived_candidate_lineups"))
        if k!='battle_end' or not isinstance(e.get('est'),dict):continue
        est=e['est']
        played=e.get('team') or []
        if len(set(played))!=5 or set(played)!=set(est.get('pick',[])):continue
        choice={tuple(sorted(t)):t for t in [est['pick'],est.get('rule',[]),
                *(r['names'] for r in (est.get('guide') or {}).get('comparisons',[]))]
                if len(t)==5 and all(n in data.units for n in t)}
        if len(choice)<2:continue
        stage_id=est['stage']
        if stage_id not in data.stages:continue
        config = {k:v for k,v in est['mods'].items()
                  if k in ('knight','mastery_slots','observed_training','observed_ex','unlisted')}
        config.update(relic_combat._effects(tuple(items.items()), tuple(points.items()),
                                            hud.get('chars') or 0, hud.get('coins') or 0))
        battle_equipment = {n:list(items) for n,items in known_equipment.items()}
        merge_equipment(battle_equipment, config.get('observed_ex', {}))
        config['observed_ex'] = battle_equipment
        guide=guidebook.get(e.get('enemy'),{})
        cache={}
        began=perf_counter()
        ranked=sorted(choice.values(),key=lambda team:value(team,config,set(config.get('unlisted',[])),cache,False,guide),reverse=True)
        tag_seconds=perf_counter()-began
        legacy_first=max(choice.values(),key=lambda team:value(team,config,set(config.get('unlisted',[])),cache,False,guide,legacy=True))
        def run(team):
            sim=battle.Battle(data,team,stage_id,config)
            result=sim.run()
            return result,sim
        ran=[]
        t=perf_counter()
        finalists=[run(team) for team in ranked[:2]]
        if not any(result.win for result,_ in finalists):
            for team in ranked[2:]:
                finalists.append(run(team))
                if finalists[-1][0].win:
                    break
        shortlist_seconds=tag_seconds+perf_counter()-t
        ran=[result for result,_ in finalists]
        audit={}
        if args.audit_all:
            t=perf_counter()
            all_results=[run(team)[0] for team in ranked]
            audit=dict(full_seconds=perf_counter()-t, full_count=len(all_results),
                       missed_win=not any(r.win for r in ran) and any(r.win for r in all_results))
        for team in ranked:
            if set(team)==set(played):
                index=ranked.index(team)
                r,sim=finalists[index] if index<len(finalists) else run(team)
                total=sum(r.dealt.values())
                report=next((event for event in es[i+1:] if event['kind'] in ('damage_report','battle_start','battle_end')),None)
                shares=(report or {}).get('shares') or {}
                if set(shares)==set(team) and total and (report or {}).get('matched')==5:
                    evidence.append(dict(enemy=e['enemy'],actual_top=max(shares,key=shares.get),
                        model_top=max(r.dealt,key=r.dealt.get),share_mae_pp=100*mean(abs(r.dealt[n]/total-shares[n]) for n in team),
                        scene=e.get('battle'),stage=stage_id,run=src.stem,t=e['t'],
                        actual_win=e['result']=='win',sim_win=r.win,actual_seconds=e.get('game'),sim_seconds=r.time,
                        actual_shares=shares,sim_shares={n:r.dealt[n]/total for n in team},
                        damage_residual_pp={n:round(100*(shares[n]-r.dealt[n]/total),2) for n in team},
                        ub_counts={a.name:a.ub_count for a in sim.ours if not a.summoner}))
        winner=max(range(len(ran)), key=lambda j: (
            ran[j].win, -ran[j].time if ran[j].win else -ran[j].left, -len(ran[j].deaths)))
        teams.append(dict(run=src.stem,t=e['t'],enemy=e['enemy'],actual=played,actual_result=e['result'],old_tag_first=legacy_first,
                          actual_seconds=e.get('game'),new=ranked[winner],tag_first=ranked[0],
                          candidates=len(ranked),sim_win=ran[winner].win))
        bench.append(dict(candidates=len(ranked),shortlist_count=len(ran),shortlist_seconds=shortlist_seconds,
                          tag_seconds=tag_seconds,**audit))
report=dict(build_seconds=build,profiles=len(preview),usable_rotations=sum(bool(v['rotation']) for v in preview.values()),
            decisions=decisions,teams=teams,played_evidence=evidence,bench=bench)
for filename,content in [('ability-preview-profiles.json',preview),('ability-preview-replay.json',report)]:
    (out/filename).write_text(json.dumps(content,ensure_ascii=False,indent=1),encoding='utf8')
print(build,len(preview),report['usable_rotations'],len(decisions),len(teams),len(evidence))
