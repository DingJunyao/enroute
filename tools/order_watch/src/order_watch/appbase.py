"""App 适配层基类：卡片模型 + 模板协议 + 跨平台共享的文本工具。

四个平台（哈啰/嘀嗒/滴滴/高德）的车主端订单卡片共享一个骨架：
  时间锚点行（可带顺路度%）→ 圆点行/区县行（起终点）→ 地址行 → 右列价格块 → 标签行
差异在：圆点符号、区县与地址的排列、价格写法、入口路径、详情页版式、危险区位置。
"""

import re
import time
from dataclasses import dataclass, field
from typing import Callable

from . import textparse as tp
from .observer import Observation, OcrLine

# 时间锚点（今天/明天/日期 + 时刻，可带区间）。各平台共用。
# 注意 [01]?\d|2[0-3]：必须支持 20-23 点，否则晚间的单全部漏采。
ANCHOR_RE = re.compile(r"(今天|今晚|今早|明天|明早|后天|大后天|\d{1,2}月\d{1,2}[日号])\s*(?:[01]?\d|2[0-3])[:：][0-5]\d")
# OCR 会把项目符号识别成多种中点：•(2022) ·(B7) ●○ ・(30FB) ･(FF65)，偶尔读成「。」
DOT_RE = re.compile(r"^[•·●○・･。．]\s*(.+)$")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
# 详情页顶部提示横幅的词，绝不能当起终点地名
BANNER_WORDS = ("该订单", "请勿", "仅支持", "学生单", "尾号", "邀请", "奖励", "候补", "可与当前", "支付", "发消息", "在线", "膨胀", "补贴", "里程")
# 接客距离：哈啰「距起点44.5公里 约59分钟」/ 滴滴「距乘客13.2km 19分钟」/ 高德「距乘客12.5km18分钟」
ETA_RE = re.compile(
    r"距(?:起点|乘客|上车点)\s*([\d.]+)\s*(?:公里|km)\s*[,，]?\s*约?\s*(?:(\d{1,2})小时)?(?:(\d{1,2})分钟)?"
)
MILEAGE_RE = re.compile(r"(?:订[单単]|下单)里程\s*([\d.]+)\s*km")
PASSENGER_RE = re.compile(r"尾号\s*\*+\s*(\d{2})")
PURE_PRICE_RE = re.compile(r"^[¥￥◎O○\s]*\d+(?:\.\d+)?\s*元?[›»>〉〉〉。.]*$")


def is_place_line(text: str) -> bool:
    """候选地名行：剥符号后 ≥2 字、含汉字、不是横幅、不是纯价格。"""
    if any(w in text for w in BANNER_WORDS):
        return False
    t = tp.clean_place(text)
    body = DOT_RE.match(t)
    t = (body.group(1) if body else t).strip()
    if len(t) < 2 or not CJK_RE.search(t):
        return False
    if PURE_PRICE_RE.match(t):
        return False
    return True


def card_anchors(ob: Observation, min_y: float = 0.24) -> list[OcrLine]:
    """列表卡片锚点 = 含日期前缀时间的行。排除状态栏/标题区（y<min_y）、价格行、里程行。"""
    out = []
    for l in ob.lines:
        if l.y < min_y or l.h < 0.014 or l.cx > 0.62:
            continue
        if "元" in l.text or MILEAGE_RE.search(l.text):
            continue
        if ANCHOR_RE.search(l.text):
            out.append(l)
    out.sort(key=lambda l: l.y)
    return out


def split_place(text: str) -> tuple[str, float | None]:
    """从一行里剥出地名和里程。支持三种排列：
    「距你4.4km 乌江客运站」「山水田园 41.3km」（距在后）、「29.9km 山水田园」（距在前）。"""
    t = tp.clean_place(text)
    body = DOT_RE.match(t)
    t = body.group(1).strip() if body else t
    dist = tp.first_dist_km(t)
    if dist is not None:
        t = re.sub(r"距你\s*[\d.]+\s*k[mM]", "", t)
        t = re.sub(r"^\s*[\d.]+\s*k[mM]\s*", "", t)
        t = re.sub(r"\s*[\d.]+\s*k[mM]\s*$", "", t)
        t = tp.clean_place(t)
    return t, dist


def is_tag_line(text: str, extra_words: tuple[str, ...] = ()) -> bool:
    words = ("已预付", "已支付", "成长值", "守信", "高速费", "人", "拼", "独享", "在线", "愿", "承担") + extra_words
    return any(w in text for w in words) and len(text) <= 34


@dataclass
class Card:
    anchor: OcrLine
    source: str = ""
    match_pct: int | None = None
    depart_start: str = ""
    depart_end: str = ""
    origin: str = ""
    origin_dist_km: float | None = None
    origin_address: str = ""
    dest: str = ""
    dest_dist_km: float | None = None
    dest_address: str = ""
    price_yuan: float | None = None
    price2_label: str = ""
    price2_yuan: float | None = None
    bonus_yuan: float | None = None
    seat: str | None = None
    tags: list[str] = field(default_factory=list)
    degraded: list[str] = field(default_factory=list)
    skip: bool = False  # 优选合拼分组卡等，不入库

    def to_row(self, platform: str, source: str) -> dict:
        return {
            "platform": platform,
            "source": source,
            "match_pct": self.match_pct,
            "depart_start": self.depart_start,
            "depart_end": self.depart_end,
            "origin": self.origin,
            "origin_dist_km": self.origin_dist_km,
            "origin_address": self.origin_address,
            "dest": self.dest,
            "dest_dist_km": self.dest_dist_km,
            "dest_address": self.dest_address,
            "price_yuan": self.price_yuan,
            "price2_label": self.price2_label,
            "price2_yuan": self.price2_yuan,
            "bonus_yuan": self.bonus_yuan,
            "seat": self.seat,
            "tags": self.tags,
            "fingerprint": tp.fingerprint(platform, source, self.depart_start, self.origin, self.dest, self.price_yuan),
            "anchor": self.anchor,
        }


# 地名里出现省略号（无论尾部的 App 截断，还是中间被掐段的「江苏第二师范…湫校区」）
# 都是「文本不完整、进详情拿全地址」的信号。OCR 偶尔把 … 读成 ..，甚至读成
# 中文字符间的单个「.」（「航空航天大.学院」——数字/外文场景的点不受影响）。
TRUNCATION_RE = re.compile(r"…|‥|\.\.|[\u4e00-\u9fff]\.[\u4e00-\u9fff]")


def is_truncated(text: str) -> bool:
    return bool(text) and bool(TRUNCATION_RE.search(text))


def is_cut_card(card: Card) -> bool:
    """屏幕底缘残卡：起终点一个都没解析到（锚点行+价格块露在外面，地名全被挡）。
    带着价也只是垃圾指纹，不落库；只缺一端的（origin 有 dest 无）仍落库等 merge_partials 合并。"""
    return not card.origin and not card.dest


def augment_place_from_labels(text: str, lines) -> str | None:
    """详情页文字地址仍被掐断时，从详情地图的标注里找回全名（嘀嗒/滴滴详情上半屏是
    带起终点标注的地图，标注是完整地名且被 Vision OCR 读成普通文本行——订单 127 的
    「南京工业职业技术大学(仙林校区)附近」全名就在图上，文字栏只有「南京工....」）。

    匹配条件：候选（单行或上下相邻两行拼接，无省略号）以掐断段头部开头、包含尾部，
    且规范化后比原文更长（严格更多信息才替换；「…北门」找不到含门牌尾注的标注时宁缺）。"""
    if not text or not is_truncated(text):
        return None
    marks = [m for m in re.finditer(r"…|‥|\.\.|(?<=[\u4e00-\u9fff])\.(?=[\u4e00-\u9fff])", text)]
    if not marks:
        return None
    head_raw = text[: marks[0].start()]
    tail = tp.norm_place(text[marks[-1].end():])
    tn = tp.norm_place(text)
    if len(tail) < 2 or not head_raw:
        return None
    # 头部可能黏着城市前缀（「南京 · 南京工…」解析后成「南京南京工」）——
    # 用头部的某个 ≥2 字后缀做前缀匹配，不要求整头相等
    head_sufs = [tp.norm_place(head_raw[i:]) for i in range(len(head_raw) - 1)]
    head_sufs = [s for s in head_sufs if len(s) >= 2]
    if not head_sufs:
        return None
    ls = sorted(lines, key=lambda l: l.y)
    joins = [l.text for l in ls]
    for a, b in zip(ls, ls[1:]):
        if b.y - a.y < 0.06:
            joins.append(a.text + b.text)
    best = None
    for cand in joins:
        c = tp.clean_place(cand)
        if is_truncated(c):
            continue
        body = DOT_RE.match(c)
        c = (body.group(1) if body else c).strip()
        cn = tp.norm_place(c)
        if len(cn) <= len(tn) or tail not in cn:
            continue
        if not any(cn.startswith(s) for s in head_sufs):
            continue
        if best is None or len(cn) > len(tp.norm_place(best)):
            best = c
    return best


def card_occluded(zones, bbox, card: Card) -> bool:
    """卡片疑似被悬浮件遮挡：卡片区域与页面悬浮件（悬浮条/刷新钮，不含底部 Tab）
    相交，且恰好缺了右列价或终点。遮挡是固定件、卡片是滚动内容——轻滑就能错开。"""
    if not bbox:
        return False
    if card.price_yuan is not None and card.dest:
        return False
    x0, y0, x1, y1 = bbox
    for zx0, zy0, zx1, zy1 in zones:
        if zy0 >= 0.90:
            continue   # 底部 Tab 不算悬浮件
        if x0 < zx1 and x1 > zx0 and y0 < zy1 and y1 > zy0:
            return True
    return False


def detail_matches(card: Card, detail: dict) -> bool:
    """详情内容与卡片复核：点偏会打开邻近单的详情，覆盖错文本比不补更糟
    （曾把「江苏第二师范」单的 origin_full 污染成邻单的「南京南站」，上车点定位跟着错）。
    能对上的字段都要对上；详情解析不出可对字段时放行（版式怪异不该丢证据）。
    地名比对剥掉「南京｜江宁区」这类前缀后比：前 6 字一致，或前 4 字互相包含
    （列表卡有中段省略号、详情 OCR 有错字时前缀比对会误伤同一单）。"""
    dep = detail.get("depart_start") or ""
    if dep and card.depart_start and dep != card.depart_start:
        return False
    if not _place_agrees(card.origin, detail.get("origin_full") or ""):
        return False
    if not _place_agrees(card.dest, detail.get("dest_full") or ""):
        return False
    return True


def _place_agrees(card_text: str, detail_text: str) -> bool:
    """单侧地名比对：空对空放行。卡侧取多个候选变体（全文 / 「南京｜江宁区 地址」剥前缀 /
    最后一个空格词），任一变体满足 前 6 字一致、前 4 字互相包含 或 尾部 3 字互相包含
    即算同单（「含山县 祁门村」vs「马鞍山・祁门村」一边带县名一边带市名，同指一地）。
    尾部兜底理论上可能放过同名后缀的邻单（两个「X客运站」），时刻与对侧字段还在守。"""
    if not card_text or not detail_text:
        return True   # 缺起点/终点的卡正要靠详情补全，空侧不构成矛盾
    c = re.split(r"[・|｜·]", card_text or "")[-1]
    variants = [tp.norm_place(c)]
    toks = c.split()
    if toks:
        variants.append(tp.norm_place(toks[-1]))
    dn = tp.norm_place(detail_text)
    for cn in variants:
        if not cn:
            continue
        if cn[:6] == dn[:6]:
            return True
        if cn[:4] and (cn[:4] in dn or dn[:4] in cn):
            return True
        if cn[-3:] and (cn[-3:] in dn or dn[-3:] in cn):
            return True
    return False


# 粗粒度地名：只有区县/商圈级、拿去地理编码会落到区县中心或商圈质心，路线严重失真——
# 这也是「要进详情补全地址」的信号（详情页有完整上/下车地址）
_COARSE_RE = re.compile(r"^[\u4e00-\u9fff]{1,4}[区县市]$")


def place_coarse(text: str) -> bool:
    t = re.sub(r"[\s….。_]+", "", text or "")
    if not t:
        return False
    if "商圈" in t:
        return True
    if len(t) <= 3:
        return True
    return bool(_COARSE_RE.match(t))


def needs_detail(card: Card) -> bool:
    """详情补救的触发条件：文本被截断（省略号）、缺主价（悬浮条遮挡）、
    或地名只有区县/商圈级。字段齐全的完整单不进详情。"""
    if is_truncated(card.origin) or is_truncated(card.dest):
        return True
    if card.price_yuan is None:
        return True
    return place_coarse(card.origin) or place_coarse(card.dest)


def card_bboxes(cards: list[Card], ob: Observation) -> dict[int, list[float]]:
    """每张卡在整屏帧上的归一化区域 [x0,y0,x1,y1]，按锚点行顶到下一卡锚点行顶取
    （与解析取文本的区域一致），供核对页裁剪证据图。返回以 anchor 对象 id 为键。"""
    anchors = sorted({id(c.anchor): c.anchor for c in cards}.values(), key=lambda l: l.y)
    out: dict[int, list[float]] = {}
    for i, a in enumerate(anchors):
        next_y = anchors[i + 1].y if i + 1 < len(anchors) else 0.92
        region = [l for l in ob.lines if a.y - 0.006 <= l.y < next_y]
        if not region:
            continue
        x0 = max(0.0, min(l.x for l in region) - 0.02)
        x1 = min(1.0, max(l.x + l.w for l in region) + 0.02)
        out[id(a)] = [round(x0, 4), round(max(0.0, a.y - 0.010), 4), round(x1, 4), round(min(1.0, next_y + 0.004), 4)]
    return out


def seat_from_tags(tags: list[str]) -> str | None:
    has_ex = any("独享" in t for t in tags)
    has_sh = any(w in t for t in tags for w in ("拼座", "拼车", "合拼", "舒适拼", "愿拼"))
    if has_ex and has_sh:
        return "可独可拼"
    if has_ex:
        return "独享"
    if has_sh:
        return "拼座"
    return None


def collect_region_lines(ob: Observation, anchor: OcrLine, next_y: float) -> tuple[list[OcrLine], list[OcrLine]]:
    """锚点卡片区域的左列（cx≤0.72）与右列，已按 y 排序。"""
    region = [l for l in ob.lines if anchor.y - 0.006 <= l.y < next_y and l.cx <= 0.985]
    left = sorted([l for l in region if l.cx <= 0.72], key=lambda l: l.y)
    right = sorted([l for l in region if l.cx > 0.72], key=lambda l: l.y)
    return left, right


def right_column_prices(right: list[OcrLine], card: Card) -> None:
    """右列价格块：主价（字号最大且非奖励/补贴行的价格行）+ 第二档 + 平台奖励。

    奖励/补贴/膨胀行（小字）即使排在前面也不能当主价；
    主价被悬浮钮遮挡只剩奖励行时，主价记缺失而不是拿奖励数充数。"""
    BONUS_LINE_RE = re.compile(
        r"(?:含接单奖励|含平台奖|含奖励|含附加服务|含动态奖励|含车费膨胀|含膨胀奖|现金补贴|含接单奖)"
    )
    if not right:
        card.degraded.append("price")
        return
    priced = [(l, tp.first_price(l.text)) for l in right]
    priced = [(l, p) for l, p in priced if p is not None]
    main = None
    main_candidates = [(l, p) for l, p in priced if not BONUS_LINE_RE.search(l.text)]
    if main_candidates:
        main = max(main_candidates, key=lambda lp: lp[0].h)
        card.price_yuan = main[1]
    else:
        card.degraded.append("price")
    for l, p in priced:
        if main is not None and l is main[0]:
            continue
        b = BONUS_LINE_RE.search(l.text)
        if b and card.bonus_yuan is None:
            card.bonus_yuan = float(p)
        m = re.search(r"(舒适拼|拼座|合拼)\s*[\¥￥]?\s*(\d+(?:\.\d+)?)", l.text)
        if m and card.price2_yuan is None:
            card.price2_label, card.price2_yuan = m.group(1), float(m.group(2))


class AppTemplate:
    """单个平台的车主端适配。导航器只认这个接口。"""

    bundle_id: str = ""
    platform: str = ""
    # 来源 → 显示名（用于 Tab 文字定位）。trip 类来源排在前面。
    sources: dict[str, str] = {}
    # 列表扫描时允许的页面类型
    list_pages: tuple[str, ...] = ("list",)
    # 返回点（详情/列表页左上返回箭头），None 表示用边缘手势
    back_pos: tuple[float, float] | None = (0.058, 0.081)

    # ---- 页面分类 ----
    def classify(self, ob: Observation) -> str:  # noqa: D102
        raise NotImplementedError

    # ---- 解析 ----
    def parse_cards(self, ob: Observation, now, source: str) -> list[Card]:
        raise NotImplementedError

    def parse_detail(self, ob: Observation, now) -> dict:
        raise NotImplementedError

    # ---- 点击定位 ----
    def tap_point_for_card(self, anchor: OcrLine) -> tuple[float, float]:
        """点卡片进详情：默认点时间行（避开右侧价格块），钳制在安全横带内。"""
        return min(max(anchor.cx, 0.10), 0.42), min(max(anchor.cy, 0.26), 0.86)

    def relocate_source_tab(self, source: str) -> Callable[[Observation], tuple[float, float] | None] | None:
        """在新鲜观察里找来源入口的点击点；None 表示无法定位。"""
        return None

    # ---- 危险区（归一化 x0,y0,x1,y1）----
    def danger_zones(self, page: str) -> list[tuple[float, float, float, float]]:
        zones = [
            (0.28, 0.83, 0.72, 0.885),   # 各家都有的中部悬浮条（自动抢单/智能听单）
            (0.82, 0.66, 1.00, 0.82),    # 列表右下 刷新/顶部 悬浮钮
            (0.00, 0.92, 1.00, 1.00),    # 底部 Tab 行
        ]
        if page == "detail":
            zones.append((0.05, 0.84, 1.00, 0.97))  # 详情页底部大按钮（抢单/候补/邀请同行/接上乘客）
        return zones

    # ---- 退出详情 ----
    def leave_detail(self, nav) -> None:
        """默认点左上返回箭头；back_pos 为 None 的模板（高德）用边缘手势覆盖。"""
        if self.back_pos:
            nav.ctx.taps += 1
            nav.driver.tap(*self.back_pos)
            time.sleep(2.0)
        else:
            nav.driver.swipe(0.02, 0.5, 0.55, 0.5)
            time.sleep(2.2)

    # ---- 弹窗关闭（扫描/归位途中遇到时用） ----
    def dismiss_popup(self, nav, page: str) -> None:
        """关闭页面上的弹窗。默认无弹窗处理；各模板按自己的弹窗家族实现。"""

    # ---- 常用路线的多路线芯片 ----
    # 四家的 route 页都是「路线芯片 + 该路线的顺路单列表」：只点 Tab 采不到其它路线。
    # 芯片发现统一规则：Tab 行（「常用路线…」）之下 0.15 屏高的带内、匹配各家芯片
    # 文字模式的行（名字+时刻 / 路线N / …出发），排除 管理/编辑/抢单胶囊等噪声；
    # 芯片的起终点概要行不含时刻且在标签行下方，天然被正则排除。
    _CHIP_RE: re.Pattern | None = None
    _CHIP_X_CLAMP = (0.05, 0.80)   # 嘀嗒收窄：芯片盒右上角有「开启自动抢单」胶囊

    def route_chips(self, ob: Observation) -> list[tuple[str, tuple[float, float]]]:
        """常用路线页的路线芯片 [(标签文字, 点击点)]；空或单个 = 无需切换。"""
        if self._CHIP_RE is None:
            return []
        tab = ob.find(self.sources["route"])
        if tab is None:
            return []
        y0, y1 = tab.cy, tab.cy + 0.15
        out: list[tuple[str, tuple[float, float]]] = []
        seen: set[str] = set()
        for l in ob.lines:
            if not (y0 < l.cy < y1):
                continue
            t = tp.clean_place(l.text)
            # 概要行「起点→终点」的箭头 OCR 常读成「一」；含箭头/一的一律不是芯片标签
            if not self._CHIP_RE.search(t) or re.search(r"管理|编辑|设置|抢单|高效|[→⇥➜]|一", t):
                continue
            key = t[:8]
            if key in seen:
                continue
            seen.add(key)
            out.append((t, (min(max(l.cx, self._CHIP_X_CLAMP[0]), self._CHIP_X_CLAMP[1]),
                            min(max(l.cy, 0.06), 0.95))))
        return out

    def relocate_route_chip(self, label: str):
        """切换路线芯片前的新鲜观察定位：按标签的稳定前缀找行（省略号尾巴在
        不同截屏里 OCR 形态不稳——「文江湾新…/新城../文江湾新」都要能命中）。"""

        key = re.sub(r"[….\s]+$", "", label)[:6]

        def f(ob: Observation) -> tuple[float, float] | None:
            if not key:
                return None
            cands = [l for l in ob.lines if key in tp.clean_place(l.text)]
            if not cands:
                return None
            t = min(cands, key=lambda l: l.y)
            return (min(max(t.cx, self._CHIP_X_CLAMP[0]), self._CHIP_X_CLAMP[1]),
                    min(max(t.cy, 0.06), 0.95))

        return f
