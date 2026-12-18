"""命令行入口。

  order-watch doctor            环境自检（设备 / 解锁 / ipb / 截屏）
  order-watch harvest           采集：--app hellobike|dida|didi|amap --modes ...
  order-watch stats             汇总统计
  order-watch report            统计报告（HTML）
  order-watch audit             逐单核对页（截图证据 + OCR + 解析 + 地理编码决策）
  order-watch parse-samples     对样本目录离线跑 OCR+解析（回归用）
"""

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

from . import amap as amap_app
from . import dida as dida_app
from . import didi as didi_app
from . import hellobike as hb
from . import safety
from . import textparse as tp
from .appbase import AppTemplate
from .driver import DEFAULT_DEVICE_UDID, DriverError, IpbDriver
from .navigator import Navigator
from .observer import observe, ocr_png, warm_up
from .store import Store

# 项目根的 data/：cli.py → order_watch → src → 项目根
DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"

# 平台注册表
TEMPLATES: dict[str, AppTemplate] = {
    hb.HelloBikeTemplate.platform: hb.HelloBikeTemplate(),
    dida_app.DidaTemplate.platform: dida_app.DidaTemplate(),
    didi_app.DidiTemplate.platform: didi_app.DidiTemplate(),
    amap_app.AmapTemplate.platform: amap_app.AmapTemplate(),
}

# 来源语义别名 → 各平台的实际来源 id（市内推荐：哈啰叫 tongcheng，其余平台叫 shinei）
MODE_ALIASES: dict[str, tuple[str, ...]] = {
    "trip": ("trip",),
    "tongcheng": ("tongcheng", "shinei"),
    "shinei": ("tongcheng", "shinei"),
    "kuacheng": ("kuacheng",),
    "route": ("route",),
}


def resolve_modes(tpl: AppTemplate, requested: list[str]) -> list[str]:
    """把请求的来源（语义 id）解析成该平台支持的来源 id，保序去重。"""
    out: list[str] = []
    for m in requested:
        for s in MODE_ALIASES.get(m, (m,)):
            if s in tpl.sources and s not in out:
                out.append(s)
    return out


def wait_for_unlock(drv: IpbDriver, timeout_s: int = 120) -> int:
    """手机熄屏/锁屏时：先侧键唤醒，再等解锁。返回 0=就绪，3=设备断开，4=超时。

    iOS 不允许外部改「自动锁定」设置，也解不开锁屏（密码必须人输）——只能唤醒
    + 等用户解锁，期间把要求打印清楚（网页端运行时这会出现在运行日志里）。"""
    try:
        drv.wake()   # 熄屏先点亮：锁屏界面看得见，用户才知道要解锁
        locked = None
        for _ in range(2):   # 偶发的 CoreDevice 隧道抖动，重试一次再下结论
            try:
                locked = drv.lock_state().get("passcodeRequired")
                break
            except Exception:  # noqa: BLE001
                time.sleep(2)
        if locked is None:
            print("!! 无法读取手机状态——USB 可能已断开。请重新插好数据线。")
            return 3
    except Exception:  # noqa: BLE001
        print("!! 无法读取手机状态——USB 可能已断开。请重新插好数据线。")
        return 3
    if not locked:
        return 0
    print(f"⚠ 手机处于锁屏，HID 点击无效。等待解锁（最多 {timeout_s} 秒）——请输入密码解锁，"
          "并把「自动锁定」设为「永不」。")
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        time.sleep(3)
        try:
            if not drv.lock_state().get("passcodeRequired"):
                print("已解锁，继续。")
                return 0
        except Exception:  # noqa: BLE001
            print("!! 与手机断开连接——请重新插好 USB 线。")
            return 3
    print("!! 等待解锁超时，任务结束（退出码 4）。请解锁手机后重新运行。")
    return 4


def cmd_doctor(args) -> int:
    print("== order-watch doctor ==")
    drv = IpbDriver()
    ok = True
    ls = drv.lock_state()
    locked = bool(ls.get("passcodeRequired"))
    print(("FAIL" if locked else "PASS"), "手机解锁状态", "(锁屏时 HID 输入无效)" if locked else "")
    ok &= not locked
    ipb = Path.home() / ".local/bin/ipb"
    print("PASS" if ipb.exists() else "FAIL", "ipb:", ipb)
    ok &= ipb.exists()
    try:
        p = drv._run(["doctor"])
        tail = [l for l in p.stdout.splitlines() if l.startswith(("PASS", "FAIL", "INFO", "WARN"))]
        for l in tail[-8:]:
            print("  ", l)
    except DriverError as exc:
        print("FAIL", "ipb doctor:", exc)
        ok = False
    shot_path = DATA_DIR / "doctor_shot.png"
    try:
        shot = drv.screenshot(shot_path)
        print("PASS", f"原生截屏 {shot.width}x{shot.height} -> {shot_path}")
    except Exception as exc:  # noqa: BLE001
        print("FAIL", "截屏:", exc)
        ok = False
    dt = warm_up()
    print("PASS", f"Vision OCR 预热 {dt:.1f}s")
    print("== 结果:", "通过" if ok else "有问题", "==")
    return 0 if ok else 1


def cmd_harvest(args) -> int:
    apps = [a.strip() for a in args.app.split(",") if a.strip()]
    unknown = [a for a in apps if a not in TEMPLATES]
    if unknown:
        print(f"未知平台: {unknown}（可选 {', '.join(TEMPLATES)}）")
        return 2
    requested = [m.strip() for m in args.modes.split(",") if m.strip()]
    drv = IpbDriver()
    rc = wait_for_unlock(drv)
    if rc:
        return rc
    store = Store(DATA_DIR / "order_watch.db")
    print("(Vision OCR 引擎预热中，首次约 30 秒——不是卡住)")
    warm_up()
    feed = _start_mac_banner_watch(lambda m: print(m, flush=True)) if args.capture_pushes else None
    for idx, app_id in enumerate(apps):
        tpl = TEMPLATES[app_id]
        if requested:
            modes = resolve_modes(tpl, requested)
            if not modes:
                print(f"[{app_id}] 所选来源均不支持（该平台可选 {list(tpl.sources)}），跳过")
                continue
        else:
            modes = list(tpl.sources)
        if idx:
            print(f"\n—— 切换平台：{app_id} ——")
        session_id = store.start_session(
            device=DEFAULT_DEVICE_UDID, app=tpl.bundle_id, modes=modes,
            params={"enter_details": args.enter_details, "min_match": args.min_match,
                    "max_swipes": args.max_swipes, "detail_limit": args.detail_limit},
        )
        frames = DATA_DIR / "frames" / f"{session_id:04d}_{time.strftime('%m%d_%H%M')}"
        print(f"会话 #{session_id}  平台: {app_id}  模式: {modes}  截图: {frames}")
        nav = Navigator(
            drv, tpl, store, session_id, frames,
            enter_details=args.enter_details,
            min_match=args.min_match,
            detail_limit=args.detail_limit,
            max_swipes=args.max_swipes,
        )
        try:
            nav.harvest(modes)
        except KeyboardInterrupt:
            print("\n(手动中止)")
            break  # 手动中止不再继续后面的平台
        except safety.SafetyError as exc:
            print(f"安全熔断: {exc}")
        except DriverError as exc:
            print(f"!! 设备异常: {exc}")
            if not drv.is_connected():
                print("!! ⚠ 与手机断开连接（USB 拔出/手机熄屏锁定过久）——请重新插好 USB 线、"
                      "解锁手机后重新运行。剩余平台不再继续，任务以状态码 3 结束。")
                _auto_reports()
                if feed:
                    feed.set()
                return 3
            print("   （连接仍在，继续下一个平台）")
            continue
        finally:
            removed = store.merge_partials(session_id)
            if removed:
                print(f"（会话末合并掉 {removed} 条半卡重复行）")
            store.end_session(session_id, nav.ctx.events)
            stats = store.stats()
            print("== 会话统计 ==")
            print(json.dumps(stats, ensure_ascii=False, indent=1))
    if feed:
        feed.set()
    _auto_reports()
    return 0


def _open_nc(drv: IpbDriver) -> None:
    """打开 iOS 通知中心：先回主屏再从顶部中央下滑——深链后可能停在任意
    App 里，直接下拉会被 App 自己的头部手势/下拉刷新干扰。"""
    drv.home()
    time.sleep(0.9)
    drv.swipe(0.5, 0.005, 0.5, 0.55, seconds=0.3)
    time.sleep(1.4)


def _match_push_card(pushes: list[dict], row) -> dict | None:
    """在当前通知中心的解析结果里找这条通知的卡。

    整卡匹配而不是匹配一行文字：平台必须一致（否则会把「20:15」这类同时刻的
    别的通知点开），时刻/起点前缀/价格加权评分，≥2 才算命中。"""
    best: dict | None = None
    best_score = 0
    for p in pushes:
        if p.get("platform") != row["platform"]:
            continue
        score = 0
        if row["depart_start"] and p["depart_start"] == row["depart_start"]:
            score += 3
        if row["origin"] and p["origin"] and row["origin"][:5] == p["origin"][:5]:
            score += 2
        if row["price_yuan"] is not None and p["price_yuan"] == row["price_yuan"]:
            score += 1
        if score > best_score:
            best, best_score = p, score
    return best if best_score >= 2 else None


def _verify_pushes(drv: IpbDriver, store: Store, limit: int) -> int:
    """逐条点开未验证的通知：深链进 App → 解析详情 → 记录是否仍有效。

    点通知卡只打开页面，不碰任何接单类按钮；每条处理完都回主屏——深链点错
    时不回主屏就会「回不来」。NC 按 App 折叠堆叠通知：第一次点击有时只是
    展开分组（页面 unknown），此时在展开态里对着同一张卡再点一次才是打开
    App；展开后能看到组内被压住的通知，所以每次点开后的屏幕都再解析入库。"""
    from .notify import parse_pushes
    from .observer import observe

    opened = 0
    for row in store.list_unopened_pushes(limit):
        tpl = TEMPLATES.get(row["platform"])
        if tpl is None:
            continue
        done = False
        ob = None
        for attempt in range(2):
            _open_nc(drv)
            shot = drv.screenshot(DATA_DIR / "frames" / f"notify_open_{row['id']}_{attempt}.png")
            (_, _), lines = ocr_png(shot.path)
            # 展开态能看到组内其它通知：顺手入库
            pushes = parse_pushes(lines, datetime.now())
            for p in pushes:
                _, is_new = store.upsert_push(p)
                if is_new:
                    print(f"  · [新·展开] {p['platform']} {p['depart_start'] or p['posted_raw']} "
                          f"{p['origin'][:14]} {p['price_yuan']}元 顺路{p['match_pct']}")
            # 整卡匹配（平台一致 + 时刻/起点/价格评分），找到才点
            card = _match_push_card(pushes, row)
            if card is None:
                break
            drv.tap(*card["tap"])
            time.sleep(2.6)
            shot2 = drv.screenshot(DATA_DIR / "frames" / f"notify_opened_{row['id']}.png")
            ob = observe(shot2, platform=row["platform"], classifier=tpl.classify)
            if ob.page != "unknown":
                done = True
                break
            # unknown：多半是点开了 NC 的分组折叠（组已展开），重开 NC 再点一次
        drv.home()   # 无论成败都回主屏：深链点错时把自己救回来
        time.sleep(0.8)
        if not done:
            print(f"  · [{row['platform']}] {(row['origin'] or '')[:14]} "
                  f"{row['depart_start'] or row['posted_raw']} → 找不到匹配的通知卡（分组折叠/已清），标记未知")
            store.mark_push_opened(row["id"], "", None, {})
            continue
        now = datetime.now()
        valid = None
        verdict_note = ""
        detail: dict = {}
        if ob.page == "detail":
            detail = tpl.parse_detail(ob, now)
            # 滴滴详情底部只剩「候补接单」= 单已被别人接走（只能排队候补）
            if "候补" in ob.text_all:
                valid = 0
                verdict_note = "已被接走（候补）"
            else:
                # 深链打开的详情要和通知对得上（点错通知会落到别的单的详情页）
                dep = detail.get("depart_start") or ""
                if row["depart_start"] and dep and dep != row["depart_start"]:
                    valid = None
                    verdict_note = "页面与通知不符（可能点错）"
                else:
                    valid = 1   # 深链直达订单详情 = 单还在
        elif ob.page in tpl.list_pages:
            cards = [c for c in tpl.parse_cards(ob, now, "push") if c.depart_start]
            hit = any(
                c.depart_start == row["depart_start"]
                and (not row["origin"] or c.origin[:6] == row["origin"][:6])
                for c in cards
            )
            valid = 1 if hit else 0
        store.mark_push_opened(row["id"], ob.page, valid, detail)
        opened += 1
        verdict = {1: "有效", 0: "无效", None: "未知"}[valid]
        if verdict_note:
            verdict = verdict_note
        print(f"  · 点开 [{row['platform']}] {row['depart_start'] or row['posted_raw']} "
              f"{(row['origin'] or '')[:14]} → {ob.page}，{verdict}"
              + (f" 里程{detail.get('order_mileage_km')}km" if detail.get("order_mileage_km") else ""))
    return opened


def cmd_notify(args) -> int:
    from datetime import datetime

    drv = IpbDriver()
    store = Store(DATA_DIR / "order_watch.db")
    total = store.conn.execute("SELECT count(*) n FROM pushes").fetchone()["n"]

    # 非截屏通道（默认）：① 直读本机通知中心库（镜像落库的）；② AX 直读通知中心面板
    # （镜像通知不落库，但面板里一条不漏）；都不行再回退截屏读手机通知中心。
    if args.source in ("auto", "mac", "panel"):
        from .macnotify import db_readable, read_nc_panel, read_pushes

        if args.source in ("auto", "mac") and db_readable():
            pushes = read_pushes(datetime.now(), since_minutes=args.since_minutes)
            new = 0
            for p in pushes:
                _, is_new = store.upsert_push(p)
                if is_new:
                    new += 1
                    print(f"  · [Mac推送] {p['platform']} {p['depart_start'] or p['posted_raw']} "
                          f"{p['origin'][:14]} {p['price_yuan']}元 顺路{p['match_pct']}")
            total = store.conn.execute("SELECT count(*) n FROM pushes").fetchone()["n"]
            print(f"== Mac 通知库直读完成（非截屏）：本次新增 {new} 条，库中累计 {total} 条")
            if args.source == "mac":
                return 0
        elif args.source in ("auto", "mac"):
            print("(Mac 通知库不可读，跳过库通道)")

        if args.source in ("auto", "panel"):
            pushes, note = read_nc_panel(datetime.now())
            if note:
                print(f"(通知中心面板直读不可用: {note})")
            else:
                new = 0
                for p in pushes:
                    _, is_new = store.upsert_push(p)
                    if is_new:
                        new += 1
                        print(f"  · [面板] {p['platform']} {p['depart_start']} "
                              f"{p['origin'][:14]} {p['price_yuan']}元 顺路{p['match_pct']}")
                total = store.conn.execute("SELECT count(*) n FROM pushes").fetchone()["n"]
                print(f"== 通知中心面板直读完成（非截屏）：读到 {len(pushes)} 条，本次新增 {new} 条，库中累计 {total} 条")
                if args.source == "panel" or pushes:
                    return 0
                print("（面板无四平台推送，回退截屏读取手机通知中心）")
        elif args.source == "panel":
            return 0

    rc = wait_for_unlock(drv)
    if rc:
        return rc
    warm_up()

    from .notify import parse_pushes

    shots = DATA_DIR / "frames" / f"notify_{time.strftime('%m%d_%H%M')}"
    shots.mkdir(parents=True, exist_ok=True)
    _open_nc(drv)
    seen_new = 0
    for round_i in range(args.scroll + 1):
        shot = drv.screenshot(shots / f"nc_{round_i}.png")
        (_, _), lines = ocr_png(shot.path)
        for p in parse_pushes(lines, datetime.now()):
            _, is_new = store.upsert_push(p)
            if is_new:
                seen_new += 1
                print(f"  · [新] {p['platform']} {p['depart_start'] or p['posted_raw']} "
                      f"{p['origin'][:14]} {p['price_yuan']}元 顺路{p['match_pct']}")
        drv.swipe(0.5, 0.62, 0.5, 0.28, seconds=0.4)   # 通知中心内向下翻历史
        time.sleep(1.2)
    drv.home()
    total = store.conn.execute("SELECT count(*) n FROM pushes").fetchone()["n"]
    print(f"== 通知读取完成：本次新增 {seen_new} 条，库中累计 {total} 条")

    if args.open_pushes:
        opened = _verify_pushes(drv, store, args.open_limit)
        print(f"== 点开验证 {opened} 条")
    return 0


def cmd_stats(args) -> None:
    store = Store(DATA_DIR / "order_watch.db")
    print(json.dumps(store.stats(), ensure_ascii=False, indent=1))


def _start_mac_banner_watch(log) -> "object | None":
    """后台横幅监听线程（AX，非截屏、零点击）：推送到达时 Mac 上弹的横幅本身就是
    AX 可读窗口——1s 轮询 NotificationCenter 进程的窗口即捕获，不需要打开通知中心
    面板。通知中心进程未运行时无横幅可读，轮询自然空转。返回 stop 句柄（.set() 结束）。"""
    import threading

    from .macnotify import banner_pushes

    stop = threading.Event()

    def worker() -> None:
        try:
            store2 = Store(DATA_DIR / "order_watch.db")
        except Exception:
            return
        seen: set[str] = set()
        while not stop.is_set():
            try:
                for p in banner_pushes(datetime.now()):
                    if p["fingerprint"] in seen:
                        continue
                    seen.add(p["fingerprint"])
                    _, is_new = store2.upsert_push(p)
                    if is_new:
                        log(f"  · [横幅AX] {p['platform']} {p['depart_start']} "
                            f"{p['origin'][:14]} {p['price_yuan']}元 顺路{p['match_pct']}")
            except Exception:
                pass
            stop.wait(1.0)

    threading.Thread(target=worker, daemon=True).start()
    log("  · [横幅AX] 后台监听已启用（Mac 横幅非截屏通道）")
    return stop


def _auto_reports() -> None:
    """采集/监控/地理编码结束后自动刷新统计报告与核对页（失败不碍主流程）。

    页面本身还有 20s 轮询 Last-Modified 的自动重载——生成侧更新后，开着的页面会自己变。"""
    try:
        from .report import generate_report, load_rows

        if load_rows():
            generate_report()
            print("统计报告已自动更新")
    except Exception as exc:  # noqa: BLE001
        print(f"(统计报告自动更新失败: {exc})")
    try:
        from .audit import build_audit_html

        build_audit_html()
        print(f"核对页已自动更新: {DATA_DIR / 'audit.html'}")
    except Exception as exc:  # noqa: BLE001
        print(f"(核对页自动更新失败: {exc})")


def cmd_parse_samples(args) -> int:
    """离线回归：对样本目录跑 OCR+解析，打印字段，不碰设备。"""
    tpl = TEMPLATES[args.app]
    warm_up()
    root = Path(args.dir)
    now = datetime.now()
    for png in sorted(root.rglob("*.png")):
        from .observer import Observation, Shot, ocr_png

        (w, h), lines = ocr_png(png)
        ob = Observation(shot=Shot(path=png, width=w, height=h, ts=0.0), lines=lines, platform=tpl.platform)
        ob.page = tpl.classify(ob)
        print(f"== {png.relative_to(root)}  page={ob.page}  {len(lines)} 行")
        if ob.page in tpl.list_pages or ob.page == "trip_orders":
            for c in tpl.parse_cards(ob, now, "samples"):
                if c.skip:
                    print("   [聚合卡，跳过]", c.anchor.text)
                    continue
                print(f"   [{c.depart_start}~{c.depart_end}] {c.origin} -> {c.dest}"
                      f"  {c.price_yuan}元 拼座{c.price2_yuan} 奖{c.bonus_yuan}"
                      f"  {c.seat} 匹配{c.match_pct}%"
                      + (f"  缺:{c.degraded}" if c.degraded else ""))
        elif ob.page == "detail":
            d = tpl.parse_detail(ob, now)
            print("   ", json.dumps({k: v for k, v in d.items() if v}, ensure_ascii=False)[:300])
    return 0


def cmd_report(args) -> int:
    from .report import generate_report, print_summary, load_rows

    rows = load_rows()
    if not rows:
        print("库里没有可用数据，先跑 order-watch harvest")
        return 1
    print_summary(rows)
    out = generate_report(Path(args.out) if args.out else None)
    print(f"\n报告已生成: {out}")
    return 0


def cmd_audit(args) -> int:
    from .audit import build_audit_html

    out = build_audit_html(Path(args.out) if args.out else None, inline=args.inline, backfill=args.backfill)
    print(f"核对页已生成: {out}")
    return 0


def cmd_monitor(args) -> int:
    from datetime import datetime

    apps = [a.strip() for a in args.app.split(",") if a.strip()]
    unknown = [a for a in apps if a not in TEMPLATES]
    if unknown:
        print(f"未知平台: {unknown}（可选 {', '.join(TEMPLATES)}）")
        return 2
    requested = [s.strip() for s in args.source.split(",") if s.strip()]
    if not requested:
        print("至少选择一个来源")
        return 2
    # 平台 × 来源的组合逐个监控（每个组合一个完整会话，动态统计按会话分组才正确）
    combos: list[tuple[str, AppTemplate, str]] = []
    for app_id in apps:
        tpl = TEMPLATES[app_id]
        got = resolve_modes(tpl, requested)
        if not got:
            print(f"[{app_id}] 所选来源均不支持（该平台可选 {list(tpl.sources)}），跳过")
            continue
        combos.extend((app_id, tpl, src) for src in got)
    if not combos:
        print("没有可监控的平台×来源组合")
        return 2
    drv = IpbDriver()
    rc = wait_for_unlock(drv)
    if rc:
        return rc
    store = Store(DATA_DIR / "order_watch.db")
    print("(Vision OCR 引擎预热中，首次约 30 秒——不是卡住)")
    warm_up()
    feed = _start_mac_banner_watch(lambda m: print(m, flush=True)) if args.capture_pushes else None
    for combo_idx, (app_id, tpl, src) in enumerate(combos):
        # 冷启动目标 App——monitor 之前不冷启动，手机停在别的平台时
        # 「长得像」的列表页会骗过 ensure_owner，直接在错误的 App 上跑
        drv.home()
        time.sleep(1.0)
        drv.launch(tpl.bundle_id)
        time.sleep(5.0)
        session_id = store.start_session(
            device=DEFAULT_DEVICE_UDID, app=tpl.bundle_id, modes=[src],
            params={"interval": args.interval, "sweeps": args.sweeps, "min_match": args.min_match},
        )
        frames = DATA_DIR / "frames" / f"{session_id:04d}_{time.strftime('%m%d_%H%M')}"
        pace = "连续" if args.interval <= 0 else f"间隔 {args.interval}s"
        print(f"监控会话 #{session_id}  {app_id}/{src}（组合 {combo_idx + 1}/{len(combos)}）"
              f"  {pace}  共 {args.sweeps} 轮（Ctrl+C 随时结束并出统计）")
        nav = Navigator(
            drv, tpl, store, session_id, frames,
            enter_details=args.enter_details,
            min_match=args.min_match,
            max_swipes=args.max_swipes,
        )
        try:
            for i in range(1, args.sweeps + 1):
                if nav.ctx.exhausted:
                    print("!! 熔断，提前结束")
                    break
                print(f"== 第 {i}/{args.sweeps} 轮 ==")
                if not tpl.ensure_owner(nav):
                    # 归位失败（手机可能被推送到微信等别的 App）：强制回桌面冷启动再试一次，
                    # 仍不行才结束——之前会直接终止并把手机留在未知页面
                    print("  ! 归位失败，强制回桌面冷启动再试一次")
                    drv.home()
                    time.sleep(1.0)
                    drv.launch(tpl.bundle_id)
                    time.sleep(5.0)
                    if not tpl.ensure_owner(nav):
                        print("!! 无法归位到列表页，结束监控")
                        break
                ob = nav.observe_now("monitor 起点")
                post = tpl.goto_source(nav, src, ob)
                if post is None:
                    print("  ! 进入列表失败，跳过本轮")
                elif src == "route" and (all_fps := nav.sweep_route_chips(post, src, full_scan=True)) is not None:
                    # 多条常用路线：逐芯片扫描完成，本轮指纹取并集
                    nav.last_fps = list(all_fps)
                else:
                    nav.sweep_list_screen(src, full_scan=True)
                tpl.leave_source(nav, src)
                fps = list(getattr(nav, "last_fps", []))
                store.record_sweep(session_id, src, i, fps)
                print(f"  ● 本轮在场 {len(fps)} 单")
                if i < args.sweeps and args.interval > 0:
                    print(f"  … {args.interval}s 后开始下一轮（期间每 20s 轻触状态栏左角保活，防止熄屏）")
                    remaining = args.interval
                    while remaining > 0:
                        chunk = min(20, remaining)
                        time.sleep(chunk)
                        remaining -= chunk
                        if remaining > 0:
                            try:
                                # 状态栏左角（时钟区）无交互；避开屏幕顶中央——那里的
                                # 轻触会被当成顶部下拉手势的起点，会拉出通知
                                drv.tap(0.06, 0.02)
                            except DriverError:
                                pass
        except KeyboardInterrupt:
            print("\n(手动结束，出统计)")
            break  # 手动结束不再继续后面的组合
        except safety.SafetyError as exc:
            print(f"安全熔断: {exc}")
        except DriverError as exc:
            print(f"!! 设备异常: {exc}")
            if not drv.is_connected():
                print("!! ⚠ 与手机断开连接——请重新插好 USB 线、解锁手机后重新运行。"
                      "剩余组合不再继续，任务以状态码 3 结束。")
                _auto_reports()
                if feed:
                    feed.set()
                return 3
            print("   （连接仍在，继续下一个组合）")
            continue
        finally:
            store.end_session(session_id, nav.ctx.events)
            print_dynamics(store, session_id)
    if feed:
        feed.set()
    _auto_reports()
    return 0


def print_dynamics(store: Store, session_id: int) -> None:
    """监控结束时的控制台动态统计。"""
    from .dynamics import build_dynamics

    dyn = build_dynamics(store, [session_id])
    if not dyn or not dyn.get("groups"):
        print("（没有可用于动态统计的轮次数据）")
        return
    for g in dyn["groups"]:
        print(f"\n== {g['label']}：{len(g['seqs'])} 轮 ==")
        for i, seq in enumerate(g["seqs"]):
            print(f"  第{g['seqs_num'][i]}轮 {seq[11:16]}  在场 {g['present'][i]}  新增 {g['new'][i]}  消失 {g['gone'][i]}")
    print(f"\n观测单总数 {dyn['orders_tracked']}")
    gone_orders = [o for o in dyn["order_rows"] if o["gone"]]
    if gone_orders:
        print("消失的单（分类按消失时距出发的剩余时间）：")
        for o in gone_orders:
            cls = "到点/超时消失" if o["remaining_min"] is not None and o["remaining_min"] < 0 else (
                "临近出发消失" if o["remaining_min"] is not None and o["remaining_min"] < 30 else "提前消失（被接走或被取消）")
            life = f"{o['lifespan_min']:.0f}分钟" if o["lifespan_min"] is not None else "?"
            rem = f"剩 {o['remaining_min']:.0f} 分" if o["remaining_min"] is not None else "?"
            print(f"  {o['depart_start'][5:16]} {o['origin'][:14]}→{o['dest'][:14]}  观测 {life}，消失时 {rem} → {cls}")
    if dyn.get("price_changes"):
        print("改价单（同单出现不同报价）：")
        for pc in dyn["price_changes"]:
            print(f"  {pc['label']}  价格序列: {pc['prices']}")


def cmd_watch(args) -> int:
    """后台监听（零接触，双通道并行）：
    - Mac 横幅 AX 线程：推送到达时 Mac 弹的横幅是 AX 可读窗口，1s 轮询即捕获；
    - 手机截图线程：devicectl 纯截图（锁屏也能拍、零 HID 输入），OCR 抽推送 +
      屏幕内容变化时把截图存档到 watch_screens/（供事后查看手机当时显示什么）。
    推送入库 pushes 表（指纹去重）。Ctrl+C 结束。"""
    import threading
    from datetime import datetime

    from .macnotify import banner_pushes
    from .observer import ocr_png, warm_up
    from .notify import parse_pushes_loose

    store = Store(DATA_DIR / "order_watch.db")
    print("(Vision OCR 引擎预热中，首次约 30 秒——不是卡住)")
    warm_up()
    drv = IpbDriver()
    frames = DATA_DIR / "frames" / f"watch_{time.strftime('%m%d_%H%M')}"
    frames.mkdir(parents=True, exist_ok=True)
    archive = DATA_DIR / "watch_screens"
    archive.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()

    def ingest(pushes, tag) -> None:
        try:
            for p in pushes:
                _, is_new = store.upsert_push(p)
                if is_new:
                    print(f"  · [{tag}] {p['platform']} {p['depart_start'] or p['posted_raw']} "
                          f"{p['origin'][:14]} {p['price_yuan']}元 顺路{p['match_pct']}", flush=True)
        except Exception:
            pass

    def mac_worker() -> None:
        while not stop.is_set():
            try:
                ingest(banner_pushes(datetime.now()), "横幅AX")
            except Exception:
                pass
            stop.wait(args.interval)

    def phone_worker() -> None:
        tmp = frames / "cur.png"
        last_sig = None
        while not stop.is_set():
            try:
                shot = drv.screenshot(tmp)
                (_, _), lines = ocr_png(shot.path)
                now = datetime.now()
                ingest(parse_pushes_loose(lines, now), "手机")
                sig = tuple(l.text for l in lines[:40])
                if sig != last_sig:
                    last_sig = sig
                    # 屏幕内容变了：存档缩图（手机当时显示什么，供事后核对）
                    from PIL import Image
                    day_dir = archive / time.strftime("%Y%m%d")
                    day_dir.mkdir(parents=True, exist_ok=True)
                    im = Image.open(tmp)
                    im.thumbnail((480, 1040))
                    im.convert("RGB").save(day_dir / f"{time.strftime('%H%M%S')}.jpg", "JPEG", quality=55)
            except Exception as exc:
                print(f"(手机截图失败: {exc})", flush=True)
            stop.wait(args.phone_interval)

    def cleanup_worker() -> None:
        keep = time.time() - args.keep_days * 86400
        while not stop.is_set():
            try:
                for d in archive.iterdir():
                    if d.is_dir() and d.stat().st_mtime < keep:
                        for f in d.iterdir():
                            f.unlink(missing_ok=True)
                        d.rmdir()
            except Exception:
                pass
            stop.wait(3600)

    ts = [threading.Thread(target=mac_worker, daemon=True),
          threading.Thread(target=phone_worker, daemon=True),
          threading.Thread(target=cleanup_worker, daemon=True)]
    for th in ts:
        th.start()
    print(f"后台监听已启动（Ctrl+C 结束）：Mac 横幅 AX 每 {args.interval}s · "
          f"手机截图每 {args.phone_interval}s（内容变化时存档 watch_screens/，留 {args.keep_days} 天）")
    try:
        while any(th.is_alive() for th in ts):
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n后台监听手动结束")
    stop.set()
    for th in ts:
        th.join(timeout=3)
    total = store.conn.execute("SELECT count(*) n FROM pushes").fetchone()["n"]
    print(f"== 已结束，库中累计推送 {total} 条")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="order-watch", description="顺风车订单自动采集（有线驱动 iPhone）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="环境自检")

    p_h = sub.add_parser("harvest", help="自动翻订单并采集")
    p_h.add_argument("--app", default="hellobike",
                     help="平台，逗号分隔可选多个: hellobike 哈啰 / dida 嘀嗒 / didi 滴滴 / amap 高德（顺序逐个采集）")
    p_h.add_argument("--modes", default="",
                     help="逗号分隔的来源；默认用该平台的全部来源。不支持的来源按平台自动跳过/映射（哈啰的市内叫 tongcheng，其余叫 shinei）")
    p_h.add_argument("--no-details", dest="enter_details", action="store_false", help="缺字段也不进详情")
    p_h.add_argument("--min-match", type=int, default=80,
                     help="顺路度门槛（%%）：行程/常用路线列表里低于它的单直接跳过；同城/跨城无百分比不套用")
    p_h.add_argument("--max-swipes", type=int, default=14, help="每个来源最多翻几屏")
    p_h.add_argument("--detail-limit", type=int, default=60, help="每次会话最多进多少个详情")
    p_h.add_argument("--capture-pushes", action="store_true",
                     help="同时读取推送通知（Mac 横幅 AX 后台监听，网页端「同时读取通知」勾选即传）")

    p_s = sub.add_parser("stats", help="汇总统计")

    p_p = sub.add_parser("parse-samples", help="离线解析样本目录（回归）")
    p_p.add_argument("--app", default="hellobike", choices=sorted(TEMPLATES))
    p_p.add_argument("--dir", default=str(Path(__file__).resolve().parent.parent.parent / "order_capture" / "data" / "samples_native"))

    p_r = sub.add_parser("report", help="分析已抓数据并生成 HTML 报告")
    p_r.add_argument("--out", default="", help="输出路径（默认 data/report.html）")

    p_a = sub.add_parser("audit", help="生成逐单核对页（截图证据 + OCR 原文 + 解析 + 地理编码决策）")
    p_a.add_argument("--out", default="", help="输出路径（默认 data/audit.html）")
    p_a.add_argument("--inline", action="store_true",
                     help="证据图内嵌为 base64（供 EnRoute 网页端抽屉展示；默认走相对路径，双击即看）")
    p_a.add_argument("--backfill", action="store_true", help="给旧订单补裁剪证据（离线重解析列表帧，不需设备）")

    p_w = sub.add_parser("watch", help="后台监听推送（零点击/锁屏可用）：Mac 横幅 AX + 手机截图轮询")
    p_w.add_argument("--interval", type=float, default=1.0, help="Mac 横幅 AX 轮询间隔秒（默认 1）")
    p_w.add_argument("--phone-interval", type=int, default=5, help="手机截图轮询间隔秒（默认 5）")
    p_w.add_argument("--keep-days", type=int, default=3, help="手机屏存档保留天数（默认 3）")

    p_n = sub.add_parser("notify", help="读取四平台订单推送（默认直读 Mac 通知库，非截屏）")
    p_n.add_argument("--source", choices=("auto", "mac", "panel", "screen"), default="auto",
                     help="读取通道：auto=通知库→通知中心面板→截屏兜底（默认，前两路非截屏）；"
                          "mac=只读通知库；panel=只读通知中心面板；screen=截屏读手机")
    p_n.add_argument("--since-minutes", type=int, default=180,
                     help="Mac 通知库回看几分钟（默认 180）")
    p_n.add_argument("--scroll", type=int, default=0,
                     help="通知中心向下翻几屏读历史（仅截屏通道；默认 0 只读第一屏）")
    p_n.add_argument("--no-open", dest="open_pushes", action="store_false",
                     help="不点开通知验证详情（只记录；仅截屏通道支持点开验证）")
    p_n.add_argument("--open-limit", type=int, default=5, help="最多点开几条未验证的通知")

    p_m = sub.add_parser("monitor", help="连续监控一个来源，统计订单出现/消失动态")
    p_m.add_argument("--app", default="hellobike", help="平台，逗号分隔可选多个")
    p_m.add_argument("--source", required=True,
                     help="来源，逗号分隔可选多个（如 trip / tongcheng,shinei / kuacheng / route；不支持的组合自动跳过）")
    p_m.add_argument("--interval", type=int, default=0,
                     help="两轮之间的间隔秒数；0（默认）= 连续监控不等待")
    p_m.add_argument("--sweeps", type=int, default=10, help="总共扫几轮")
    p_m.add_argument("--min-match", type=int, default=0,
                     help="监控模式的顺路度门槛，默认 0 = 全部记录（动态统计需要看到所有单）")
    p_m.add_argument("--no-details", dest="enter_details", action="store_false", help="不进详情")
    p_m.add_argument("--max-swipes", type=int, default=14, help="每轮最多翻几屏（监控会全列表到底）")
    p_m.add_argument("--capture-pushes", action="store_true",
                     help="同时读取推送通知（Mac 横幅 AX 后台监听，网页端「同时读取通知」勾选即传）")

    p_g = sub.add_parser("geocode", help="订单地点地理编码 + 路线规划，输出 EnRoute 地图数据")
    p_g.add_argument("--routes", type=int, default=-1, help="规划驾车路线的单数；默认 -1 = 全部已定位订单（有缓存）")
    p_g.add_argument("--only-matched", action="store_true", help="只输出双边坐标齐全的单")
    p_g.add_argument("--fallback-city", default="南京", help="地点无区县信息时的兜底城市（POI 搜索限定）")
    p_g.add_argument("--refresh", action="store_true", help="清空全部 POI 缓存（含历史命中——选点策略修过后旧错误不会自愈）重查")
    p_g.add_argument("--max-dist-km", type=float, default=800.0, help="POI 距南京超过该距离视为误匹配丢弃")

    args = ap.parse_args(argv)
    if args.cmd == "doctor":
        return cmd_doctor(args)
    if args.cmd == "harvest":
        return cmd_harvest(args)
    if args.cmd == "stats":
        cmd_stats(args)
        return 0
    if args.cmd == "parse-samples":
        return cmd_parse_samples(args)
    if args.cmd == "report":
        return cmd_report(args)
    if args.cmd == "audit":
        return cmd_audit(args)
    if args.cmd == "monitor":
        return cmd_monitor(args)
    if args.cmd == "watch":
        return cmd_watch(args)
    if args.cmd == "notify":
        return cmd_notify(args)
    if args.cmd == "geocode":
        from .geocode import run_geocode

        run_geocode(args.routes, args.only_matched, args.fallback_city, args.refresh, args.max_dist_km)
        _auto_reports()   # 核对页的地理编码决策/路线变了，报告的路线数也变了
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
