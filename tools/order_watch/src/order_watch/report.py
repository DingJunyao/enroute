"""分析与报告：把抓到的订单数据变成 HTML 报告（ECharts 内嵌，离线可看）。

分析维度（对应用户的原始问题「订单以什么时间、路线居多」）：
- 出发时间分布（按小时 × 平台）
- 发布提前量（首次见到 → 出发）
- 区县级起终点（OD）Top 对
- 价格分布、元/公里、座位类型
- 顺路度分布（仅显示百分比的平台）
- 数据质量（详情补全率、缺失字段）
"""

import json
import re
import sqlite3
import time
import urllib.request
from datetime import datetime
from pathlib import Path

from .cli import DATA_DIR
from .store import Store, ensure_schema

DB_PATH = DATA_DIR / "order_watch.db"

# 合理时间窗：早于采集开始或晚于 3 周的都是解析坏值
TIME_MIN, TIME_MAX = "2026-12-13", "2027-01-03"

# 区县解析：三级策略——① 已知区县白名单（采集覆盖的都市圈） substring 匹配；
# ② OCR 纠错；③ 通用「X区/X县」正则 + 停用词兜底；④ 市级。
# 白名单精度远高于裸正则（裸正则会把「校区/街区/社区」当区名）。
KNOWN_DISTRICTS = [
    # 南京
    "江宁区", "溧水区", "浦口区", "栖霞区", "玄武区", "秦淮区", "鼓楼区", "建邺区",
    "雨花台区", "六合区", "高淳区", "江北新区",
    # 马鞍山
    "花山区", "雨山区", "博望区", "当涂县", "含山县", "和县",
    # 滁州
    "全椒县", "来安县", "天长市", "定远县", "凤阳县", "南谯区", "琅琊区",
    # 芜湖
    "镜湖区", "鸠江区", "弋江区", "湾沚区", "繁昌区", "南陵县", "无为市",
    # 常州 / 镇江
    "金坛区", "溧阳市", "武进区", "新北区", "天宁区", "钟楼区",
    "丹徒区", "润州区", "京口区", "丹阳市", "扬中市", "句容市",
    # 合肥 / 宣城 / 扬州 / 泰州 / 无锡 / 苏州
    "包河区", "蜀山区", "庐阳区", "瑶海区", "长丰县", "肥东县", "肥西县",
    "宣州区", "郎溪县", "广德市", "泾县",
    "邗江区", "广陵区", "江都区", "仪征市",
    "海陵区", "姜堰区", "高港区", "兴化市",
    "宜兴市", "江阴市", "梁溪区", "滨湖区", "新吴区",
    "昆山市", "常熟市", "太仓市", "吴江区", "吴中区",
]
# OCR 常见误读 → 正确区名
OCR_FIX = {"漂水区": "溧水区", "檬水区": "溧水区", "雨花台区": "雨花台区", "楼霞区": "栖霞区"}
DISTRICT_RE = re.compile(r"[\u4e00-\u9fff]{1,6}?(?:区|县)")
CITY_RE = re.compile(r"[\u4e00-\u9fff]{1,6}?市")
# 裸正则兜底时要排除的「伪区名」后缀
FAKE_DISTRICT_RE = re.compile(r"(社区|校区|街区|景区|园区|宿舍|风景区|工业区|商业区|新区直管|超市|小区|开发区)")


def extract_district(text: str) -> str:
    """从起终点串里提取区/县名；提取不到返回空串（报告里归「未知」）。"""
    if not text:
        return ""
    for k in KNOWN_DISTRICTS:
        if k in text:
            return OCR_FIX.get(k, k)
    m = DISTRICT_RE.search(text)
    if m and len(m.group(0)) >= 2 and not FAKE_DISTRICT_RE.search(m.group(0)):
        return OCR_FIX.get(m.group(0), m.group(0))
    # 市级：至少 3 字（「城市职业学院」的「城市」不算），后面紧跟「场」的也排除
    # （「天环冷冻批发市场」会读出「批发市」）
    for m in CITY_RE.finditer(text):
        if len(m.group(0)) < 3:
            continue
        if text[m.end():m.end() + 1] == "场":
            continue
        return m.group(0)
    return ""


def load_rows() -> list[dict]:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    ensure_schema(conn)
    rows = []
    # 主统计只取「采集会话」的订单：monitor 会话（params 带 interval）绕过了
    # 顺路度门槛，属于动态数据，只进报告的「订单动态」章节。
    for r in conn.execute(
        "SELECT o.* FROM orders o JOIN sessions se ON se.id = o.session_id "
        "WHERE se.params_json NOT LIKE '%\"interval\"%' AND o.blocked=0 ORDER BY o.depart_start"
    ):
        d = dict(r)
        if not (TIME_MIN <= (d["depart_start"] or "")[:10] <= TIME_MAX):
            continue  # 解析坏值（如 2027）
        d["origin_district"] = extract_district(d["origin_full"] or d["origin"])
        d["dest_district"] = extract_district(d["dest_full"] or d["dest"])
        try:
            d["depart_hour"] = int(d["depart_start"][11:13])
        except (ValueError, IndexError):
            d["depart_hour"] = -1
        try:
            dep = datetime.strptime(d["depart_start"], "%Y-%m-%d %H:%M")
            seen = datetime.strptime(d["first_seen"], "%Y-%m-%d %H:%M:%S")
            d["advance_min"] = int((dep - seen).total_seconds() // 60)
        except (ValueError, TypeError):
            d["advance_min"] = None
        if d["order_mileage_km"] and d["order_mileage_km"] >= 5 and d["price_yuan"]:
            d["yuan_per_km"] = round(d["price_yuan"] / d["order_mileage_km"], 2)
        else:
            d["yuan_per_km"] = None
        rows.append(d)
    return rows


def _echarts_js() -> str:
    """取 ECharts 库（首次从镜像下载缓存到 data/，之后离线内嵌）。"""
    cached = DATA_DIR / "echarts.min.js"
    if cached.exists() and cached.stat().st_size > 100_000:
        return cached.read_text(errors="ignore")
    urls = (
        "https://registry.npmmirror.com/echarts/5.5.1/files/dist/echarts.min.js",
        "https://cdn.jsdelivr.net/npm/echarts@5.5.1/dist/echarts.min.js",
    )
    for url in urls:
        try:
            data = urllib.request.urlopen(url, timeout=30).read()
            if len(data) > 100_000:
                cached.write_bytes(data)
                return data.decode(errors="ignore")
        except Exception:
            continue
    return ""


PLATFORM_NAMES = {"hellobike": "哈啰", "dida": "嘀嗒", "didi": "滴滴", "amap": "高德"}
SOURCE_NAMES = {
    "tongcheng": "同城", "kuacheng": "跨城", "trip": "行程",
    "shinei": "市内", "route": "常用路线",
}


def build_dynamics_stats() -> dict | None:
    """订单动态（monitor 会话）：每轮在场/新增/消失、生存时长、消失时剩余时间、改价。"""
    from .dynamics import build_dynamics
    from .store import Store, ensure_schema

    dyn = build_dynamics(Store(DB_PATH))
    if not dyn or not dyn.get("groups"):
        return None
    lifespans = sorted(dyn["lifespans"])
    remainings = sorted(dyn["remainings"])
    # 生存时长分桶（分钟）
    life_buckets = ["<5分", "5-15分", "15-30分", "30-60分", "1-2小时", "2小时+"]
    life_counts = [0] * len(life_buckets)
    for v in lifespans:
        i = 0 if v < 5 else 1 if v < 15 else 2 if v < 30 else 3 if v < 60 else 4 if v < 120 else 5
        life_counts[i] += 1
    # 消失时剩余时间分桶
    rem_buckets = ["出发后", "0-30分", "30-60分", "1-2小时", "2小时+"]
    rem_counts = [0] * len(rem_buckets)
    for v in remainings:
        i = 0 if v < 0 else 1 if v < 30 else 2 if v < 60 else 3 if v < 120 else 4
        rem_counts[i] += 1
    return {
        "groups": dyn["groups"],
        "orders_tracked": dyn["orders_tracked"],
        "life": {"buckets": life_buckets, "counts": life_counts},
        "remaining": {"buckets": rem_buckets, "counts": rem_counts},
        "price_changes": dyn["price_changes"],
    }


def build_stats(rows: list[dict]) -> dict:
    platforms = sorted({r["platform"] for r in rows})
    # 1. 平台 × 来源单量
    src_labels, by_src = [], {}
    for r in rows:
        key = f"{PLATFORM_NAMES.get(r['platform'], r['platform'])}·{SOURCE_NAMES.get(r['source'], r['source'])}"
        by_src[key] = by_src.get(key, 0) + 1
    src_pairs = sorted(by_src.items(), key=lambda kv: -kv[1])
    # 2. 出发小时分布 × 平台
    hours = list(range(24))
    hour_series = []
    for p in platforms:
        counts = [0] * 24
        for r in rows:
            if r["platform"] == p and r["depart_hour"] >= 0:
                counts[r["depart_hour"]] += 1
        hour_series.append({"name": PLATFORM_NAMES.get(p, p), "data": counts})
    # 3. 区县级 OD Top 对
    od = {}
    for r in rows:
        o, d = r["origin_district"], r["dest_district"]
        if not o and not d:
            continue
        key = f"{o or '未知'} → {d or '未知'}"
        od[key] = od.get(key, 0) + 1
    od_top = sorted(od.items(), key=lambda kv: -kv[1])[:20]
    # 3b. 各平台起点区县 Top
    od_by_platform = {}
    for p in platforms:
        c = {}
        for r in rows:
            if r["platform"] == p and r["origin_district"]:
                c[r["origin_district"]] = c.get(r["origin_district"], 0) + 1
        od_by_platform[PLATFORM_NAMES.get(p, p)] = sorted(c.items(), key=lambda kv: -kv[1])[:8]
    # 4. 价格（分平台箱线图需要原始值）
    price_box = []
    for p in platforms:
        vals = [r["price_yuan"] for r in rows if r["platform"] == p and r["price_yuan"]]
        if vals:
            vals.sort()
            n = len(vals)
            q = lambda k: vals[min(n - 1, int(k * n))]
            price_box.append({
                "name": PLATFORM_NAMES.get(p, p),
                "min": vals[0], "q1": q(0.25), "median": q(0.5), "q3": q(0.75), "max": vals[-1],
                "n": n,
            })
    # 5. 元/公里散点（有里程的单）
    ypk = [
        {"platform": PLATFORM_NAMES.get(r["platform"], r["platform"]),
         "km": r["order_mileage_km"], "yuan": r["price_yuan"], "ypk": r["yuan_per_km"]}
        for r in rows if r.get("yuan_per_km")
    ]
    # 6. 提前量分桶
    buckets = ["<0（临近出发）", "0-30分", "30-60分", "1-2小时", "2-4小时", "4-8小时", "8小时+"]
    adv_counts = [0] * len(buckets)
    for r in rows:
        a = r.get("advance_min")
        if a is None:
            continue
        idx = 0 if a < 0 else 1 if a < 30 else 2 if a < 60 else 3 if a < 120 else 4 if a < 240 else 5 if a < 480 else 6
        adv_counts[idx] += 1
    # 7. 座位占比 × 平台
    seat_series = []
    for p in platforms:
        c = {"独享": 0, "拼座": 0, "可独可拼": 0, "未知": 0}
        for r in rows:
            if r["platform"] == p:
                c[r["seat"] or "未知"] = c.get(r["seat"] or "未知", 0) + 1
        seat_series.append({"name": PLATFORM_NAMES.get(p, p), "data": [c.get(k, 0) for k in ("独享", "拼座", "可独可拼", "未知")]})
    # 8. 顺路度分布
    match_vals = sorted(r["match_pct"] for r in rows if r["match_pct"] is not None)
    match_hist = {}
    for v in match_vals:
        match_hist[v] = match_hist.get(v, 0) + 1
    # 9. 数据质量
    total = len(rows)
    ok_detail = sum(1 for r in rows if r["detail_state"] == "ok")
    missing = {"price": 0, "origin": 0, "dest": 0}
    for r in rows:
        if not r["price_yuan"]:
            missing["price"] += 1
        if not (r["origin"] or r["origin_full"]):
            missing["origin"] += 1
        if not (r["dest"] or r["dest_full"]):
            missing["dest"] += 1
    quality = {"total": total, "ok_detail": ok_detail, "missing": missing,
               "district_known": sum(1 for r in rows if r["origin_district"] and r["dest_district"])}
    return {
        "dynamics": build_dynamics_stats(),
        "platforms": [PLATFORM_NAMES.get(p, p) for p in platforms],
        "src_pairs": src_pairs,
        "hours": hours, "hour_series": hour_series,
        "od_top": od_top, "od_by_platform": od_by_platform,
        "price_box": price_box, "ypk": ypk,
        "advance": {"buckets": buckets, "counts": adv_counts},
        "seat_series": seat_series, "seat_cats": ["独享", "拼座", "可独可拼", "未知"],
        "match_hist": sorted(match_hist.items()),
        "quality": quality,
        "generated_at": time.strftime("%Y-%m-%d %H:%M"),
    }


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>顺风车订单采集报告</title>
<style>
  body { font-family: -apple-system, "PingFang SC", sans-serif; margin: 0; background: #f5f6f8; color: #222; }
  header { background: #1f2d3d; color: #fff; padding: 20px 28px; }
  header h1 { margin: 0 0 6px; font-size: 20px; }
  header .sub { color: #9fb3c8; font-size: 13px; }
  main { max-width: 1100px; margin: 0 auto; padding: 18px; }
  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
  .card { background: #fff; border-radius: 10px; padding: 14px 16px; box-shadow: 0 1px 3px rgba(0,0,0,.08); }
  .card h2 { font-size: 15px; margin: 2px 0 4px; }
  .card .note { color: #888; font-size: 12px; margin-bottom: 6px; }
  .chart { width: 100%; height: 320px; }
  .chart.tall { height: 420px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { padding: 6px 8px; border-bottom: 1px solid #eee; text-align: left; }
  th { color: #666; font-weight: 500; }
  td.num { text-align: right; font-variant-numeric: tabular-nums; }
  .full { grid-column: 1 / -1; }
  .badges span { display: inline-block; background: #eef2f7; border-radius: 6px; padding: 3px 10px; margin: 2px 6px 2px 0; font-size: 13px; }
</style>
</head>
<body>
<header>
  <h1>顺风车订单采集报告</h1>
  <div class="sub">生成时间 {generated_at} · 数据源 tools/order_watch/data/order_watch.db · 时间窗 {time_min} ~ {time_max}</div>
</header>
<main>
  <div class="card full">
    <h2>总览</h2>
    <div class="badges" id="overview"></div>
    <div class="note">单量受采集轮数影响（不同平台采集轮数不同），跨平台数量不能直接比较；看结构和分布更有意义。</div>
  </div>
  <div class="grid">
    <div class="card"><h2>平台 × 来源 单量</h2><div class="chart" id="c_src"></div></div>
    <div class="card"><h2>出发时间分布（按小时）</h2><div class="note" id="hour_note"></div><div class="chart" id="c_hour"></div></div>
    <div class="card"><h2>价格分布（元，按平台）</h2><div class="chart" id="c_price"></div></div>
    <div class="card"><h2>元 / 公里（有里程数据的单）</h2><div class="chart" id="c_ypk"></div></div>
    <div class="card"><h2>发布提前量（首次见到 → 出发）</h2><div class="chart" id="c_adv"></div></div>
    <div class="card"><h2>座位类型占比</h2><div class="chart" id="c_seat"></div></div>
    <div class="card full"><h2>起终点 Top 路线（区县级）</h2><div class="note">从起终点文本解析区/县；截断或无区名前缀的归「未知」。更细的路线聚合需要地理编码（二期）。</div><div id="od_table"></div></div>
    <div class="card"><h2>各平台起点区县 Top</h2><div id="od_platform"></div></div>
    <div class="card"><h2>顺路度分布（显示百分比的单）</h2><div class="chart" id="c_match"></div></div>
    <div class="card full" id="dyn-card" style="display:none;">
      <h2>订单动态（连续监控）</h2>
      <div class="note">来自 order-watch monitor 的轮次快照：每轮全列表扫描一次。消失分类按「消失时距出发的剩余时间」——司机侧无法区分被接走与被取消。</div>
      <div class="badges" id="dyn_badges"></div>
      <div class="chart" id="c_dyn"></div>
      <div class="grid">
        <div><h2 style="font-size:14px">观测生存时长</h2><div class="chart" id="c_life"></div></div>
        <div><h2 style="font-size:14px">消失时距出发的剩余时间</h2><div class="chart" id="c_rem"></div></div>
      </div>
      <h2 style="font-size:14px">改价单（同单不同报价）</h2>
      <div id="pc_table"></div>
    </div>
    <div class="card full"><h2>数据质量</h2><div class="badges" id="quality"></div></div>
  </div>
</main>
<script>{echarts_js}</script>
<script>
const S = {stats_json};
const C = {
  grid: { left: 40, right: 20, top: 30, bottom: 30 },
  axis: { axisLine: { lineStyle: { color: '#ccc' } }, axisLabel: { color: '#555' } }
};

// 总览
const ov = document.getElementById('overview');
const byP = {};
S.src_pairs.forEach(([k, v]) => { const p = k.split('·')[0]; byP[p] = (byP[p] || 0) + v; });
ov.innerHTML = `共 <b>${S.quality.total}</b> 单 · 详情已补 <b>${S.quality.ok_detail}</b> · ` +
  Object.entries(byP).map(([p, n]) => `${p} <b>${n}</b>`).join(' · ');

// 平台×来源
echarts.init(document.getElementById('c_src')).setOption({
  grid: { left: 110, right: 40, top: 20, bottom: 30 }, xAxis: { type: 'value', ...C.axis },
  yAxis: { type: 'category', data: S.src_pairs.map(p => p[0]), ...C.axis, inverse: true },
  series: [{ type: 'bar', data: S.src_pairs.map(p => p[1]), label: { show: true, position: 'right' } }]
});

// 出发小时
echarts.init(document.getElementById('c_hour')).setOption({
  grid: C.grid, legend: { top: 0 },
  xAxis: { type: 'category', data: S.hours.map(h => h + '点'), ...C.axis },
  yAxis: { type: 'value', ...C.axis },
  series: S.hour_series.map(s => ({ name: s.name, type: 'bar', data: s.data, stack: 'x' }))
});
const peak = S.hour_series.map(s => ({ n: s.name, h: s.data.indexOf(Math.max(...s.data)), v: Math.max(...s.data) }));
document.getElementById('hour_note').textContent = '峰值：' + peak.map(p => `${p.n} ${p.h}点（${p.v}单）`).join('，');

// 价格箱线
echarts.init(document.getElementById('c_price')).setOption({
  grid: C.grid,
  yAxis: { type: 'category', data: S.price_box.map(b => b.name + `（${b.n}单）`), ...C.axis },
  xAxis: { type: 'value', name: '元', ...C.axis },
  series: [{ type: 'boxplot',
    data: S.price_box.map(b => [b.min, b.q1, b.median, b.q3, b.max]) }]
});

// 元/km
const ypkByP = {};
S.ypk.forEach(r => { (ypkByP[r.platform] = ypkByP[r.platform] || []).push([r.km, r.ypk]); });
echarts.init(document.getElementById('c_ypk')).setOption({
  grid: C.grid, legend: { top: 0 },
  tooltip: { trigger: 'item', formatter: p => `${p.seriesName}<br>里程 ${p.value[0]}km → ${p.data[2]}元，${p.value[1]}元/km` },
  xAxis: { type: 'value', name: '订单里程 km', ...C.axis },
  yAxis: { type: 'value', name: '元/km', ...C.axis },
  series: Object.entries(ypkByP).map(([name, pts]) => ({
    name, type: 'scatter', data: pts.map(p => [p[0], p[1], (p[0] * p[1]).toFixed(1)]),
    symbolSize: 9, label: { show: true, formatter: p => p.data[2] + '元', position: 'top', fontSize: 10 }
  }))
});

// 提前量
echarts.init(document.getElementById('c_adv')).setOption({
  grid: C.grid,
  xAxis: { type: 'category', data: S.advance.buckets, ...C.axis, axisLabel: { rotate: 20, color: '#555' } },
  yAxis: { type: 'value', ...C.axis },
  series: [{ type: 'bar', data: S.advance.counts, label: { show: true, position: 'top' } }]
});

// 座位
echarts.init(document.getElementById('c_seat')).setOption({
  grid: C.grid, legend: { top: 0 },
  xAxis: { type: 'category', data: S.seat_series.map(s => s.name), ...C.axis },
  yAxis: { type: 'value', ...C.axis },
  series: S.seat_cats.map((cat, i) => ({
    name: cat, type: 'bar', stack: 's',
    data: S.seat_series.map(s => s.data[i])
  }))
});

// OD 表
let odHtml = '<table><tr><th>起点区县 → 终点区县</th><th>单数</th></tr>';
S.od_top.forEach(([k, v]) => { odHtml += `<tr><td>${k}</td><td class="num">${v}</td></tr>`; });
odHtml += '</table>';
document.getElementById('od_table').innerHTML = odHtml;

let odpHtml = '<table><tr><th>平台</th><th>起点区县 Top</th></tr>';
Object.entries(S.od_by_platform).forEach(([p, items]) => {
  odpHtml += `<tr><td>${p}</td><td>${items.map(i => `${i[0]} ${i[1]}`).join('、')}</td></tr>`;
});
odpHtml += '</table>';
document.getElementById('od_platform').innerHTML = odpHtml;

// 顺路度
echarts.init(document.getElementById('c_match')).setOption({
  grid: C.grid,
  xAxis: { type: 'category', data: S.match_hist.map(m => m[0] + '%'), ...C.axis },
  yAxis: { type: 'value', ...C.axis },
  series: [{ type: 'bar', data: S.match_hist.map(m => m[1]), label: { show: true, position: 'top' } }]
});

// 订单动态
const D = S.dynamics;
if (D && D.groups && D.groups.length) {
  document.getElementById('dyn-card').style.display = '';
  document.getElementById('dyn_badges').innerHTML =
    `监控会话 <b>${D.groups.length}</b> · 追踪订单 <b>${D.orders_tracked}</b> · 生存时长中位数 ${medianOf(D.lifespans)} 分 · 改价单 ${D.price_changes.length}`;
  const labels = [], present = [], fresh = [], gone = [];
  D.groups.forEach(g => g.seqs_num.forEach((num, i) => {
    labels.push(`${g.label.replace(/（.*）/, '')} 第${num}轮`);
    present.push(g.present[i]); fresh.push(g.new[i]); gone.push(g.gone[i]);
  }));
  echarts.init(document.getElementById('c_dyn')).setOption({
    grid: { left: 40, right: 20, top: 30, bottom: 70 }, legend: { top: 0 },
    tooltip: { trigger: 'axis' },
    xAxis: { type: 'category', data: labels, axisLabel: { rotate: 30, color: '#555', fontSize: 10 } },
    yAxis: { type: 'value' },
    series: [
      { name: '在场', type: 'bar', data: present },
      { name: '新增', type: 'bar', data: fresh },
      { name: '消失', type: 'bar', data: gone }
    ]
  });
  echarts.init(document.getElementById('c_life')).setOption({
    grid: { left: 40, right: 20, top: 20, bottom: 30 },
    xAxis: { type: 'category', data: D.life.buckets, axisLabel: { rotate: 20, color: '#555' } },
    yAxis: { type: 'value' },
    series: [{ type: 'bar', data: D.life.counts, label: { show: true, position: 'top' } }]
  });
  echarts.init(document.getElementById('c_rem')).setOption({
    grid: { left: 40, right: 20, top: 20, bottom: 30 },
    xAxis: { type: 'category', data: D.remaining.buckets, axisLabel: { rotate: 20, color: '#555' } },
    yAxis: { type: 'value' },
    series: [{ type: 'bar', data: D.remaining.counts, label: { show: true, position: 'top' } }]
  });
  let pcHtml = D.price_changes.length
    ? '<table><tr><th>单</th><th>价格序列（元）</th></tr>'
    : '<div class="note">监控期间未观察到改价。</div>';
  if (D.price_changes.length) {
    D.price_changes.forEach(pc => { pcHtml += `<tr><td>${pc.label}</td><td class="num">${pc.prices.join(' → ')}</td></tr>`; });
    pcHtml += '</table>';
  }
  document.getElementById('pc_table').innerHTML = pcHtml;
}
function medianOf(arr) { if (!arr || !arr.length) return '-'; const s = [...arr].sort((a,b)=>a-b); return Math.round(s[Math.floor(s.length/2)]); }

// 质量
const q = S.quality;
document.getElementById('quality').innerHTML =
  `<span>总数 ${q.total}</span><span>详情已补 ${q.ok_detail}（${Math.round(100*q.ok_detail/q.total)}%）</span>` +
  `<span>缺价格 ${q.missing.price}</span><span>缺起点 ${q.missing.origin}</span><span>缺终点 ${q.missing.dest}</span>` +
  `<span>起终点区县齐全 ${q.district_known}（${Math.round(100*q.district_known/q.total)}%）</span>`;

// 自动更新：每 30s 探一次文件 Last-Modified，变了就重载（file:// 下 fetch 不可用，静默跳过——
// 生成侧在 harvest/geocode/monitor 结束时自动重生成文件，开着的页面会自己变）
let _lastM = null;
setInterval(async () => {
  try {
    const r = await fetch(location.href, { method: 'HEAD', cache: 'no-store' });
    const m = r.headers.get('last-modified');
    if (m && _lastM && m !== _lastM) location.replace(location.pathname + '?autoupd=' + Date.now());
    if (m) _lastM = m;
  } catch (e) {}
}, 30000);
</script>
</body>
</html>
"""


def generate_report(out_path: Path | None = None) -> Path:
    rows = load_rows()
    stats = build_stats(rows)
    stats["time_min"], stats["time_max"] = TIME_MIN, TIME_MAX
    js = _echarts_js()
    html = HTML_TEMPLATE.replace("{echarts_js}", js)
    html = html.replace("{stats_json}", json.dumps(stats, ensure_ascii=False))
    html = html.replace("{generated_at}", stats["generated_at"])
    html = html.replace("{time_min}", TIME_MIN).replace("{time_max}", TIME_MAX)
    out = out_path or (DATA_DIR / "report.html")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return out


def print_summary(rows: list[dict]) -> None:
    stats = build_stats(rows)
    print(f"== 数据摘要（{stats['quality']['total']} 单）==")
    print("平台×来源：")
    for k, v in stats["src_pairs"]:
        print(f"  {k:<14} {v}")
    print("起点区县 Top：")
    for p, items in stats["od_by_platform"].items():
        print(f"  {p}: " + "、".join(f"{k}{v}" for k, v in items))
    print("OD Top5：")
    for k, v in stats["od_top"][:5]:
        print(f"  {k}  {v}")
    print("价格（中位数）：", {b["name"]: b["median"] for b in stats["price_box"]})
    print("数据质量：", stats["quality"])
