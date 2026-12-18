"""CLI：snap 截一帧 / watch 循环采样（自动滚动 + 自动进详情）/ parse / review / stats。"""

import argparse
import os
import random
import signal
import subprocess
import time
from datetime import datetime
from pathlib import Path

from . import capture as capture_mod
from . import inject as inject_mod
from . import ocr as ocr_mod
from . import parse as parse_mod
from . import stats as stats_mod
from . import store as store_mod

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "capture.db"
SHOTS_DIR = DATA_DIR / "screenshots"

PLATFORMS = ("hellobike", "dida", "didi", "amap")
UNKNOWN = "unknown"


def _warn_if_blank(png: Path) -> None:
    if capture_mod.looks_blank(png):
        print(
            "警告：截屏内容接近纯色，多半是没给「屏幕录制」权限"
            "（系统设置 → 隐私与安全性 → 屏幕录制，给宿主 App 授权后重开）。"
        )


def _process_frame(conn, win: dict, platform: str | None, verbose: bool = True) -> dict:
    """截一帧 → OCR → 平台识别 → 解析入库。platform=None 时自动识别。

    返回 {"stored": bool, "platform": str, "orders": list, "img_w": int}。
    """
    ts = datetime.now()
    ts_str = ts.strftime(store_mod.TS_FMT)
    shots = SHOTS_DIR / (platform or UNKNOWN)
    shots.mkdir(parents=True, exist_ok=True)
    tmp = shots / "tmp_capture.png"
    frame_hash = capture_mod.snap_window(win["window_id"], tmp)
    empty = {"stored": False, "platform": platform or UNKNOWN, "orders": [], "img_w": 0}
    if store_mod.frame_seen(conn, frame_hash):
        tmp.unlink()
        return empty
    lines = ocr_mod.ocr_image(tmp)
    img_w, _ = capture_mod.image_size(tmp)
    detected = platform or parse_mod.detect_platform(lines) or UNKNOWN
    final_dir = SHOTS_DIR / detected
    final_dir.mkdir(parents=True, exist_ok=True)
    final = final_dir / f"{ts.strftime('%Y%m%d_%H%M%S')}_{frame_hash[:8]}.png"
    tmp.rename(final)
    capture_id = store_mod.insert_capture(
        conn, detected, ts_str, str(final), frame_hash
    )
    if capture_id is None:
        final.unlink()
        return {**empty, "platform": detected, "img_w": img_w}
    orders, status = parse_mod.parse_capture(lines, ts)
    store_mod.set_ocr(conn, capture_id, lines, status)
    store_mod.upsert_orders(conn, capture_id, detected, ts_str, orders)
    if verbose:
        print(
            f"[{ts_str}] 新帧 [{detected}]：OCR {len(lines)} 行，"
            f"解析 {len(orders)} 单（{status}）"
        )
    return {"stored": True, "platform": detected, "orders": orders, "img_w": img_w}


def _tap_details(conn, win: dict, orders: list[dict], img_w: int) -> None:
    """对缺起终点的订单：点卡片进详情 → 截一帧 → 返回手势。

    只点卡片位置和左边缘返回手势，绝不点击接单/确认类按钮。
    """
    tapped = 0
    for o in orders:
        if o.get("origin") and o.get("dest"):
            continue
        if tapped >= 3 or not img_w or o.get("anchor_y") is None:
            continue
        print(f"  进详情补全起终点：{o['depart_at']}")
        inject_mod.click(win, img_w / 2, o["anchor_y"] + 40, img_w)
        time.sleep(1.8)
        _process_frame(conn, win, None)
        inject_mod.swipe_back(win, img_w)
        time.sleep(1.4)
        tapped += 1


def cmd_snap(args) -> None:
    win = capture_mod.find_window(args.window)
    print(
        f"截屏目标窗口：{win['owner']} / {win['name'] or '(无名)'} "
        f"(id={win['window_id']}, {win['width']}x{win['height']})"
    )
    conn = store_mod.connect(args.db)
    res = _process_frame(conn, win, args.platform)
    if not res["stored"]:
        print("该帧与已有帧重复（画面没变），未入库。")
    latest = conn.execute(
        "SELECT image_path FROM captures ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if latest:
        _warn_if_blank(Path(latest["image_path"]))


def cmd_watch(args) -> None:
    win = capture_mod.find_window(args.window)
    print(
        f"截屏目标窗口：{win['owner']} / {win['name'] or '(无名)'} "
        f"(id={win['window_id']}, {win['width']}x{win['height']})"
    )
    print("OCR 初始化…")
    ocr_mod.get_engine()
    conn = store_mod.connect(args.db)
    frames = new_frames = n_orders = idle = 0
    active_win_id = None
    if args.auto:
        print(
            f"自动模式：每轮滚动一屏，连续 {args.max_idle} 轮无新内容自动结束。"
            "运行期间请保持镜像窗口在最前面，不要动鼠标。"
        )
    else:
        print(
            f"手动模式：手机上刷订单列表（每 {args.interval:g}s 采一帧），"
            "画面变化才会入库；Ctrl+C 结束。"
        )
    stopping: list[bool] = []

    def _raise_interrupt(signum, frame):
        # Ctrl+C / kill 可能到达两次（父进程转发 + 自身收到），清理阶段只认第一次
        if stopping:
            return
        stopping.append(True)
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, _raise_interrupt)
    signal.signal(signal.SIGTERM, _raise_interrupt)
    try:
        while True:
            if args.auto:
                try:
                    win = capture_mod.find_window(args.window)
                except SystemExit as e:
                    print(f"{e} 3 秒后重试…")
                    time.sleep(3)
                    continue
                if win["window_id"] != active_win_id:
                    inject_mod.activate(win)
                    active_win_id = win["window_id"]
            frames += 1
            try:
                res = _process_frame(conn, win, args.platform)
                if res["stored"]:
                    new_frames += 1
                    n_orders += len(res["orders"])
                    idle = 0
                    if args.tap_details:
                        _tap_details(conn, win, res["orders"], res["img_w"])
                else:
                    idle += 1
            except subprocess.CalledProcessError as e:
                err = (e.stderr or b"").decode(errors="ignore").strip()
                print(f"截屏失败（{err}），下一轮重试…")
            if args.auto:
                if idle >= args.max_idle:
                    print(f"连续 {idle} 轮无新内容，认为列表已到底，结束。")
                    break
                inject_mod.scroll_center(win, lines=5)
                time.sleep(random.uniform(1.5, 3.0))
            else:
                time.sleep(args.interval)
    except KeyboardInterrupt:
        pass
    finally:
        for p in SHOTS_DIR.glob("*/tmp_capture.png"):
            os.remove(str(p))
        mode = "自动" if args.auto else "手动"
        print(f"\n结束（{mode}）：截屏 {frames} 轮，入库 {new_frames} 帧，解析 {n_orders} 单。")
        print(f"看统计：uv run order-capture stats")


def cmd_parse(args) -> None:
    conn = store_mod.connect(args.db)
    n_caps, n_orders = store_mod.rebuild_orders(conn)
    print(f"已用当前规则重跑 {n_caps} 帧的解析，重建 {n_orders} 条订单。")


def cmd_review(args) -> None:
    conn = store_mod.connect(args.db)
    row = conn.execute("SELECT * FROM captures WHERE id=?", (args.id,)).fetchone()
    if row is None:
        raise SystemExit(f"capture #{args.id} 不存在。")
    print(
        f"#{row['id']}  {row['platform']}  {row['ts_captured']}  "
        f"状态={row['parse_status']}  {row['image_path']}"
    )
    for i, l in enumerate(ocr_mod.loads_lines(row["ocr_json"])):
        print(f"  [{i:>2}] y={l['y']:<6.0f} {l['text']!r}  score={l['score']:.2f}")


def cmd_stats(args) -> None:
    conn = store_mod.connect(args.db)
    print(stats_mod.report(conn, args.platform, args.days))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="order-capture",
        description="顺风车订单采集统计：镜像窗口 + Mac 侧截屏 + 本地 OCR + SQLite",
    )
    p.add_argument("--db", type=Path, default=DB_PATH, help="SQLite 库路径")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_capture_args(sp, interval=False):
        sp.add_argument("--platform", choices=PLATFORMS, default=None,
                        help="指定平台则不自动识别（hellobike=哈啰 dida=嘀嗒 didi=滴滴 amap=高德）")
        sp.add_argument("--window", default=None,
                        help="窗口名/应用名关键词，默认自动匹配 iPhone 镜像/Device Hub 窗口")
        if interval:
            sp.add_argument("--interval", type=float, default=2.0,
                            help="手动模式采样间隔秒数，默认 2")

    snap = sub.add_parser("snap", help="截一帧：截图 → OCR → 平台识别 → 解析入库")
    add_capture_args(snap)
    snap.set_defaults(func=cmd_snap)

    watch = sub.add_parser("watch", help="循环采样：手动刷列表，或 --auto 自动滚动")
    add_capture_args(watch, interval=True)
    watch.add_argument("--auto", action="store_true",
                       help="自动滚动列表采集（需「辅助功能」权限，窗口保持最前）")
    watch.add_argument("--tap-details", action="store_true", dest="tap_details",
                       help="对缺起终点的订单自动进详情补全（实验性，需「辅助功能」权限）")
    watch.add_argument("--max-idle", type=int, default=4, dest="max_idle",
                       help="auto 模式连续多少轮无新内容后结束，默认 4")
    watch.set_defaults(func=cmd_watch)

    parse_p = sub.add_parser("parse", help="用当前解析规则重跑全部截帧")
    parse_p.set_defaults(func=cmd_parse)

    review = sub.add_parser("review", help="查看某帧的 OCR 行（调规则用）")
    review.add_argument("--id", type=int, required=True, help="capture id")
    review.set_defaults(func=cmd_review)

    stats_p = sub.add_parser("stats", help="统计报表")
    stats_p.add_argument("--platform")
    stats_p.add_argument("--days", type=int, help="只看最近 N 天")
    stats_p.set_defaults(func=cmd_stats)
    return p


def main() -> None:
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
