"""SQLite 存储：captures 存原始帧与 OCR 文本（规则可重跑），orders 由 captures 派生。"""

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from .parse import fingerprint, parse_capture

SCHEMA = """
CREATE TABLE IF NOT EXISTS captures (
    id INTEGER PRIMARY KEY,
    platform TEXT NOT NULL,
    ts_captured TEXT NOT NULL,
    image_path TEXT NOT NULL,
    frame_hash TEXT NOT NULL,
    ocr_json TEXT NOT NULL DEFAULT '[]',
    parse_status TEXT NOT NULL DEFAULT 'pending',
    UNIQUE(platform, frame_hash)
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY,
    platform TEXT NOT NULL,
    depart_at TEXT NOT NULL,
    origin TEXT,
    dest TEXT,
    price_yuan REAL,
    seat_type TEXT,
    fingerprint TEXT NOT NULL UNIQUE,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    seen_count INTEGER NOT NULL DEFAULT 1,
    capture_id INTEGER NOT NULL REFERENCES captures(id)
);
"""

TS_FMT = "%Y-%m-%d %H:%M:%S"


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def insert_capture(
    conn: sqlite3.Connection,
    platform: str,
    ts_captured: str,
    image_path: str,
    frame_hash: str,
) -> int | None:
    try:
        cur = conn.execute(
            "INSERT INTO captures(platform, ts_captured, image_path, frame_hash) "
            "VALUES (?, ?, ?, ?)",
            (platform, ts_captured, image_path, frame_hash),
        )
        conn.commit()
        return int(cur.lastrowid)
    except sqlite3.IntegrityError:
        return None


def frame_seen(conn: sqlite3.Connection, frame_hash: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM captures WHERE frame_hash=?", (frame_hash,)
        ).fetchone()
        is not None
    )


def set_ocr(
    conn: sqlite3.Connection, capture_id: int, lines: list[dict], status: str
) -> None:
    conn.execute(
        "UPDATE captures SET ocr_json=?, parse_status=? WHERE id=?",
        (json.dumps(lines, ensure_ascii=False), status, capture_id),
    )
    conn.commit()


def upsert_orders(
    conn: sqlite3.Connection,
    capture_id: int,
    platform: str,
    ts_captured: str,
    orders: list[dict],
) -> int:
    for o in orders:
        fp = fingerprint(platform, o)
        row = conn.execute(
            "SELECT id FROM orders WHERE fingerprint=?", (fp,)
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE orders SET last_seen=?, seen_count=seen_count+1 WHERE id=?",
                (ts_captured, row["id"]),
            )
            continue
        # 列表帧可能缺起终点，详情帧补全了：同「平台+出发时间+价格」视为同一单，合并填空
        price = o.get("price_yuan")
        if price is not None:
            merged = conn.execute(
                "SELECT id FROM orders WHERE platform=? AND depart_at=? "
                "AND ABS(price_yuan - ?) < 0.01",
                (platform, o["depart_at"], price),
            ).fetchone()
        else:
            merged = conn.execute(
                "SELECT id FROM orders WHERE platform=? AND depart_at=? "
                "AND price_yuan IS NULL",
                (platform, o["depart_at"]),
            ).fetchone()
        if merged:
            conn.execute(
                "UPDATE orders SET origin=COALESCE(origin, ?), "
                "dest=COALESCE(dest, ?), seat_type=COALESCE(seat_type, ?), "
                "last_seen=?, seen_count=seen_count+1 WHERE id=?",
                (
                    o.get("origin"),
                    o.get("dest"),
                    o.get("seat_type"),
                    ts_captured,
                    merged["id"],
                ),
            )
            continue
        conn.execute(
            "INSERT INTO orders(platform, depart_at, origin, dest, price_yuan, "
            "seat_type, fingerprint, first_seen, last_seen, capture_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                platform,
                o["depart_at"],
                o.get("origin"),
                o.get("dest"),
                o.get("price_yuan"),
                o.get("seat_type"),
                fp,
                ts_captured,
                ts_captured,
                capture_id,
            ),
        )
    conn.commit()
    return len(orders)


def rebuild_orders(conn: sqlite3.Connection) -> tuple[int, int]:
    """用当前解析规则重跑全部 captures（orders 整表重建）。"""
    conn.execute("DELETE FROM orders")
    rows = conn.execute(
        "SELECT id, platform, ts_captured, ocr_json FROM captures ORDER BY ts_captured"
    ).fetchall()
    total = 0
    for r in rows:
        lines = json.loads(r["ocr_json"] or "[]")
        now = datetime.strptime(r["ts_captured"], TS_FMT)
        orders, status = parse_capture(lines, now)
        conn.execute(
            "UPDATE captures SET parse_status=? WHERE id=?", (status, r["id"])
        )
        upsert_orders(conn, r["id"], r["platform"], r["ts_captured"], orders)
        total += len(orders)
    conn.commit()
    return len(rows), total
