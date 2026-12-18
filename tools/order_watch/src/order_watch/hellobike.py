"""哈啰顺风车（com.jingyao.EasyBike）适配层。

页面类型（样本在 tools/order_capture/data/samples_native/hellobike/）：
- launch_splash / popup_launch / app_home / owner / trip_orders / list / detail / content / reward
两种采集模式：
- mode=trip    车主页 → 点「寻找乘客中」行程卡 → 顺路订单页（卡片带 顺路度%）
- mode=rec     车主页 → Tab：同城订单 / 跨城订单 / 常用路线
"""

import re
import time

from . import textparse as tp
from .appbase import (
    ANCHOR_RE,
    AppTemplate,
    Card,
    DOT_RE,
    ETA_RE,
    MILEAGE_RE,
    PASSENGER_RE,
    card_anchors,
    collect_region_lines,
    is_place_line,
    right_column_prices,
    seat_from_tags,
    split_place,
)
from .observer import Observation, OcrLine

BUNDLE_ID = "com.jingyao.EasyBike"
PLATFORM = "hellobike"

# 实测过的固定坐标（归一化）。
POS = {
    "tab_owner_home": (0.297, 0.940),   # 首页底部「车主」
    "popup_close": (0.499, 0.795),      # 冷启动弹窗 ×
    "popup_promo_close": (0.499, 0.758),  # 「天降大红包」营销弹窗 ×（在「立即领取」按钮下方，实测）
    "back_detail": (0.058, 0.081),      # 详情/顺路订单页 左上返回
    "caret_list": (0.080, 0.108),       # 列表页左上 ˅（收起回车主页）
}

BONUS_RE = re.compile(r"(?:含接单奖励|含平台奖|含奖励|含附加服务|含动态奖励)\s*(\d+(?:\.\d+)?)")
# Vision 偶尔把「单」读成日文「単」
MILEAGE_TEXT_RE = re.compile(r"订[单単]里程")
INCOME_RE = re.compile(r"收入\s*([\d.]+)\s*元")

TAG_WORDS = (
    "1人", "2人", "3人", "4人", "独享", "舒适拼", "拼座", "拼车", "合拼", "已预付",
    "超守信乘客", "成长值加成", "愿摊高速费", "愿协商高速费", "不承担高速费", "可协商",
    "已拼", "特快独享", "每小时价高", "接受拼座", "不拼", "感谢费", "送货", "准时宝",
)


def _is_tag_line(text: str) -> bool:
    return any(w in text for w in ("已预付", "成长值", "守信", "高速费", "人", "拼", "独享")) and len(text) <= 30


def _is_noise(text: str) -> bool:
    return any(w in text for w in ("没有更多", "到底了", "刷新", "顶部", "自动抢单", "听单", "求助"))


class HelloBikeTemplate(AppTemplate):
    bundle_id = BUNDLE_ID
    platform = PLATFORM
    sources = {"trip": "寻找乘客中", "tongcheng": "同城订单", "kuacheng": "跨城订单", "route": "常用路线"}
    list_pages = ("trip_orders", "list")
    back_pos = POS["back_detail"]
    # 路线芯片（名字+时刻，如「公司到溧水18:10」）；横滑被裁的芯片只露出「…」尾巴，
    # 也收进来（点露出的部分同样能切换）；起终点概要行靠噪声表（箭头/一）排除
    _CHIP_RE = re.compile(r"\d{1,2}[:：]\d{2}|…|\.{2}")

    # ------------------------------------------------ 分类

    def classify(self, ob: Observation) -> str:
        t = ob.text_all
        if ob.find("邀请车主") and ob.find("立即参与"):
            return "popup_launch"
        if ob.find("天降大红包") or (ob.find("首单券") and ob.find("立即领取")):
            # 乘客端营销弹窗（领券类），盖在列表页上层——「立即领取」含禁词绝不能点，
            # 只点弹窗下方的悬浮 ×。判定要放在 list 之前：弹窗遮不住底层的 Tab 行。
            return "popup_promo"
        if ob.find("尾号") or MILEAGE_TEXT_RE.search(t):
            return "detail"
        # 车主页要放在 content/reward 之前：它的快捷图标里也有「奖励中心」
        if ob.find("发布并搜索") and (ob.find("你将从") or ob.find("寻找乘客中") or ob.find("乘客已确认")):
            return "owner"
        if ob.find("顺路订单") and (ob.find("85%以上顺路") or ob.find("预约返程") or ob.find("智能排序")):
            return "trip_orders"
        if ob.find("同城订单") and ob.find("跨城订单") and ob.find("常用路线"):
            return "list"
        if ob.find("搜你想看的") or ob.find("听全文") or ob.find("来源｜") or ob.find("来源 |"):
            return "content"
        if ob.find("邀请有奖") or ob.find("券包套餐") or ob.find("接单神券"):
            return "reward"
        if ob.find("哈啰租车") or (ob.find("打车") and ob.find("骑行") and ob.find("消息")):
            return "app_home"
        if len(ob.lines) < 6:
            return "launch_splash"
        return "unknown"

    # ------------------------------------------------ 列表解析

    def parse_cards(self, ob: Observation, now, source: str) -> list[Card]:
        anchors = self._card_anchors(ob)
        out = []
        for i, a in enumerate(anchors):
            next_y = anchors[i + 1].y if i + 1 < len(anchors) else 0.92
            out.append(self._parse_card(ob, a, next_y, now, source))
        return out

    def _card_anchors(self, ob: Observation) -> list[OcrLine]:
        return card_anchors(ob)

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
        # 标签行只在左列找；右列的价格行（如「舒适拼35.6元」）也含「拼」字，不能混进来
        tag_top = min((l.y for l in tag_lines), default=next_y)

        if dot_lines:
            o_line, d_line = dot_lines[0], dot_lines[1] if len(dot_lines) > 1 else None
            c.origin, c.origin_dist_km = split_place(o_line.text)
            if d_line:
                c.dest, c.dest_dist_km = split_place(d_line.text)
            # 地址行归属：跟在哪个 • 行后面就是哪一端的地址
            last_dot_y, last_is_origin = o_line.y, True
            for l in left:
                if l is o_line or l is d_line or _is_tag_line(l.text) or DOT_RE.match(l.text.strip()):
                    if DOT_RE.match(l.text.strip()) and l is not o_line:
                        last_dot_y, last_is_origin = l.y, False
                    continue
                if l.y > last_dot_y + 0.008 and l.y < tag_top - 0.002:
                    addr = tp.clean_place(l.text)
                    if not addr or _is_noise(addr):
                        continue
                    if last_is_origin and not c.origin_address:
                        c.origin_address = addr
                    elif not last_is_origin and not c.dest_address:
                        c.dest_address = addr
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
        if m := MILEAGE_RE.search(t):
            out["order_mileage_km"] = float(m.group(1))
        m2 = ETA_RE.search(t)
        if m2 and (m2.group(2) or m2.group(3)):
            out["pickup_dist_km"] = float(m2.group(1))
            out["pickup_eta_min"] = int(m2.group(2) or 0) * 60 + int(m2.group(3) or 0)
        if m := PASSENGER_RE.search(t):
            out["passenger_tail"] = m.group(1)
        for l in ob.lines:
            if l.y < 0.5:
                continue
            if "订单里程" in l.text or (ANCHOR_RE.search(l.text) and l.h >= 0.014):
                win = tp.resolve_window(l.text, now)
                if win:
                    out["depart_start"], out["depart_end"] = win
                break
        dots = [l for l in ob.lines if l.y > 0.55 and DOT_RE.match(l.text.strip()) and is_place_line(l.text)]
        if dots:
            out["origin_full"], _ = split_place(dots[0].text)
            if len(dots) > 1:
                out["dest_full"], _ = split_place(dots[1].text)
        # 底部两档价格按钮：文字与数字常被 Vision 拆成两行，按「同行 y、数字在右」配对
        band = [l for l in ob.lines if 0.70 <= l.cy <= 0.875]
        labels = [l for l in band if re.fullmatch(r"(舒适拼|拼座|独享|合拼)", tp.clean_place(l.text))]
        nums = [l for l in band if re.fullmatch(r"[¥￥]?\d+(?:\.\d+)?元?", tp.clean_place(l.text))]
        for lab in labels:
            cand = [n for n in nums if abs(n.cy - lab.cy) < 0.012 and n.cx > lab.cx]
            if not cand:
                continue
            p = tp.first_price(min(cand, key=lambda n: n.cx - lab.cx).text)
            if p is None:
                continue
            if "舒适拼" in lab.text and out["price_yuan"] is None:
                out["price_yuan"], out["price2_label"] = p, "舒适拼"
            elif out["price2_yuan"] is None:
                out["price2_label"], out["price2_yuan"] = tp.clean_place(lab.text), p
        if out["price_yuan"] is None:
            for l in band:
                m = re.search(r"舒适拼\s*[\¥￥]?\s*(\d+(?:\.\d+)?)", l.text)
                if m:
                    out["price_yuan"], out["price2_label"] = float(m.group(1)), "舒适拼"
                    break
        # 「收入」变体详情页（拼成/独享单没有两档价按钮）：收入19.1元
        if out["price_yuan"] is None:
            m = INCOME_RE.search(t)
            if m:
                out["price_yuan"] = float(m.group(1))
        for l in ob.lines:
            if l.y < 0.60 or l.y >= 0.87:
                continue
            if re.fullmatch(r"(舒适拼|拼座|独享|合拼)", tp.clean_place(l.text)):
                continue
            for w in TAG_WORDS:
                if w in l.text and w not in out["tags"]:
                    out["tags"].append(w)
        out["seat"] = seat_from_tags(out["tags"])
        return out

    # ------------------------------------------------ 导航

    def ensure_owner(self, nav) -> bool:
        """无论当前在哪，把 App 归位到车主页。"""
        for attempt in range(14):
            ob = nav.observe_now("ensure_owner")
            page = ob.page
            if page == "owner":
                return True
            if page == "popup_launch":
                nav.ctx.taps += 1
                nav.driver.tap(*POS["popup_close"])
                time.sleep(1.5)
            elif page == "popup_promo":
                nav.ctx.taps += 1
                nav.driver.tap(*POS["popup_promo_close"])
                time.sleep(1.5)
            elif page == "app_home":
                nav.ctx.taps += 1
                nav.driver.tap(*POS["tab_owner_home"])
                time.sleep(2.2)
            elif page in ("trip_orders", "detail", "content", "reward"):
                nav.ctx.taps += 1
                nav.driver.tap(*POS["back_detail"])
                time.sleep(2.0)
            elif page == "list":
                nav.ctx.taps += 1
                nav.driver.tap(*POS["caret_list"])
                time.sleep(2.0)
            elif page == "launch_splash":
                time.sleep(2.5)
            else:
                if "哈啰" not in ob.text_all or attempt >= 9:
                    nav.log(f"  ! 未知页面（无哈啰特征），回桌面重启 App（屏上文本: {ob.text_all[:36]}）")
                    nav.driver.home()
                    time.sleep(1.0)
                    nav.driver.launch(self.bundle_id)
                    time.sleep(4.5)
                else:
                    nav.ctx.taps += 1
                    nav.driver.tap(*POS["back_detail"])
                    time.sleep(2.0)
        return False

    def dismiss_popup(self, nav, page: str) -> None:
        """关闭哈啰弹窗家族：冷启动邀请弹窗 / 领券类营销弹窗。"""
        pos = POS["popup_close"] if page == "popup_launch" else POS["popup_promo_close"]
        nav.ctx.taps += 1
        nav.driver.tap(*pos)
        time.sleep(1.5)

    def goto_source(self, nav, source: str, ob: Observation) -> Observation | None:
        """从车主页进入指定来源的列表页。返回点击后的观察；失败返回 None。"""
        if source == "trip":
            title = ob.find("寻找乘客中")
            if title is None:
                nav.log("  ! 车主页没有「寻找乘客中」的行程，跳过行程模式")
                return None
            post = nav.guarded_tap(0, 0, "寻找乘客中", ob, "trip_orders", after_wait=2.6,
                                   relocate=self._relocate_trip_title)
            if post is None or post.page != "trip_orders":
                nav.log(f"  ! 没有进入顺路订单页（page={post.page if post else 'None'}）")
                return None
            return post
        label = self.sources[source]
        post = nav.guarded_tap(0, 0, label, ob, "list", after_wait=2.4,
                               relocate=self._relocate_owner_tab(label))
        if post is not None and post.page == "detail":
            nav.log("  · Tab 点击误开详情，退出后重试")
            nav.ctx.taps += 1
            nav.driver.tap(*POS["back_detail"])
            time.sleep(2.0)
            ob2 = nav.observe_now("重试前")
            if ob2.page == "owner":
                post = nav.guarded_tap(0, 0, label, ob2, "list", after_wait=2.4,
                                       relocate=self._relocate_owner_tab(label))
        if post is None or post.page != "list":
            nav.log(f"  ! 没有进入列表页（page={post.page if post else 'None'}）")
            return None
        return post

    def leave_source(self, nav, source: str) -> None:
        pos = POS["back_detail"] if source == "trip" else POS["caret_list"]
        nav.ctx.taps += 1
        nav.driver.tap(*pos)
        time.sleep(2.0)

    @staticmethod
    def _relocate_trip_title(ob: Observation) -> tuple[float, float] | None:
        t = ob.find("寻找乘客中")
        if t is None:
            return None
        return min(max(t.cx, 0.10), 0.42), min(max(t.cy, 0.30), 0.80)

    @staticmethod
    def _relocate_owner_tab(label: str):
        """车主页 Tab 实时定位。三个标签同行；OCR 偶尔合并相邻标签，用等距插值。
        不做 y 钳制：点标签自身中心，安全层拦危险位置。"""
        keys = ("同城订单", "跨城订单", "常用路线")

        def f(ob: Observation) -> tuple[float, float] | None:
            found: dict[str, OcrLine] = {}
            for l in ob.lines:
                if l.y <= 0.5:
                    continue
                for k in keys:
                    if k in l.text and k not in found:
                        found[k] = l
            if label in found:
                t = found[label]
                return min(max(t.cx, 0.08), 0.72), min(max(t.cy, 0.70), 0.93)
            known = [keys.index(k) for k in found]
            if len(known) < 2:
                return None
            idx = keys.index(label)
            lo, hi = min(known), max(known)
            if not lo <= idx <= hi:
                return None
            nx = found[keys[lo]].cx + (found[keys[hi]].cx - found[keys[lo]].cx) * (idx - lo) / (hi - lo)
            ny = (found[keys[lo]].cy + found[keys[hi]].cy) / 2
            return min(max(nx, 0.08), 0.72), min(max(ny, 0.70), 0.93)

        return f


# ---- 模块级常量 ----
# （split_place / card_anchors 等工具由 appbase 提供）
