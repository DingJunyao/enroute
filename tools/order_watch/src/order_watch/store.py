"""SQLite 存储：sessions / frames / orders。库文件在 tools/order_watch/data/（gitignore）。"""

import json
import re
import sqlite3
import time
from pathlib import Path


def _tp_norm(text: str) -> str:
    return re.sub(r"[\s·・•●○,，。;；:：()（）\-—_/\\|….*]+", "", text or "")

def ensure_schema(conn: sqlite3.Connection) -> None:
    """已有库的增量迁移：截图证据列、blocked 列与 geo_overrides 表（幂等，各入口都可调用）。"""
    for col, ddl in (
        ("blocked", "INTEGER NOT NULL DEFAULT 0"),
        ("list_bbox", "TEXT DEFAULT ''"),     # 列表卡在整屏帧上的区域 [x0,y0,x1,y1]（归一化）
        ("detail_bbox", "TEXT DEFAULT ''"),
        ("list_crop", "TEXT DEFAULT ''"),     # 证据裁剪图路径（相对 data/），供核对页展示
        ("detail_crop", "TEXT DEFAULT ''"),
    ):
        try:
            conn.execute(f"ALTER TABLE orders ADD COLUMN {col} {ddl}")
        except sqlite3.OperationalError:
            pass  # 列已存在
    conn.execute(
        "CREATE TABLE IF NOT EXISTS geo_overrides ("
        " order_id INTEGER NOT NULL, side TEXT NOT NULL,"
        " lng REAL NOT NULL, lat REAL NOT NULL, poi_name TEXT DEFAULT '',"
        " PRIMARY KEY (order_id, side))"
    )
    conn.commit()


SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    device TEXT,
    app TEXT,
    modes TEXT NOT NULL DEFAULT '',       -- 逗号分隔: trip,tongcheng,kuacheng,route
    params_json TEXT NOT NULL DEFAULT '{}',
    events_json TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS frames (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    ts TEXT NOT NULL,
    seq INTEGER NOT NULL,
    page TEXT,
    image_path TEXT NOT NULL,
    ocr_json TEXT NOT NULL DEFAULT '[]',
    width INTEGER, height INTEGER
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    platform TEXT NOT NULL,
    source TEXT NOT NULL,                 -- trip | tongcheng | kuacheng | route
    fingerprint TEXT NOT NULL,
    depart_start TEXT NOT NULL,
    depart_end TEXT DEFAULT '',
    origin TEXT DEFAULT '',
    origin_full TEXT DEFAULT '',
    origin_address TEXT DEFAULT '',
    origin_dist_km REAL,
    dest TEXT DEFAULT '',
    dest_full TEXT DEFAULT '',
    dest_dist_km REAL,
    dest_address TEXT DEFAULT '',
    match_pct INTEGER,
    price_yuan REAL,
    price2_label TEXT DEFAULT '',
    price2_yuan REAL,
    bonus_yuan REAL,
    seat TEXT,
    tags_json TEXT NOT NULL DEFAULT '[]',
    order_mileage_km REAL,
    pickup_dist_km REAL,
    pickup_eta_min INTEGER,
    passenger_tail TEXT,
    detail_state TEXT DEFAULT 'none',     -- none | ok | failed
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    seen_count INTEGER NOT NULL DEFAULT 1,
    list_frame_id INTEGER,
    detail_frame_id INTEGER,
    UNIQUE(fingerprint)
);
CREATE INDEX IF NOT EXISTS idx_orders_fp ON orders(fingerprint);
CREATE INDEX IF NOT EXISTS idx_orders_dep ON orders(depart_start);
CREATE TABLE IF NOT EXISTS sweeps (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    ts TEXT NOT NULL,
    source TEXT NOT NULL,
    seq INTEGER NOT NULL,
    fps TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS pushes (
    id INTEGER PRIMARY KEY,
    platform TEXT NOT NULL,               -- hellobike | dida | didi | amap
    title TEXT DEFAULT '',
    body TEXT DEFAULT '',
    posted_raw TEXT DEFAULT '',           -- 通知显示的时间（现在/N分钟前/昨天）
    depart_start TEXT DEFAULT '',
    origin TEXT DEFAULT '',
    price_yuan REAL,
    match_pct INTEGER,
    fingerprint TEXT NOT NULL,
    opened INTEGER NOT NULL DEFAULT 0,    -- 是否点开验证过
    open_page TEXT DEFAULT '',            -- 点开后的页面类型
    valid INTEGER,                        -- 1 有效 0 无效 NULL 未知
    detail_json TEXT DEFAULT '',
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    seen_count INTEGER NOT NULL DEFAULT 1,
    UNIQUE(fingerprint)
);
"""


class Store:
    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        ensure_schema(self.conn)

    # ---- sessions ----

    def start_session(self, device: str, app: str, modes: list[str], params: dict) -> int:
        cur = self.conn.execute(
            "INSERT INTO sessions(started_at, device, app, modes, params_json) VALUES (?,?,?,?,?)",
            (time.strftime("%Y-%m-%d %H:%M:%S"), device, app, ",".join(modes), json.dumps(params, ensure_ascii=False)),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def end_session(self, session_id: int, events: list[str]) -> None:
        self.conn.execute(
            "UPDATE sessions SET ended_at=?, events_json=? WHERE id=?",
            (time.strftime("%Y-%m-%d %H:%M:%S"), json.dumps(events, ensure_ascii=False), session_id),
        )
        self.conn.commit()

    # ---- frames ----

    def add_frame(self, session_id: int, seq: int, shot, obs) -> int:
        cur = self.conn.execute(
            "INSERT INTO frames(session_id, ts, seq, page, image_path, ocr_json, width, height) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (
                session_id, time.strftime("%Y-%m-%d %H:%M:%S"), seq, obs.page,
                str(shot.path), obs.to_json(), shot.width, shot.height,
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    # ---- orders ----

    def upsert_order(self, session_id: int, row: dict, frame_id: int) -> tuple[int, bool]:
        """按指纹插入或合并（seen_count/last_seen）。返回 (id, 是否新单)。

        row 可带 bbox（列表卡在整屏帧上的归一化区域），落库作核对页的证据定位。"""
        existing = self.conn.execute(
            "SELECT id, seen_count FROM orders WHERE fingerprint=?", (row["fingerprint"],)
        ).fetchone()
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        bbox = json.dumps(row.get("bbox") or [])
        if existing:
            self.conn.execute(
                "UPDATE orders SET last_seen=?, seen_count=seen_count+1, list_frame_id=?, list_bbox=? WHERE id=?",
                (now, frame_id, bbox, existing["id"]),
            )
            self.conn.commit()
            return int(existing["id"]), False
        cur = self.conn.execute(
            """INSERT INTO orders(session_id, platform, source, fingerprint, depart_start, depart_end,
                 origin, origin_address, origin_dist_km, dest, dest_dist_km, dest_address, match_pct,
                 price_yuan, price2_label, price2_yuan, bonus_yuan, seat, tags_json,
                 first_seen, last_seen, list_frame_id, list_bbox)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                session_id, row["platform"], row["source"], row["fingerprint"],
                row["depart_start"], row["depart_end"], row["origin"], row["origin_address"],
                row["origin_dist_km"], row["dest"], row["dest_dist_km"], row["dest_address"], row["match_pct"],
                row["price_yuan"], row["price2_label"], row["price2_yuan"], row["bonus_yuan"],
                row["seat"], json.dumps(row["tags"], ensure_ascii=False), now, now, frame_id, bbox,
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid), True

    def apply_detail(self, order_id: int, detail: dict, frame_id: int, state: str) -> None:
        """详情解析结果落库。price_yuan 同样要落——列表价被悬浮条遮挡时，
        详情页是唯一能拿到主价的地方（此前只写 price2，补救拿到的主价被丢弃）。"""
        self.conn.execute(
            """UPDATE orders SET
                 origin_full=?, dest_full=?, order_mileage_km=?, pickup_dist_km=?, pickup_eta_min=?,
                 passenger_tail=?,
                 depart_start=CASE WHEN ?<>'' THEN ? ELSE depart_start END,
                 depart_end=CASE WHEN ?<>'' THEN ? ELSE depart_end END,
                 price_yuan=COALESCE(?, price_yuan),
                 price2_label=CASE WHEN ?<>'' THEN ? ELSE price2_label END,
                 price2_yuan=COALESCE(?, price2_yuan),
                 seat=COALESCE(?, seat),
                 detail_state=?, detail_frame_id=?
               WHERE id=?""",
            (
                detail.get("origin_full") or "", detail.get("dest_full") or "",
                detail.get("order_mileage_km"), detail.get("pickup_dist_km"), detail.get("pickup_eta_min"),
                detail.get("passenger_tail"),
                detail.get("depart_start") or "", detail.get("depart_start") or "",
                detail.get("depart_end") or "", detail.get("depart_end") or "",
                detail.get("price_yuan"),
                detail.get("price2_label") or "", detail.get("price2_label") or "",
                detail.get("price2_yuan"),
                detail.get("seat"), state, frame_id, order_id,
            ),
        )
        self.conn.commit()

    def pending_details(self, session_id: int, limit: int) -> list[sqlite3.Row]:
        """本会话需要补详情的单：缺价格或缺地名，或明确要求全部。"""
        return self.conn.execute(
            """SELECT id, depart_start, origin, dest, price_yuan FROM orders
               WHERE session_id=? AND detail_state='none'
                 AND (price_yuan IS NULL OR origin='' OR dest='')
               ORDER BY depart_start LIMIT ?""",
            (session_id, limit),
        ).fetchall()

    def merge_partials(self, session_id: int) -> int:
        """会话末合并：屏幕底缘裁切的半卡（缺终点/价格）与后面完整出现的同单合并。

        匹配条件：同会话、同来源、同出发时刻，且起点名前 6 个规范字相同（或半卡完全无内容）。
        返回删除的行数。
        """
        rows = self.conn.execute(
            "SELECT id, source, depart_start, origin, dest, price_yuan, seen_count FROM orders "
            "WHERE session_id=? ORDER BY id", (session_id,)
        ).fetchall()

        def fullness(r: sqlite3.Row) -> int:
            return (1 if r["origin"] else 0) + (1 if r["dest"] else 0) + (1 if r["price_yuan"] is not None else 0)

        removed = 0
        for partial in rows:
            if fullness(partial) == 3:
                continue
            for full in rows:
                if full["id"] == partial["id"] or full["source"] != partial["source"]:
                    continue
                if full["depart_start"] != partial["depart_start"] or fullness(full) < 3:
                    continue
                o_p = _tp_norm(partial["origin"])
                o_f = _tp_norm(full["origin"])
                same_origin = (o_p and o_f and o_p[:6] == o_f[:6]) or (not o_p and not partial["dest"])
                if same_origin:
                    self.conn.execute(
                        "UPDATE orders SET seen_count=seen_count+?, last_seen=last_seen WHERE id=?",
                        (partial["seen_count"], full["id"]),
                    )
                    self.conn.execute("DELETE FROM orders WHERE id=?", (partial["id"],))
                    removed += 1
                    break
        self.conn.commit()
        return removed

    def set_blocked(self, order_id: int, blocked: bool) -> None:
        self.conn.execute("UPDATE orders SET blocked=? WHERE id=?", (1 if blocked else 0, order_id))
        self.conn.commit()

    def set_evidence(self, order_id: int, side: str, bbox: list, crop: str) -> None:
        """记录核对页证据：bbox（归一化区域）与裁剪图路径（相对 data/）。side: list | detail。"""
        col = "list" if side == "list" else "detail"
        self.conn.execute(
            f"UPDATE orders SET {col}_bbox=?, {col}_crop=? WHERE id=?", (json.dumps(bbox), crop, order_id)
        )
        self.conn.commit()

    def set_override(self, order_id: int, side: str, lng: float, lat: float, poi_name: str) -> None:
        ensure_schema(self.conn)
        self.conn.execute(
            "INSERT OR REPLACE INTO geo_overrides(order_id, side, lng, lat, poi_name) VALUES (?,?,?,?,?)",
            (order_id, side, lng, lat, poi_name),
        )
        self.conn.commit()

    def load_overrides(self) -> dict[tuple[int, str], dict]:
        ensure_schema(self.conn)
        out = {}
        for r in self.conn.execute("SELECT * FROM geo_overrides"):
            out[(r["order_id"], r["side"])] = {
                "lng": r["lng"], "lat": r["lat"], "poi_name": r["poi_name"],
            }
        return out

    def record_sweep(self, session_id: int, source: str, seq: int, fps: list[str]) -> None:
        self.conn.execute(
            "INSERT INTO sweeps(session_id, ts, source, seq, fps) VALUES (?,?,?,?,?)",
            (session_id, time.strftime("%Y-%m-%d %H:%M:%S"), source, seq, json.dumps(fps)),
        )
        self.conn.commit()

    # ---- 推送通知 ----

    def upsert_push(self, row: dict) -> tuple[int, bool]:
        """按指纹插入或合并（seen_count/last_seen）。返回 (id, 是否新通知)。"""
        existing = self.conn.execute(
            "SELECT id, seen_count FROM pushes WHERE fingerprint=?", (row["fingerprint"],)
        ).fetchone()
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        if existing:
            self.conn.execute(
                "UPDATE pushes SET last_seen=?, seen_count=seen_count+1 WHERE id=?",
                (now, existing["id"]),
            )
            self.conn.commit()
            return int(existing["id"]), False
        cur = self.conn.execute(
            """INSERT INTO pushes(platform, title, body, posted_raw, depart_start, origin,
                 price_yuan, match_pct, fingerprint, first_seen, last_seen)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                row["platform"], row["title"], row["body"], row["posted_raw"],
                row["depart_start"], row["origin"], row["price_yuan"], row["match_pct"],
                row["fingerprint"], now, now,
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid), True

    def mark_push_opened(self, push_id: int, page: str, valid: int | None, detail: dict) -> None:
        self.conn.execute(
            "UPDATE pushes SET opened=1, open_page=?, valid=?, detail_json=? WHERE id=?",
            (page, valid, json.dumps(detail, ensure_ascii=False), push_id),
        )
        self.conn.commit()

    def list_unopened_pushes(self, limit: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM pushes WHERE opened=0 AND platform<>'' ORDER BY id LIMIT ?", (limit,)
        ).fetchall()

    def load_sweeps(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT s.*, se.app FROM sweeps s JOIN sessions se ON se.id = s.session_id ORDER BY s.session_id, s.seq"
        ).fetchall()
        out = []
        for r in rows:
            out.append({**dict(r), "fps": json.loads(r["fps"])})
        return out

    def stats(self) -> dict:
        rows = self.conn.execute(
            """SELECT platform, source,
                     count(*) n,
                     sum(detail_state='ok') n_detail,
                     min(depart_start) min_dep, max(depart_start) max_dep
               FROM orders GROUP BY platform, source"""
        ).fetchall()
        return [dict(r) for r in rows]
