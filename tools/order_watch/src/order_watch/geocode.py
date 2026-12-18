"""地理编码与路线规划：把抓到的订单文本地点转成 GCJ02 坐标，供 EnRoute 地图可视化。

- 高德 key 读自 EnRoute 的 backend/data/enroute.db（config_kv.providers.amap.ws_key），只读。
- QPS 限速 3（个人 key 档），本地匀速 + 限流退避，结果缓存进 order_watch.db 的 geocache/route_cache 表。
- 输出 backend/data/collected_orders.json 供后端 /api/collected_orders 接口下发。
"""

import json
import re
import sqlite3
import time
import urllib.parse
import urllib.request
from pathlib import Path

from .cli import DATA_DIR
from .report import TIME_MAX, TIME_MIN, extract_district  # 复用区县解析与时间窗
from .store import ensure_schema

DB_PATH = DATA_DIR / "order_watch.db"
ENROUTE_DB = Path(__file__).resolve().parent.parent.parent.parent.parent / "backend" / "data" / "enroute.db"
OUTPUT_JSON = Path(__file__).resolve().parent.parent.parent.parent.parent / "backend" / "data" / "collected_orders.json"

# 出发地/目的地的区县 → 城市（POI 搜索的 city 提示，提高命中率并限制范围）
DISTRICT_CITY = {
    **{k: "南京" for k in ("江宁区", "溧水区", "浦口区", "栖霞区", "玄武区", "秦淮区", "鼓楼区", "建邺区", "雨花台区", "六合区", "高淳区", "江北新区")},
    **{k: "马鞍山" for k in ("花山区", "雨山区", "博望区", "当涂县", "含山县", "和县")},
    **{k: "滁州" for k in ("全椒县", "来安县", "天长市", "定远县", "凤阳县", "南谯区", "琅琊区")},
    **{k: "芜湖" for k in ("镜湖区", "鸠江区", "弋江区", "湾沚区", "繁昌区", "南陵县", "无为市")},
    **{k: "常州" for k in ("金坛区", "溧阳市", "武进区", "新北区", "天宁区", "钟楼区")},
    **{k: "镇江" for k in ("丹徒区", "润州区", "京口区", "丹阳市", "扬中市", "句容市")},
    **{k: "合肥" for k in ("包河区", "蜀山区", "庐阳区", "瑶海区", "长丰县", "肥东县", "肥西县")},
    "宣州区": "宣城", "郎溪县": "宣城", "广德市": "宣城",
    "邗江区": "扬州", "广陵区": "扬州", "江都区": "扬州", "仪征市": "扬州",
    "海陵区": "泰州", "姜堰区": "泰州", "兴化市": "泰州",
    "宜兴市": "无锡", "江阴市": "无锡",
    "昆山市": "苏州", "常熟市": "苏州", "太仓市": "苏州", "吴江区": "苏州",
    # 数据里出现过的长途城市
    "歙县": "黄山", "屯溪区": "黄山", "徽州区": "黄山",
    "临朐县": "潍坊", "坊子区": "潍坊", "潍城区": "潍坊", "奎文区": "潍坊",
    "裕安区": "六安", "金安区": "六安", "寿县": "淮南",
    "宿豫区": "宿迁", "泗洪县": "宿迁", "沭阳县": "宿迁",
    "茅箭区": "十堰", "丹江口": "十堰",
    "盱眙县": "淮安", "淮安区": "淮安", "清江浦区": "淮安",
}

# 单次请求间隔（3 QPS 留余量）
MIN_INTERVAL = 0.36


def load_amap_key() -> str:
    conn = sqlite3.connect(ENROUTE_DB)
    try:
        row = conn.execute("SELECT value FROM config_kv WHERE key='providers'").fetchone()
        return json.loads(row[0]).get("amap", {}).get("ws_key", "")
    finally:
        conn.close()


def _str(x: object) -> str:
    if isinstance(x, list):
        return "".join(str(i) for i in x)
    return str(x) if x is not None else ""


class AmapClient:
    """高德 Web 服务 API：本地匀速限速 + 限流退避。"""

    def __init__(self, key: str) -> None:
        self.key = key
        self._last = 0.0

    def get(self, path: str, params: dict) -> dict:
        params = {**params, "key": self.key}
        url = f"https://restapi.amap.com{path}?" + urllib.parse.urlencode(params)
        for attempt in range(3):
            wait = self._last + MIN_INTERVAL - time.time()
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            try:
                with urllib.request.urlopen(url, timeout=15) as resp:
                    data = json.loads(resp.read().decode())
            except Exception as exc:  # 网络抖动：退避重试
                if attempt == 2:
                    raise
                time.sleep(1.5 * (attempt + 1))
                continue
            # 10021/10022 = QPS 超限 / 访问过快
            if data.get("infocode") in ("10021", "10022", "10019"):
                time.sleep(1.5 * (attempt + 1))
                continue
            return data
        return data


def clean_place_text(text: str) -> str:
    """清理地点文本：去掉距你前缀、日期时间前缀、截断符号，保留地名主体。"""
    t = text or ""
    t = re.sub(r"距你\s*[\d.]+\s*k[mM]", "", t)
    t = re.sub(r"距我\s*[\d.]+\s*k[mM]", "", t)
    # 「今天13:30-13:45」「明天 8:00」等时间前缀（高德详情解析曾把它并进地名）
    t = re.sub(
        r"^\s*(今天|今晚|今早|明天|明早|后天|大后天|\d{1,2}月\d{1,2}[日号])?\s*"
        r"[01]?\d[:：][0-5]\d(\s*[-–—~至]\s*(?:[01]?\d|2[0-3])[:：][0-5]\d)?\s*",
        "", t,
    )
    t = re.sub(r"[…。.]+$", "", t).strip()
    t = re.sub(r"^[•·●○]\s*", "", t)
    return t.strip()


def keyword_variants(text: str, district: str) -> list[str]:
    """递进的关键词：完整清理文本 → 去掉「市｜区」前缀取地名主体。"""
    t = clean_place_text(text)
    out = [t] if t else []
    # 嘀嗒「南京｜江宁区 地址」、哈啰「滁州市・全椒县 地址」→ 取分隔符后的主体
    tail = re.split(r"[・|｜·]", t)[-1].strip()
    if tail and tail != t:
        out.append(tail)
    return [k for k in out if len(k) >= 3]


def ensure_geo_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS geocache (
            keywords TEXT NOT NULL,
            city TEXT NOT NULL DEFAULT '',
            lng REAL, lat REAL,
            poi_name TEXT DEFAULT '',
            district TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'miss',
            checked_at TEXT NOT NULL,
            PRIMARY KEY (keywords, city)
        );
        CREATE TABLE IF NOT EXISTS hubs (
            name TEXT NOT NULL,
            city TEXT NOT NULL,
            lng REAL NOT NULL,
            lat REAL NOT NULL,
            PRIMARY KEY (name, city, lng, lat)
        );
        CREATE TABLE IF NOT EXISTS route_cache (
            key TEXT PRIMARY KEY,
            points TEXT NOT NULL,
            distance_m REAL,
            duration_s REAL,
            fetched_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS geo_log (
            raw_text TEXT PRIMARY KEY,      -- 订单里的原始地点文本（地理编码按文本去重）
            keywords TEXT DEFAULT '',
            city TEXT DEFAULT '',
            status TEXT DEFAULT '',         -- ok | miss | far | ring_ok | ring_fixed | ring_dropped
            poi_name TEXT DEFAULT '',
            district TEXT DEFAULT '',
            lng REAL, lat REAL,
            candidates TEXT DEFAULT '[]',   -- 当次搜索的全部候选与得分（JSON，供核对页看落选原因）
            note TEXT DEFAULT '',
            checked_at TEXT
        );
        """
    )


def _norm_poi(s: str) -> str:
    return re.sub(r"[\s（）()\-—·・、,，。.…]", "", s or "")


def score_candidate(kw: str, c: dict, expected_district: str = "", rank: int = 0) -> float:
    """候选评分：关键词↔POI 名的公共前缀覆盖率为主，名字互相包含加分，期望区县加权。

    城市限定会让高德硬凑出同城模糊匹配（「安徽工业大学」在南京凑出「南京理工大学
    紫金学院」）——名字本身差得远，公共前缀几乎为零，一评分就现形。"""
    k, n = _norm_poi(kw), _norm_poi(c.get("poi_name", ""))
    if not k or not n:
        return 0.0
    prefix = 0
    for a, b in zip(k, n):
        if a != b:
            break
        prefix += 1
    s = prefix / len(k)
    if n in k or k in n:
        s += 0.2
    if rank == 0:
        s += 0.15   # 高德自己的排序权重
    if expected_district and c.get("district") == expected_district:
        s += 0.5
    return s


def log_geocode(conn: sqlite3.Connection, raw_text: str, keywords: str, city: str, status: str,
                poi: dict | None, candidates: list[dict], note: str = "") -> None:
    """记录一次地理编码决策（核对页展示「为什么选了它/落选原因」）。"""
    conn.execute(
        "INSERT OR REPLACE INTO geo_log(raw_text, keywords, city, status, poi_name, district, lng, lat,"
        " candidates, note, checked_at) VALUES (?,?,?,?,?,?,?,?,?,?,datetime('now'))",
        (
            raw_text, keywords, city, status,
            (poi or {}).get("poi_name", ""), (poi or {}).get("district", ""),
            (poi or {}).get("lng"), (poi or {}).get("lat"),
            json.dumps(candidates, ensure_ascii=False), note,
        ),
    )
    conn.commit()


def log_ring(conn: sqlite3.Connection, text: str, status: str, note: str) -> None:
    """里程环校验结果补记到该侧地点的 geo_log 行。"""
    conn.execute("UPDATE geo_log SET status=?, note=? WHERE raw_text=?", (status, note, text))
    conn.commit()


def geocode_place(client: AmapClient, conn: sqlite3.Connection, text: str, district: str,
                  fallback_city: str = "", max_dist_km: float = 800.0) -> dict | None:
    """递进尝试：城市提示三级——文本里直接写的市 → 区县映射 → 用户指定的兜底城市。

    城市提示只到「兜底」级（文本和区县都没说在哪）时，城市限定会硬凑出同城模糊匹配：
    此时把全国候选一并纳入，按名称相似度 + 期望区县评分选点——宁选外地的真匹配，
    不选同城的硬凑。相似度太低的宁缺毋滥（记 miss，核对页可见）。
    结果缓存进 geocache；每次决策（含全部候选与得分）写 geo_log。"""
    from .report import CITY_RE

    m = CITY_RE.search(text)
    text_city = m.group(0)[:-1] if m else ""
    map_city = DISTRICT_CITY.get(district, "")
    city = text_city or map_city or fallback_city
    weak_hint = not (text_city or map_city)   # 只有兜底城市 = 弱提示，纳入全国候选
    chosen: dict | None = None
    used_kw = ""
    log_cands: list[dict] = []
    for kw in keyword_variants(text, district):
        used_kw = used_kw or kw
        cached = conn.execute(
            "SELECT lng, lat, poi_name, district, status FROM geocache WHERE keywords=? AND city=?",
            (kw, city),
        ).fetchone()
        if cached:
            if cached["status"] == "ok":
                chosen = {"lng": cached["lng"], "lat": cached["lat"],
                          "poi_name": cached["poi_name"], "district": cached["district"]}
                log_geocode(conn, text, used_kw, city, "ok", chosen, [], note="geocache 命中")
                return chosen
            continue   # 该关键词有未命中缓存，换下一个关键词
        cands = geocode_candidates(client, kw, city)
        if weak_hint or not city:
            cands += geocode_candidates(client, kw, "")
        cands = _dedupe_cands(cands)
        # 超远候选直接出局（全国搜索会带回外地的同名店/同名校），但仍计入日志供核对
        near_ids = {id(c) for c in cands if approx_dist_km(c["lng"], c["lat"]) <= max_dist_km}
        scored = sorted(
            ((score_candidate(kw, c, district, i), c) for i, c in enumerate(cands)),
            key=lambda t: -t[0],
        )
        if scored:
            log_cands = [
                {"name": c.get("poi_name", ""), "district": c.get("district", ""),
                 "lng": c.get("lng"), "lat": c.get("lat"), "score": round(s, 2), "far": id(c) not in near_ids}
                for s, c in scored[:6]
            ]
        top = next(((s, c) for s, c in scored if id(c) in near_ids), None)
        if top and top[0] >= 0.35:
            chosen = top[1]
            conn.execute(
                "INSERT OR REPLACE INTO geocache(keywords, city, lng, lat, poi_name, district, status, checked_at)"
                " VALUES (?,?,?,?,?,?,'ok',datetime('now'))",
                (kw, city, chosen["lng"], chosen["lat"], chosen["poi_name"], chosen["district"]),
            )
            conn.commit()
            break
        conn.execute(
            "INSERT OR REPLACE INTO geocache(keywords, city, status, checked_at) VALUES (?,?,'miss',datetime('now'))",
            (kw, city),
        )
        conn.commit()
    log_geocode(conn, text, used_kw, city, "ok" if chosen else "miss", chosen, log_cands)
    return chosen


def _dedupe_cands(cands: list[dict]) -> list[dict]:
    out, seen = [], set()
    for c in cands:
        k = (_norm_poi(c.get("poi_name", "")), round(c["lng"], 5), round(c["lat"], 5))
        if k in seen:
            continue
        seen.add(k)
        out.append(c)
    return out


def fetch_route(client: AmapClient, conn: sqlite3.Connection, o: dict, d: dict) -> list | None:
    """驾车路线折线（带缓存）。"""
    key = f"{o['lng']:.6f},{o['lat']:.6f}|{d['lng']:.6f},{d['lat']:.6f}"
    row = conn.execute("SELECT points FROM route_cache WHERE key=?", (key,)).fetchone()
    if row:
        return json.loads(row[0])
    data = client.get(
        "/v3/direction/driving",
        {"origin": f"{o['lng']:.6f},{o['lat']:.6f}", "destination": f"{d['lng']:.6f},{d['lat']:.6f}", "extensions": "base"},
    )
    path = ((data.get("route") or {}).get("paths") or [None])[0]
    if not path:
        return None
    points: list[list[float]] = []
    for step in path.get("steps") or []:
        for pair in (step.get("polyline") or "").split(";"):
            if not pair:
                continue
            lng, lat = pair.split(",")
            points.append([float(lng), float(lat)])
    if not points:
        return None
    conn.execute(
        "INSERT OR REPLACE INTO route_cache(key, points, distance_m, duration_s, fetched_at) VALUES (?,?,?,?,datetime('now'))",
        (key, json.dumps(points), float(path.get("distance", 0)), float(path.get("duration", 0))),
    )
    conn.commit()
    return points


JUNK_TEXTS = {"在线", "刚刚在线", "离线"}

# 交通枢纽（用户要屏蔽的出发/到达点类型）
HUB_KEYWORDS = ("火车站", "客运站", "汽车站", "机场")


def fetch_hubs(client: AmapClient, conn: sqlite3.Connection, cities: set[str]) -> list[dict]:
    """按城市搜索交通枢纽 POI（缓存进 hubs 表，去重后返回）。"""
    hubs: list[dict] = []
    for city in sorted(cities):
        cached = conn.execute("SELECT name, lng, lat FROM hubs WHERE city=?", (city,)).fetchall()
        if cached:
            hubs += [dict(name=r["name"], city=city, lng=r["lng"], lat=r["lat"]) for r in cached]
            continue
        for kw in HUB_KEYWORDS:
            data = client.get("/v3/place/text", {
                "keywords": kw, "city": city, "citylimit": "true",
                "offset": 10, "page": 1, "extensions": "base",
            })
            for poi in (data.get("pois") or []):
                if not poi.get("location"):
                    continue
                try:
                    lng, lat = (float(x) for x in poi["location"].split(","))
                except ValueError:
                    continue
                name = _str(poi.get("name", ""))
                conn.execute(
                    "INSERT OR IGNORE INTO hubs(name, city, lng, lat) VALUES (?,?,?,?)",
                    (name, city, lng, lat),
                )
                hubs.append({"name": name, "city": city, "lng": lng, "lat": lat})
            conn.commit()
    # 按名称+坐标去重（不同关键词可能命中同一枢纽）
    out, seen = [], set()
    for h in hubs:
        k = (h["name"], round(h["lng"], 4), round(h["lat"], 4))
        if k in seen:
            continue
        seen.add(k)
        out.append(h)
    return out


# 距离合理性：POI 距运营中心（南京）超过此值视为误匹配，丢弃（可按城市增改）
HOME = (118.78, 32.06)


def approx_dist_km(lng: float, lat: float) -> float:
    import math

    dx = (lng - HOME[0]) * 111 * math.cos(math.radians(32))
    dy = (lat - HOME[1]) * 111
    return (dx * dx + dy * dy) ** 0.5


def haversine_km(lng1: float, lat1: float, lng2: float, lat2: float) -> float:
    import math

    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def geocode_candidates(client: AmapClient, keywords: str, city: str = "") -> list[dict]:
    """POI 搜索原始候选（前 5 个，不读写缓存），供里程环消歧用。

    长复合名（如「T1航站楼-P1停车场-地下通道1号」）常搜不到：按「-」逐级截短重试。"""
    tried = [keywords]
    if "-" in keywords:
        segs = [seg for seg in keywords.split("-") if seg]
        for keep in (2, 1):
            if len(segs) >= keep:
                tried.append("-".join(segs[:keep]))
    for kw in tried:
        params = {"keywords": kw, "offset": 5, "page": 1, "extensions": "base"}
        if city:
            params["city"] = city
            params["citylimit"] = "true"
        data = client.get("/v3/place/text", params)
        out = []
        for poi in (data.get("pois") or [])[:5]:
            if not poi.get("location"):
                continue
            try:
                lng, lat = (float(x) for x in poi["location"].split(","))
            except ValueError:
                continue
            ad = poi.get("adname", "")
            if isinstance(ad, list):
                ad = "".join(str(x) for x in ad)
            out.append({"lng": lng, "lat": lat, "poi_name": _str(poi.get("name", "")), "district": ad})
        if out:
            return out
    return []


def pick_by_ring(cands: list[dict], anchor: dict, mileage_km: float) -> dict | None:
    """从候选里挑「距 anchor ≈ 里程」的那个（直线 ≈ 里程 × 0.55~1.05）。"""
    best, best_err = None, None
    for c in cands:
        straight = haversine_km(anchor["lng"], anchor["lat"], c["lng"], c["lat"])
        err = abs(straight - mileage_km * 0.8)  # 直线约等于里程的 0.75~0.85
        if best_err is None or err < best_err:
            best, best_err = c, err
    if best is None or best_err > mileage_km * 0.5:
        return None
    return best


def run_geocode(routes: int, only_matched: bool, fallback_city: str = "南京", refresh: bool = False,
                max_dist_km: float = 800.0) -> None:
    key = load_amap_key()
    if not key:
        raise SystemExit("没在 backend/data/enroute.db 的 config_kv 里找到 amap ws_key")
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    ensure_geo_tables(conn)
    ensure_schema(conn)
    overrides = {}
    for r in conn.execute("SELECT * FROM geo_overrides"):
        overrides[(r["order_id"], r["side"])] = r
    blocked_ids = {r[0] for r in conn.execute("SELECT id FROM orders WHERE blocked=1")}
    if refresh:
        # 连历史「ok」一起清——选点策略修过后，缓存里的错误结果不会自愈
        n = conn.execute("DELETE FROM geocache").rowcount
        conn.commit()
        print(f"清掉 {n} 条 POI 缓存（含历史命中），将按当前策略全量重查")
    client = AmapClient(key)

    rows = [
        dict(r)
        for r in conn.execute("SELECT * FROM orders ORDER BY depart_start")
        # 用户手动屏蔽的单与时间窗外的解析坏值（如 2027）不进地图
        if TIME_MIN <= (r["depart_start"] or "")[:10] <= TIME_MAX and r["id"] not in blocked_ids
    ]
    # 去重：同一单可能出现在多个来源（指纹含来源不同），按内容合并
    seen: dict[tuple, dict] = {}
    for r in rows:
        k = (r["platform"], r["depart_start"], r["origin"], r["dest"], r["price_yuan"])
        if k in seen:
            seen[k]["sources"] = seen[k].get("sources", [r["source"]]) + [r["source"]]
            continue
        r["sources"] = [r["source"]]
        seen[k] = r
    orders = list(seen.values())
    print(f"库内 {len(rows)} 行，去重后 {len(orders)} 单")

    # 收集需要地理编码的地点
    need: dict[str, tuple[str, str]] = {}  # 原始文本 → (district, 位置)
    pair_city: dict[str, str] = {}         # 文本 → 对侧地点推出的城市提示
    for o in orders:
        ot = o["origin_full"] or o["origin"] or ""
        dt = o["dest_full"] or o["dest"] or ""
        od, dd = extract_district(ot), extract_district(dt)
        for side, text, other_d in (("origin", ot, dd), ("dest", dt, od)):
            if not text or text.strip() in JUNK_TEXTS:
                continue
            need.setdefault(text, (extract_district(text), side))
            # 自己没写区县、同单对侧写了 → 对侧城市作兜底提示（弱提示，仍并全国候选；
            # 跨城单不会被它锁死——评分和全国候选才是主裁决）
            if not extract_district(text) and other_d and other_d in DISTRICT_CITY:
                pair_city.setdefault(text, DISTRICT_CITY[other_d])
    print(f"待地理编码地点（唯一）：{len(need)}")

    geo: dict[str, dict | None] = {}
    done = 0
    for text, (district, _side) in need.items():
        hit = geocode_place(client, conn, text, district, pair_city.get(text) or fallback_city, max_dist_km)
        if hit and approx_dist_km(hit["lng"], hit["lat"]) > max_dist_km:
            print(f"  ! 丢弃超远误匹配({approx_dist_km(hit['lng'], hit['lat']):.0f}km): {text[:24]} -> {hit['poi_name']}")
            log_geocode(conn, text, "", "", "far", hit, [], note="距运营中心超远")
            hit = None
        geo[text] = hit
        done += 1
        if done % 20 == 0:
            print(f"  … {done}/{len(need)}")
    hits = sum(1 for v in geo.values() if v)
    print(f"地理编码命中 {hits}/{len(need)}")

    # 交通枢纽：订单覆盖到的城市都采一遍（缓存），供前端按半径屏蔽
    cities = {fallback_city}
    for o in orders:
        for side in ("origin", "dest"):
            d = extract_district(o[f"{side}_full"] or o[side] or "")
            if d and d in DISTRICT_CITY:
                cities.add(DISTRICT_CITY[d])
    hubs = fetch_hubs(client, conn, cities)
    print(f"交通枢纽 {len(hubs)} 个（城市：{'、'.join(sorted(cities))}）")

    # 里程环校验：有「订单里程」的单，直线距离应与里程相符；不符或单边缺失 → 用候选×里程重新消歧
    ring_fixed = ring_dropped = 0
    for o in orders:
        mile = o["order_mileage_km"]
        if not mile or mile < 3:
            continue
        ot = o["origin_full"] or o["origin"] or ""
        dt = o["dest_full"] or o["dest"] or ""
        po, pd = geo.get(ot), geo.get(dt)
        if not ot or not dt:
            continue
        od_district = extract_district(ot)
        dd_district = extract_district(dt)
        straight = haversine_km(po["lng"], po["lat"], pd["lng"], pd["lat"]) if (po and pd) else None
        ok = straight is not None and 0.3 <= straight / mile <= 1.1
        if ok:
            continue
        # 重新消歧：两侧都重新搜候选（不信任旧结果），城市限定 + 全国合并，
        # 名称相似度过低的候选先剔除（不能拿两个都错的点凑出一个「恰好符合里程」的对）
        if ot.strip() in JUNK_TEXTS or dt.strip() in JUNK_TEXTS:
            continue

        def ring_cands(text: str, district_hint: str) -> list[dict]:
            kw = clean_place_text(text)
            city = DISTRICT_CITY.get(district_hint, "") or fallback_city
            cands = _dedupe_cands(
                geocode_candidates(client, kw, city) + geocode_candidates(client, kw, "")
            )
            trusted = [c for c in cands if score_candidate(kw, c, district_hint) >= 0.35]
            return trusted or cands

        oc = ring_cands(ot, od_district)
        dc = ring_cands(dt, dd_district)
        best_pair, best_err = None, None
        for a in oc or ([po] if po else []):
            for b in dc or ([pd] if pd else []):
                d = haversine_km(a["lng"], a["lat"], b["lng"], b["lat"])
                err = abs(d - mile * 0.8)
                if best_err is None or err < best_err:
                    best_pair, best_err = (a, b), err
        good = best_pair and best_err <= mile * 0.5
        if good:
            po, pd = best_pair
            ring_fixed += 1
            print(f"  ≈ 里程消歧 {mile:.0f}km: {ot[:16]} -> {po['poi_name'][:14]} / {dt[:14]} -> {pd['poi_name'][:14]}")
            log_ring(conn, ot, "ring_fixed", f"里程{mile:.0f}km，按里程环改选 {po['poi_name']}")
            log_ring(conn, dt, "ring_fixed", f"里程{mile:.0f}km，按里程环改选 {pd['poi_name']}")
        else:
            ring_dropped += 1
            po = pd = None
            log_ring(conn, ot, "ring_dropped", f"里程{mile:.0f}km，找不到与里程相符的候选对，该单坐标弃用")
            log_ring(conn, dt, "ring_dropped", f"里程{mile:.0f}km，找不到与里程相符的候选对，该单坐标弃用")
        geo[ot], geo[dt] = po, pd

    # 组装订单（应用手动重定位覆写）
    out_orders = []
    for o in orders:
        po = geo.get(o["origin_full"] or o["origin"] or "")
        pd = geo.get(o["dest_full"] or o["dest"] or "")
        for side, val in (("pickup", po), ("dropoff", pd)):
            ov = overrides.get((o["id"], side))
            if ov is not None and val is not None:
                val = {"lng": ov["lng"], "lat": ov["lat"], "poi_name": ov["poi_name"]}
                if side == "pickup":
                    po = val
                else:
                    pd = val
        if only_matched and not (po and pd):
            continue
        out_orders.append({
            "id": o["id"],
            "platform": o["platform"],
            "sources": o["sources"],
            "depart_start": o["depart_start"],
            "depart_end": o["depart_end"],
            "captured_at": o["first_seen"],   # 采集时间（首次见到该单）
            "origin": o["origin_full"] or o["origin"],
            "dest": o["dest_full"] or o["dest"],
            "origin_district": extract_district(o["origin_full"] or o["origin"] or ""),
            "dest_district": extract_district(o["dest_full"] or o["dest"] or ""),
            "price_yuan": o["price_yuan"],
            "price2_yuan": o["price2_yuan"],
            "bonus_yuan": o["bonus_yuan"],
            "seat": o["seat"],
            "match_pct": o["match_pct"],
            "order_mileage_km": o["order_mileage_km"],
            "pickup": po, "dropoff": pd,
            "route": None,
        })

    # 路线规划：双边坐标齐全的单，按（顺路度、价格）取前 N
    ok_orders = [o for o in out_orders if o["pickup"] and o["dropoff"]]
    ok_orders.sort(key=lambda o: (-(o["match_pct"] or -1), -(o["price_yuan"] or 0)))
    targets = ok_orders if routes < 0 else ok_orders[: max(0, routes)]
    routed = 0
    for o in targets:
        pts = fetch_route(client, conn, o["pickup"], o["dropoff"])
        if pts:
            o["route"] = pts
            routed += 1
    print(f"路线规划 {routed}/{len(targets)}（缓存命中不计）")
    print(f"里程环：修正 {ring_fixed}，丢弃 {ring_dropped}")

    OUTPUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_JSON.write_text(
        json.dumps(
            {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "hubs": hubs, "orders": out_orders},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"已写出 {OUTPUT_JSON}（{len(out_orders)} 单，含路线 {routed}）")
    miss = [(t, d) for t, (d, _s) in need.items() if not geo.get(t)]
    if miss:
        print("未命中的地点（前 10）：")
        for t, d in miss[:10]:
            print(f"  [{d}] {t}")
