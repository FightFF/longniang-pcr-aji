"""CN Alpha tree. Track positive evidence for lit and dim nodes separately."""
import cv2
import numpy as np

from .. import alpha

# 24 x 6 text cell densities, normalized to 1360 x 765.
LOBBY = "2447530000000000000000006257443344244434455235326446a75557733558a4996676453535645766359380665956586369555685667566b95765255433356535262644563433"
ENTRY = "1434404000203013332033003a3363777533a50886726743398873472054a5545a57497039a983585342631a8b746a0337039339037859195b845867000100100000000100000000"
TITLE = "23444410000000000000000044568323001213023330231043a4554464895258464547744838555958797375934955444563855856687a7525485464550455285267357856477475"


def matches(img, box, signature):
    x,y,w,h = box
    gray = cv2.cvtColor(img[y-18:y+h+18,x-18:x+w+18], cv2.COLOR_BGR2GRAY)
    ink = (gray < 155 if signature == ENTRY else gray > 197).astype(np.float32)
    template = np.array([int(v,16) for v in signature],np.float32).reshape(6,24)
    for scale in (1,1.02,.98):
        for dx,dy in ((0,0),(3,0),(0,3),(3,3),(5,5)):
            small = cv2.resize(ink[dy:,dx:], None, fx=24/w/scale, fy=6/h/scale, interpolation=cv2.INTER_AREA)
            if cv2.matchTemplate(small,template,cv2.TM_CCOEFF_NORMED).max() > .70:
                return True
    return False


def lobby(img):
    return matches(img,(80,19,172,46),LOBBY) and matches(img,(1077,248,147,34),ENTRY)


def frame(img):
    if not matches(img,(94,24,172,46),TITLE):
        return None
    hsv = cv2.cvtColor(img,cv2.COLOR_BGR2HSV)
    bar = cv2.inRange(hsv[604:649,260:1090],(98,82,170),(119,255,255))
    # Thin blue highlights can join the thumb to the track on MuMu captures.
    bar = cv2.morphologyEx(bar, cv2.MORPH_OPEN, np.ones((5, 3), np.uint8))
    knobs = [(x+260,y+604+h//2) for x,y,w,h,a in cv2.connectedComponentsWithStats(bar)[2][1:]
             if 172 <= w <= 194 and 8 <= h <= 19 and a >= 1250]
    if len(knobs) != 1:
        return None
    left,sy = map(int,knobs[0])
    # Both lit and dim junctions fix the grid. A lock overlaps the upper
    # left corner of a dim hexagon, shifting its bounding centre slightly.
    gold = cv2.inRange(hsv,(8,100,50),(35,255,255))
    anchors = [(int(x+w//2),int(y+h//2)) for x,y,w,h,a in cv2.connectedComponentsWithStats(gold)[2][1:]
               if 110 <= w <= 139 and 123 <= h <= 148 and 280 <= y <= 314 and a > 4500]
    if not anchors:
        return None
    # Slider position disambiguates repeating groups. Refine the grid against gold junctions.
    origin = 100 - 3.4*(left-299)
    xs = [x-760*round((x-origin)/760) for x,y in anchors]
    if any(abs(x-origin)>48 for x in xs):
        return None
    x0 = round(sum(xs)/len(xs))
    cy = round(sum(y for x,y in anchors)/len(anchors))
    seen, dim = set(), set()
    for col in range(17):
        x = x0+190*col
        if not 60 <= x <= 1300:
            continue
        base = 1+10*(col//4)
        if col%4 == 0:
            if any(abs(x-u)<12 and abs(cy-v)<8 for u,v in anchors):
                centre = hsv[cy-50:cy+50,x-50:x+50]
                bright = cv2.inRange(centre,(8,140,200),(35,255,255)).mean()
                white = cv2.inRange(centre,(0,0,205),(180,90,255)).mean()
                if bright > 32 and white > 10:
                    seen.add(base)
                elif bright < 15 and white < 10 and np.median(centre[:,:,2]) < 165:
                    dim.add(base)
            continue
        for side in (-1,0,1):
            if side == 1 and x > 1040:
                continue
            y = cy+173*side
            patch = hsv[y-55:y+55,x-55:x+55]
            violet = cv2.inRange(patch,(115,111,40),(150,255,214))
            cyan = cv2.inRange(patch,(90,125,190),(111,255,255))
            if violet.mean()>63 and cyan.mean()>39:
                seen.add(base+3*(col%4-1)+2-side)
            elif (violet.mean()>63 and cyan.mean()<12 and
                  cv2.inRange(patch,(92,90,60),(115,255,180)).mean()>38):
                dim.add(base+3*(col%4-1)+2-side)
    return (left,sy,seen,dim) if len(seen)+len(dim)>=4 else None


def resolve_nodes(seen, dim):
    if seen & dim:
        raise ValueError("阿尔法节点前后识别冲突，已保留原档")
    # A dark prerequisite rules out downstream nodes. Never infer a lit
    # node from a missing observation, even if a later node looks lit.
    if set(alpha.next_nodes(sorted(seen))) - dim:
        raise ValueError("阿尔法有可解锁节点未能确认亮暗，已保留原档")
    return sorted(seen)


def collect(root, flow):
    version = alpha.fields(root)["version"]
    w,h = flow.dev.size
    if abs(w/h-16/9) > .05:
        raise ValueError("阿尔法采集仅支持 16:9 画面")
    def shot():
        return cv2.resize(flow._shot(),(1360,765))
    def point(x,y):
        return (x*w/1360,y*h/765)
    def stable():
        last = None
        for _ in range(10):
            flow.human.wait(.24)
            now = frame(shot())
            if now and last and abs(now[0]-last[0])<=2 and now[2:]==last[2:]:
                return now
            last = now
        raise ValueError("未能确认阿尔法页面、滑块和点亮节点，已保留原档")
    if lobby(shot()) and lobby(shot()):
        flow.human.tap((*point(1120,250),*point(60,20)), "打开阿尔法强化")
        flow.human.wait(.65)
    left,sy,nodes,off = stable()
    seen, dim = set(), set()
    forward = left <= 310
    slider = True
    for _ in range(16):
        if left <= 310:
            forward = True
        if forward:
            if (seen or dim) and not (seen | dim).intersection(nodes | off):
                raise ValueError("阿尔法相邻画面未重叠，已保留原档")
            seen.update(nodes)
            dim.update(off)
            if seen & dim:
                raise ValueError("阿尔法节点前后识别冲突，已保留原档")
            flow.log.say(f"  阿尔法从左向右采集，确认点亮 {len(seen)}，未点亮 {len(dim)}")
            if left >= 865:
                ids = resolve_nodes(seen, dim)
                flow.stop.check()
                return alpha.save(root,dict(ids=ids,version=version),scan=True)
        direction = 1 if forward else -1
        if slider:
            x,y = left+91,sy
            end = max(382,min(980,x+direction*164))
        else:
            # Some clients expose a read-only scrollbar. Pan the canvas instead.
            x,y,end = (920,278,360) if forward else (360,278,920)
        flow.human.swipe(point(x,y),point(end,y),duration=.55,hold_end=.2)
        old = left
        left,sy,nodes,off = stable()
        if (left-old)*direction < 8:
            if slider and abs(left-old)<8:
                slider = False
                continue
            raise ValueError("阿尔法拖动方向或距离异常，已保留原档")
    raise ValueError("阿尔法采集未到达末端，已保留原档")
