"""通知中心采集：读取 iOS 通知里的四平台订单推送——推送比扫列表更快。

通知中心版式（2026-12-17 实机，样本在 data/samples_native/）：
- 每张通知卡右上有时间标记（现在 / N分钟前 / 昨天 / H:mm），是分卡锚点；
- 卡内 = 标题行 + 1~3 行正文，正文直接带订单要素：
  · 滴滴「新订单提醒」：独享单，距你3.7公里，20:15出发，顺路度92，车费17.9元
  · 哈啰「哈啰顺路订单提醒」：发现一个顺路度75%，价格24.9元，接单立奖2.4元的独享单，
    距起点4.4km，今日19:15出发，从文汇苑-南门-东南…
- 归属靠文字特征（OCR 读不了 App 图标颜色）；嘀嗒/高德推送措辞待样本补充。
"""

import re

from . import textparse as tp
from .observer import OcrLine

# 时间标记：每张通知卡右上角（cx>0.7）
TIME_TAG_RE = re.compile(r"^(现在|\d+分钟前|\d+小时前|昨天|前天|星期[一二三四五六日天]|\d{1,2}:\d{2})$")
# 归属特征：OCR 只有文字，图标颜色用不上。待嘀嗒/高德样本后补正则。
PLATFORM_HINTS: list[tuple[str, re.Pattern]] = [
    ("hellobike", re.compile(r"哈啰")),
    ("didi", re.compile(r"车费|滴滴")),
    ("dida", re.compile(r"嘀嗒")),
    ("amap", re.compile(r"高德|顺风车\s*订单")),
]
MATCH_PUSH_RE = re.compile(r"顺路度\s*(\d{1,3})")       # 通知里「顺路度92」无 %
BONUS_PUSH_RE = re.compile(r"(?:接单立奖|接单奖)\s*([\d.]+)\s*元")
ORIGIN_PUSH_RE = re.compile(r"从([^，。；]+?)(?:出发|…|＄|\. .)?$")


def extract_push(platform: str, title: str, body: str, posted_raw: str, now) -> dict:
    """从归属明确的推送文本抽订单要素（横幅/通知中心截屏/Mac 通知库三通道共用）（时刻/顺路度/价格/起点）+ 指纹。"""
    text = body.replace("今日", "今天").replace("今晚", "今天")
    win = tp.resolve_window(text, now)
    m = MATCH_PUSH_RE.search(text)
    origin_m = ORIGIN_PUSH_RE.search(text)
    price = tp.first_price(text)
    origin = (origin_m.group(1).strip() if origin_m else "")
    return {
        "platform": platform,
        "title": title,
        "body": body,
        "posted_raw": posted_raw,
        "depart_start": win[0] if win else "",
        "origin": origin,
        "price_yuan": price,
        "match_pct": int(m.group(1)) if m else None,
        "fingerprint": tp.fingerprint(platform, "push", win[0] if win else "", origin[:12], "", price),
    }


def parse_banner(lines: list[OcrLine], now) -> dict | None:
    """屏幕顶部的推送横幅（推送到达瞬间弹出、几秒后自动收起）。

    采集/监控的观察循环本来就截屏，顺带对顶部区域跑这个解析——零额外耗时，
    推送到达瞬间即入库，比开通知中心快一个数量级。
    特征校验：归属词命中 + 带时刻/顺路度/价格之一，防止把 App 自己的标题栏当横幅。"""
    rows = sorted(
        (l for l in lines if 0.02 < l.y < 0.12 and 0.18 <= l.cx < 0.75),
        key=lambda l: (l.y, l.cx),
    )
    if not rows:
        return None
    body = " ".join(tp.clean_place(l.text) for l in rows)
    platform = ""
    for plat, pat in PLATFORM_HINTS:
        if pat.search(body):
            platform = plat
            break
    if not platform:
        return None
    probe = body.replace("今日", "今天")
    signal = (tp.first_price(probe) is not None or MATCH_PUSH_RE.search(probe)
              or tp.resolve_window(probe, now))
    if not signal:
        return None
    return extract_push(platform, rows[0].text, body, "横幅", now)


def _card_rows(lines: list[OcrLine], y0: float, y1: float) -> list[OcrLine]:
    """卡内文本行：0.18≤cx<0.72（左侧避开 App 图标碎片、右侧避开时间标记行），
    最多 5 行（标题+4 正文，iOS 折叠上限）。"""
    rows = sorted(
        (l for l in lines if y0 <= l.y < y1 and 0.18 <= l.cx < 0.72),
        key=lambda l: (l.y, l.cx),
    )
    out: list[OcrLine] = []
    for l in rows:
        if out and l.y - out[-1].y > 0.05:   # 卡内行距 ~0.03，跳变说明落到下一张卡（堆叠组）
            break
        out.append(l)
        if len(out) >= 5:
            break
    return out


def parse_pushes(lines: list[OcrLine], now) -> list[dict]:
    """把通知中心 OCR 行解析成四平台的订单推送列表。"""
    tags = sorted(
        (l for l in lines if l.cx > 0.7 and TIME_TAG_RE.match(tp.clean_place(l.text))),
        key=lambda l: l.y,
    )
    out: list[dict] = []
    for i, tag in enumerate(tags):
        y0 = tag.y - 0.03
        y1 = tags[i + 1].y - 0.03 if i + 1 < len(tags) else min(tag.y + 0.2, 0.88)
        rows = _card_rows(lines, y0, y1)
        if not rows:
            continue
        title = tp.clean_place(rows[0].text)
        body = " ".join(tp.clean_place(l.text) for l in rows[1:])
        full = f"{title} {body}"
        platform = ""
        for plat, pat in PLATFORM_HINTS:
            if pat.search(full):
                platform = plat
                break
        if not platform:
            continue   # 头条/支付宝/会员营销等无关通知

        push = extract_push(platform, title, body, tp.clean_place(tag.text), now)
        # 点开验证用的卡内点击点（标题行中心，钳在安全带内）
        t0 = rows[0]
        push["tap"] = (min(max(t0.cx, 0.2), 0.6), min(max(t0.cy, 0.06), 0.85))
        out.append(push)
    return out


# 锁屏推送正文特征：滴滴/嘀嗒/哈啰的推送正文都带其中之一
PUSH_BODY_RE = re.compile(r"距你\s*[\d.]+\s*(?:公里|km)|顺路度?\s*\d{1,3}|车费\s*[\d.]+\s*元|顺路度\d+%")


def parse_pushes_loose(lines: list[OcrLine], now) -> list[dict]:
    """锁屏兜底解析：手机锁屏上的通知卡没有右上时间标签（那是通知中心的版式），
    parse_pushes 会空手——按正文特征行直接抽（归属靠词、要素靠行内正则）。"""
    out = parse_pushes(lines, now)
    if out:
        return out
    seen_fps = set()
    for l in lines:
        t = tp.clean_place(l.text)
        if not PUSH_BODY_RE.search(t):
            continue
        plat = ""
        for p, pat in PLATFORM_HINTS:
            if pat.search(t):
                plat = p
                break
        if not plat:
            continue
        push = extract_push(plat, "锁屏推送", t, "", now)
        if push["depart_start"] and push["fingerprint"] not in seen_fps:
            seen_fps.add(push["fingerprint"])
            out.append(push)
    return out
