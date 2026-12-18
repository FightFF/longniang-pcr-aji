"""三列角色一览定位。列表只估位置，强化页复核身份后才允许写入。"""
import cv2
import numpy as np

from .. import chars, unique_equipment
from ..runner import Halt
from ..vision import cards
from ..vision.pages import to_norm


def pending(book):
    result = []
    for i, g in enumerate(book.sightings):
        slots = (g.get("training") or {}).get("unique") or {}
        if not g.get("name") or not {"1", "2"} <= slots.keys() or unique_equipment.pending(slots):
            result.append(i)
    return result


def checkpoint(book):
    progress = book.scan.get("progress") or {}
    order = progress.get("order", [])
    if not isinstance(order, list) or not order or any(
            type(i) is not int or not 0 <= i < len(book.sightings) for i in order):
        raise Halt("没有可用的角色断点，请先扫描角色。仅需补漏时请选择「补采未确认项」。")
    for key, i in (("first", order[0]), ("last", order[-1])):
        if cards.same_card(chars._dec(progress.get(key, "")), book.sightings[i]["fp"]) < .98:
            raise Halt("断点与当前头像库不一致，请重新扫描角色。")
    return order.copy()


def record(book, order, index):
    if not order:
        book.scan["progress"] = {"first": chars._enc(book.sightings[index]["fp"]), "order": order}
    order.append(index)
    book.scan["progress"].update(order=order, last=chars._enc(book.sightings[index]["fp"]))


def thumb(frame):
    hsv = cv2.cvtColor(frame[90:625, 1200:1250], cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (96, 80, 160), (120, 255, 255))
    hits = [int(y+90) for x,y,w,h,a in cv2.connectedComponentsWithStats(mask)[2][1:]
            if 12 <= x <= 34 and 7 <= w <= 15 and 18 <= h <= 180 and a >= 130]
    return hits[0] if len(hits) == 1 else None


def displacement(before, after):
    # Only compare the artwork. Exclude the scrollbar, floating actions and menu.
    scores = cv2.matchTemplate(after[112:591, 104:1100], before[508:585, 104:1100],
                               cv2.TM_CCOEFF_NORMED)[:, 0]
    y = int(scores.argmax())
    return 396-y if scores[y] >= .76 else None


def row_pitch(frame):
    # Correlate the gutters between columns, not the different illustrations.
    estimates = []
    for left in (424, 810):
        band = frame[:, left:left+36]
        scores = cv2.matchTemplate(band[298:425], band[110:222], cv2.TM_CCOEFF_NORMED)
        if scores.max() >= .65:
            estimates.append(188 + int(scores.argmax()))
    return min(estimates) if estimates and all(192 <= p <= 198 for p in estimates) else 195


def _swipe(flow, down):
    w,h = flow.dev.size
    x = w * .48
    start,end = (195, 548) if down else (548, 195)
    flow.human.swipe((x, h*start/720), (x, h*end/720), duration=.45, hold_end=.23)
    flow._wait(.20)
    last = to_norm(flow._shot())
    for _ in range(9):
        flow._wait(.12)
        img = flow._shot()
        now = to_norm(img)
        if thumb(now) is not None and cv2.absdiff(now[130:580:4,100:1100:4],
                                                   last[130:580:4,100:1100:4]).mean() < 3:
            return now
        last = now
    flow._halt(img, "角色列表滑动后未稳定或滚动条不可见，已保留断点")


def open_near(flow, img, position):
    frame = to_norm(img)
    if "览" not in flow._title(img) or thumb(frame) is None:
        flow._halt(img, "请打开三列「角色一览」，选择全部角色并保持原排序")
    # Reset to the top before counting rows. Near the top the thumb can round to the same pixel.
    stalled = 0
    for _ in range(130):
        prev = frame
        frame = _swipe(flow, True)
        if displacement(prev, frame) == 0:
            if thumb(frame) <= 110:
                break
            stalled += 1
            if stalled >= 3:
                raise Halt("角色列表无法向上滚动，请检查遮挡或筛选")
        else:
            stalled = 0
    else:
        raise Halt("角色列表没有回到顶部，请检查排序或筛选")
    row, col = divmod(position, 3)
    y = 198 + row*row_pitch(frame)
    for _ in range(130):
        if y <= 528:
            break
        prev = frame
        frame = _swipe(flow, False)
        moved = displacement(prev, frame)
        if moved is None or moved < 8:
            # Start from an earlier visible card, never blindly click the expected row.
            flow.log.say("  列表位移无法继续确认，改用强化页头像查找。")
            col, y = 0, 210
            break
        y -= moved
    else:
        raise Halt("角色列表定位超出范围")
    img = flow._shot()
    current = to_norm(img)
    if ("览" not in flow._title(img) or thumb(current) is None
            or displacement(frame, current) != 0 or not 125 <= y <= 528):
        flow._halt(img, "角色列表位置已变化，取消点击")
    x = (230, 625, 1020)[col]
    flow._tap((x-14,y-9,28,18), "打开候选角色核对头像")
    flow._wait(.35)


def seek(flow, position, target, avatar):
    img = flow._shot()
    if avatar(to_norm(img)) is None:
        open_near(flow, img, position)
    first = None
    for _ in range(601):
        flow.stop.check()
        pair = flow._until(lambda _, frame: avatar(frame) is not None, timeout=3)
        if not pair:
            raise Halt("未进入角色强化页，请检查筛选或手动打开目标角色后重试")
        fp = avatar(pair[1])
        flow._wait(.15)
        current = avatar(to_norm(flow._shot()))
        if cards.same_card(current, fp) < .9:
            raise Halt("角色头像不稳定，未写入数据")
        if min(cards.same_card(current, target), cards.same_card(fp, target)) >= chars.SAME_SIGHT:
            if sum(cards.same_card(current, g["fp"]) >= chars.SAME_SIGHT
                   for g in flow.chars.sightings) != 1:
                raise Halt("存在相似头像，无法唯一确认目标，已停止")
            flow.log.say("  已确认目标头像。")
            return
        if first is None:
            first = fp
            flow.log.say("  顺序有变化，逐个核对头像，跳过非目标角色的练度。")
        elif cards.same_card(first, fp) >= .9:
            break
        if flow._next_character(fp) is None:
            break
    raise Halt("未找到目标头像，请检查是否切换账号、头像或筛选条件。已保留记录。")
