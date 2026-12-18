"""窗口定位与 Mac 侧截屏（不接触手机系统，零注入）。"""

import hashlib
import subprocess
from pathlib import Path

import Quartz

# 匹配 iPhone 镜像窗口的关键词（owner 名或窗口名）
_WINDOW_KEYS = ("iphone", "镜像", "mirroring")


def list_windows() -> list[dict]:
    infos = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly
        | Quartz.kCGWindowListExcludeDesktopElements,
        Quartz.kCGNullWindowID,
    )
    out = []
    for w in infos:
        if w.get("kCGWindowLayer", 0) != 0:
            continue
        bounds = w.get("kCGWindowBounds") or {}
        width = bounds.get("Width", 0)
        height = bounds.get("Height", 0)
        if width < 200 or height < 200:
            continue
        out.append(
            {
                "owner": w.get("kCGWindowOwnerName") or "",
                "name": w.get("kCGWindowName") or "",
                "window_id": int(w.get("kCGWindowNumber", 0)),
                "width": int(width),
                "height": int(height),
            }
        )
    return out


def find_window(filter_: str | None = None) -> dict:
    wins = list_windows()
    if not wins:
        raise SystemExit("当前没有任何可见窗口。")

    def matches(w: dict, key: str) -> bool:
        return key in w["owner"].lower() or key in w["name"].lower()

    if filter_:
        for w in wins:
            if matches(w, filter_.lower()):
                return w
        raise SystemExit(
            f"找不到匹配「{filter_}」的窗口。可见窗口："
            f"{[(w['owner'], w['name']) for w in wins]}"
        )

    for w in wins:
        hay = (w["owner"] + " " + w["name"]).lower()
        if any(k in hay for k in _WINDOW_KEYS):
            return w
    raise SystemExit(
        "没找到 iPhone 镜像窗口。请先打开「iPhone 镜像」App 连上手机，"
        "或用 --window 指定窗口名关键词。可见窗口："
        f"{[(w['owner'], w['name']) for w in wins]}"
    )


def snap_window(window_id: int, out_path: Path) -> str:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["screencapture", "-x", "-o", "-l", str(window_id), str(out_path)],
        check=True,
        capture_output=True,
    )
    if not out_path.exists() or out_path.stat().st_size == 0:
        raise SystemExit(
            "截屏没有生成文件：多半是「屏幕录制」权限未授权"
            "（系统设置 → 隐私与安全性 → 屏幕录制，给运行本命令的 App 授权后重试）。"
        )
    return hashlib.sha256(out_path.read_bytes()).hexdigest()


def image_size(png_path: Path) -> tuple[int, int]:
    import cv2

    img = cv2.imread(str(png_path))
    if img is None:
        return 0, 0
    h, w = img.shape[:2]
    return int(w), int(h)


def looks_blank(png_path: Path) -> bool:
    """截出的图接近纯色，多半是没给屏幕录制权限。"""
    try:
        import cv2

        img = cv2.imread(str(png_path), cv2.IMREAD_GRAYSCALE)
        if img is None:
            return True
        return float(img.std()) < 2.0
    except Exception:
        return False
