"""核对页：逐单摊开采集链路的每一步中间产物，供人工核对坏结果。

每单展示：列表卡/详情页截图证据（evidence/ 裁剪图）+ 卡上 OCR 原文 + 解析字段 +
采集时间 + 地理编码决策（选中 POI、全部候选与得分、里程环/超远/手动重定位标记）+
驾车路线摘要。动机：OCR 只剩区县级地名、高德硬凑到别的城市、价格被悬浮条遮挡……
这些坏结果只有对着原始证据才能核对。

输出 data/audit.html（默认图片走相对路径，双击即看；--inline 内嵌 base64，
供 EnRoute 后端经 blob 抽屉下发——iframe 里相对路径不可用）。
"""

import json
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from .cli import DATA_DIR
from .report import PLATFORM_NAMES, SOURCE_NAMES, TIME_MAX, TIME_MIN, extract_district

DB_PATH = DATA_DIR / "order_watch.db"
OUTPUT_HTML = DATA_DIR / "audit.html"


def _load_json(s: str, default):
    try:
        return json.loads(s) if s else default
    except (ValueError, TypeError):
        return default


def _load_lines(s: str) -> list[dict]:
    """frames.ocr_json 是整个 Observation 的 JSON，取其中 lines。"""
    d = _load_json(s, {})
    return [l for l in d.get("lines", []) if isinstance(l, dict)] if isinstance(d, dict) else []


def _frame_lines(frames: dict[int, dict], frame_id) -> list[dict]:
    """整屏帧的 OCR 行 [{t,x,y,w,h}]。"""
    f = frames.get(frame_id)
    if not f:
        return []
    return f["lines"]


def _norm_key(s: str) -> str:
    return re.sub(r"[\s·・•●○。.…]+", "", s or "")


def backfill_evidence(conn: sqlite3.Connection) -> int:
    """给没有 bbox 的旧订单补裁剪证据：用库内存的整屏 OCR 行离线重解析列表帧，
    按出发时刻+起点前缀对上订单后裁卡图（不需要设备，帧 PNG 还在就能补）。"""
    from . import textparse as tp
    from .appbase import card_bboxes
    from .cli import TEMPLATES
    from .evidence import save_crop
    from .observer import Observation, OcrLine, Shot

    frames = {
        r["id"]: dict(r)
        for r in conn.execute("SELECT id, image_path, ocr_json, width, height FROM frames")
    }
    # 按帧分组待补订单（一个帧解析一次）
    by_frame: dict[int, list[sqlite3.Row]] = {}
    for r in conn.execute(
        "SELECT id, platform, source, fingerprint, depart_start, origin, list_frame_id, list_bbox"
        " FROM orders WHERE list_crop='' AND list_frame_id IS NOT NULL"
    ):
        by_frame.setdefault(r["list_frame_id"], []).append(r)
    done = 0
    for fid, orders in by_frame.items():
        f = frames.get(fid)
        if not f or not f["ocr_json"]:
            continue
        tpl = TEMPLATES.get(orders[0]["platform"])
        if tpl is None:
            continue
        lines_raw = _load_lines(f["ocr_json"])
        if not lines_raw:
            continue
        lines = [OcrLine(text=l["t"], x=l["x"], y=l["y"], w=l["w"], h=l["h"], score=l.get("s", 1.0)) for l in lines_raw]
        ob = Observation(
            shot=Shot(path=Path(f["image_path"]), width=f["width"] or 1170, height=f["height"] or 2532, ts=0.0),
            lines=lines, platform=tpl.platform,
        )  # type: ignore[arg-type]
        ob.page = tpl.classify(ob)
        if ob.page not in tpl.list_pages:
            continue
        cards = tpl.parse_cards(ob, datetime.now(), orders[0]["source"])
        boxes = card_bboxes(cards, ob)
        for o in orders:
            # 指纹优先，退化为 时刻+起点前缀（解析器升级后同帧文本可能有微小出入）
            hit = next((
                c for c in cards
                if tp.fingerprint(o["platform"], o["source"], c.depart_start, c.origin, c.dest, c.price_yuan)
                == o["fingerprint"]
            ), None)
            if hit is None:
                dep = (o["depart_start"] or "")[11:16]
                key = _norm_key(o["origin"])[:6]
                hit = next((
                    c for c in cards
                    if c.depart_start[11:16] == dep and _norm_key(c.origin)[:6] == key and key
                ), None)
            if hit is None:
                continue
            bbox = boxes.get(id(hit.anchor))
            if not bbox:
                continue
            saved = save_crop(Path(f["image_path"]), bbox, f"evidence/o{o['id']}_list.jpg")
            if saved:
                conn.execute(
                    "UPDATE orders SET list_bbox=?, list_crop=? WHERE id=?",
                    (json.dumps(bbox), saved, o["id"]),
                )
                done += 1
    conn.commit()
    return done


def build_rows(conn: sqlite3.Connection) -> list[dict]:
    """组装核对行：orders × sessions × frames × geo_log × overrides × route_cache。"""
    ensure = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='geo_log'").fetchone()
    sessions = {
        r["id"]: dict(r)
        for r in conn.execute("SELECT id, app, modes, params_json, started_at FROM sessions")
    }
    frames: dict[int, dict] = {}
    for r in conn.execute("SELECT id, image_path, ocr_json FROM frames"):
        frames[r["id"]] = {"image_path": r["image_path"], "lines": _load_lines(r["ocr_json"])}
    geo_log = {
        r["raw_text"]: dict(r)
        for r in conn.execute("SELECT * FROM geo_log")
    } if ensure else {}
    overrides: dict[tuple[int, str], dict] = {}
    for r in conn.execute("SELECT * FROM geo_overrides"):
        overrides[(r["order_id"], r["side"])] = dict(r)
    route_meta: dict[str, dict] = {}
    for r in conn.execute("SELECT key, distance_m, duration_s FROM route_cache"):
        route_meta[r["key"]] = {"distance_m": r["distance_m"], "duration_s": r["duration_s"]}

    rows = []
    for o in conn.execute(
        "SELECT * FROM orders ORDER BY first_seen DESC, id DESC"
    ):
        o = dict(o)
        sess = sessions.get(o["session_id"], {})
        is_monitor = '"interval"' in (sess.get("params_json") or "")
        row = {
            "id": o["id"],
            "platform": o["platform"],
            "platform_name": PLATFORM_NAMES.get(o["platform"], o["platform"]),
            "source": o["source"],
            "source_name": SOURCE_NAMES.get(o["source"], o["source"]),
            "monitor": is_monitor,
            "session": f"#{o['session_id']} {sess.get('app', '')}",
            "depart_start": o["depart_start"],
            "depart_end": o["depart_end"],
            "captured_at": o["first_seen"],   # 采集时间（首次见到）
            "last_seen": o["last_seen"],
            "seen_count": o["seen_count"],
            "origin": o["origin_full"] or o["origin"],
            "dest": o["dest_full"] or o["dest"],
            "origin_district": extract_district(o["origin_full"] or o["origin"]),
            "dest_district": extract_district(o["dest_full"] or o["dest"]),
            "match_pct": o["match_pct"],
            "price_yuan": o["price_yuan"],
            "price2_label": o["price2_label"],
            "price2_yuan": o["price2_yuan"],
            "bonus_yuan": o["bonus_yuan"],
            "seat": o["seat"],
            "tags": _load_json(o["tags_json"], []),
            "order_mileage_km": o["order_mileage_km"],
            "pickup_dist_km": o["pickup_dist_km"],
            "pickup_eta_min": o["pickup_eta_min"],
            "passenger_tail": o["passenger_tail"],
            "detail_state": o["detail_state"],
            "blocked": bool(o["blocked"]),
            "list_crop": o["list_crop"],
            "detail_crop": o["detail_crop"],
            "list_frame": (frames.get(o["list_frame_id"]) or {}).get("image_path", ""),
            "detail_frame": (frames.get(o["detail_frame_id"]) or {}).get("image_path", ""),
            "list_ocr": [],
            "detail_ocr": [],
            "geo": {},
            "overrides": [],
            "route": None,
            "issues": [],
        }
        # 卡上 OCR 原文：按落库的 bbox 区域从整屏帧行里滤出（原始证据，防止解析环节丢字）
        bbox = _load_json(o["list_bbox"], [])
        if bbox and o["list_frame_id"] in frames:
            lines = [l for l in _frame_lines(frames, o["list_frame_id"]) if bbox[1] - 0.01 <= l["y"] < bbox[3]]
            row["list_ocr"] = [{"t": l["t"]} for l in lines[:30]]
        dbbox = _load_json(o["detail_bbox"], [])
        if dbbox and o["detail_frame_id"] in frames:
            lines = [l for l in _frame_lines(frames, o["detail_frame_id"]) if dbbox[1] <= l["y"] < dbbox[3]]
            row["detail_ocr"] = [{"t": l["t"]} for l in lines[:40]]
        # 地理编码决策（按原始地点文本查 geo_log）
        for side, text in (("origin", o["origin_full"] or o["origin"]), ("dest", o["dest_full"] or o["dest"])):
            if not text:
                continue
            g = geo_log.get(text)
            if g:
                row["geo"][side] = {
                    "text": text,
                    "status": g["status"],
                    "poi_name": g["poi_name"],
                    "district": g["district"],
                    "lng": g["lng"],
                    "lat": g["lat"],
                    "candidates": _load_json(g["candidates"], []),
                    "note": g["note"],
                }
        row["overrides"] = [
            {"side": s, "lng": v["lng"], "lat": v["lat"], "poi_name": v["poi_name"]}
            for (oid, s), v in overrides.items() if oid == o["id"]
        ]
        # 路线摘要（route_cache 按「起|终」坐标键查）
        # 坐标来源：覆写优先，其次 geo 决策
        def _pt(side: str, gkey: str):
            ov = next((v for (oid, s), v in overrides.items() if oid == o["id"] and s == side), None)
            if ov:
                return ov["lng"], ov["lat"]
            g = row["geo"].get(gkey)
            if g and g["status"] == "ok":
                return g["lng"], g["lat"]
            return None

        po, pd = _pt("pickup", "origin"), _pt("dropoff", "dest")
        if po and pd:
            key = f"{po[0]:.6f},{po[1]:.6f}|{pd[0]:.6f},{pd[1]:.6f}"
            row["route"] = route_meta.get(key)
        # 问题标记（核对页默认先看问题单）
        if not o["price_yuan"] and not o["price2_yuan"]:
            row["issues"].append("缺价格")
        if not row["origin"]:
            row["issues"].append("缺起点")
        if not row["dest"]:
            row["issues"].append("缺终点")
        for side, text in (("起点", row["origin"]), ("终点", row["dest"])):
            from .appbase import place_coarse
            if text and place_coarse(text):
                row["issues"].append(f"{side}是粗粒度地名")
        for side in ("origin", "dest"):
            g = row["geo"].get(side)
            if g and g["status"] in ("miss", "far", "ring_dropped"):
                row["issues"].append({"origin": "起点", "dest": "终点"}[side] + "地理编码失败")
        if row["overrides"]:
            row["issues"].append("手动重定位")
        if row["blocked"]:
            row["issues"].append("已屏蔽")
        # 时间窗外的解析坏值仍然展示（核对正是要看它），只打标记
        if not (TIME_MIN <= (o["depart_start"] or "")[:10] <= TIME_MAX):
            row["issues"].append("出发时间异常")
        rows.append(row)
    return rows


def build_audit_html(out_path: Path | None = None, inline: bool = False, backfill: bool = False) -> Path:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    from .geocode import ensure_geo_tables
    from .store import ensure_schema
    ensure_schema(conn)
    ensure_geo_tables(conn)   # route_cache / geo_log 等表在空库上也要能读
    if backfill:
        n = backfill_evidence(conn)
        print(f"（补裁旧订单证据 {n} 张）")
    rows = build_rows(conn)
    conn.close()

    if inline:
        for r in rows:
            for k in ("list_crop", "detail_crop"):
                if r[k]:
                    p = DATA_DIR / r[k]
                    if p.exists():
                        import base64
                        r[k] = f"data:image/jpeg;base64,{base64.b64encode(p.read_bytes()).decode()}"
    stats = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "total": len(rows),
        "issues": sum(1 for r in rows if r["issues"]),
        "time_min": TIME_MIN,
        "time_max": TIME_MAX,
    }
    html = HTML_TEMPLATE.replace("{stats_json}", json.dumps({"stats": stats, "rows": rows}, ensure_ascii=False))
    html = html.replace("{generated_at}", stats["generated_at"])
    out = out_path or OUTPUT_HTML
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return out


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>订单采集核对页</title>
<style>
  body { font-family: -apple-system, "PingFang SC", sans-serif; margin: 0; background: #f0f2f5; color: #222; }
  header { background: #1f2d3d; color: #fff; padding: 14px 24px; position: sticky; top: 0; z-index: 5; }
  header h1 { margin: 0 0 4px; font-size: 18px; }
  header .sub { color: #9fb3c8; font-size: 12px; }
  .toolbar { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; align-items: center; font-size: 13px; }
  .toolbar input, .toolbar select { background: #2a3b50; color: #eee; border: 1px solid #3d5270; border-radius: 6px; padding: 4px 8px; }
  .toolbar label { color: #c7d4e4; display: flex; align-items: center; gap: 4px; }
  .count { color: #9fb3c8; margin-left: auto; }
  main { max-width: 1180px; margin: 0 auto; padding: 14px; }
  .order { background: #fff; border-radius: 10px; margin-bottom: 14px; box-shadow: 0 1px 3px rgba(0,0,0,.08); overflow: hidden; }
  .order.blocked { opacity: .55; }
  .head { display: flex; flex-wrap: wrap; gap: 6px 14px; padding: 10px 16px; border-bottom: 1px solid #eee; font-size: 13px; align-items: baseline; }
  .head .plat { font-weight: 600; }
  .head .oid { color: #999; font-variant-numeric: tabular-nums; }
  .head .cap { color: #0a7d43; }
  .head .dep { color: #555; }
  .badge { display: inline-block; border-radius: 5px; padding: 1px 8px; font-size: 12px; margin-left: 4px; }
  .badge.warn { background: #fdf2e3; color: #b96a00; }
  .badge.bad { background: #fdeaea; color: #c0392b; }
  .badge.info { background: #e8f1fd; color: #1c64d9; }
  .badge.okb { background: #e8f7ee; color: #178a50; }
  .body { display: flex; gap: 14px; padding: 12px 16px; flex-wrap: wrap; }
  .shots { flex: 0 0 300px; display: flex; flex-direction: column; gap: 8px; }
  .shots img { width: 100%; border: 1px solid #ddd; border-radius: 6px; background: #fafafa; }
  .shots .noimg { font-size: 12px; color: #999; border: 1px dashed #ccc; border-radius: 6px; padding: 14px 8px; text-align: center; }
  .shots .cap { font-size: 11px; color: #888; text-align: center; }
  .info { flex: 1 1 480px; min-width: 300px; font-size: 13px; display: flex; flex-direction: column; gap: 8px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { padding: 3px 8px; border-bottom: 1px solid #f0f0f0; text-align: left; vertical-align: top; }
  th { color: #888; font-weight: 500; white-space: nowrap; width: 84px; }
  .ocr { background: #f7f8fa; border-radius: 6px; padding: 6px 10px; font-size: 12px; color: #555; line-height: 1.7; }
  .ocr .t { color: #aaa; margin-right: 6px; }
  .geo { border-left: 3px solid #d8dee6; padding-left: 10px; }
  .geo .st-ok { color: #178a50; } .geo .st-bad { color: #c0392b; } .geo .st-fix { color: #b96a00; }
  .geo .cand { color: #888; font-size: 12px; margin-top: 2px; }
  .geo .cand .win { color: #178a50; font-weight: 600; }
  .route-s { color: #555; font-size: 12px; }
</style>
</head>
<body>
<header>
  <h1>订单采集核对页</h1>
  <div class="sub">生成时间 {generated_at} · 截图/OCR/解析/地理编码逐单核对 · 时间窗 <span id="tmin"></span> ~ <span id="tmax"></span></div>
  <div class="toolbar">
    <select id="f_plat"><option value="">全部平台</option></select>
    <select id="f_src"><option value="">全部来源</option></select>
    <label><input type="checkbox" id="f_issue"> 只看问题单</label>
    <label><input type="checkbox" id="f_blocked"> 含已屏蔽</label>
    <input id="f_q" type="search" placeholder="搜地点/POI 文本" style="width: 180px;">
    <span class="count" id="count"></span>
  </div>
</header>
<main id="list"></main>
<script>
const DATA = {stats_json};
const rows = DATA.rows;
const ST_LABEL = { ok: '命中', miss: '未命中', far: '超远丢弃', ring_ok: '里程环通过',
                   ring_fixed: '里程环改选', ring_dropped: '里程环弃用' };

// 筛选器选项
for (const p of [...new Set(rows.map(r => r.platform))]) {
  document.getElementById('f_plat').insertAdjacentHTML('beforeend',
    `<option value="${p}">${rows.find(r => r.platform === p).platform_name}</option>`);
}
for (const s of [...new Set(rows.map(r => r.source))]) {
  document.getElementById('f_src').insertAdjacentHTML('beforeend',
    `<option value="${s}">${rows.find(r => r.source === s).source_name}</option>`);
}
document.getElementById('tmin').textContent = DATA.stats.time_min;
document.getElementById('tmax').textContent = DATA.stats.time_max;

function passes(r) {
  const plat = document.getElementById('f_plat').value;
  const src = document.getElementById('f_src').value;
  const issueOnly = document.getElementById('f_issue').checked;
  const showBlocked = document.getElementById('f_blocked').checked;
  const q = document.getElementById('f_q').value.trim();
  if (plat && r.platform !== plat) return false;
  if (src && r.source !== src) return false;
  if (issueOnly && !r.issues.length) return false;
  if (!showBlocked && r.blocked) return false;
  if (q) {
    const hay = [r.origin, r.dest, r.geo.origin && r.geo.origin.poi_name, r.geo.dest && r.geo.dest.poi_name]
      .filter(Boolean).join(' ');
    if (!hay.includes(q)) return false;
  }
  return true;
}

function geoLine(side, label, g) {
  if (!g) return `<tr><th>${label}</th><td><span class="st-bad">无地理编码记录</span></td></tr>`;
  const cls = g.status === 'ok' ? 'st-ok' : (g.status === 'ring_fixed' ? 'st-fix' : 'st-bad');
  let cands = '';
  if (g.candidates && g.candidates.length) {
    cands = '<div class="cand">候选: ' + g.candidates.map(c =>
      `${c.name}(${c.district || '?'}${c.far ? ',超远' : ''} <b>${c.score}</b>)`
    ).join(' · ') + '</div>';
  }
  const coord = (g.lng != null) ? ` [${g.lng.toFixed(4)}, ${g.lat.toFixed(4)}]` : '';
  const note = g.note ? ` — ${g.note}` : '';
  return `<tr><th>${label}</th><td class="geo">
    <span class="${cls}">${ST_LABEL[g.status] || g.status}</span>
    ${g.poi_name ? `<b>${g.poi_name}</b>(${g.district || '?'})${coord}` : ''}${note}${cands}</td></tr>`;
}

function orderHtml(r) {
  const badges = r.issues.map(i =>
    `<span class="badge ${i === '手动重定位' ? 'info' : (i === '已屏蔽' ? 'info' : 'bad')}">${i}</span>`).join('');
  const listImg = r.list_crop
    ? `<img loading="lazy" src="${r.list_crop}"><div class="cap">列表卡（采集 ${r.captured_at || '?'}）</div>`
    : `<div class="noimg">无列表卡裁剪图${r.list_frame ? `<br>整帧: ${r.list_frame}` : ''}</div>`;
  const detailImg = r.detail_crop
    ? `<img loading="lazy" src="${r.detail_crop}"><div class="cap">详情页</div>`
    : '';
  const price = r.price_yuan != null ? `${r.price_yuan}元` : (r.price2_yuan != null ? `${r.price2_label}${r.price2_yuan}元` : '—');
  const routeS = r.route
    ? `驾车 ${(r.route.distance_m / 1000).toFixed(1)}km / ${(r.route.duration_s / 60).toFixed(0)}分`
    : '（无路线）';
  const ocrHtml = r.list_ocr.length
    ? `<div class="ocr">` + r.list_ocr.map((l, i) => `<div><span class="t">${String(i + 1).padStart(2, '0')}</span>${esc(l.t)}</div>`).join('') + `</div>`
    : '<div class="ocr">（无 OCR 原文记录）</div>';
    return `<div class="order ${r.blocked ? 'blocked' : ''}" id="o${r.id}">
    <div class="head">
      <span class="oid">#${r.id}</span>
      <span class="plat">${r.platform_name} · ${r.source_name}${r.monitor ? ' · 监控' : ''}</span>
      <span class="dep">出发 ${r.depart_start}${r.depart_end ? '~' + r.depart_end.slice(11, 16) : ''}</span>
      <span class="cap">采集 ${r.captured_at || '?'}</span>
      <span>价格 <b>${price}</b></span>
      ${r.order_mileage_km ? `<span>里程 ${r.order_mileage_km}km</span>` : ''}
      ${r.match_pct != null ? `<span>顺路 ${r.match_pct}%</span>` : ''}
      <span>详情${r.detail_state === 'ok' ? '已补' : '未进'}</span>
      <span style="color:#999">${r.session}</span>
      ${badges}
    </div>
    <div class="body">
      <div class="shots">${listImg}${detailImg}</div>
      <div class="info">
        <table>
          <tr><th>上车</th><td>${esc(r.origin) || '—'} <span style="color:#999">${r.origin_district || ''}</span></td></tr>
          <tr><th>下车</th><td>${esc(r.dest) || '—'} <span style="color:#999">${r.dest_district || ''}</span></td></tr>
          ${r.seat ? `<tr><th>座位</th><td>${esc(r.seat)}${r.tags.length ? ' · ' + esc(r.tags.join(' / ')) : ''}</td></tr>` : ''}
          ${r.pickup_dist_km ? `<tr><th>接客</th><td>距上车点 ${r.pickup_dist_km}km${r.pickup_eta_min ? ' / ' + r.pickup_eta_min + '分' : ''}</td></tr>` : ''}
          ${r.passenger_tail ? `<tr><th>乘客</th><td>尾号**${esc(r.passenger_tail)}</td></tr>` : ''}
          ${geoLine('origin', '起点定位', r.geo.origin)}
          ${geoLine('dest', '终点定位', r.geo.dest)}
          ${r.overrides.length ? `<tr><th>重定位</th><td>${r.overrides.map(o => `${o.side === 'pickup' ? '上车' : '下车'} → ${esc(o.poi_name)} [${o.lng.toFixed(4)}, ${o.lat.toFixed(4)}]`).join('；')}</td></tr>` : ''}
          <tr><th>路线</th><td class="route-s">${routeS}</td></tr>
        </table>
        <details><summary style="cursor:pointer;color:#888;font-size:12px">卡上 OCR 原文（${r.list_ocr.length} 行）</summary>${ocrHtml}</details>
      </div>
    </div>
  </div>`;
}

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

function render() {
  const list = document.getElementById('list');
  const visible = rows.filter(passes);
  document.getElementById('count').textContent =
    `共 ${rows.length} 单（${DATA.stats.issues} 单有问题标记），当前显示 ${visible.length} 单`;
  if (!visible.length) { list.innerHTML = '<div style="padding:40px;color:#999">没有符合条件的订单</div>'; return; }
  // 分批渲染：先出前 40 单，滚动到底自动续（几百单一次全渲染会卡）
  let shown = 0;
  list.innerHTML = '';
  const batch = () => {
    const frag = visible.slice(shown, shown + 40).map(orderHtml).join('');
    list.insertAdjacentHTML('beforeend', frag);
    shown += 40;
  };
  batch();
  window.onscroll = () => {
    if (window.innerHeight + window.scrollY >= document.body.offsetHeight - 400 && shown < visible.length) batch();
  };
}
for (const id of ['f_plat', 'f_src', 'f_issue', 'f_blocked', 'f_q']) {
  document.getElementById(id).addEventListener('input', () => { render(); saveState(); });
}
// 自动更新配套：筛选与滚动位置存 sessionStorage，重载后找回（采集跑完页面自己刷新时上下文不丢）
function saveState() {
  try {
    sessionStorage.setItem('audit_filters', JSON.stringify(
      ['f_plat', 'f_src', 'f_issue', 'f_blocked', 'f_q'].map(id => {
        const el = document.getElementById(id);
        return [id, el.type === 'checkbox' ? el.checked : el.value];
      })
    ));
    sessionStorage.setItem('audit_scroll', String(window.scrollY));
  } catch (e) {}
}
function restoreState() {
  try {
    for (const [id, v] of JSON.parse(sessionStorage.getItem('audit_filters') || '[]')) {
      const el = document.getElementById(id);
      if (!el) continue;
      if (el.type === 'checkbox') el.checked = v === true; else el.value = v;
    }
  } catch (e) {}
}
window.addEventListener('beforeunload', saveState);
setInterval(saveState, 5000);
restoreState();
render();
const sy = parseInt(sessionStorage.getItem('audit_scroll') || '0', 10);
if (sy > 0) window.scrollTo(0, sy);
// 自动更新：每 20s 探一次文件 Last-Modified，变了就重载（file:// 下 fetch 不可用，静默跳过——
// 生成侧在 harvest/geocode/monitor 结束时自动重生成文件，开着的页面会自己变）
let _lastM = null;
setInterval(async () => {
  try {
    const r = await fetch(location.href, { method: 'HEAD', cache: 'no-store' });
    const m = r.headers.get('last-modified');
    if (m && _lastM && m !== _lastM) { saveState(); location.replace(location.pathname + '?autoupd=' + Date.now()); }
    if (m) _lastM = m;
  } catch (e) {}
}, 20000);
</script>
</body>
</html>
"""
