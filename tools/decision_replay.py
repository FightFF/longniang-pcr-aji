"""Local decision viewer, shared between the launcher and standalone exports."""
import argparse
from html import escape
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from longniang_pcr.decision_replay import runs, snapshot, name, card, goods


def h(value):
    return escape(str(value if value is not None else '未知'))


def num(value):
    return f'{value:,.2f}' if isinstance(value,(int,float)) else '·'


def pct(value):
    return f'{value*100:.1f}%' if isinstance(value,(int,float)) else '·'


def table(head, records):
    return '<table><tr>'+''.join(f'<th>{h(c)}</th>' for c in head)+'</tr>'+''.join(
        '<tr>'+''.join(f'<td>{h(c)}</td>' for c in row)+'</tr>' for row in records)+'</table>'


def detail(x):
    r=x['event']
    k=r['kind']
    d=x.get('decision') or {}
    cur=x.get('current') or {}
    body=[]
    if 'comparison' in x:
        cmp=x['comparison']
        body.append(table(['出处','胜负','游戏秒数'],[
            (f"MZQ · 行 {cmp['review_line']}",'胜' if cmp['win'] else '败',num(cmp['seconds'])),
            (f"实战 · 行 {x['line']}",name(r.get('result')),num(r.get('game')))]))
        if cmp['partial']:
            body.append('开战输入不完整')
    if k=='reward_choice':
        scores={o['option']:o for o in (d.get('decisions') or d.get('offers') or []) if 'option' in o}
        shadow={a['slot']:a for a in cur.get('cards') or []}
        values=[]
        for i,c in enumerate(r['options'],1):
            o=scores.get(i-1,{})
            v=shadow.get(i,{})
            levels=f"{c['points_before']} → {c['points_after']}" if c.get('points_before') is not None and c.get('points_after') is not None else ''
            values.append(('已选' if i==r['selected_slot'] else i,card(c),levels,
                           num(o.get('points')),pct(o.get('route_clear')),pct(o.get('boss_clear')),num(v.get('points'))))
        body.append(h(d.get('decision_source') or name(r.get('method'))))
        if d.get('mark_rounds'):
            body.append(table(['每项采样上限','模型首选','累计毫秒'],[
                (step['draws'],step['pick']+1,step['elapsed_ms']) for step in d['mark_rounds']]))
            body.append('预算内采用最后完整轮' if d.get('mark_budget_limited') else '已完成全部采样')
            times=d.get('mark_stage_ms',{})
            body.append(table(['排队','输入','候选','特征','推理','行程复评（毫秒）'],[
                (times.get('queue'),num(times.get('input',0)+times.get('state_input',0)),
                 times.get('candidates'),times.get('features'),times.get('inference'),d.get('route_review_ms'))]))
        body.append(table(['选项','名称','系列点数','当时评分','路线胜率','首领胜率','影子重算'],values))
        old=x.get('recorded_shadow')
        if old:
            body.append('当时影子选择 · '+h(old.get('shadow_slot') or old.get('status')))
        if cur:
            body.append(f"当前排序 · {h(cur.get('base_slot','未重算'))}　当前影子 · {h(cur.get('shadow_slot') or cur.get('status'))}")
    elif k=='shop_plan':
        body.append(f"余额 {h(r.get('coins'))}　{h(r.get('why'))}")
        body.append(table(['货格','商品','状态'],[(i+1,goods(g),name(g[5])) for i,g in enumerate(r['items'])]))
        if cur:
            body.append('当前策略 · '+h(cur.get('action') or cur.get('status'))+'　'+h(cur.get('reason','')))
    elif k in ('combined_review','combined_relay_review'):
        body.append(table(['模型 / 方案','MZQ','秒','敌方余血'],[(m,'胜' if a.get('win') else '败' if a.get('win') is False else '未知',
                     num(a.get('sec')),a.get('enemy_remaining_hp')) for m,a in zip(r.get('tested') or [],r.get('evidence') or []) if isinstance(a,dict)]))
    elif k in ('combined_plan','team_plan','combined_relay_plan','battle_end','boss_team_result','tag_snapshot'):
        team=r.get('names') or r.get('team') or []
        body.append(h('、'.join(map(str,team))))
        if k=='combined_plan':
            body.append(f"预测胜率 {pct(r.get('l1_win'))}　预测耗时 {num(r.get('l1_seconds'))} 秒")
        if k=='combined_relay_plan':
            body.extend(h(f"第 {i} 队 · "+'、'.join(map(str,t))) for i,t in enumerate(r.get('teams') or [],1))
        if r.get('source'):
            body.append('来源 · '+h(r['source'])+'　裁决 · '+h(r.get('judge') or '未记录'))
    elif k=='plan':
        body.append('路线 · '+h(' → '.join(map(str,r.get('path') or []))))
    if k=='shop_done':
        a=x.get('audit',{})
        body.append(table(['进店','商品支出','刷新费','离店','购物分','后续到店'],[
            (a.get('start'),a.get('paid'),a.get('fees'),r.get('coins'),a.get('points'),
             a.get('later') if a.get('completed') else f"已见 {a.get('later',0)} 次，行程未闭合")]))
        body.append(h('、'.join(a.get('problems',[])) or (
            '逐笔对账通过' if a.get('balanced') else '缺少起止余额，无法完整对账')))
        if 'available_points' in a:
            if a.get('scan_lines'):
                body.append('历史扫描 · 行 '+h('、'.join(map(str,a['scan_lines']))))
                body.append(table(['货格','商品','状态'],[(i+1,goods(g),name(g[5])) for i,g in enumerate(a['items'])]))
            body.append(table(['离店货架','可再购分数上限','所需最低金币','折扣系数','刷新状态','单次费用上限'],[
                (a['reason'],a['available_points'],a['min_cost'],a['factor'],a['refresh'],a['refresh_max'])]))
            body.append('只计算当时可买的遗物和随机印记，不含刷新或后续到店收益。')
        else:
            body.append('缺少可核对的离店货架，无法判断是否漏买。')
        body.append(table(['购入'],[(goods(item),) for item in r.get('bought',[]) if isinstance(item,list) and len(item)>=5]))
    return ''.join('<div>'+b+'</div>' for b in body if b)


PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>黎明界 · 决策回放</title><style>
*{box-sizing:border-box}body{margin:auto;max-width:1150px;padding:14px;background:#f2f5f8;color:#203549;font:14px/1.65 "Microsoft YaHei",sans-serif}
h1{font-size:21px;margin:0}small{color:#567085}nav{position:sticky;top:0;background:#f2f5f8;padding:10px 0;display:flex;gap:7px;flex-wrap:wrap;align-items:center;z-index:1}
select,input,button{border:1px solid #cdd9e1;padding:7px;border-radius:6px;background:white;color:inherit}
button,summary{cursor:pointer}button:hover{background:#d8ecea}input[type=search]{flex:1;min-width:140px}
article{border:1px solid #dee6eb;border-radius:9px;background:white;margin:5px 0;overflow:hidden}
summary{display:flex;align-items:center;gap:10px;padding:10px 13px}summary:hover{background:#f5fcfb}
summary:before{content:'›';color:#527184}details[open]>summary:before{content:'⌄'}
time{font:12px monospace;color:#5d7284}em{font-style:normal;color:#087066;background:#e6f6f2;padding:1px 7px;border-radius:5px}
strong{flex:1;font-weight:500;overflow-wrap:anywhere}b{color:#a03c1b}section{padding:6px 18px 14px;overflow:auto}section>div{margin:6px 0}
table{width:100%;border-collapse:collapse;text-align:left}td,th{padding:5px 9px;border-bottom:1px solid #e6ebee}th{background:#eef4f8}
pre{padding:12px;background:#152739;color:#def3ee;font-size:12px;white-space:pre-wrap;word-break:break-all}
@media(max-width:720px){summary{flex-wrap:wrap;gap:5px}strong{flex-basis:100%}body{padding:6px}}
</style><body>"""
SCRIPT = """<script>
const el=id=>document.getElementById(id), rows=Array.from(document.querySelectorAll('article'));
function filter(){
 let n=0;
 for(const r of rows){
  r.hidden=['game','area','group'].some(k=>el(k).value && el(k).value!==r.dataset[k]) ||
    (el('flag').checked && !r.dataset.flag) || !r.textContent.toLowerCase().includes(el('search').value.trim().toLowerCase());
  n+=!r.hidden;
 }
 el('count').textContent=n+' 条';
}
document.querySelector('nav').oninput=filter;
el('reset').onclick=()=>{for(const n of document.querySelectorAll('select,input')){n.value='';n.checked=false}filter()};
filter();
</script></body></html>"""


def shop_overview(rows):
    visits = [x for x in rows if 'audit' in x]
    if not visits:
        return ''
    records = []
    for x in visits:
        a, r = x['audit'], x['event']
        label = '实际末店' if a['last'] else (f"后续 {a['later']} 店" if a['later'] else '未闭合')
        records.append((x['game'],x['area'],a.get('start'),a.get('paid'),a.get('fees'),r.get('coins'),
                        a.get('points'),a.get('available_points'),label,x['flag'] or a.get('reason','货架待核')))
    return (f'<details style="overflow:auto"><summary>全记录商店对账 · {len(visits)} 次离店</summary>'+
            table(['局','区','进店','商品','刷新费','离店','购物分','现货还能买几分','到店情况','复核'],records)+
            '<small>现货分按当时余额计算，不代表整局损失。未结束的行程不判定末店。</small></details>')


def render(data):
    rows=data['rows']
    chunks=[PAGE,'<h1>黎明界 · 决策回放</h1>',h(data['run']),
            f"　{len(rows)} 条记录　{sum(bool(x['flag']) for x in rows)} 条需复查　跳过 {len(data['issues'])} 行",
            '<br><small>记录按时间顺序排列，点开任意一条就能查看原始数据和日志行号。选项从 1 开始编号。回放只根据当时记下的选项和商店商品重新评分，不会重新模拟战斗。</small>',
            shop_overview(rows),'<nav>']
    for key,label in [('game','全部行程'),('area','全部区域'),('group','全部类型')]:
        choices=sorted({x[key] for x in rows if x[key] is not None})
        chunks.append(f'<select id="{key}" aria-label="{label}"><option value="">{label}</option>')
        for c in choices:
            title={'game':f'第 {c} 局','area':f'{c} 区'}.get(key,c)
            chunks.append(f'<option value="{h(c)}">{h(title)}</option>')
        chunks.append('</select>')
    chunks.append('<input id="search" type="search" placeholder="角色、遗物 ID、敌人或事件"><label><input type="checkbox" id="flag">只看复查</label><button id="reset">重置</button><small id="count"></small></nav>')
    for x in rows:
        r=x['event']
        t=int(x['time'] or 0)
        context=f"第 {x['game']} 局 · {x['area'] or '?'} 区"
        if r.get('n') is not None and x['group']=='战斗':
            context+=f" · 战 {r['n']}"+(f" / 尝试 {r['attempt']+1}" if type(r.get('attempt')) is int else '')
        attrs=' '.join(f'data-{k}="{h(x[k])}"' for k in ('area','game','group','flag'))
        try:
            body=detail(x)
        except (KeyError,ValueError,TypeError,AttributeError,IndexError):
            body='旧版字段缺失，参见原记录。'
        raw=h(json.dumps(x,ensure_ascii=False,indent=2))
        chunks.append(f'<article {attrs}><details><summary><time>{t//60:02}:{t%60:02}</time><small>{h(context)}</small><em>{x["group"]}</em><strong>{h(x["title"])}</strong><b>{h(x["flag"])}</b></summary><section>{body}<details><summary>原始记录 · 第 {x["line"]} 行 · {h(r["kind"])}</summary><pre>{raw}</pre></details></section></details></article>')
    chunks.extend(['<small>日志 SHA256 · '+h(data['sha256'])+'</small>',SCRIPT])
    return ''.join(chunks)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run',nargs='?')
    parser.add_argument('--recorded-only',action='store_true')
    args=parser.parse_args()
    files=runs(ROOT)
    selected=args.run or next(iter(files),None)
    if selected not in files:
        parser.error('找不到运行记录')
    data=snapshot(files[selected],not args.recorded_only)
    output=ROOT/'logs'/'replays'
    output.mkdir(exist_ok=True)
    base=output/(selected+'_'+data['sha256'][:10]+('_original' if args.recorded_only else ''))
    for ext,content in [('.html',render(data)),('.json',json.dumps(data,ensure_ascii=False))]:
        path=base.with_suffix(ext)
        path.write_text(content,encoding='utf8')
        print(path)
