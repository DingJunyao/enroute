"""高德地图（com.autonavi.amap）适配层。

实机结构（2026-12-13 探索）：
- 首页 icon 网格「顺风车」（y≈0.72，OCR 定位）→ 顺风车页（乘客输入 + 行程卡
  + Tab 市内订单/跨城订单/常用路线订单，位置随弹窗/内容漂移 0.75~0.90，OCR 定位）。
- 冷启动可能弹「推荐好友 做车主1200元」弹窗，× 在弹窗下方中点 (0.499, 0.743)。
- 跨城卡片：锚点「距你12.5km 明天 01:25-01:40」（距你与时间同行）
  + 「南京市・江宁区」（区行，无点）+ 「•T1航站楼-…」（点行地址）
  + 「无湖市•鸠江区」+「•鸠江区万春街道木龙」（终点同构）
  + 右列「46.95元」+「含车费膨胀9.2元」+「订单里程74.9km」+「1人・拼座」。
  无顺路百分比。
- 详情页：地图 +「全程87.4km 预估用时1小时49分」+「距乘客12.5km18分钟」（无空格！）
  + 时间行「明天 01:25-01:40订单里程74.9km」（时间与里程同行）
  + 「距你12.5km 南京市・江宁区」+「• T1航站楼…」（起点）+ 「芜湖市・鸠江区」+「•鸠江区…」（终点）
  + 「◎46.95元」+「尾号**68・1人・拼座」+ 底部全宽「邀请同行」（危险）。
- 返回：详情页左上箭头 OCR 不稳定，用 iOS 边缘右滑手势退出。
- 行程页（trip，2026-12-17）：顺风车页（车主 Tab）点行程卡「正在寻找顺路乘客」（右侧>）进入，
  首页底部也有同款行程卡（带「查看」按钮）但工具统一从顺风车页进。页面结构：
  标题「正在寻找顺路乘客…」（吸顶）+ 操作行「⚡自动抢单(5次)/修改行程/预约返程」（危险，滚走）
  + 行程条（滚走）+ 筛选行「智能排序/时间筛选/高级筛选」（吸顶；普通列表此处是「区/县」，
  是区分特征）+ 订单流。
  **卡片版式差异**：顺路度行与时间行拆成两行——「85%顺路 · 距你1.7km」在上，
  「今天 21:15」是锚点行（可无结束时间）；match_pct 要回看锚点上一行合并。
  卡片右下「立即同行」（危险）。返回箭头 (0.076, 0.087)（行程页边缘手势无效）。
"""

import re
import time

from . import textparse as tp
from .appbase import (
    DOT_RE,
    AppTemplate,
    Card,
    card_anchors,
    collect_region_lines,
    is_place_line,
    right_column_prices,
    seat_from_tags,
    split_place,
)
from .observer import Observation, OcrLine

BUNDLE_ID = "com.autonavi.amap"
PLATFORM = "amap"

POS = {
    "popup_close": (0.499, 0.743),   # 推荐弹窗 ×
    "back_trip": (0.076, 0.087),     # 行程页返回箭头（实测；边缘手势在行程页无效）
}

TAG_WORDS = ("1人", "2人", "3人", "4人", "独享", "拼座", "已支付", "愿分摊高速费", "承担全部高速费", "在线")


class AmapTemplate(AppTemplate):
    bundle_id = BUNDLE_ID
    platform = PLATFORM
    sources = {"trip": "行程顺路单", "shinei": "市内订单", "kuacheng": "跨城订单", "route": "常用路线订单"}
    list_pages = ("trip_list", "list")
    back_pos = (0.0, 0.0)  # 占位：高德详情用边缘手势返回（见 leave_detail）
    # 路线芯片「公司到溧水 18:10 工作日」（名字+时刻）；概要行不含时刻被排除
    _CHIP_RE = re.compile(r"\d{1,2}[:：]\d{2}")

    def danger_zones(self, page: str) -> list[tuple[float, float, float, float]]:
        zones = [
            (0.28, 0.83, 0.72, 0.885),   # 各家都有的中部悬浮条（自动抢单/智能听单）
            (0.82, 0.66, 1.00, 0.82),    # 列表右下 刷新/顶部 悬浮钮
            (0.00, 0.92, 1.00, 1.00),    # 底部 Tab 行
        ]
        if page == "trip_list":
            zones.append((0.00, 0.10, 1.00, 0.225))  # 顶部操作行「⚡自动抢单(5次)/修改行程/预约返程」
        if page == "detail":
            zones.append((0.05, 0.84, 1.00, 0.97))  # 详情页底部大按钮（抢单/候补/邀请同行/接上乘客）
        return zones

    # ------------------------------------------------ 分类

    def classify(self, ob: Observation) -> str:
        t = ob.text_all
        # 列表判定要在 detail 之前：列表卡片上也同时有「邀请同行」和「订单里程」
        if ob.find("市内订单") and ob.find("跨城订单"):
            return "list"
        if ob.find("时间筛选"):
            # 行程页吸顶筛选行是「智能排序/时间筛选/高级筛选」；普通列表此处是「区/县」
            return "trip_list"
        if ob.find("尾号"):
            return "detail"
        if ob.find("邀请车主") or (ob.find("做车主") and ob.find("1200")):
            return "popup"
        # 顺风车页顶部是「你要去哪儿」输入框。注意不能只用「正在寻找顺路乘客」判断——
        # 高德首页（地图+图标网格）上也有一张同样的行程卡。
        if ob.find("你要去哪儿"):
            return "owner"
        if ob.find("顺风车") and (ob.find("公交地铁") or ob.find("高德扫街榜") or ob.find("实时公交")):
            return "app_home"
        if len(ob.lines) < 6:
            return "launch_splash"
        return "unknown"

    # ------------------------------------------------ 列表解析

    def parse_cards(self, ob: Observation, now, source: str) -> list[Card]:
        anchors = card_anchors(ob)
        if source == "trip":
            # 行程条「今天 20:00｜海乐城(2号门) → …」也像时间锚点，但它含路线箭头
            anchors = [a for a in anchors if "→" not in a.text and "⇒" not in a.text]
        out = []
        for i, a in enumerate(anchors):
            next_y = anchors[i + 1].y if i + 1 < len(anchors) else 0.92
            out.append(self._parse_card(ob, a, next_y, now, source))
        return out

    def _parse_card(self, ob: Observation, anchor: OcrLine, next_y: float, now, source: str) -> Card:
        left, right = collect_region_lines(ob, anchor, next_y)
        c = Card(anchor=anchor, source=source)
        c.match_pct = tp.match_pct(anchor.text)
        win = tp.resolve_window(anchor.text, now)
        if win:
            c.depart_start, c.depart_end = win
        else:
            c.degraded.append("depart")
        # 「距你Xkm」在锚点行内 → 起点距离
        c.origin_dist_km = tp.first_dist_km(anchor.text)
        if source == "trip":
            # 行程页把顺路度和距离拆在锚点上一行（「85%顺路 · 距你1.7km」），回看合并
            above = [l for l in ob.lines if 0.004 < anchor.y - l.y < 0.05
                     and (tp.match_pct(l.text) is not None or tp.first_dist_km(l.text))]
            if above:
                top = above[0]
                if c.match_pct is None:
                    c.match_pct = tp.match_pct(top.text)
                if c.origin_dist_km is None:
                    c.origin_dist_km = tp.first_dist_km(top.text)

        tag_lines = [l for l in left if _is_tag_line(l.text)]
        tag_top = min((l.y for l in tag_lines), default=next_y)

        # 高德卡片有两种子结构，统一按「地点行顺序配对」处理：
        # - 跨城：「区名行（无点）+ 点行地址」→ 紧邻点行并入上一条
        # - 市内：「区・地址」行内自带点 → 各自成一条
        # 地点行 = 左列里非锚点、非标签、非噪声、非纯价格的行。
        place_lines = []
        for l in left:
            if l is anchor or _is_tag_line(l.text) or not is_place_line(l.text):
                continue
            if l.y < anchor.y - 0.004 or l.y >= tag_top - 0.002:
                continue
            place_lines.append(l)
        merged: list[str] = []
        merged_y: list[float] = []
        merged_dot: list[bool] = []   # 每条是否以点行开头
        for l in place_lines:
            t, dist = split_place(l.text)
            has_dot = bool(DOT_RE.match(l.text.strip()))
            # 紧邻点行并入上一条，仅当上一条是「区名行（无点）」——跨城卡的
            # 「南京市・江宁区」+「•T1航站楼…」。trip 卡起终点两行都带点，不能并
            # （否则终点被吃进起点）。
            if has_dot and merged and not merged_dot[-1] and l.y - merged_y[-1] < 0.045:
                merged[-1] = f"{merged[-1]} {t}".strip()   # 紧邻点行 → 并入上一条（区名+地址）
            else:
                merged.append(t)
                merged_y.append(l.y)
                merged_dot.append(has_dot)
        if merged:
            c.origin = merged[0]
        else:
            c.degraded.append("origin")
        if len(merged) > 1:
            c.dest = merged[1]
        else:
            c.degraded.append("dest")

        right_column_prices(right, c)
        for l in tag_lines:
            for w in TAG_WORDS:
                if w in l.text and w not in c.tags:
                    c.tags.append(w)
        c.seat = seat_from_tags(c.tags)
        if c.seat is None:
            c.degraded.append("seat")
        return c

    # ------------------------------------------------ 详情

    def parse_detail(self, ob: Observation, now) -> dict:
        from .appbase import MILEAGE_RE, ETA_RE, PASSENGER_RE

        out = {"order_mileage_km": None, "pickup_dist_km": None, "pickup_eta_min": None,
               "passenger_tail": None, "origin_full": "", "dest_full": "",
               "depart_start": "", "depart_end": "", "price_yuan": None,
               "price2_label": "", "price2_yuan": None, "seat": None, "tags": []}
        t = ob.text_all
        if m := MILEAGE_RE.search(t):
            out["order_mileage_km"] = float(m.group(1))
        m2 = ETA_RE.search(t)
        if m2 and (m2.group(2) or m2.group(3)):
            out["pickup_dist_km"] = float(m2.group(1))
            out["pickup_eta_min"] = int(m2.group(2) or 0) * 60 + int(m2.group(3) or 0)
        if m := PASSENGER_RE.search(t):
            out["passenger_tail"] = m.group(1)
        for l in ob.lines:
            if l.y < 0.35:
                continue
            if ANCHOR_RE_LOCAL.search(l.text):
                win = tp.resolve_window(l.text, now)
                if win:
                    out["depart_start"], out["depart_end"] = win
                break
        # 起终点：与列表同构的「地点行顺序配对」（跨城=区名行+紧邻点行；市内/行程=行内自带点）
        cand = [l for l in ob.lines if 0.35 < l.y < 0.82 and not _is_tag_line(l.text)
                and is_place_line(l.text)]
        pair = []
        pair_y = []
        pair_dot = []   # 每条是否以点行开头：点行只并入无点区名行，两条带点行各自成条
        for l in cand:
            t, _ = split_place(l.text)
            has_dot = bool(DOT_RE.match(l.text.strip()))
            if has_dot and pair and not pair_dot[-1] and l.y - pair_y[-1] < 0.045:
                pair[-1] = f"{pair[-1]} {t}".strip()
            else:
                pair.append(t)
                pair_y.append(l.y)
                pair_dot.append(has_dot)
        if pair:
            out["origin_full"] = pair[0]
        if len(pair) > 1:
            out["dest_full"] = pair[1]
        # 价格：右列「◎46.95元」
        for l in ob.lines:
            if l.y < 0.45 or l.cx < 0.55:
                continue
            p = tp.first_price(l.text)
            if p is not None and out["price_yuan"] is None:
                out["price_yuan"] = p
                break
        for l in ob.lines:
            if l.y < 0.45:
                continue
            for w in TAG_WORDS:
                if w in l.text and w not in out["tags"]:
                    out["tags"].append(w)
        out["seat"] = seat_from_tags(out["tags"])
        return out

    # ------------------------------------------------ 导航

    def ensure_owner(self, nav) -> bool:
        for attempt in range(12):
            ob = nav.observe_now("ensure_owner")
            if ob.page in ("list", "owner"):
                return True
            if ob.page == "trip_list":
                nav.ctx.taps += 1
                nav.driver.tap(*POS["back_trip"])
                time.sleep(2.2)
            if ob.page == "popup":
                nav.ctx.taps += 1
                nav.driver.tap(*POS["popup_close"])
                time.sleep(2.0)
            elif ob.page == "detail":
                self.leave_detail(nav)
            elif ob.page == "app_home":
                e = ob.find("顺风车")
                if e and e.cy > 0.4:
                    nav.ctx.taps += 1
                    nav.driver.tap(min(max(e.cx, 0.08), 0.92), min(max(e.cy, 0.4), 0.9))
                    time.sleep(3.5)
                else:
                    # 图标网格不在屏幕上（首页被滚动过）：翻回顶部再找
                    nav.driver.swipe(0.5, 0.35, 0.5, 0.75)
                    time.sleep(1.5)
            elif ob.page == "launch_splash":
                # 微信等内容稀少的页面 OCR 行数少，会被误判成启动页——连续 3 次就强制重启
                self._splash = getattr(self, "_splash", 0) + 1
                if self._splash >= 3:
                    nav.log("  ! 连续停在启动页/稀疏页面，回桌面重启 App")
                    self._splash = 0
                    nav.driver.home()
                    time.sleep(1.0)
                    nav.driver.launch(self.bundle_id)
                    time.sleep(4.5)
                else:
                    time.sleep(2.5)
            else:
                nav.log(f"  ! 未知页面，回桌面重启 App（屏上文本: {ob.text_all[:36]}）")
                nav.driver.home()
                time.sleep(1.0)
                nav.driver.launch(self.bundle_id)
                time.sleep(6.0)
        return False

    def goto_source(self, nav, source: str, ob: Observation) -> Observation | None:
        if source == "trip":
            post = nav.guarded_tap(0, 0, "正在寻找顺路乘客", ob, "trip_list", after_wait=3.0,
                                   relocate=self._relocate_trip_card)
            if post is None or post.page != "trip_list":
                nav.log(f"  ! 没有进入行程顺路单页（page={post.page if post else 'None'}）")
                return None
            return post
        label = self.sources[source]
        post = nav.guarded_tap(0, 0, label, ob, "list", after_wait=2.8,
                               relocate=self._relocate_tab(label))
        if post is None or post.page != "list":
            nav.log(f"  ! 没有进入 {label} 列表（page={post.page if post else 'None'}）")
            return None
        if source == "route":
            # 点 Tab 后视图常停在页面上半（Tab 在 y≈0.7）：屏幕里混着车主区的
            # 行程卡（「今天 20:00」会被当卡片锚点解析出垃圾行），芯片行也不可见
            tab_line = post.find(label)
            if tab_line is not None and tab_line.cy > 0.5:
                nav.driver.scroll_up()
                time.sleep(1.6)
                post = nav.observe_now("route 预滚")
        return post

    def leave_source(self, nav, source: str) -> None:
        if source == "trip":
            nav.ctx.taps += 1
            nav.driver.tap(*POS["back_trip"])
            time.sleep(2.2)
            return
        # 其余三个 Tab 同级，无需返回

    @staticmethod
    def _relocate_trip_card(ob: Observation) -> tuple[float, float] | None:
        """顺风车页行程卡「正在寻找顺路乘客」标题行（y≈0.58，右侧有 > 箭头）。

        首页底部也有同款行程卡（y≈0.80），但 ensure_owner 归位到顺风车页后才进 trip，
        取最靠上出现会落在顺风车页这张。钳制避开顶部输入区与底部 Tab 行。"""
        cands = [l for l in ob.lines if "正在寻找顺路乘客" in l.text]
        if not cands:
            return None
        t = min(cands, key=lambda l: l.y)
        return min(max(t.cx, 0.10), 0.70), min(max(t.cy, 0.38), 0.66)

    def leave_detail(self, nav) -> None:
        """高德详情返回箭头 OCR 不稳定：用 iOS 边缘右滑手势退出。"""
        nav.driver.swipe(0.02, 0.5, 0.55, 0.5)
        time.sleep(2.2)

    @staticmethod
    def _relocate_tab(label: str):
        def f(ob: Observation) -> tuple[float, float] | None:
            cands = [l for l in ob.lines if label in l.text]
            if not cands:
                return None
            t = min(cands, key=lambda l: l.y)
            # x 上限 0.75：「常用路线订单」Tab 文字中心 (≈0.82, ≈0.70) 与右下
            # 「刷新」悬浮钮危险区 (0.82,0.66,1.0,0.82) 重叠，点文字左端避开
            return min(max(t.cx, 0.08), 0.75), min(max(t.cy, 0.05), 0.915)

        return f


ANCHOR_RE_LOCAL = re.compile(
    r"(今天|今晚|今早|明天|明早|后天|大后天|\d{1,2}月\d{1,2}[日号])\s*(?:[01]?\d|2[0-3])[:：][0-5]\d"
)


def _is_tag_line(text: str) -> bool:
    return any(w in text for w in ("已支付", "愿", "承担", "拼座", "独享", "订单里程", "在线")) and len(text) <= 30
