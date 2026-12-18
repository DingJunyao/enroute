"""导航状态机（通用）：观察 → 决策 → 安全校验 → 动作 → 确认。

固定节奏（2026-12-13 教训）：
- 每次点击前重新截图分类，不允许拿旧观察点坐标；
- 点击后必须复查页面是否变成预期形态，没变就记 stall，不盲目补点；
- 进详情只点卡片时间行，退出只点左上返回（模板可覆盖）；
- 含「抢单/接单/确认/邀请」类文字的行永远不点。

平台差异全部在 AppTemplate（hellobike.py / dida.py / didi.py / amap.py）里。
"""

import time
from datetime import datetime
from pathlib import Path

from . import safety
from .appbase import AppTemplate, augment_place_from_labels, card_bboxes, card_occluded, detail_matches, is_cut_card, needs_detail
from .driver import DriverError, IpbDriver
from .evidence import EVIDENCE_DIR, save_crop
from .notify import parse_banner
from .observer import Observation, observe
from .store import Store


class Navigator:
    def __init__(
        self,
        driver: IpbDriver,
        template: AppTemplate,
        store: Store,
        session_id: int,
        frames_dir: Path,
        *,
        enter_details: bool = True,
        min_match: int = 80,
        detail_limit: int = 60,
        max_swipes: int = 14,
        verbose: bool = True,
    ) -> None:
        self.driver = driver
        self.tpl = template
        self.store = store
        self.session_id = session_id
        self.frames_dir = frames_dir
        self.enter_details = enter_details
        self.min_match = min_match
        self.detail_limit = detail_limit
        self.max_swipes = max_swipes
        self.verbose = verbose
        self.ctx = safety.SafetyContext()
        self.seq = 0
        self.detail_used = 0
        self.last_fps: list[str] = []
        self.now = datetime.now()

    # ---- 基础 ----

    def log(self, msg: str) -> None:
        self.ctx.note(msg)
        if self.verbose:
            print(msg, flush=True)

    def observe_now(self, note: str = "") -> Observation:
        self.seq += 1
        shot = self.driver.screenshot(self.frames_dir / f"{self.seq:04d}.png")
        ob = observe(shot, platform=self.tpl.platform, classifier=self.tpl.classify)
        frame_id = self.store.add_frame(self.session_id, self.seq, shot, ob)
        ob.frame_id = frame_id  # type: ignore[attr-defined]
        if note:
            self.log(f"  [观察 #{self.seq}] page={ob.page} {note}")
        # 顺带抓顶部推送横幅：推送到达瞬间横幅就在屏幕上，零额外截屏成本
        try:
            p = parse_banner(ob.lines, self.now)
            if p:
                _, is_new = self.store.upsert_push(p)
                if is_new:
                    self.log(f"  · [横幅] {p['platform']} {p['depart_start'] or p['posted_raw']} "
                             f"{p['origin'][:14]} {p['price_yuan']}元 顺路{p['match_pct']}")
        except Exception:  # noqa: BLE001  横幅检测绝不能影响采集主流程
            pass
        return ob

    def banner_on_screen(self, ob: Observation) -> bool:
        """顶部推送横幅在场（平台推送，或微信等其他 App 的横幅）。此时点击顶部区域的
        按钮（返回箭头 y≈0.081、行程卡）会被横幅截胡，把手机带去别的 App——
        曾把 monitor 卡死在未知页面。"""
        from . import textparse as tp

        if parse_banner(ob.lines, self.now):
            return True
        band = " ".join(tp.clean_place(l.text) for l in ob.lines_in_band(0.012, 0.115))
        return "微信" in band

    def guarded_tap(self, nx: float, ny: float, target_text: str, ob_ref: Observation,
                    expect_page: str | tuple, after_wait: float = 1.6,
                    relocate=None, expect_pages: tuple | None = None) -> Observation | None:
        """新鲜观察复核 → 安全校验 → 点击 → 复查。返回点击后的观察。

        复核条件：页面类型一致（expect_pages 提供合法页集合时用它，如 route 页
        在 owner/list 之间游走），且目标文字仍在页面上（各家顶部都有轮播，
        不能整页比对文本）。relocate 提供时用新鲜观察重新计算点击坐标。"""
        pages = expect_pages or (ob_ref.page,)
        fresh = self.observe_now("点击前复核")
        if fresh.page not in pages:
            self.log(f"  ! 点击前页面已变化 {ob_ref.page}→{fresh.page}，放弃本次点击")
            return None
        if self.banner_on_screen(fresh):
            # 推送横幅随时会叠在屏幕顶部：点击正好命中横幅会被带去别的 App，等它收起
            self.log("  · 点击前有推送横幅在屏，等它收起")
            time.sleep(3.5)
            fresh = self.observe_now("横幅收起复核")
            if fresh.page not in pages or self.banner_on_screen(fresh):
                self.log("  ! 横幅仍在或页面已变化，放弃本次点击")
                return None
        if relocate is not None:
            pt = relocate(fresh)
            if pt is None:
                self.log("  ! 新观察里找不到点击目标，放弃本次点击")
                return None
            nx, ny = pt
        elif target_text and target_text not in fresh.text_all:
            self.log("  ! 页面上已找不到目标文字，放弃本次点击")
            return None
        safety.check_tap(nx, ny, target_text, fresh.page, zones=self.tpl.danger_zones(fresh.page))
        if self.ctx.exhausted:
            raise safety.SafetyError("会话点击上限/熔断已触发")
        self.ctx.taps += 1
        self.ctx.last_tap_ts = time.time()
        self.driver.tap(nx, ny)
        time.sleep(after_wait)
        return self.observe_now("点击后")

    # ---- 主流程 ----

    def harvest(self, modes: list[str]) -> bool:
        # 强制切到目标 App：上一个会话可能把手机留在别的 App 里，
        # 而各家的列表页长得像（都有「市内订单/跨城订单」），仅靠页面特征会认错 App。
        self.driver.home()
        time.sleep(1.0)
        self.driver.launch(self.tpl.bundle_id)
        time.sleep(5.0)
        if not self.tpl.ensure_owner(self):
            self.log("!! 无法到达车主页，会话终止")
            return False
        results = {}
        for mode in modes:
            if mode not in self.tpl.sources:
                self.log(f"!! {self.tpl.platform} 不支持来源 {mode}，跳过")
                results[mode] = True
                continue
            if self.ctx.exhausted:
                self.log("!! 熔断，提前结束剩余来源")
                break
            try:
                results[mode] = self.sweep_source(mode)
            except (safety.SafetyError, DriverError) as exc:
                self.log(f"!! 来源 {mode} 中止: {exc}")
                results[mode] = False
            if not self.tpl.ensure_owner(self):
                self.log("!! 无法归位到车主页，终止")
                return False
        return all(results.values())

    def _chip_visible_after_scrollback(self, label: str) -> bool:
        """滑动直到芯片行可见。三种情形：列表滚走了（page=list 但芯片行被收起，
        哈啰）→ 内容下移回顶；还停在页面上部（滴滴 route 点 Tab 后停在 owner
        视图，芯片在下方）→ 内容上移翻下来；滑过头回到 owner（哈啰）→ 继续
        翻下来自愈。滑进无关页面（detail 等）就放弃。"""
        f = self.tpl.relocate_route_chip(label)
        legal = set(self.tpl.list_pages) | {"owner"}
        for _ in range(3):
            ob = self.observe_now("芯片行探测")
            if ob.page not in legal:
                return False
            pt = f(ob)
            if pt is not None and pt[1] <= 0.90:
                # 芯片要完整可见才能点；贴着屏幕底缘（滴滴 owner 视图 y≈0.95）时
                # 点它容易落进底部 Tab 危险区，先翻下来
                return True
            if ob.page == "list":
                self.driver.swipe(0.5, 0.25, 0.5, 0.80, seconds=0.35)   # 内容下移 = 回顶
            else:
                self.driver.scroll_up()                                  # 内容上移 = 翻下来
            time.sleep(0.9)
        return False

    def sweep_route_chips(self, post: Observation, source: str, full_scan: bool = False) -> set[str] | None:
        """route 多芯片逐个切换+扫描。返回本轮指纹并集；None = 不走芯片路径（≤1 条）。"""
        chips = self.tpl.route_chips(post)
        if len(chips) <= 1:
            return None
        all_fps: set[str] = set()
        for label, (nx, ny) in chips:
            if self.ctx.exhausted:
                self.log("!! 熔断，剩余路线不再切换")
                break
            if not self._chip_visible_after_scrollback(label):
                self.log(f"  ! 无法定位芯片行，跳过「{label}」")
                continue
            try:
                post2 = self.guarded_tap(nx, ny, label, post, post.page, after_wait=2.4,
                                         relocate=self.tpl.relocate_route_chip(label),
                                         expect_pages=tuple(set(self.tpl.list_pages) | {"owner"}))
            except safety.SafetyError as exc:
                self.log(f"  ! 切换路线「{label}」被安全层拦下: {exc}")
                continue
            if post2 is None:
                self.log(f"  ! 切换路线「{label}」失败，跳过")
                continue
            self.log(f"  == 常用路线「{label}」")
            self.sweep_list_screen(source, full_scan=full_scan)
            all_fps.update(getattr(self, "last_fps", []))
        return all_fps

    def sweep_source(self, source: str) -> bool:
        ob = self.observe_now("sweep_source 起点")
        post = self.tpl.goto_source(self, source, ob)
        if post is None:
            return False
        if source == "route":
            all_fps = self.sweep_route_chips(post, source)
            if all_fps is not None:
                self.tpl.leave_source(self, source)
                return True
        ok = self.sweep_list_screen(source)
        self.tpl.leave_source(self, source)
        return ok

    # ---- 列表扫描（逐屏解析 + 缺字段才进详情） ----

    def sweep_list_screen(self, source: str, full_scan: bool = False) -> bool:
        """扫描一个来源的列表。full_scan=True（监控模式）时不因「没有新单」提前停，
        一定翻到底，保证每轮覆盖完整列表（消失判定才可靠）。"""
        seen: set[str] = set()
        self.last_fps = []
        sweep_fps: set[str] = set()
        details_done: set[str] = set()
        stalled = 0
        orders_new = 0
        prev_signature: tuple | None = None
        same_screens = 0
        nudges = 0
        for swipe_i in range(self.max_swipes):
            ob = self.observe_now(f"列表 {source} 第{swipe_i + 1}屏")
            if ob.page in ("content", "reward", "detail"):
                # 误入内容页/活动页，或上一步滑动退化成了点按落在卡片上：先退出再继续
                self.log(f"  · 扫描中停在 {ob.page} 页，退出后继续")
                self.tpl.leave_detail(self)
                continue
            if ob.page.startswith("popup"):
                # 扫描途中弹出弹窗（如哈啰「天降大红包」）：关掉后继续，不放弃本来源
                self.log(f"  · 扫描中弹出 {ob.page}，关闭后继续")
                self.tpl.dismiss_popup(self, ob.page)
                continue
            if ob.page not in self.tpl.list_pages:
                self.log(f"  ! 列表页变成 {ob.page}，停止本来源")
                self.last_fps = sorted(sweep_fps)
                return orders_new > 0
            cards = [c for c in self.tpl.parse_cards(ob, self.now, source) if c.depart_start]
            # 到底兜底：有的到底标记被悬浮条遮挡（哈啰「没有更多新单」被「自动听单」盖住，
            # OCR 只剩碎片），词表认不出。滚动后卡片集完全不变，只有「已到底」或
            # 「没滚动成功」两种可能，都该停——monitor 的 full_scan 也不例外。
            signature = tuple(sorted(
                (c.depart_start, c.origin[:12], c.dest[:12], str(c.price_yuan))
                for c in cards if not c.skip
            ))
            if signature and signature == prev_signature:
                same_screens += 1
                if same_screens >= 2:
                    self.log("  · 连续两屏内容不变，视为到底")
                    break
            else:
                same_screens = 0
            prev_signature = signature
            if not cards:
                if ob.find("到底了") or ob.find("没有更多") or ob.find("暂无更多"):
                    self.log("  · 已到底")
                    break
                stalled += 1
                if stalled >= 2:
                    self.log("  · 连续两屏没有卡片，停止")
                    break
                self.driver.scroll_up()
                continue
            boxes = card_bboxes(cards, ob)
            new_in_screen = 0
            skipped_match = skipped_cut = 0
            for card in cards:
                if card.skip:
                    continue
                if is_cut_card(card):
                    skipped_cut += 1  # 屏幕底缘残卡：地名一个都没有，带价也只是垃圾指纹
                    continue
                if not passes_match_gate(card.match_pct, self.min_match):
                    skipped_match += 1
                    continue
                row = card.to_row(self.tpl.platform, source)
                row["bbox"] = boxes.get(id(card.anchor))
                oid, is_new = self.store.upsert_order(self.session_id, row, ob.frame_id)
                self._save_list_evidence(oid, ob, row["bbox"])
                sweep_fps.add(row["fingerprint"])
                if is_new:
                    new_in_screen += 1
                    orders_new += 1
                    seen.add(row["fingerprint"])
                    tag = f"新单 {card.depart_start} {card.origin[:14]}→{card.dest[:14]} {card.price_yuan}元"
                    if card.degraded:
                        tag += f" 缺:{','.join(card.degraded)}"
                    self.log(f"  · {tag}")
                # 详情只是补救：文本被截断（省略号）、缺主价（悬浮条遮挡）、或地名只有
                # 区县/商圈级时才进（完整单不进，详情预算有限）。
                if (
                    self.enter_details
                    and self.detail_used < self.detail_limit
                    and needs_detail(card)
                    and row["fingerprint"] not in details_done
                ):
                    details_done.add(row["fingerprint"])
                    self.detail_used += 1
                    if not self.visit_detail(card, oid):
                        # 详情失败往往意味着页面已偏航，本屏剩余锚点的坐标已不可信
                        break
            if skipped_match or skipped_cut:
                self.log(f"  · 本屏跳过：低于顺路度门槛 {skipped_match} 单、底缘残卡 {skipped_cut} 单")
            # 轻滑两种情形（用户 2026-12-18 提议"滑动一点点屏幕使其完整展现"）：
            # ① 残卡贴底：只缺终点、锚点在屏幕下部；
            # ② 悬浮件遮挡：卡与悬浮条/刷新钮相交且恰好缺了价或终点（固定件遮滚动内容，滑动即错开）。
            # 完整版以新指纹入库，半卡由会话末 merge_partials 合并；不翻整屏、计次封顶。
            if nudges < 3 and any(
                (c.origin and not c.dest and c.anchor.cy > 0.72)
                or card_occluded(self.tpl.danger_zones(ob.page), boxes.get(id(c.anchor)), c)
                for c in cards
                if not c.skip and passes_match_gate(c.match_pct, self.min_match)
            ):
                nudges += 1
                self.log("  · 卡片贴底或被悬浮件遮挡，轻滑补全")
                self.driver.swipe(0.5, 0.76, 0.5, 0.46, seconds=0.35)
                time.sleep(1.2)
                continue
            if ob.find("到底了") or ob.find("没有更多") or ob.find("暂无更多"):
                self.log("  · 已到底")
                break
            if new_in_screen == 0 and not full_scan:
                stalled += 1
                if stalled >= 2:
                    self.log("  · 连续两屏没有新单，视为到底")
                    self.last_fps = sorted(sweep_fps)
                    break
            else:
                stalled = 0
            self.ctx.stalls = 0
            self.driver.scroll_up()
            time.sleep(1.4)
        self.last_fps = sorted(sweep_fps)
        self.log(f"  == 来源 {source} 完成：在场 {len(sweep_fps)}，新单 {orders_new}，详情 {len(details_done)}")
        return True

    def _save_list_evidence(self, order_id: int, ob: Observation, bbox: list | None) -> None:
        """把这一单的列表卡裁成证据小图（已存在则不重裁——同一单会反复出现在屏幕上）。"""
        if not bbox:
            return
        rel = f"evidence/o{order_id}_list.jpg"
        if (EVIDENCE_DIR / f"o{order_id}_list.jpg").exists():
            return
        saved = save_crop(ob.shot.path, bbox, rel)
        if saved:
            self.store.set_evidence(order_id, "list", bbox, saved)

    def visit_detail(self, card, order_id: int) -> bool:
        """点卡片时间行 → 详情解析 → 内容复核 → 返回列表。失败不影响主流程。"""
        anchor = card.anchor
        # 点击前新鲜复核：横幅在屏（会被截胡带去别的 App）或页面已偏航都不点
        pre = self.observe_now("进详情前复核")
        if pre.page not in self.tpl.list_pages:
            self.log("  · 跳过详情（点击前页面已变化）")
            return False
        if self.banner_on_screen(pre):
            self.log("  · 跳过详情（点击前有推送横幅在屏）")
            return False
        nx, ny = self.tpl.tap_point_for_card(anchor)
        try:
            safety.check_tap(nx, ny, anchor.text, "list", zones=self.tpl.danger_zones("list"))
        except safety.SafetyError as exc:
            self.log(f"  · 跳过详情（安全层: {exc}）")
            return False
        self.ctx.taps += 1
        self.driver.tap(nx, ny)
        time.sleep(2.4)
        ob = self.observe_now("详情")
        if ob.page == "detail":
            detail = self.tpl.parse_detail(ob, self.now)
            # 详情页文字地址被掐断时，从详情地图的标注里找回全名（嘀嗒/滴滴详情上半屏地图）
            for key in ("origin_full", "dest_full"):
                fixed = augment_place_from_labels(detail.get(key) or "", ob.lines)
                if fixed:
                    self.log(f"    地址补全(地图标注): {(detail.get(key) or '')[:14]} → {fixed[:20]}")
                    detail[key] = fixed
            if not detail_matches(card, detail):
                # 点偏打开了邻单的详情：覆盖错文本比不补更糟，只记 mismatch 留证据
                self.log(
                    f"  ! 详情与卡不符（可能点偏）：卡[{card.origin[:10]}→{card.dest[:10]}] "
                    f"详情[{(detail.get('origin_full') or '')[:10]}→{(detail.get('dest_full') or '')[:10]}]，不覆盖"
                )
                self.store.apply_detail(order_id, {}, ob.frame_id, "mismatch")
                self.tpl.leave_detail(self)
                self.observe_now("返回列表")
                return True
            self.store.apply_detail(order_id, detail, ob.frame_id, "ok")
            # 详情页整屏也是证据（完整地址/里程/价格，供核对页比对列表卡文本）
            detail_bbox = [0.0, 0.05, 1.0, 0.92]
            saved = save_crop(ob.shot.path, detail_bbox, f"evidence/o{order_id}_detail.jpg")
            if saved:
                self.store.set_evidence(order_id, "detail", detail_bbox, saved)
            self.log(
                f"    详情: {detail['origin_full'][:18]}→{detail['dest_full'][:18]}"
                f" 里程{detail['order_mileage_km']}km 接客{detail['pickup_dist_km']}km/{detail['pickup_eta_min']}min"
            )
            self.tpl.leave_detail(self)
            back = self.observe_now("返回列表")
            if back.page not in self.tpl.list_pages:
                self.log("  ! 返回后不在列表页，尝试归位")
                self.tpl.ensure_owner(self)
                return False
            return True
        if ob.page in ("content", "reward"):
            # 点错了（内容卡/活动横幅）：先退出去再继续
            self.tpl.leave_detail(self)
            self.observe_now("退出误入页")
        # 没进详情：原地不动（不能按返回），继续列表
        self.ctx.stalls += 1
        self.log(f"  · 点击卡片后页面={ob.page}，跳过该详情")
        return False


def passes_match_gate(match_pct: int | None, min_match: int) -> bool:
    """顺路度门槛：平台显示百分比时低于门槛跳过；不显示百分比不套用。"""
    return match_pct is None or match_pct >= min_match
