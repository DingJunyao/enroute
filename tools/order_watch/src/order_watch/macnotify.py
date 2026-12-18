"""Mac 通道（非截屏）读四平台订单推送，两级：

1. **通知库直读**：iPhone 镜像到 Mac 的通知理论上落在
   ~/Library/Group Containers/group.com.apple.usernoted/db2/db
   （record.data 是二进制 plist：req.titl/subt/body；app.identifier 是来源包名）。
   本机 2026-12-18 实测：短信/来电等苹果系镜像会落库，**第三方 App 的镜像通知不落库**
   （只活在通知中心面板里）——库通道只覆盖苹果系落库的情况。
2. **通知中心面板直读**：用 AX API（辅助功能）读打开着的面板——镜像通知无论落不落库
   都显示在面板里，标题/正文/时间标签齐全，一条不漏。需要给运行终端「辅助功能」权限；
   读取时要开一下面板（Quartz 合成点击菜单栏时钟），读完收起。

`notify --source auto`（默认）按 1 → 2 → 截屏兜底的顺序取；harvest/monitor 期间
的 5s 轮询线程仍走库通道（开面板轮询会不断弹 UI，不用于实时通道——实时兜底是手机横幅直采）。
"""

import plistlib
import sqlite3
import subprocess
import time
from datetime import datetime
from pathlib import Path

from . import textparse as tp
from .notify import PLATFORM_HINTS, TIME_TAG_RE, extract_push

DB_PATH = Path.home() / "Library/Group Containers/group.com.apple.usernoted/db2/db"
APPLE_EPOCH = 978307200   # Core Data 时间戳基准（2001-01-01），delivered_date 需加回

# 四平台 iOS 包名 → 平台 id（与各模板 BUNDLE_ID 一致）
BUNDLE_PLATFORM = {
    "com.jingyao.EasyBike": "hellobike",
    "com.didapinche.taxi": "dida",
    "com.xiaojukeji.didi": "didi",
    "com.autonavi.amap": "amap",
}


def db_readable(db_path: Path = DB_PATH) -> bool:
    """只读连接在 WAL 热状态下会因 -shm 写权限失败——退而用普通连接（只读用途，从不写）。"""
    for uri in (f"file:{db_path}?mode=ro", None):
        try:
            conn = sqlite3.connect(uri if uri else str(db_path))
            try:
                conn.execute("SELECT 1 FROM record LIMIT 1")
                return True
            finally:
                conn.close()
        except Exception:
            continue
    return False


def platform_apps_seen(db_path: Path = DB_PATH) -> set[str]:
    """库里出现过的四平台包名（为空 = iPhone 通知按 App 镜像没开）。"""
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            ids = {r[0] for r in conn.execute("SELECT identifier FROM app")}
        finally:
            conn.close()
    except Exception:
        return set()
    return ids & BUNDLE_PLATFORM.keys()


def _match_platform(identifier: str, title: str, body: str) -> str:
    if identifier in BUNDLE_PLATFORM:
        return BUNDLE_PLATFORM[identifier]
    full = f"{title} {body}"
    for plat, pat in PLATFORM_HINTS:
        if pat.search(full):
            return plat
    return ""


def read_pushes(now: datetime, since_minutes: int = 180, db_path: Path = DB_PATH) -> list[dict]:
    """读取镜像库里四平台的订单推送（非截屏）。只保留能解析出出发时刻的——
    时刻过旧的推送解析不出未来出发时间，对司机无用，不落库。
    字段结构/指纹与横幅、截屏通道一致，store 层按指纹去重。"""
    cutoff = time.time() - since_minutes * 60 - APPLE_EPOCH
    out: list[dict] = []
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except Exception:
        return out
    try:
        rows = conn.execute(
            "SELECT a.identifier, r.delivered_date, r.data FROM record r JOIN app a USING(app_id) "
            "WHERE r.delivered_date >= ? ORDER BY r.delivered_date",
            (cutoff,),
        ).fetchall()
    except Exception:
        return out
    finally:
        conn.close()
    for ident, dd, data in rows:
        try:
            req = (plistlib.loads(data) or {}).get("req") or {}
        except Exception:
            continue
        title = str(req.get("titl") or "")
        body = " ".join(x for x in (str(req.get("subt") or ""), str(req.get("body") or "")) if x).strip()
        if not body:
            continue
        plat = _match_platform(ident, title, body)
        if not plat:
            continue   # 短信/来电/其他 App 的镜像通知
        posted = datetime.fromtimestamp((dd or 0) + APPLE_EPOCH).strftime("%H:%M")
        push = extract_push(plat, title, body, posted, now)
        if not push["depart_start"]:
            continue
        out.append(push)
    return out


# ---------------------------------------------------------------- 面板直读

def _screen_width() -> int:
    try:
        import Quartz
        return int(Quartz.CGDisplayBounds(Quartz.CGMainDisplayID()).size.width)
    except Exception:
        return 1440


def _click(x: float, y: float) -> None:
    import Quartz
    pt = Quartz.CGPointMake(x, y)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateMouseEvent(
        None, Quartz.kCGEventMouseMoved, pt, Quartz.kCGMouseButtonLeft))
    time.sleep(0.08)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateMouseEvent(
        None, Quartz.kCGEventLeftMouseDown, pt, Quartz.kCGMouseButtonLeft))
    time.sleep(0.08)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateMouseEvent(
        None, Quartz.kCGEventLeftMouseUp, pt, Quartz.kCGMouseButtonLeft))
    time.sleep(0.08)


def _nc_pid() -> int | None:
    try:
        out = subprocess.run(["pgrep", "-xi", "NotificationCenter"], capture_output=True, text=True)
        return int(out.stdout.split()[0]) if out.stdout.strip() else None
    except Exception:
        return None


def _ax_value(el, attr):
    import ApplicationServices as AS
    ref = AS.AXUIElementCopyAttributeValue(el, attr, None)
    return ref[1] if ref and ref[0] == 0 else None


def _panel_windows(pid: int) -> list:
    try:
        import ApplicationServices as AS
        app = AS.AXUIElementCreateApplication(pid)
        return _ax_value(app, "AXWindows") or []
    except Exception:
        return []


def _ax_window_texts(win) -> list[str]:
    """单个 AX 窗口内全部 AXStaticText 的值（BFS，深度/总量封顶防挂）。"""
    texts: list[str] = []
    try:
        stack = [(win, 0)]
        seen = 0
        while stack and seen < 500:
            el, depth = stack.pop()
            seen += 1
            try:
                role = _ax_value(el, "AXRole") or ""
            except Exception:
                continue
            if role == "AXStaticText":
                v = _ax_value(el, "AXValue")
                if v:
                    texts.append(str(v).strip())
                continue
            if depth < 14:
                for k in reversed(_ax_value(el, "AXChildren") or []):
                    stack.append((k, depth + 1))
    except Exception:
        return []
    return texts


def _panel_texts(pid: int) -> list[str]:
    """通知中心面板全部文本（所有窗口摊平）。"""
    out: list[str] = []
    try:
        import ApplicationServices as AS
        app = AS.AXUIElementCreateApplication(pid)
        for w in _ax_value(app, "AXWindows") or []:
            out.extend(_ax_window_texts(w))
    except Exception:
        pass
    return out


def _window_texts_all(pid: int) -> list[list[str]]:
    """通知中心进程当前每个窗口的文本（横幅 = 一窗一条；面板 = 一个大窗）。
    后台横幅监听用：无需点击，窗口出现即推送到达。"""
    out: list[list[str]] = []
    try:
        import ApplicationServices as AS
        app = AS.AXUIElementCreateApplication(pid)
        for w in _ax_value(app, "AXWindows") or []:
            texts = _ax_window_texts(w)
            if texts:
                out.append(texts)
    except Exception:
        pass
    return out


def read_nc_panel(now: datetime) -> tuple[list[dict], str]:
    """读通知中心面板（非截屏）：面板没开就 Quartz 点菜单栏时钟打开，读完收起。

    返回 (pushes, note)；note 非空表示不可用及原因（权限缺失/面板读不到）。"""
    pid = _nc_pid()
    was_open = bool(_panel_windows(pid)) if pid else False
    texts = _panel_texts(pid) if (pid and was_open) else []
    # 面板状态不确定（进程按需退出、时钟点击是开关切换）：读不到就再点一次、再读，两轮封顶
    for _ in range(3):
        if texts:
            break
        _click(_screen_width() - 140, 10)
        time.sleep(1.6)
        pid = _nc_pid()
        if pid:
            texts = _panel_texts(pid)
    if not texts:
        return [], "面板读不到文本（需给运行终端「辅助功能」权限）"
    if not was_open and pid and _panel_windows(pid):
        _click(_screen_width() - 140, 10)   # 自己打开的，读完收起
    return _group_texts(texts, now), ""


def _group_texts(texts: list[str], now: datetime) -> list[dict]:
    """面板文本流 → 通知卡：时间标签（N分钟前/H:mm）跟随在卡内容之后，据此分卡。"""
    out: list[dict] = []
    buf: list[str] = []
    for t in texts:
        t = t.strip()
        if TIME_TAG_RE.match(t):
            if buf:
                title, body = buf[0], " ".join(buf[1:])
                plat = _match_platform("", title, body)
                if plat:
                    push = extract_push(plat, title, body, t, now)
                    if push["depart_start"]:
                        out.append(push)
            buf = []
        else:
            buf.append(t)
    out.reverse()   # 面板从最新到最旧，按时间正序返回
    return out


def banner_pushes(now: datetime) -> list[dict]:
    """AX 读当前屏幕上的通知横幅窗口（后台监听通道，零点击）。
    横幅 = 一窗一条通知（标题行+正文行）；面板窗口（含时间标签）按面板分卡解析。"""
    pid = _nc_pid()
    if pid is None:
        return []
    out: list[dict] = []
    for wtexts in _window_texts_all(pid):
        if not wtexts:
            continue
        if any(TIME_TAG_RE.match(x) for x in wtexts):
            out.extend(_group_texts(wtexts, now))   # 面板开着时整个面板是一个窗口
            continue
        if len(wtexts) < 2:
            continue
        title, body = wtexts[0], " ".join(wtexts[1:])
        plat = _match_platform("", title, body)
        if not plat:
            continue
        push = extract_push(plat, title, body, "横幅", now)
        if push["depart_start"]:
            out.append(push)
    return out
