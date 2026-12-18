"""Read explicit evidence from the combat HUD; never persist its pixels."""
import re
import unicodedata
import numpy as np

from .. import ocr
from .pages import to_norm
from .cards import BATTLE_HP, SLOTS


def party_tp(img, members):
    """Match a horizontal blue fill below each portrait's HP strip."""
    norm = to_norm(img)
    x0, step, width, _, bottom = BATTLE_HP
    for member in members:
        x = x0 + step * (member["slot"] - 1)
        strip = norm[bottom:bottom+22, x:x+width].astype(np.int16)
        b, g, r = strip.transpose(2, 0, 1)
        blue = (b > 145) & (b-r > 65) & (g > 65) & (b-g > 12)
        ends = []
        for line in blue:
            if not line[:3].any():
                continue
            start = int(line.argmax())
            empty = np.flatnonzero(~line[start:])
            end = start + int(empty[0]) if empty.size else width
            if end >= 4 and not line[end+2:].any():
                ends.append(end)
        ratio = None
        if len(ends) >= 3 and max(ends)-min(ends) <= 3:
            ratio = round(float(np.median(ends)) / width, 3)
        member.update(tp_ratio=ratio, tp_full=None if ratio is None else ratio == 1,
                      ub_ready=False if ratio is not None and ratio < 1 else None)
    candidates = {m["slot"]: m for m in members if m["state"] == "alive" and m["ub_ready"] is None}
    if candidates:
        for text, (x, _, w, _), confidence in ocr.read_items(norm[bottom-150:bottom-10, x0:x0+(SLOTS-1)*step+width]):
            if confidence < .9 or text.strip().upper() not in ("UB READY", "READY", "可发动", "可释放"):
                continue
            center = x + w/2
            slot = int(center // step) + 1
            if slot in candidates and center % step < width:
                candidates[slot]["ub_ready"] = True


def read(img, enemy, maximum):
    header = to_norm(img)[:160, :1020]
    items = ocr.read_items_or_none(header)
    evidence = []
    fractions, hp_pairs, shields = set(), set(), set()
    rows = [(unicodedata.normalize("NFKC", text).replace(" ", "").replace(",", ""),
             box) for text, box, confidence in items or () if confidence >= .86]
    names = [box for text, box in rows if enemy and enemy in text]
    for text, (x, y, w, h) in rows:
        near_name = any(abs(y - by) <= 75 and x < bx + bw + 450 and x + w > bx - 100
                        for bx, by, bw, bh in names)
        pair = re.search(r"(?<!\d)(\d+)/(\d{5,})(?!\d)", text)
        hp_label = bool(re.search(r"(?:HP|生命值?|血量)", text, re.I))
        if pair and int(pair[2]) > 0 and (int(pair[2]) == maximum or near_name and hp_label):
            if int(pair[1]) <= int(pair[2]):
                current, maximum_hp = int(pair[1]), int(pair[2])
                hp_pairs.add((current, maximum_hp))
                fractions.add(round(current / maximum_hp, 4))
                evidence.append(text)
        pct = re.fullmatch(r"(?:(?:剩余|剩餘)?(?:HP|生命值?|血量)[:：]?)?(\d+(?:\.\d+)?)%", text, re.I)
        if pct and near_name and float(pct[1]) <= 100:
            fractions.add(round(float(pct[1]) / 100, 4))
            evidence.append(text)
        if near_name:
            if re.fullmatch(r"(?:护盾|護盾|屏障)(?:消失|解除|破碎|已破)", text):
                shields.add(False)
                evidence.append(text)
            elif re.fullmatch(r"(?:获得|獲得|展开|展開)(?:护盾|護盾|屏障)|(?:护盾|護盾|屏障)(?:生效|中)", text):
                shields.add(True)
                evidence.append(text)
    current, maximum_hp = next(iter(hp_pairs)) if len(hp_pairs) == 1 and len(fractions) == 1 else (None, None)
    return dict(boss_hp=current, boss_max_hp=maximum_hp,
                boss_hp_ratio=next(iter(fractions)) if len(fractions) == 1 else None,
                shield=next(iter(shields)) if len(shields) == 1 else None,
                evidence=evidence, ocr_available=items is not None)
