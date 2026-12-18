"""订单动态统计：从 monitor 会话的轮次快照（sweeps 表）计算生命周期。

分类口径（司机侧只能看到「在不在列表里」）：
- 消失时距出发的剩余时间 < 0 → 到点/超时消失（出发时间过了才不见）
- 剩余 0~30 分钟 → 临近出发消失
- 剩余 > 30 分钟 → 提前消失（被别人接走或乘客取消，两者无法区分）

OCR 抖动会让同一单的指纹微变（地名差一个字）→ 幻影「新增+消失」。
生命周期匹配因此用宽松键：出发时间 + 价格 + 地名前 6 个规范字。
"""

import json
import sqlite3
from datetime import datetime

from .textparse import norm_place


def _parse(ts: str, fmt: str = "%Y-%m-%d %H:%M:%S") -> datetime | None:
    try:
        return datetime.strptime(ts, fmt)
    except (ValueError, TypeError):
        return None


def build_dynamics(store, session_ids: list[int] | None = None) -> dict | None:
    """对指定会话（默认全部有轮次快照的会话）计算动态统计。"""
    conn = store.conn
    conn.row_factory = sqlite3.Row
    q = "SELECT s.*, se.app FROM sweeps s JOIN sessions se ON se.id = s.session_id"
    if session_ids:
        marks = ",".join("?" for _ in session_ids)
        rows = conn.execute(f"{q} WHERE s.session_id IN ({marks}) ORDER BY s.session_id, s.seq", session_ids).fetchall()
    else:
        rows = conn.execute(f"{q} ORDER BY s.session_id, s.seq").fetchall()
    if not rows:
        return None

    groups: list[dict] = []
    order_rows_all: list[dict] = []
    lifespans: list[float | None] = []
    remainings: list[float | None] = []
    price_changes: list[dict] = []
    orders_tracked_total = 0

    cur_key, cur = None, None

    def flush_group():
        nonlocal cur_key, cur, orders_tracked_total
        if cur is None:
            return
        g = cur

        def loose_key(fp: str):
            o = conn.execute("SELECT * FROM orders WHERE fingerprint=?", (fp,)).fetchone()
            if o is None:
                return None, None
            k = "|".join([
                o["platform"], o["depart_start"],
                norm_place(o["origin"])[:6], norm_place(o["dest"])[:6],
                f"{o['price_yuan']:g}" if o["price_yuan"] is not None else "",
            ])
            return k, o

        loose_first: dict[str, int] = {}
        loose_last: dict[str, int] = {}
        loose_row: dict[str, sqlite3.Row] = {}
        per_seq: list[set[str]] = []
        for sd in g["fps_sets"]:
            keys: set[str] = set()
            for fp in sd["fps"]:
                k, o = loose_key(fp)
                if k is None:
                    continue
                keys.add(k)
                loose_first.setdefault(k, sd["seq"])
                loose_last[k] = sd["seq"]
                loose_row.setdefault(k, o)
            per_seq.append(keys)

        max_seq = max(sd["seq"] for sd in g["fps_sets"])
        ts_map = {sd["seq"]: _parse(sd["ts"]) for sd in g["fps_sets"]}
        new_counts, gone_counts = [], []
        prev: set[str] = set()
        for keys in per_seq:
            new_counts.append(len(keys - prev))
            gone_counts.append(len(prev - keys))
            prev = keys

        rows_out = []
        for k in sorted(loose_last):
            o = loose_row[k]
            first, last = loose_first[k], loose_last[k]
            first_ts, last_ts = ts_map[first], ts_map[last]
            lifespan = (last_ts - first_ts).total_seconds() / 60 if first_ts and last_ts else None
            dep = _parse(o["depart_start"], "%Y-%m-%d %H:%M") if o else None
            remaining = (dep - last_ts).total_seconds() / 60 if dep and last_ts else None
            lifespans.append(lifespan)
            remainings.append(remaining)
            rows_out.append({
                "key": k, "platform": o["platform"], "depart_start": o["depart_start"],
                "origin": o["origin"], "dest": o["dest"], "price_yuan": o["price_yuan"],
                "first": first, "last": last,
                "appeared": first > min(sd["seq"] for sd in g["fps_sets"]),
                "gone": last < max_seq,
                "lifespan_min": lifespan, "remaining_min": remaining,
            })
        order_rows_all.extend(rows_out)
        groups.append({
            "label": f"{g['app']}·{g['source']}（会话#{g['session_id']}）",
            "seqs": [sd["ts"] for sd in g["fps_sets"]],
            "seqs_num": [sd["seq"] for sd in g["fps_sets"]],
            "present": [len(keys) for keys in per_seq],
            "new": new_counts, "gone": gone_counts,
            "orders_tracked": len(loose_last),
        })
        orders_tracked_total += len(loose_last)

    for r in rows:
        key = (r["session_id"], r["source"])
        if key != cur_key:
            flush_group()
            cur_key = key
            cur = {"session_id": key[0], "source": key[1], "app": r["app"], "fps_sets": []}
        cur["fps_sets"].append({"seq": r["seq"], "ts": r["ts"], "fps": set(json.loads(r["fps"]))})
    flush_group()

    # 改价检测：同（出发时间+起点+终点）出现不同报价
    seen: dict[tuple, set] = {}
    for o in order_rows_all:
        key = (o["platform"], o["depart_start"], norm_place(o["origin"])[:12], norm_place(o["dest"])[:12])
        seen.setdefault(key, set()).add(o["price_yuan"])
    for key, prices in seen.items():
        vals = {p for p in prices if p is not None}
        if len(vals) > 1:
            price_changes.append({
                "label": f"{key[0]} {key[1][5:16]} {key[2][:10]}→{key[3][:10]}",
                "prices": sorted(vals),
            })

    return {
        "groups": groups,
        "orders_tracked": orders_tracked_total,
        "order_rows": order_rows_all,
        "lifespans": [v for v in lifespans if v is not None],
        "remainings": [v for v in remainings if v is not None],
        "price_changes": price_changes,
    }
