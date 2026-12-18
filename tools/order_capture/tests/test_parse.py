import sqlite3
from datetime import datetime
from pathlib import Path

from order_capture import store
from order_capture.parse import (
    detect_platform,
    is_place_like,
    parse_capture,
    parse_price,
    parse_seat,
    resolve_departure,
)

NOW = datetime(2026, 12, 7, 10, 0)  # 周一
LATE_NIGHT = datetime(2026, 12, 7, 23, 30)


def line(text: str, y: float = 0.0) -> dict:
    return {"text": text, "score": 0.99, "x": 0.0, "y": y, "w": 100.0, "h": 20.0}


def test_time_today():
    assert resolve_departure("今天 18:30", NOW) == datetime(2026, 12, 7, 18, 30)


def test_time_tomorrow():
    assert resolve_departure("明早 08:05", NOW) == datetime(2026, 12, 8, 8, 5)


def test_time_weekday():
    assert resolve_departure("周五 09:00", NOW) == datetime(2026, 12, 11, 9, 0)


def test_bare_time_late_night_rolls_to_tomorrow():
    assert resolve_departure("07:30", LATE_NIGHT) == datetime(2026, 12, 8, 7, 30)


def test_month_day():
    assert resolve_departure("12月20日 06:40", NOW) == datetime(2026, 12, 20, 6, 40)


def test_no_time():
    assert resolve_departure("软件园二期", NOW) is None


def test_price():
    assert parse_price("¥45.5") == 45.5
    assert parse_price("38元") == 38.0
    assert parse_price("3.5公里") is None
    assert parse_price("拼座") is None


def test_seat():
    assert parse_seat("独享") == "独享"
    assert parse_seat("不拼车") == "独享"
    assert parse_seat("拼座") == "拼座"
    assert parse_seat("2人已拼") == "拼座"
    assert parse_seat("¥38") is None


def test_place_like():
    assert is_place_like("软件园二期")
    assert is_place_like("厦门北站")
    assert not is_place_like("¥38")
    assert not is_place_like("出发地")
    assert not is_place_like("今天 18:30")


def test_parse_capture_stacked_route():
    lines = [
        line("哈啰顺风车", 10),
        line("今天 18:30", 100),
        line("软件园二期", 140),
        line("厦门北站", 180),
        line("¥38", 220),
        line("拼座 高速费自理", 240),
    ]
    orders, status = parse_capture(lines, NOW)
    assert status == "parsed"
    assert len(orders) == 1
    o = orders[0]
    assert o["depart_at"] == "2026-12-07 18:30"
    assert o["origin"] == "软件园二期"
    assert o["dest"] == "厦门北站"
    assert o["price_yuan"] == 38.0
    assert o["seat_type"] == "拼座"


def test_parse_capture_route_single_line():
    lines = [
        line("18:30", 100),
        line("软件园二期 → 厦门北站", 140),
        line("¥38", 220),
    ]
    orders, status = parse_capture(lines, NOW)
    assert status == "parsed"
    assert orders[0]["origin"] == "软件园二期"
    assert orders[0]["dest"] == "厦门北站"
    assert orders[0]["price_yuan"] == 38.0


def test_parse_capture_two_cards():
    lines = [
        line("今天 18:30", 100),
        line("软件园二期", 140),
        line("厦门北站", 180),
        line("¥38", 220),
        line("明天 08:00", 300),
        line("机场大道", 340),
        line("高铁站", 380),
        line("¥52", 420),
    ]
    orders, status = parse_capture(lines, NOW)
    assert status == "parsed"
    assert len(orders) == 2
    assert orders[0]["origin"] == "软件园二期" and orders[0]["price_yuan"] == 38.0
    assert orders[1]["depart_at"] == "2026-12-08 08:00"
    assert orders[1]["origin"] == "机场大道" and orders[1]["dest"] == "高铁站"
    assert orders[1]["price_yuan"] == 52.0


def test_parse_capture_empty():
    orders, status = parse_capture([line("哈啰顺风车", 10)], NOW)
    assert orders == []
    assert status == "failed"


def test_parse_capture_ignores_non_order_screen():
    # 设置页/状态栏抠出的孤立时间，没有价格和起终点，不算订单
    lines = [line("更新时间10:02", 500), line("软件园二期", 560)]
    orders, status = parse_capture(lines, NOW)
    assert orders == []
    assert status == "failed"


def test_detect_platform():
    assert detect_platform([line("哈啰顺风车", 10), line("接单大厅", 50)]) == "hellobike"
    assert detect_platform([line("嘀嗒出行", 10)]) == "dida"
    assert detect_platform([line("滴滴顺风车", 10)]) == "didi"
    assert detect_platform([line("高德地图", 10), line("高德顺风车", 50)]) == "amap"
    assert detect_platform([line("设置", 10), line("18:30", 50)]) is None


def test_store_merge_detail_completes_list_row(tmp_path: Path):
    """列表帧缺起终点、详情帧补全：合并为一行而不是两条订单。"""
    conn = store.connect(tmp_path / "t.db")
    list_orders, _ = parse_capture(
        [line("今天 18:30", 100), line("¥38", 220)], NOW
    )
    detail_orders, _ = parse_capture(
        [
            line("今天 18:30", 80),
            line("软件园二期", 140),
            line("厦门北站", 200),
            line("¥38", 260),
        ],
        NOW,
    )
    assert list_orders[0]["origin"] is None and list_orders[0]["price_yuan"] == 38.0
    assert detail_orders[0]["origin"] == "软件园二期"
    store.upsert_orders(conn, 1, "hellobike", "2026-12-07 10:00:00", list_orders)
    store.upsert_orders(conn, 2, "hellobike", "2026-12-07 10:01:00", detail_orders)
    rows = conn.execute("SELECT * FROM orders").fetchall()
    assert len(rows) == 1
    assert rows[0]["origin"] == "软件园二期"
    assert rows[0]["dest"] == "厦门北站"
    assert rows[0]["seen_count"] == 2


def test_store_roundtrip(tmp_path: Path):
    conn = store.connect(tmp_path / "t.db")
    lines = [line("今天 18:30", 100), line("软件园二期", 140), line("厦门北站", 180)]
    orders, status = parse_capture(lines, NOW)
    cid = store.insert_capture(conn, "hellobike", "2026-12-07 10:00:00", "x.png", "abc")
    assert cid is not None
    store.set_ocr(conn, cid, lines, status)
    assert store.upsert_orders(conn, cid, "hellobike", "2026-12-07 10:00:00", orders) == 1
    # 同一订单再见：曝光 +1 而非新行
    store.upsert_orders(conn, cid, "hellobike", "2026-12-07 10:05:00", orders)
    row = conn.execute("SELECT seen_count, last_seen FROM orders").fetchone()
    assert row["seen_count"] == 2
    assert row["last_seen"] == "2026-12-07 10:05:00"
    # 重建后一致
    caps, total = store.rebuild_orders(conn)
    assert (caps, total) == (1, 1)
    assert isinstance(conn, sqlite3.Connection)
