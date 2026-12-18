"""统计报表：平台总览、出发时段分布、热门线路。"""

import sqlite3


def report(conn: sqlite3.Connection, platform: str | None, days: int | None) -> str:
    where = ["1=1"]
    params: list = []
    if platform:
        where.append("platform=?")
        params.append(platform)
    if days:
        where.append("first_seen >= datetime('now', 'localtime', ?)")
        params.append(f"-{days} days")
    cond = " AND ".join(where)

    lines: list[str] = []

    rows = conn.execute(
        f"SELECT platform, COUNT(*) AS n, SUM(seen_count) AS exposures "
        f"FROM orders WHERE {cond} GROUP BY platform ORDER BY platform",
        params,
    ).fetchall()
    lines.append("== 平台总览（唯一订单 / 曝光次数）==")
    if not rows:
        lines.append("  （暂无数据）")
    for r in rows:
        lines.append(f"  {r['platform']:<10} {r['n']:^6} / {r['exposures']}")

    lines.append("")
    lines.append("== 出发时段分布（唯一订单数）==")
    rows = conn.execute(
        f"SELECT substr(depart_at, 12, 2) AS hour, COUNT(*) AS n "
        f"FROM orders WHERE {cond} GROUP BY hour ORDER BY hour",
        params,
    ).fetchall()
    if not rows:
        lines.append("  （暂无数据）")
    else:
        max_n = max(r["n"] for r in rows) or 1
        for r in rows:
            bar = "▇" * max(1, round(r["n"] / max_n * 30))
            lines.append(f"  {r['hour']}时 {r['n']:>4}  {bar}")

    lines.append("")
    lines.append("== 热门线路 TOP 15（唯一订单数）==")
    rows = conn.execute(
        f"SELECT origin, dest, COUNT(*) AS n, ROUND(AVG(price_yuan), 1) AS avg_price "
        f"FROM orders WHERE {cond} AND origin IS NOT NULL AND dest IS NOT NULL "
        f"GROUP BY origin, dest ORDER BY n DESC, origin LIMIT 15",
        params,
    ).fetchall()
    if not rows:
        lines.append("  （暂无数据）")
    for r in rows:
        price = f"  均¥{r['avg_price']}" if r["avg_price"] is not None else ""
        lines.append(f"  {r['origin']} → {r['dest']}   {r['n']} 单{price}")

    lines.append("")
    lines.append("== 价格（有解析到价格的订单）==")
    row = conn.execute(
        f"SELECT COUNT(*) AS n, ROUND(MIN(price_yuan), 1) AS lo, "
        f"ROUND(AVG(price_yuan), 1) AS avg_p, ROUND(MAX(price_yuan), 1) AS hi "
        f"FROM orders WHERE {cond} AND price_yuan IS NOT NULL",
        params,
    ).fetchone()
    if row and row["n"]:
        lines.append(f"  {row['n']} 单，¥{row['lo']} ~ ¥{row['hi']}，均值 ¥{row['avg_p']}")
    else:
        lines.append("  （暂无数据）")

    return "\n".join(lines)
