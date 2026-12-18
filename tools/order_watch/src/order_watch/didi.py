"""滴滴出行（com.xiaojukeji.didi）适配层。

实机结构（2026-12-13 探索）：
- 首页 icon 网格里有「顺风车」（OCR 定位，y≈0.77）→ 顺风车页（乘客输入 + 自己的行程卡
  + 底部 Tab 市内订单/跨城订单/常用路线订单，位置随滚动漂移 0.43~0.90，必须 OCR 定位）。
- 左下「听单」悬浮钮（危险）；卡片右下「邀请同行」（危险）；冲单奖横幅。
- 跨城卡片：时间行与「距你Xkm」同行但 OCR 拆成两行 + 「• 南京市・…起点」（•）
  + 「● 镇江市・…终点」（● 实心圆）+ 右列「106.46元」+「含膨胀奖13.89元」
  + 「订单里程120.9km」+「2人愿拼」。无顺路百分比。
- 详情页：地图 +「接送乘客预估总用时2小时」+「距乘客13.2km 19分钟」+ 时间行
  + dot 起终点全名 + 「● 106.46元」（价格行带圆点前缀，不能当地名）
  + 「订单里程120.9km」+「2人愿拼｜尾号**79」+ 底部「候补接单」全宽按钮（危险）。
- 返回箭头 (0.068, 0.076)。
- 行程页（trip，2026-12-17）：顺风车页（车主 Tab）点行程卡「正在寻找乘客…」进入——
  标题「选择乘客邀请同行」（吸顶，滚动后仍在）+ 右上黄色「开启自动抢单」胶囊（危险！）
  + 行程条（「今天20:00｜海乐城-…→…」+「预约返程」）+「智能推荐/过滤限行订单」+ 订单流。
  卡片锚点行「70%顺路 今天19:00-19:15」（行程目标单带顺路度）或
  「距你2.7km 明天06:55-07:10」（其他区域推荐单，无顺路度），其余结构与普通卡同构。
  卡片右下「立即同行/邀请同行」（危险，点锚点行左半避开）。返回箭头 (0.082, 0.087)，无挽留弹窗。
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

BUNDLE_ID = "com.xiaojukeji.didi"
PLATFORM = "didi"

POS = {
    "back_detail": (0.068, 0.076),
    "back_trip": (0.082, 0.087),   # 行程页返回箭头（实测）
}

TAG_WORDS = ("1人愿拼", "2人愿拼", "3人愿拼", "4人愿拼", "拼座", "独享", "已支付", "愿协商高速费", "不承担高速费", "已拼")


class DidiTemplate(AppTemplate):
    bundle_id = BUNDLE_ID
    platform = PLATFORM
    sources = {"trip": "行程顺路单", "shinei": "市内订单", "kuacheng": "跨城订单", "route": "常用路线订单"}
    list_pages = ("trip_list", "list")
    back_pos = POS["back_detail"]
    # 路线芯片「下班 18:10出发」（名字+时刻+出发）
    _CHIP_RE = re.compile(r"\d{1,2}[:：]\d{2}出[发発]")

    def danger_zones(self, page: str) -> list[tuple[float, float, float, float]]:
        zones = [
            (0.82, 0.66, 1.00, 0.82),   # 列表右下 刷新 悬浮钮
            (0.00, 0.92, 1.00, 1.00),   # 底部 Tab 行
        ]
        if page == "list":
            zones.append((0.00, 0.84, 0.16, 0.94))  # 左下「听单」悬浮钮
        if page == "trip_list":
            zones.append((0.64, 0.10, 1.00, 0.18))  # 右上「开启自动抢单」黄色胶囊
        if page == "detail":
            zones += [(0.05, 0.84, 1.00, 0.97), (0.60, 0.78, 1.00, 0.86)]  # 候补接单大按钮区
        return zones

    # ------------------------------------------------ 分类

    def classify(self, ob: Observation) -> str:
        t = ob.text_all
        if ob.find("尾号") or ob.find("候补接单") or ob.find("预估总用时"):
            return "detail"
        if ob.find("市内订单") and ob.find("跨城订单"):
            return "list"
        if ((ob.find("预约返程") and ob.find("过滤限行订单"))
                or ob.find("寻找顺路乘客") or ob.find("选择乘客邀请同行")):
            # 行程页。右上胶囊文案会轮播（「开启自动抢单」↔「黑科技 更高效」）、
            # 标题也随状态变（「选择乘客邀请同行」「正在努力寻找顺路乘客」），
            # 只能靠行程条/推荐区的固定词；标题吸顶，滚动态靠「寻找顺路乘客」。
            return "trip_list"
        if ob.find("你要去哪儿") or ob.find("正在寻找乘客"):
            # 顺风车页：Tab 行在下方，OCR 能看到 Tab 文字时也算 list（列表在其下）
            if ob.find("智能排序") or ob.find("距你"):
                return "list"
            return "owner"
        if ob.find("打车") and ob.find("顺风车") and ob.find("代驾"):
            return "app_home"
        if len(ob.lines) < 6:
            return "launch_splash"
        return "unknown"

    # ------------------------------------------------ 列表解析

    def parse_cards(self, ob: Observation, now, source: str) -> list[Card]:
        anchors = card_anchors(ob)
        if source == "trip":
            # 行程条「今天20:00｜海乐城-…→江苏斯坦福…」也像时间锚点，但它含路线箭头
            anchors = [a for a in anchors if "→" not in a.text and "⇒" not in a.text]
        out = []
        for i, a in enumerate(anchors):
            next_y = anchors[i + 1].y if i + 1 < len(anchors) else 0.92
            out.append(self._parse_card(ob, a, next_y, now, source))
        return out

    def _parse_card(self, ob: Observation, anchor: OcrLine, next_y: float, now, source: str) -> Card:
        # 滴滴的时间行与「距你Xkm」同行但被 OCR 拆成两行（cx 不同，y 相同）。
        # 用锚点行自己的 y 作区域起点即可，「距你」行由圆点行外的独立行兜底。
        left, right = collect_region_lines(ob, anchor, next_y)
        c = Card(anchor=anchor, source=source)
        c.match_pct = tp.match_pct(anchor.text)
        win = tp.resolve_window(anchor.text, now)
        if win:
            c.depart_start, c.depart_end = win
        else:
            c.degraded.append("depart")
        if source == "trip" and c.match_pct is None:
            # 行程卡顺路度与时间同行但被 OCR 拆成两段（「70%顺路」cx=0.16 / 时间 cx=0.40，y 相同）
            for l in left:
                if l is anchor or abs(l.cy - anchor.cy) >= 0.012:
                    continue
                if tp.match_pct(l.text) is not None:
                    c.match_pct = tp.match_pct(l.text)
                    break

        dot_lines = [l for l in left if DOT_RE.match(l.text.strip()) and is_place_line(l.text)]
        tag_lines = [l for l in left if _is_tag_line(l.text)]
        tag_top = min((l.y for l in tag_lines), default=next_y)

        if dot_lines:
            o_line, d_line = dot_lines[0], dot_lines[1] if len(dot_lines) > 1 else None
            c.origin, c.origin_dist_km = split_place(o_line.text)
            if d_line:
                c.dest, c.dest_dist_km = split_place(d_line.text)
        # 「距你Xkm」独立行（时间行左侧）→ 距离兜底
        for l in left:
            if l is anchor:
                continue
            if _is_tag_line(l.text) or DOT_RE.match(l.text.strip()):
                continue
            if abs(l.cy - anchor.cy) < 0.012 and tp.first_dist_km(l.text):
                c.origin_dist_km = c.origin_dist_km or tp.first_dist_km(l.text)
        if not c.origin:
            c.degraded.append("origin")
        if not c.dest:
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
            if l.y < 0.45:
                continue
            if ANCHOR_RE_LOCAL.search(l.text):
                win = tp.resolve_window(l.text, now)
                if win:
                    out["depart_start"], out["depart_end"] = win
                break
        dots = [l for l in ob.lines if l.y > 0.45 and DOT_RE.match(l.text.strip()) and is_place_line(l.text)]
        if dots:
            out["origin_full"], _ = split_place(dots[0].text)
            if len(dots) > 1:
                out["dest_full"], _ = split_place(dots[1].text)
        # 价格：右列「● 106.46元」；主价 = 字号最大的价格行（「含膨胀奖」小字行可能排在前面）
        priced = [(l, tp.first_price(l.text)) for l in ob.lines
                  if l.y > 0.5 and l.cx > 0.55]
        priced = [(l, p) for l, p in priced if p is not None]
        if priced:
            out["price_yuan"] = max(priced, key=lambda lp: lp[0].h)[1]
        for l in ob.lines:
            if l.y < 0.5:
                continue
            for w in TAG_WORDS:
                if w in l.text and w not in out["tags"]:
                    out["tags"].append(w)
        out["seat"] = seat_from_tags(out["tags"])
        return out

    # ------------------------------------------------ 导航

    def ensure_owner(self, nav) -> bool:
        """归位到顺风车页（滴滴的顺风车页同时容纳三个订单 Tab）。"""
        for attempt in range(12):
            ob = nav.observe_now("ensure_owner")
            if ob.page in ("list", "owner"):
                return True
            if ob.page == "trip_list":
                nav.ctx.taps += 1
                nav.driver.tap(*POS["back_trip"])
                time.sleep(2.2)
            elif ob.page == "detail":
                nav.ctx.taps += 1
                nav.driver.tap(*POS["back_detail"])
                time.sleep(2.0)
            elif ob.page == "app_home":
                e = ob.find("顺风车")
                if e and abs(e.cy - _grid_row_y(ob)) < 0.06:
                    nav.ctx.taps += 1
                    nav.driver.tap(min(max(e.cx, 0.08), 0.92), min(max(e.cy, 0.3), 0.9))
                    time.sleep(3.5)
                else:
                    nav.ctx.taps += 1
                    nav.driver.tap(0.311, 0.766)
                    time.sleep(3.5)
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
            post = nav.guarded_tap(0, 0, "正在寻找乘客", ob, "trip_list", after_wait=3.0,
                                   relocate=self._relocate_trip_card)
            if post is None or post.page != "trip_list":
                nav.log(f"  ! 没有进入行程顺路单页（page={post.page if post else 'None'}）")
                return None
            return post
        label = self.sources[source]
        post = nav.guarded_tap(0, 0, label, ob, "list", after_wait=2.8,
                               relocate=self._relocate_tab(label))
        if post is None or post.page not in ("list", "owner"):
            nav.log(f"  ! 没有进入 {label} 列表（page={post.page if post else 'None'}）")
            return None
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
        """顺风车页行程卡「正在寻找乘客…」标题行（y≈0.53）。

        钳制避开顶部输入区、下方「查看全部」和左下「听单」悬浮钮。"""
        cands = [l for l in ob.lines if "正在寻找乘客" in l.text]
        if not cands:
            return None
        t = min(cands, key=lambda l: l.y)
        return min(max(t.cx, 0.10), 0.60), min(max(t.cy, 0.34), 0.68)

    @staticmethod
    def _relocate_tab(label: str):
        """Tab 实时定位：取该文字最靠下的出现（Tab 行在页面下半部；行程卡里不含这些词）。"""

        def f(ob: Observation) -> tuple[float, float] | None:
            cands = [l for l in ob.lines if label in l.text]
            if not cands:
                return None
            t = min(cands, key=lambda l: l.y)
            return min(max(t.cx, 0.08), 0.92), min(max(t.cy, 0.05), 0.915)

        return f


ANCHOR_RE_LOCAL = re.compile(
    r"(今天|今晚|今早|明天|明早|后天|大后天|\d{1,2}月\d{1,2}[日号])\s*(?:[01]?\d|2[0-3])[:：][0-5]\d"
)


def _grid_row_y(ob: Observation) -> float:
    """首页 icon 网格行的 y（以「代驾」为参照；找不到就用 0.77）。"""
    e = ob.find("代驾") or ob.find("打车")
    return e.cy if e else 0.77


def _is_tag_line(text: str) -> bool:
    return any(w in text for w in ("已支付", "愿", "承担", "人愿拼", "订单里程", "完单率")) and len(text) <= 30
