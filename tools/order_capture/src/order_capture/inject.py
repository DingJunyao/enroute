"""Mac 侧合成输入：向显示手机画面的窗口发送点击/滚动/手势（需「辅助功能」权限）。

只做只读导航：滚动列表、点进订单详情、返回手势。
绝不点击任何「接单 / 确认 / 抢单」类按钮 —— 自动导航闭环里只有卡片点击和返回。
"""

import subprocess
import time

import Quartz


def _bounds_of(window_id: int) -> dict:
    infos = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID
    )
    for w in infos:
        if int(w.get("kCGWindowNumber", -1)) == window_id:
            b = w.get("kCGWindowBounds") or {}
            if b:
                return dict(b)
    raise SystemExit("目标窗口已不在屏幕上（可能切换了镜像方式或窗口被关掉）。")


def activate(win: dict) -> None:
    subprocess.run(
        ["osascript", "-e", f'tell application "{win["owner"]}" to activate'],
        capture_output=True,
    )


def to_screen(win: dict, px: float, py: float, img_w: float) -> tuple[float, float]:
    """截图像素坐标 → 全局屏幕点坐标（截屏是窗口的 2x/3x 位图，窗口 bounds 是点）。"""
    b = _bounds_of(win["window_id"])
    scale = float(b["Width"]) / img_w
    return float(b["X"]) + px * scale, float(b["Y"]) + py * scale


def _mouse(etype: int, x: float, y: float) -> None:
    ev = Quartz.CGEventCreateMouseEvent(None, etype, (x, y), Quartz.kCGMouseButtonLeft)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)


def click(win: dict, px: float, py: float, img_w: float) -> None:
    x, y = to_screen(win, px, py, img_w)
    _mouse(Quartz.kCGEventMouseMoved, x, y)
    time.sleep(0.08)
    _mouse(Quartz.kCGEventLeftMouseDown, x, y)
    time.sleep(0.06)
    _mouse(Quartz.kCGEventLeftMouseUp, x, y)


def scroll_center(win: dict, lines: int = 5) -> None:
    """在窗口中部滚轮向下翻列表；负数向下，正数向上。"""
    b = _bounds_of(win["window_id"])
    x = float(b["X"]) + float(b["Width"]) * 0.5
    y = float(b["Y"]) + float(b["Height"]) * 0.45
    _mouse(Quartz.kCGEventMouseMoved, x, y)
    time.sleep(0.05)
    for _ in range(2):
        ev = Quartz.CGEventCreateScrollWheelEvent(
            None, Quartz.kCGScrollEventUnitLine, 1, -lines
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
        time.sleep(0.06)


def drag(win: dict, px: float, py: float, img_w: float, dy_px: float = -260.0) -> None:
    """模拟触摸滑动：dy 负=向上滑=列表向后翻页。"""
    x, y = to_screen(win, px, py, img_w)
    b = _bounds_of(win["window_id"])
    scale = float(b["Width"]) / img_w
    steps = 12
    _mouse(Quartz.kCGEventMouseMoved, x, y)
    time.sleep(0.05)
    _mouse(Quartz.kCGEventLeftMouseDown, x, y)
    time.sleep(0.08)
    for i in range(1, steps + 1):
        _mouse(Quartz.kCGEventLeftMouseDragged, x, y + dy_px * scale * i / steps)
        time.sleep(0.02)
    time.sleep(0.06)
    _mouse(Quartz.kCGEventLeftMouseUp, x, y + dy_px * scale)


def swipe_back(win: dict, img_w: float) -> None:
    """iOS 返回手势：屏幕左边缘向右滑（详情页 → 列表）。"""
    b = _bounds_of(win["window_id"])
    scale = float(b["Width"]) / img_w
    y = float(b["Y"]) + float(b["Height"]) * 0.5
    x0 = float(b["X"]) + 2.0
    x1 = float(b["X"]) + float(b["Width"]) * 0.45
    _mouse(Quartz.kCGEventMouseMoved, x0, y)
    time.sleep(0.05)
    _mouse(Quartz.kCGEventLeftMouseDown, x0, y)
    time.sleep(0.08)
    for i in range(1, 11):
        _mouse(Quartz.kCGEventLeftMouseDragged, x0 + (x1 - x0) * i / 10, y)
        time.sleep(0.02)
    _mouse(Quartz.kCGEventLeftMouseUp, x1, y)
