"""离线测试：地理编码选点策略 / 详情触发条件 / apply_detail 落库 / 核对页组装。

不碰真实 API（用假 client 与临时 SQLite），不碰设备。
"""

import sqlite3
from pathlib import Path

import pytest

from order_watch import audit
from order_watch.appbase import Card, needs_detail, place_coarse
from order_watch.geocode import ensure_geo_tables, geocode_place, score_candidate
from order_watch.observer import OcrLine
from order_watch.store import Store


# ---------------------------------------------------------------- 选点评分

def _cand(name, lng, lat, district):
    return {"lng": lng, "lat": lat, "poi_name": name, "district": district}


def test_score_wrong_city_fuzzy_match_loses():
    """城市限定硬凑出的同城模糊匹配，名字前缀覆盖率低，必须输给外地的真匹配。"""
    kw = "安徽工业大学秀山校区（北1门7）"
    wrong = _cand("南京理工大学紫金学院", 118.9, 32.1, "栖霞区")
    right = _cand("安徽工业大学(秀山校区)", 118.5, 31.7, "花山区")
    assert score_candidate(kw, wrong, rank=0) < 0.35
    assert score_candidate(kw, right, rank=0) > score_candidate(kw, wrong, rank=1)


def test_score_district_bonus_and_containment():
    kw = "南京鼓楼医院（南部院区）"
    c = _cand("南京鼓楼医院", 118.7, 32.0, "溧水区")
    base = score_candidate(kw, c)
    boosted = score_candidate(kw, c, expected_district="溧水区")
    assert boosted == base + 0.5
    # 名字被关键词完整包含时加分
    assert score_candidate(kw, c) > score_candidate(kw, _cand("溧水区人民医院", 118.7, 32.0, "溧水区"))


class FakeClient:
    """按 (city, keywords) 返回预置候选的高德假 client；记录调用供断言。"""

    def __init__(self, results):
        self.results = results
        self.calls = []

    def get(self, path, params):
        self.calls.append((params.get("city"), params.get("keywords")))
        pois = self.results.get((params.get("city"), params.get("keywords")), [])
        return {"status": "1", "pois": pois}


def _poi(name, lng, lat, adname):
    return {"name": name, "location": f"{lng},{lat}", "adname": adname}


@pytest.fixture()
def geo_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_geo_tables(conn)
    return conn


def test_geocode_place_nationwide_when_hint_weak(geo_conn):
    """无市名无区县（弱提示）时纳入全国候选：不能拿同城硬凑点交差。"""
    client = FakeClient({
        ("南京", "安徽工业大学秀山校区（北1门7）"): [_poi("南京理工大学紫金学院", 118.90, 32.10, "栖霞区")],
        (None, "安徽工业大学秀山校区（北1门7）"): [_poi("安徽工业大学(秀山校区)", 118.52, 31.68, "花山区")],
    })
    hit = geocode_place(client, geo_conn, "安徽工业大学秀山校区（北1门7）", "", fallback_city="南京")
    assert hit is not None and hit["poi_name"] == "安徽工业大学(秀山校区)"
    # 全国搜索确实发生了
    assert (None, "安徽工业大学秀山校区（北1门7）") in client.calls
    # 决策进 geo_log，候选一并记录
    row = geo_conn.execute("SELECT * FROM geo_log WHERE raw_text=?", ("安徽工业大学秀山校区（北1门7）",)).fetchone()
    assert row["status"] == "ok" and row["poi_name"] == "安徽工业大学(秀山校区)"
    cands = [c["name"] for c in __import__("json").loads(row["candidates"])]
    assert "南京理工大学紫金学院" in cands


def test_geocode_place_rejects_low_similarity(geo_conn):
    """只有沾不上边的硬凑候选时宁缺毋滥（记 miss），不返回错误点。"""
    client = FakeClient({
        ("南京", "乌江客运站"): [_poi("南京南站", 118.75, 31.97, "雨花台区")],
    })
    hit = geocode_place(client, geo_conn, "乌江客运站", "", fallback_city="南京")
    assert hit is None
    row = geo_conn.execute("SELECT * FROM geo_log WHERE raw_text=?", ("乌江客运站",)).fetchone()
    assert row["status"] == "miss"


def test_geocode_place_district_hint_stays_city_scoped(geo_conn):
    """区县提示明确时不做全国搜索（同名异地由区县校验挡住）。"""
    client = FakeClient({
        ("滁州", "琅琊区 山鑫城"): [_poi("山鑫城", 118.32, 32.32, "琅琊区")],
    })
    hit = geocode_place(client, geo_conn, "滁州市・琅琊区 山鑫城", "琅琊区", fallback_city="南京")
    assert hit is not None and hit["district"] == "琅琊区"
    assert (None, "琅琊区 山鑫城") not in client.calls


# ---------------------------------------------------------------- 详情触发

def _card(**kw) -> Card:
    defaults = dict(
        anchor=OcrLine(text="今天15:45", x=0.1, y=0.3, w=0.2, h=0.02, score=1.0),
        depart_start="2026-12-13 15:45",
    )
    defaults.update(kw)
    return Card(**defaults)


def test_place_coarse():
    assert place_coarse("溧水区")
    assert place_coarse("东山商圈")
    assert place_coarse("万达")
    assert place_coarse("马鞍山市")
    assert not place_coarse("南京鼓楼医院（南部院区）")
    assert not place_coarse("马鞍山东站（进站口）")
    assert not place_coarse("")


def test_needs_detail_triggers():
    # 缺主价（悬浮条遮挡）
    assert needs_detail(_card(price_yuan=None, origin="星悦精品影院", dest="南京晓庄学院"))
    # 粗粒度地名
    assert needs_detail(_card(price_yuan=29.9, origin="溧水区", dest="南京南站"))
    # 截断省略号
    assert needs_detail(_card(price_yuan=29.9, origin="南京鼓楼医院（南部院…", dest="马鞍山市・花山区"))
    # 字段齐全的完整单不进
    assert not needs_detail(_card(price_yuan=29.9, origin="星悦精品影院·学城店", dest="南京晓庄学院（方山校区）南门"))


def test_augment_place_from_labels():
    """详情页文字地址被掐断时，从详情地图标注找回全名（订单 127 真实样本）。"""
    from order_watch.appbase import augment_place_from_labels
    from order_watch.observer import OcrLine

    def L2(text, y):
        return OcrLine(text=text, x=0.2, y=y, w=0.3, h=0.02, score=1.0)

    # o127 详情页：地图标注两行拼出全名 + 终点标注 + 城市名噪声
    lines = [
        L2("距上车点64.5公里，48分钟", 0.24),
        L2("泰州", 0.23),
        L2("南京工业职业技术大学", 0.33),
        L2("(仙林校区)附近", 0.36),
        L2("马鞍山", 0.44),
        L2("天德世家2号楼", 0.29),
        L2("常州", 0.41),
    ]
    got = augment_place_from_labels("南京南京工…（仙林校区）附近", lines)
    assert got is not None and "南京工业职业技术大学" in got and "仙林校区" in got
    assert "…" not in got
    # 单点型掐断（… 被 OCR 读成中文字间的单点）同样能补
    got2 = augment_place_from_labels(
        "江苏第二师范学.石湫校区）-北门",
        [OcrLine(text="江苏第二师范学院(石湫校区)-北门", x=0.2, y=0.30, w=0.3, h=0.02, score=1.0)],
    )
    assert got2 == "江苏第二师范学院(石湫校区)-北门"
    # 终点本身没被掐断 → 不动
    assert augment_place_from_labels("天德世家2号楼", lines) is None
    # 没有可匹配的标注 → 不动（宁缺毋滥）
    assert augment_place_from_labels("某某大厦…A座", [L2("毫不相关的地点", 0.3)]) is None
    # 候选更长才替换：标注比原文还短时不替换
    assert augment_place_from_labels("南京大学…鼓楼校区北门", [L2("南京大学", 0.3)]) is None


def test_card_occluded():
    """卡片与悬浮件相交且缺价/缺终点 → 疑似遮挡；底部 Tab 不算悬浮件。"""
    from order_watch.appbase import card_occluded

    zones = [(0.28, 0.83, 0.72, 0.885), (0.82, 0.66, 1.00, 0.82), (0.00, 0.92, 1.00, 1.00)]
    # 卡压在刷新钮区（右列价格被遮）且缺价
    assert card_occluded(zones, [0.05, 0.70, 0.95, 0.85], _card(price_yuan=None, origin="A", dest="B"))
    # 与悬浮件不相交
    assert not card_occluded(zones, [0.05, 0.30, 0.95, 0.55], _card(price_yuan=None, origin="A", dest="B"))
    # 只压到底部 Tab（不算悬浮件）
    assert not card_occluded(zones, [0.05, 0.93, 0.95, 1.0], _card(price_yuan=None, origin="A", dest="B"))
    # 字段齐全不判遮挡
    assert not card_occluded(zones, [0.05, 0.70, 0.95, 0.85], _card(price_yuan=35.0, origin="A", dest="B"))
    # 无 bbox 无法判定
    assert not card_occluded(zones, None, _card(price_yuan=None, origin="A", dest="B"))


# ---------------------------------------------------------------- apply_detail

def _order_row(fp="fp1") -> dict:
    return {
        "platform": "hellobike", "source": "tongcheng", "fingerprint": fp,
        "depart_start": "2026-12-13 15:45", "depart_end": "",
        "origin": "溧水区", "origin_address": "", "origin_dist_km": None,
        "dest": "", "dest_dist_km": None, "dest_address": "",
        "match_pct": 82, "price_yuan": None, "price2_label": "", "price2_yuan": None,
        "bonus_yuan": None, "seat": None, "tags": [], "bbox": [0.0, 0.3, 0.9, 0.5],
    }


def test_apply_detail_persists_price(tmp_path):
    """详情补救拿到的主价必须落库（此前只写 price2，主价被丢弃）。"""
    store = Store(tmp_path / "t.db")
    oid, is_new = store.upsert_order(1, _order_row(), frame_id=1)
    assert is_new
    store.apply_detail(oid, {
        "origin_full": "南京市・溧水区XX路3号", "dest_full": "马鞍山市・花山区YY",
        "order_mileage_km": 32.4, "pickup_dist_km": 2.1, "pickup_eta_min": 5,
        "passenger_tail": "68", "depart_start": "2026-12-13 15:45", "depart_end": "2026-12-13 15:55",
        "price_yuan": 31.2, "price2_label": "舒适拼", "price2_yuan": 28.4, "seat": "可独可拼",
    }, frame_id=2, state="ok")
    row = store.conn.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
    assert row["price_yuan"] == 31.2
    assert row["price2_yuan"] == 28.4
    assert row["origin_full"] == "南京市・溧水区XX路3号"
    assert row["depart_end"] == "2026-12-13 15:55"
    assert row["list_bbox"] == "[0.0, 0.3, 0.9, 0.5]"


def test_apply_detail_keeps_existing_price(tmp_path):
    """详情没解析出主价时不能把已有列表价抹掉。"""
    store = Store(tmp_path / "t.db")
    row = _order_row()
    row["price_yuan"] = 25.0
    oid, _ = store.upsert_order(1, row, frame_id=1)
    store.apply_detail(oid, {"price_yuan": None}, frame_id=2, state="ok")
    assert store.conn.execute("SELECT price_yuan FROM orders WHERE id=?", (oid,)).fetchone()[0] == 25.0


# ---------------------------------------------------------------- 核对页组装

def test_build_rows_issues_and_geo(tmp_path):
    store = Store(tmp_path / "t.db")
    conn = store.conn
    ensure_geo_tables(conn)
    sid = store.start_session("dev", "com.test", ["route"], {})
    conn.execute(
        "INSERT INTO frames(id, session_id, ts, seq, page, image_path, ocr_json, width, height)"
        " VALUES (1, ?, '2026-12-13 15:00:00', 1, 'list', 'x.png', ?, 1170, 2532)",
        (sid, '{"page":"list","platform":"hellobike","size":[1170,2532],"ts":0,'
              '"lines":[{"t":"今天15:45 82%顺路","x":0.1,"y":0.3,"w":0.3,"h":0.02,"s":1.0},'
              '{"t":"•乌江客运站","x":0.1,"y":0.33,"w":0.3,"h":0.02,"s":1.0}]}'),
    )
    row = _order_row()
    oid, _ = store.upsert_order(sid, row, frame_id=1)
    from order_watch.geocode import log_geocode
    log_geocode(conn, "溧水区", "溧水区", "南京", "miss", None, [{"name": "XX", "district": "", "lng": 1, "lat": 2, "score": 0.1}])
    rows = audit.build_rows(conn)
    assert len(rows) == 1
    r = rows[0]
    assert r["id"] == oid
    assert r["captured_at"] is not None
    assert "缺价格" in r["issues"] and "缺终点" in r["issues"]
    assert r["geo"]["origin"]["status"] == "miss"
    assert r["list_ocr"] == [{"t": "今天15:45 82%顺路"}, {"t": "•乌江客运站"}]


def test_mac_notify_read(tmp_path):
    """Mac 通知库直读：按包名归属平台、解析要素、过滤无关/过期通知。"""
    import plistlib
    import sqlite3
    import time as _time
    from datetime import datetime

    from order_watch import macnotify

    db = tmp_path / "db2" / "db"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE app (app_id INTEGER PRIMARY KEY, identifier VARCHAR);"
        "CREATE TABLE record (rec_id INTEGER PRIMARY KEY, app_id INTEGER, data BLOB, delivered_date REAL);"
    )
    now = _time.time()
    def add(app_id, ident, title, body, age_min):
        r = conn.execute("SELECT COALESCE(MAX(app_id),0)+1 FROM app").fetchone()[0]
        conn.execute("INSERT INTO app VALUES (?,?)", (r, ident))
        aid = app_id if app_id is not None else r
        payload = plistlib.dumps({"req": {"titl": title, "subt": "", "body": body}})
        conn.execute(
            "INSERT INTO record (app_id, data, delivered_date) VALUES (?,?,?)",
            (aid, payload, now - age_min * 60 - macnotify.APPLE_EPOCH),
        )
        return aid
    dida_aid = add(None, "com.didapinche.taxi", "嘀嗒出行",
                   "新订单：今天19:30出发，顺路度85%，23.5元，从江北大道出发", 10)
    add(dida_aid, "com.didapinche.taxi", "嘀嗒出行", "很久以前的旧推送", 600)          # 过期 → 丢
    sms_aid = add(None, "com.apple.mobilesms", "10657xxx", "【银行】验证码123456", 5)  # 无关 → 丢
    conn.commit()

    pushes = macnotify.read_pushes(datetime(2026, 12, 18, 18, 0), since_minutes=180, db_path=db)
    assert len(pushes) == 1
    p = pushes[0]
    assert p["platform"] == "dida"
    assert p["depart_start"] == "2026-12-18 19:30"
    assert p["match_pct"] == 85 and p["price_yuan"] == 23.5
    assert macnotify.db_readable(db)
    assert macnotify.platform_apps_seen(db) == {"com.didapinche.taxi"}
    assert macnotify.platform_apps_seen(tmp_path / "nonexistent") == set()
