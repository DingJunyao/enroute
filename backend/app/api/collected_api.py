"""实验：下发 order_watch 采集的订单（含地理编码/路线），供前端订单地图页可视化。

数据文件由 tools/order_watch 的 `uv run order-watch geocode` 写出：
backend/data/collected_orders.json（gitignore，含真实起终点坐标，勿提交）。

另提供网页端触发采集/监控/地理编码/统计报告的运行接口：
- POST /api/collected/run     后台子进程执行 order-watch 子命令（同时只允许一个）
- GET  /api/collected/status  轮询运行状态与输出尾部
- POST  /api/collected/stop   中断当前运行（SIGINT，给 CLI 清理机会）
- GET  /api/collected/report  下发生成的统计报告 HTML
- GET  /api/collected/audit   下发生成的逐单核对页 HTML（图片已内嵌）
"""

import json
import signal
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from shutil import which

from fastapi import HTTPException
from fastapi.responses import FileResponse
from fastapi.routing import APIRouter
from pydantic import BaseModel

router = APIRouter(prefix="/api")

COLLECTED_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "collected_orders.json"


# ---- 网页端运行 order-watch ----

REPO_ROOT = Path(__file__).resolve().parents[3]
ORDER_WATCH_DIR = REPO_ROOT / "tools" / "order_watch"
REPORT_PATH = ORDER_WATCH_DIR / "data" / "report.html"
AUDIT_PATH = ORDER_WATCH_DIR / "data" / "audit.html"
TOOL_DB = ORDER_WATCH_DIR / "data" / "order_watch.db"


def ensure_tool_db() -> None:
    """order_watch 库的增量迁移（blocked 列 / geo_overrides 表），与 CLI 侧一致。"""
    import sqlite3 as _sq

    conn = _sq.connect(TOOL_DB)
    try:
        try:
            conn.execute("ALTER TABLE orders ADD COLUMN blocked INTEGER NOT NULL DEFAULT 0")
        except _sq.OperationalError:
            pass
        conn.execute(
            "CREATE TABLE IF NOT EXISTS geo_overrides ("
            " order_id INTEGER NOT NULL, side TEXT NOT NULL,"
            " lng REAL NOT NULL, lat REAL NOT NULL, poi_name TEXT DEFAULT '',"
            " PRIMARY KEY (order_id, side))"
        )
        conn.commit()
    finally:
        conn.close()

_RUN_LOCK = threading.Lock()
_RUN: dict = {"proc": None, "action": "", "started": "", "log": "", "exit": None}


class RunIn(BaseModel):
    action: str  # harvest | monitor | geocode | report | audit | watch | notify
    params: dict = {}


def _uv() -> str:
    return which("uv") or "/opt/homebrew/bin/uv"


def _as_list(v) -> list[str]:
    """参数归一为数组：接受数组或逗号分隔字符串（兼容旧单值 app/source/modes）。"""
    if v is None:
        return []
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    return [x.strip() for x in str(v).split(",") if x.strip()]


def _build_cmd(action: str, params: dict) -> list[str]:
    base = [_uv(), "run", "order-watch"]
    if action == "harvest":
        apps = _as_list(params.get("apps")) or _as_list(params.get("app")) or ["hellobike"]
        modes = _as_list(params.get("modes"))
        cmd = base + [
            "harvest", "--app", ",".join(apps),
            "--min-match", str(params.get("minMatch", 80)),
        ]
        if modes:
            cmd += ["--modes", ",".join(modes)]  # 不传 = 各平台全部来源
        if params.get("noDetails"):
            cmd += ["--no-details"]
        if params.get("maxSwipes"):
            cmd += ["--max-swipes", str(params["maxSwipes"])]
        if params.get("notifyCapture"):
            cmd += ["--capture-pushes"]
        return cmd
    if action == "monitor":
        apps = _as_list(params.get("apps")) or _as_list(params.get("app")) or ["hellobike"]
        sources = _as_list(params.get("sources")) or _as_list(params.get("source")) or ["trip"]
        cmd = base + [
            "monitor", "--app", ",".join(apps), "--source", ",".join(sources),
            "--interval", str(params.get("interval", 0)),
            "--sweeps", str(params.get("sweeps", 10)),
            "--min-match", str(params.get("minMatch", 0)),
        ]
        if params.get("notifyCapture"):
            cmd += ["--capture-pushes"]
        return cmd
    if action == "geocode":
        return base + ["geocode"]
    if action == "report":
        return base + ["report"]
    if action == "audit":
        # --inline 把证据图内嵌 base64：网页端走 blob 抽屉，iframe 里相对路径不可用
        return base + ["audit", "--inline"]
    if action == "watch":
        cmd = base + ["watch", "--phone-interval", str(params.get("phoneInterval", 5))]
        if params.get("keepDays"):
            cmd += ["--keep-days", str(params["keepDays"])]
        return cmd
    if action == "notify":
        return base + ["notify"]
    raise ValueError(f"未知动作: {action}")


@router.post("/collected/run")
def collected_run(body: RunIn):
    with _RUN_LOCK:
        proc = _RUN.get("proc")
        if proc is not None and proc.poll() is None:
            raise HTTPException(status_code=409, detail="已有任务在运行，请先等它完成或在下方停止")
        try:
            cmd = _build_cmd(body.action, body.params or {})
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        log_path = ORDER_WATCH_DIR / "data" / "run_logs" / f"{body.action}_{int(time.time())}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        logf = open(log_path, "w")
        p = subprocess.Popen(
            cmd, cwd=ORDER_WATCH_DIR, stdout=logf, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        logf.close()
        _RUN.update({
            "proc": p, "action": body.action, "log": str(log_path),
            "started": datetime.now().strftime("%H:%M:%S"), "exit": None,
        })
        return {"ok": True, "action": body.action, "pid": p.pid}


@router.get("/collected/status")
def collected_status():
    proc = _RUN.get("proc")
    if proc is None:
        return {"running": False, "action": None, "lines": [], "exit": None}
    running = proc.poll() is None
    lines: list[str] = []
    try:
        with open(_RUN.get("log", ""), errors="ignore") as f:
            lines = f.read().splitlines()[-40:]
    except OSError:
        pass
    exit_code = None
    if not running:
        exit_code = proc.returncode
        _RUN["exit"] = exit_code
    return {
        "running": running,
        "action": _RUN.get("action"),
        "started": _RUN.get("started"),
        "lines": lines,
        "exit": exit_code,
    }


@router.post("/collected/stop")
def collected_stop():
    proc = _RUN.get("proc")
    if proc is None or proc.poll() is not None:
        return {"ok": True, "running": False}
    proc.send_signal(signal.SIGINT)  # 让 CLI 走 KeyboardInterrupt 的清理路径
    time.sleep(0.6)
    if proc.poll() is None:
        proc.terminate()
    return {"ok": True, "running": proc.poll() is None}


class BlockIn(BaseModel):
    id: int
    blocked: bool


class OverrideIn(BaseModel):
    id: int
    side: str  # pickup | dropoff
    lng: float
    lat: float
    name: str


@router.post("/collected/block")
def collected_block(body: BlockIn):
    ensure_tool_db()
    import sqlite3 as _sq

    conn = _sq.connect(TOOL_DB)
    try:
        conn.execute("UPDATE orders SET blocked=? WHERE id=?", (1 if body.blocked else 0, body.id))
        conn.commit()
    finally:
        conn.close()
    return {"ok": True}


@router.post("/collected/override")
def collected_override(body: OverrideIn):
    ensure_tool_db()
    import sqlite3 as _sq

    conn = _sq.connect(TOOL_DB)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO geo_overrides(order_id, side, lng, lat, poi_name) VALUES (?,?,?,?,?)",
            (body.id, body.side, body.lng, body.lat, body.name),
        )
        conn.commit()
    finally:
        conn.close()
    # 同步 JSON：该单坐标立即生效，旧驾车路线作废
    if COLLECTED_PATH.exists():
        data = json.loads(COLLECTED_PATH.read_text(encoding="utf-8"))
        for o in data.get("orders", []):
            if o.get("id") == body.id:
                o[body.side] = {"lng": body.lng, "lat": body.lat, "poi_name": body.name}
                o["route"] = None
                break
        COLLECTED_PATH.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return {"ok": True}


@router.get("/collected/report")
def collected_report():
    if not REPORT_PATH.exists():
        raise HTTPException(status_code=404, detail="还没有统计报告：先运行一次 report")
    return FileResponse(REPORT_PATH, media_type="text/html")


@router.get("/collected/audit")
def collected_audit():
    if not AUDIT_PATH.exists():
        raise HTTPException(status_code=404, detail="还没有核对页：先运行一次「生成核对页」")
    # blob iframe 里相对路径解析不了——无论文件是 CLI（默认相对路径）还是 --inline 生成的，
    # 下发时统一把证据图内嵌为 data URL（按文件 mtime 缓存，避免每次重编码）
    from fastapi.responses import Response

    return Response(content=_audit_inlined_html(), media_type="text/html")


_AUDIT_INLINE_CACHE: dict = {"mtime": None, "html": ""}


def _audit_inlined_html() -> str:
    mtime = AUDIT_PATH.stat().st_mtime
    if _AUDIT_INLINE_CACHE.get("mtime") == mtime:
        return _AUDIT_INLINE_CACHE["html"]
    import base64 as _b64
    import re as _re

    def _repl(m: "re.Match[str]") -> str:
        rel = m.group(0)
        p = ORDER_WATCH_DIR / "data" / rel
        if not p.exists():
            return rel
        mime = "image/png" if rel.lower().endswith(".png") else "image/jpeg"
        return f"data:{mime};base64,{_b64.b64encode(p.read_bytes()).decode()}"

    html = AUDIT_PATH.read_text(encoding="utf-8")
    html = _re.sub(r"evidence/[\w./-]+\.(?:jpg|jpeg|png)", _repl, html)
    _AUDIT_INLINE_CACHE.update(mtime=mtime, html=html)
    return html


@router.get("/collected_orders")
def collected_orders():
    if not COLLECTED_PATH.exists():
        raise HTTPException(status_code=404, detail="还没有采集数据：先在 tools/order_watch 跑 uv run order-watch geocode")
    ensure_tool_db()
    data = json.loads(COLLECTED_PATH.read_text(encoding="utf-8"))
    orders = data.get("orders", [])
    # 应用手动重定位覆写 + 富化 blocked/观测时间（读 order_watch 库）
    import sqlite3 as _sq

    overrides, meta = {}, {}
    try:
        conn = _sq.connect(TOOL_DB)
        conn.row_factory = _sq.Row
        try:
            for r in conn.execute("SELECT * FROM geo_overrides"):
                overrides[(r["order_id"], r["side"])] = {
                    "lng": r["lng"], "lat": r["lat"], "poi_name": r["poi_name"],
                }
            for r in conn.execute("SELECT id, blocked, first_seen, last_seen, seen_count FROM orders"):
                meta[r["id"]] = dict(r)
        finally:
            conn.close()
    except _sq.OperationalError:
        pass
    for o in orders:
        ov = overrides.get(o.get("id"), {})
        for side in ("pickup", "dropoff"):
            if (o.get("id"), side) in overrides:
                o[side] = overrides[(o.get("id"), side)]
                o["route"] = None
        m = meta.get(o.get("id"), {})
        o["blocked"] = bool(m.get("blocked"))
        o["first_seen"] = m.get("first_seen")
        o["last_seen"] = m.get("last_seen")
        o["seen_count"] = m.get("seen_count", 0)
    return {
        "generated_at": data.get("generated_at"),
        "total_in_db": len(orders),
        "geo_ok": sum(1 for o in orders if o.get("pickup") and o.get("dropoff")),
        "routed": sum(1 for o in orders if o.get("route")),
        "hubs": data.get("hubs", []),
        "orders": orders,
    }
