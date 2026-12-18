"""特别装备页的三个图标。在标签测试版中随本地图集启用。"""
import json
import re
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

DATA = Path(__file__).resolve().parents[1] / "data"
SLOTS = ((169,224), (334,143), (499,225))


@lru_cache(maxsize=1)
def samples():
    with np.load(DATA/"ex_test_affix_samples.npz") as src:
        return dict(src)


def matches(frame, patch, x, y):
    h,w = patch.shape[:2]
    region = frame[y-6:y+h+6,x-6:x+w+6]
    scores = cv2.matchTemplate(region,patch,cv2.TM_CCOEFF_NORMED)
    return float(scores.max())


def selected(frame):
    hits = [i for i,(x,y) in enumerate(SLOTS) if matches(frame,samples()["corner"],x-61,y-54)>.85]
    if len(hits)==1:
        return hits[0]
    # The detail panel follows the selected slot even while its corner is faint.
    large = cv2.resize(frame[214:344,647:777],(64,64),interpolation=cv2.INTER_AREA)
    detail = large[20:46,15:50]
    if detail.std(axis=(0,1)).max()<15:
        return None
    scores = []
    for i,(x,y) in enumerate(SLOTS):
        icon = cv2.resize(frame[y-49:y+49,x-49:x+49],(64,64),interpolation=cv2.INTER_AREA)
        scores.append((matches(icon,detail,15,20),i))
    best, second, _ = sorted(scores,reverse=True)
    return best[1] if best[0]>.85 and best[0]-second[0]>.10 else None


def affixes(frame):
    from . import ocr
    rows = []
    for y in (421,455,490,524):
        parts = []
        for field,x0,x1,options in (("label",950,1072,["魔法防御贯穿"]*4),
                                     ("grade",1083,1100,["S","S","S","A"]),
                                     ("value",1210,1226,["3","3","3","2"])):
            score, text = max((matches(frame,samples()[field+str(i)],x0,y-10),value)
                              for i,value in enumerate(options))
            if score<.92:
                box = {"label":(942,y-14,135,28),"grade":(1080,y-14,26,28),
                       "value":(1144,y-14,86,28)}[field]
                text = ocr.read_box(frame,box).strip().replace(" ","")
            parts.append(text)
        stat,grade,value = parts
        if stat in ("魔法防御贯穿","物理防御贯穿","生命值","HP","物理攻击力","魔法攻击力","物理防御力","魔法防御力","物理暴击","魔法暴击") and grade in ("S","A","B","C","D") and re.fullmatch(r"\d+(?:\.\d+)?%?",value):
            rows.append(dict(row=len(rows)+1,stat=stat,grade=grade,value=value))
        else:
            rows.append(None)
    return rows


def normal_page(norm):
    def blue(x, y):
        b, g, r = norm[y,x].astype(int)
        return b > 150 and b-r > 65 and g-r > 20
    return blue(1160,88) and blue(690,180)


@lru_cache(maxsize=1)
def library():
    if not (DATA / "ex_test_icons.npz").is_file():
        return {}
    catalog = json.loads((DATA / "ex_test_catalog.json").read_text(encoding="utf-8"))
    with np.load(DATA / "ex_test_icons.npz") as images:
        return {int(k):(catalog[k], feature(images[k][:,:,::-1])) for k in images.files}


def feature(icon):
    # Exclude the EX lettering, frame, and limit-break diamonds.
    return cv2.resize(icon,(64,64),interpolation=cv2.INTER_AREA)[17:48,9:55].astype(np.float32)


def read(norm):
    slots = []
    for i,(x,y) in enumerate(SLOTS):
        image = norm[y-49:y+49,x-49:x+49]
        query = feature(image)
        rank = sorted((float(np.mean(abs(query-template))), key) for key,(item,template) in library().items()
                      if item["category"]//100 == i+1)
        if len(rank)<2 or rank[0][0]>25 or rank[1][0]-rank[0][0]<4:
            # Rainbow icons have a different frame and can shift inside it.
            region = cv2.resize(norm[y-57:y+57,x-57:x+57],(74,74)).astype(np.float32)
            scores = sorted(((float(cv2.matchTemplate(region,t,cv2.TM_CCOEFF_NORMED).max()),k)
                             for k,(d,t) in library().items() if d["category"]//100==i+1),reverse=True)
            if scores[0][0]<.80 or scores[0][0]-scores[1][0]<.025:
                slots.append(None)
                continue
            key = scores[0][1]
        else:
            key = rank[0][1]
        item = library()[key][0]
        colors = [norm[y+37,x-35+j*12].astype(int) for j in range(5)]
        diamonds = [b>145 and (b-r>65 or (r-g>55 and b-g>40)) for b,g,r in colors]
        level = sum(bool(hit) for hit in diamonds)
        maximum = {1:3,2:4,3:5,4:5,5:0}[item["rarity"]]
        slot = dict(id=key, name=item["name"], enhance_level=level)
        if level==maximum and all(diamonds[:level]):
            slot.update(stats=item["max"], buffs=item["buffs"])
        elif level <= maximum and all(diamonds[:level]) and maximum:
            # Intermediate enhancement is an estimate between the two master-data endpoints.
            stats = {k:round(item["default"].get(k,0)+(value-item["default"].get(k,0))*level/maximum)
                     for k,value in item["max"].items()}
            slot.update(stats=stats, buffs=item["buffs"], estimated_stats=0<level<maximum)
        if item["rarity"] == 5:
            slot.update(stats=item["max"],buffs=item["buffs"],enhance_level=0)
        slots.append(slot)
    return slots
