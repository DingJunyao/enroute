"""嘀嗒出行（com.didapinche.taxi）适配层。

实机结构（2026-12-13，样本在 /tmp 探索记录 + data/samples_native/dida/；trip 页 2026-12-17）：
- 启动直接落在「顺风车主」列表页：顶部是自己的行程卡（正在寻找顺路乘客…），
  下方 Tab 行 市内订单 / 跨城订单 / 常用路线（位置随状态漂移：0.536 或 0.075，必须 OCR 定位）。
- 市内卡片：锚点「明天00:10-00:20」+ 「•距你11.1km <起点>」+ 右列 ¥40.63
  + 「•江宁区・上坊 <终点地址>」+ 现金补贴 + 标签（1人 独享 已支付 不承担高速费）。
- 跨城卡片：锚点 + 「• 南京｜江宁区」（仅区名）+ 下一行地址「未来科技城… 30.4km」
  + 「• 潍坊｜临朐县」+ 地址 + ¥282.5。
- 跨城页顶部有「优选合拼」分组卡（85%顺路、2单｜共2人、含奖励¥126.1）——聚合卡，跳过不入库。
- 常用路线页：路线芯片（路线1/路线2，芯片右上角有「开启自动抢单」胶囊——危险）
  + 卡片带顺路度「明天17:55-18:25 70%顺路」+ 「•距你11.6km <起点>」+ 「• 29.9km <终点>」（距离在前）。
- 详情页：地图 + 「距上车点26.6公里，28分钟」+ 完整起终点 + 尾号**59
  + 底部全宽「顺路接上乘客」按钮（危险）+ 左上返回 (0.066,0.093)。
- 悬浮「智能听单｜设置」条（中部）；底部 Tab（首页/顺风车主/现金/消息/我的）。
- 行程页（trip）：点主页顶部自己的行程卡（「正在寻找顺路乘客…」）进入——
  顶部行程卡含「自动抢单」开关（危险！），下方「自选单216/合拼单」Tab + 订单列表。
  卡片与市内/跨城卡同构，锚点行尾带「65%顺路」。滚动后行程卡滚走、Tab 吸顶。
  空态时点返回会弹「开启自动抢单」挽留弹窗：右半「开启自动抢单」（危险）、
  左半「仍要返回」可点。返回箭头同 (0.066,0.093)。
"""

import re
import time

from . import safety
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

BUNDLE_ID = "com.didapinche.taxi"
PLATFORM = "dida"

POS = {
    "back_detail": (0.066, 0.093),
    "back_route": (0.066, 0.093),
    "back_trip": (0.066, 0.093),   # 行程页返回箭头（与详情页同位，实测）
    "stay_left": (0.20, 0.905),    # 挽留弹窗「仍要返回」（左半；右半是「开启自动抢单」绝不能点）
}

TAG_WORDS = ("1人", "2人", "3人", "4人", "独享", "拼车", "合拼", "已支付", "愿协商高速费", "不承担高速费", "舒适拼", "拼座")


class DidaTemplate(AppTemplate):
    bundle_id = BUNDLE_ID
    platform = PLATFORM
    sources = {"trip": "行程顺路单", "shinei": "市内订单", "kuacheng": "跨城订单", "route": "常用路线"}
    list_pages = ("trip_list", "list")
    back_pos = POS["back_detail"]
    # 路线芯片「路线 1/路线 2」；x 收窄避开芯片盒右上角的「开启自动抢单」胶囊
    _CHIP_RE = re.compile(r"路线\s*\d")
    _CHIP_X_CLAMP = (0.05, 0.42)

    # ------------------------------------------------ 分类

    def classify(self, ob: Observation) -> str:
        t = ob.text_all
        if ob.find("尾号") or ob.find("顺路接上乘客"):
            return "detail"
        if ob.find("自选单") and (ob.find("合拼单") or ob.find("自动抢单")) \
                and not re.search(r"路线\s*\d", t):
            # 行程页与常用路线页共用「自选单/合拼单」列表（route 页芯片盒里也有
            # 「开启自动抢单」）——有「路线N」芯片的是 route 页，落到 list 判定
            return "trip_list"
        if ob.find("市内订单") and ob.find("跨城订单") and ob.find("常用路线"):
            return "list"
        if ob.find("正在寻找顺路乘客") or ob.find("输入目的地"):
            # 行程卡区可见但没有 Tab 行 → 还在页面上部（列表被行程卡挡住）
            return "list" if ob.find("智能排序") else "owner"
        if ob.find("路线1") or ob.find("路线2") or ob.find("自选单"):
            return "list"
        if ob.find("首页") and ob.find("顺风车主") and ob.find("消息"):
            return "app_home"
        if len(ob.lines) < 6:
            return "launch_splash"
        return "unknown"

    # ------------------------------------------------ 列表解析

    def parse_cards(self, ob: Observation, now, source: str) -> list[Card]:
        anchors = card_anchors(ob)
        if source == "trip":
            # 行程卡首行（「明天17:40-18:40｜南京·…→马鞍山·…」）也像时间锚点，
            # 但它含路线箭头，不是订单卡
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

        dot_lines = [l for l in left if DOT_RE.match(l.text.strip()) and is_place_line(l.text)]
        tag_lines = [l for l in left if _is_tag_line(l.text)]
        tag_top = min((l.y for l in tag_lines), default=next_y)

        # 优选合拼聚合卡：区域内有「单｜共」字样 → 跳过
        if any("单｜共" in l.text or "单|共" in l.text for l in left):
            c.skip = True
            return c

        if dot_lines:
            o_line, d_line = dot_lines[0], dot_lines[1] if len(dot_lines) > 1 else None
            c.origin, c.origin_dist_km = split_place(o_line.text)
            if d_line:
                c.dest, c.dest_dist_km = split_place(d_line.text)
            # 地址行归属：跟在哪个圆点行后面就是哪一端；嘀嗒跨城的圆点行只有区名，
            # 地址在下一行（无圆点），合并成「区名 地址」
            last_dot_y, last_is_origin = o_line.y, True
            for l in left:
                if l is o_line or l is d_line or _is_tag_line(l.text) or DOT_RE.match(l.text.strip()):
                    if DOT_RE.match(l.text.strip()) and l is not o_line:
                        last_dot_y, last_is_origin = l.y, False
                    continue
                if l.y > last_dot_y + 0.006 and l.y < tag_top - 0.002:
                    addr = tp.clean_place(l.text)
                    if not addr or _is_noise(addr):
                        continue
                    addr, dist = split_place(addr)
                    if last_is_origin:
                        c.origin_dist_km = c.origin_dist_km or dist
                        c.origin_address = c.origin_address or addr
                        c.origin = f"{c.origin} {addr}".strip() if c.origin else addr
                    else:
                        c.dest_dist_km = c.dest_dist_km or dist
                        c.dest_address = c.dest_address or addr
                        c.dest = f"{c.dest} {addr}".strip() if c.dest else addr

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
        out = {"order_mileage_km": None, "pickup_dist_km": None, "pickup_eta_min": None,
               "passenger_tail": None, "origin_full": "", "dest_full": "",
               "depart_start": "", "depart_end": "", "price_yuan": None,
               "price2_label": "", "price2_yuan": None, "seat": None, "tags": []}
        t = ob.text_all
        from .appbase import MILEAGE_RE, ETA_RE, PASSENGER_RE

        if m := MILEAGE_RE.search(t):
            out["order_mileage_km"] = float(m.group(1))
        m2 = ETA_RE.search(t)
        if m2 and (m2.group(2) or m2.group(3)):
            out["pickup_dist_km"] = float(m2.group(1))
            out["pickup_eta_min"] = int(m2.group(2) or 0) * 60 + int(m2.group(3) or 0)
        if m := PASSENGER_RE.search(t):
            out["passenger_tail"] = m.group(1)
        # 时间锚点：含日期前缀时间的行（详情卡片顶部）
        for l in ob.lines:
            if l.y < 0.4:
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
        # 价格：右列带 ¥ 的行（详情卡片右侧 ¥282.5）
        for l in ob.lines:
            if l.y < 0.45 or l.cx < 0.6:
                continue
            p = tp.first_price(l.text)
            if p is not None and out["price_yuan"] is None:
                out["price_yuan"] = p
                break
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
        """嘀嗒启动即落在列表页，列表页就是「车主」主页，无需专门归位。"""
        for attempt in range(10):
            ob = nav.observe_now("ensure_owner")
            if ob.page == "list":
                return True
            if ob.page == "trip_list":
                nav.ctx.taps += 1
                nav.driver.tap(*POS["back_trip"])
                time.sleep(2.0)
                self._dismiss_stay_popup(nav)
            elif ob.page == "detail":
                nav.ctx.taps += 1
                nav.driver.tap(*POS["back_detail"])
                time.sleep(2.0)
            elif ob.page == "app_home":
                # 点底部「顺风车主」Tab——用 OCR 定位
                t = ob.find("顺风车主")
                if t:
                    nav.ctx.taps += 1
                    nav.driver.tap(min(max(t.cx, 0.1), 0.9), 0.949)
                    time.sleep(2.4)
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
                time.sleep(4.5)
        return False

    def goto_source(self, nav, source: str, ob: Observation) -> Observation | None:
        if source == "trip":
            post = nav.guarded_tap(0, 0, "正在寻找顺路乘客", ob, "trip_list", after_wait=2.8,
                                   relocate=self._relocate_trip_card)
            if post is None or post.page != "trip_list":
                nav.log(f"  ! 没有进入行程顺路单页（page={post.page if post else 'None'}）")
                return None
            return post
        label = self.sources[source]
        post = nav.guarded_tap(0, 0, label, ob, "list", after_wait=2.6,
                               relocate=self._relocate_tab(label))
        if post is None or post.page != "list":
            nav.log(f"  ! 没有进入 {label} 列表（page={post.page if post else 'None'}）")
            return None
        return post

    def leave_source(self, nav, source: str) -> None:
        if source == "trip":
            nav.ctx.taps += 1
            nav.driver.tap(*POS["back_trip"])
            time.sleep(2.0)
            self._dismiss_stay_popup(nav)
            return
        # 其余三个 Tab 同级，点「市内订单」回到默认列表即可；无需返回动作

    def _dismiss_stay_popup(self, nav) -> None:
        """空态行程页点返回会弹「开启自动抢单」挽留弹窗——点左半「仍要返回」关掉。"""
        ob = nav.observe_now("返回后复核")
        if not ob.find("仍要返回"):
            return
        try:
            nav.guarded_tap(0, 0, "仍要返回", ob, ("trip_list", "list"), after_wait=2.0,
                            relocate=lambda o: POS["stay_left"])
        except safety.SafetyError as exc:  # noqa: S110
            nav.log(f"  ! 挽留弹窗处理被安全层拦下（不影响主流程）: {exc}")

    def tap_point_for_card(self, anchor: OcrLine) -> tuple[float, float]:
        # 时间行左半（嘀嗒卡片右下没有按钮，但保持远离价格列）
        return min(max(anchor.cx, 0.10), 0.42), min(max(anchor.cy, 0.26), 0.88)

    def danger_zones(self, page: str) -> list[tuple[float, float, float, float]]:
        zones = [
            (0.28, 0.83, 0.72, 0.885),   # 中部「智能听单」悬浮条
            (0.82, 0.66, 1.00, 0.82),    # 列表右下 刷新 悬浮钮
            (0.00, 0.92, 1.00, 1.00),    # 底部 Tab 行
        ]
        if page == "trip_list":
            # 行程卡里的「自动抢单」开关与设置行（页面顶部全宽）
            zones.append((0.00, 0.155, 1.00, 0.345))
            # 空态返回时的挽留弹窗按钮区：只封右半「开启自动抢单」，左半「仍要返回」要能点
            zones.append((0.36, 0.83, 1.00, 0.97))
        return zones

    @staticmethod
    def _relocate_trip_card(ob: Observation) -> tuple[float, float] | None:
        """主页顶部自己的行程卡（「正在寻找顺路乘客…」标题行）。

        标题行 y≈0.42；钳制避开行程卡上部的开关行和下方的 Tab 行。"""
        cands = [l for l in ob.lines if "正在寻找顺路乘客" in l.text]
        if not cands:
            return None
        t = min(cands, key=lambda l: l.y)
        return min(max(t.cx, 0.10), 0.60), min(max(t.cy, 0.34), 0.60)

    @staticmethod
    def _relocate_tab(label: str):
        """Tab 行实时定位。三个 Tab 同行；取最靠上的一组出现（行程卡区不会有这些词）。"""

        def f(ob: Observation) -> tuple[float, float] | None:
            cands = [l for l in ob.lines if label in l.text]
            if not cands:
                return None
            t = min(cands, key=lambda l: l.y)
            return min(max(t.cx, 0.06), 0.94), min(max(t.cy, 0.05), 0.62)

        return f


ANCHOR_RE_LOCAL = re.compile(
    r"(今天|今晚|今早|明天|明早|后天|大后天|\d{1,2}月\d{1,2}[日号])\s*(?:[01]?\d|2[0-3])[:：][0-5]\d"
)


def _is_tag_line(text: str) -> bool:
    return any(w in text for w in ("已支付", "高速费", "人", "拼", "独享", "合")) and len(text) <= 34


def _is_noise(text: str) -> bool:
    return any(w in text for w in ("智能听单", "设置", "刷新", "顶部", "回到顶部", "没有更多", "到底了", "求助"))
