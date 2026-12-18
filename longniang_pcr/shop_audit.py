"""Reconcile recorded shop receipts without feeding future visits into planning."""
from itertools import groupby


def shelf(plan, coins):
    from .shopplan import goods_of, SHOP_REFRESH_COSTS

    # Each visible slot can be bought once. Keep the cheapest basket at each score.
    costs = {0: 0}
    for item in goods_of(plan['items'], map(tuple, plan.get('skip', []))):
        for score, cost in list(costs.items()):
            total = cost + item.price
            if total <= coins:
                key = score + item.points
                costs[key] = min(costs.get(key, total), total)
    score = max(costs)
    states = [item[5] for item in plan['items']]
    if score:
        reason = '有可买现货'
    elif 'buy' in states:
        reason = '无符合策略且买得起的商品'
    elif states and all(s == 'sold' for s in states):
        reason = '已售罄'
    elif 'poor' in states and set(states) <= {'poor', 'sold'}:
        reason = '余钱不足'
    else:
        return {}
    n = plan['refreshes']
    limit = plan.get('refresh_max')
    if n >= len(SHOP_REFRESH_COSTS) or (limit is not None and SHOP_REFRESH_COSTS[n] > limit):
        refresh = '刷新到限'
    elif not plan.get('can_refresh'):
        refresh = '不可刷新'
    else:
        refresh = '可刷新' if SHOP_REFRESH_COSTS[n] <= coins else '刷新费不足'
    return dict(available_points=score, min_cost=costs[score], reason=reason,
                refresh=refresh, factor=plan.get('factor'), refresh_max=limit)


def scanned_plan(done, scans, last_action):
    # Area 4 has three rows. The middle view overlaps both other views.
    tail = [(line, r) for line, r in scans if line > last_action
            and r.get('area') == done['area'] and r['coins'] == done['coins']]
    if not tail or tail[-1] != scans[-1]:
        return None
    line, bottom = tail[-1]
    items = bottom['items']
    if len(items) != 6 or (bottom.get('rows') or [0])[-1] <= 490:
        return None
    lines = [line]
    if done['area'] == 4:
        top = next(((n, s) for n, s in reversed(tail[:-1]) if len(s['items']) == 3), None)
        if not top:
            return None
        items = top[1]['items'] + items
        lines.insert(0, top[0])
    return dict(items=items, skip=done.get('skipped', []), refreshes=done['refreshes'],
                can_refresh=bottom.get('refresh'), scan_lines=lines)


def reconcile(done, events, scans, last_action):
    from .strategy import SHOP_POINTS

    buys = [r['item'] for r in events if r['kind'] == 'shop_buy']
    fees = [r['cost'] for r in events if r['kind'] == 'shop_refresh']
    start, left = done.get('start_coins'), done.get('coins')
    if start is None and scans and scans[0][1].get('area') == done.get('area'):
        start = scans[0][1]['coins']
    paid = sum(item[4] for item in buys)
    points = sum(SHOP_POINTS.get(item[0], 0) for item in buys)
    problems = []
    balance = start
    for event in events:
        if balance is None:
            break
        if event['kind'] == 'shop_buy':
            balance -= event['item'][4]
            observed = event.get('left')
        elif event['kind'] == 'shop_refresh':
            observed = event.get('have')
            if observed is not None and observed != balance:
                problems.append('刷新前余额不符')
                break
            balance -= event['cost']
            observed = None
        else:
            observed = event.get('coins')
        if balance < 0 or (observed is not None and observed != balance):
            problems.append('逐笔余额不符')
            break
    if done.get('unresolved'):
        problems.append('待核实扣款')
    if buys != done.get('bought') or points != done.get('purchase_points', points):
        problems.append('商品回执不符')
    if len(fees) != done.get('refreshes') or sum(fees) != done.get('refresh_cost', sum(fees)):
        problems.append('刷新回执不符')
    if paid + sum(fees) != done.get('spent'):
        problems.append('消费合计不符')
    if start is not None and left is not None and start - left != done['spent']:
        problems.append('余额不符')
    audit = dict(start=start, paid=paid, fees=sum(fees), points=points, problems=problems,
                 balanced=not problems and start is not None and left is not None)
    plan = events[-1] if events else {}
    if (not problems and left is not None and plan.get('kind') == 'shop_plan'
            and plan.get('act') == 'leave' and plan.get('coins') == left
            and plan.get('area') == done.get('area') and plan.get('refreshes') == done.get('refreshes')):
        audit.update(shelf(plan, left))
        audit['source'] = '离店计划'
    elif not problems and left is not None and not any(r['kind']=='shop_plan' for r in events):
        recovered = scanned_plan(done, scans, last_action)
        if recovered:
            audit.update(shelf(recovered, left))
            audit.update(source='历史扫描', scan_lines=recovered['scan_lines'], items=recovered['items'])
    return audit


def audit_shops(rows):
    for _, group in groupby(rows, key=lambda row: row['game']):
        visits, events = [], []
        last_action = 0
        ended = False
        for row in group:
            r = row['event']
            kind = r['kind']
            if kind == 'done':
                ended = bool(r.get('ok') or r.get('cleared') or r.get('retreat_confirmed'))
            elif kind in ('shop_plan', 'shop_buy', 'shop_refresh', 'shop_buy_unresolved',
                          'shop_plan_fallback', 'shop_buy_cancel', 'shop_refresh_replan'):
                events.append(r)
                last_action = row['line']
            elif kind == 'shop_done':
                try:
                    row['audit'] = reconcile(r, events, row.pop('scans', []), last_action)
                except (KeyError, ValueError, TypeError, IndexError, ImportError):
                    row['audit'] = dict(problems=['记录不完整'], balanced=False)
                visits.append(row)
                events = []
        for i, row in enumerate(visits):
            a = row['audit']
            later = len(visits) - i - 1
            last = ended and not events and not later
            a.update(later=later, last=last, completed=ended and not events)
            if last:
                row['title'] += ' · 实际末店'
            if a['problems']:
                row['flag'] = '账目待核'
            elif a.get('available_points'):
                if last:
                    row['flag'] = '末店仍可买'
                elif later:
                    a['reason'] = '留钱后再次到店'
            row['title'] += ' · ' + a.get('reason', '货架待核')
