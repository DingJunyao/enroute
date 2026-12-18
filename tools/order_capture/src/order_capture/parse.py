"""订单字段解析规则（v0）。

时间 / 价格 / 拼独享规则跨平台通用、较可靠；起终点 v0 只支持两种形态：
1. 单行「A → B」；2. 卡片区域内恰好两条地点行（上=出发地，下=目的地）。
拿到真实截图后按各 App 卡片版式迭代本文件。
"""

import re
from datetime import datetime, timedelta, date

TIME_RE = re.compile(r"(?<!\d)([01]?\d|2[0-3])[:：]([0-5]\d)(?!\d)")
PRICE_RE = re.compile(r"[¥￥]\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*元")
ROUTE_SEP_RE = re.compile(r"\s*(?:→|->|—>|⇒|=>|＞|至|到)\s*")
MONTH_DAY_RE = re.compile(r"(\d{1,2})月(\d{1,2})[日号]")

REL_DAY_WORDS = {"今天": 0, "今晚": 0, "今早": 0, "明天": 1, "明早": 1, "后天": 2, "大后天": 3}
WEEKDAY_WORDS = {"周一": 0, "周二": 1, "周三": 2, "周四": 3, "周五": 4, "周六": 5, "周日": 6, "周天": 6}

NOISE_WORDS = (
    "出发地", "目的地", "顺风车", "立即", "确认", "发布", "全部", "筛选",
    "首页", "我的", "消息", "订单", "搜索", "历史", "常用", "地址",
    "乘客", "车主", "接单", "大厅", "抢单", "顺路", "推荐", "更多",
    "高速费", "感谢费", "待确认", "已抢单", "新订单", "地图", "定位",
    "登录", "注册", "钱包", "优惠券", "客服", "设置", "发现", "行程",
    "预约", "拼成", "已拼", "人已订", "剩余", "约", "公里",
)

PLACE_HINTS = (
    "路", "街", "巷", "道", "区", "县", "市", "镇", "村", "大厦", "广场",
    "小区", "大学", "医院", "站", "机场", "中心", "园", "城", "湾", "山",
    "湖", "桥", "门", "公寓", "酒店", "学校", "口", "楼", "场", "馆", "苑",
)

PLATFORM_KEYWORDS = {
    "hellobike": ("哈啰",),
    "dida": ("嘀嗒",),
    "didi": ("滴滴",),
    "amap": ("高德",),
}


def resolve_departure(text: str, now: datetime) -> datetime | None:
    """把一行文本里的「日期 + 时间」解析成绝对时间；没有日期词按今天，明显在过去则顺延一天。"""
    m = TIME_RE.search(text)
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    day_offset: int | None = None
    for word, off in REL_DAY_WORDS.items():
        if word in text:
            day_offset = off
            break
    if day_offset is None:
        for word, wd in WEEKDAY_WORDS.items():
            if word in text:
                day_offset = (wd - now.weekday()) % 7
                break
    if day_offset is None:
        m2 = MONTH_DAY_RE.search(text)
        if m2:
            try:
                d = date(now.year, int(m2.group(1)), int(m2.group(2)))
            except ValueError:
                return None
            day_offset = (d - now.date()).days
            if day_offset < 0:
                return None
    if day_offset is None:
        day_offset = 0
    target = (now + timedelta(days=day_offset)).date()
    depart = datetime(target.year, target.month, target.day, hh, mm)
    if day_offset == 0 and depart < now - timedelta(hours=2):
        depart += timedelta(days=1)
    return depart


def parse_price(text: str) -> float | None:
    m = PRICE_RE.search(text)
    if not m:
        return None
    value = float(m.group(1) or m.group(2))
    return value if 1 <= value <= 2000 else None


def parse_seat(text: str) -> str | None:
    if any(w in text for w in ("独享", "不拼", "包车", "整车")):
        return "独享"
    if "拼" in text:
        return "拼座"
    return None


def is_place_like(text: str) -> bool:
    t = text.strip()
    if not 2 <= len(t) <= 40:
        return False
    if "¥" in t or "￥" in t or TIME_RE.search(t):
        return False
    if any(n in t for n in NOISE_WORDS):
        return False
    if re.fullmatch(r"[\d.\s]+", t):
        return False
    return any(h in t for h in PLACE_HINTS) or bool(ROUTE_SEP_RE.search(t))


def parse_capture(lines: list[dict], now: datetime) -> tuple[list[dict], str]:
    """对一个截帧的 OCR 行做卡片切分与字段解析。

    以含时间的行作为卡片锚点，卡片区域 = 本锚点 y 到下一个锚点 y 之间。
    返回 (订单列表, 状态 parsed/failed/empty)。
    """
    usable = [l for l in lines if l.get("text")]
    anchors: list[tuple[float, datetime]] = []
    for l in usable:
        dep = resolve_departure(l["text"], now)
        if dep is not None:
            anchors.append((l["y"], dep))
    anchors.sort()

    orders: list[dict] = []
    for k, (y, dep) in enumerate(anchors):
        next_y = anchors[k + 1][0] if k + 1 < len(anchors) else float("inf")
        region = [l for l in usable if y - 5 <= l["y"] < next_y]
        price = seat = None
        for l in region:
            if price is None:
                price = parse_price(l["text"])
            if seat is None:
                seat = parse_seat(l["text"])
        origin = dest = None
        for l in sorted(region, key=lambda x: x["y"]):
            t = l["text"].strip()
            if ROUTE_SEP_RE.search(t) and is_place_like(t):
                parts = [p.strip() for p in ROUTE_SEP_RE.split(t) if p.strip()]
                if len(parts) >= 2:
                    origin, dest = parts[0], parts[-1]
                    break
        if origin is None:
            stacked = [
                l["text"].strip()
                for l in sorted(region, key=lambda x: x["y"])
                if is_place_like(l["text"])
            ]
            if len(stacked) >= 2:
                origin, dest = stacked[0], stacked[1]
            elif len(stacked) == 1:
                origin = stacked[0]
        # 防误报门槛：设置页等界面偶尔能抠出时间，但没有价格/起终点的不算订单
        if price is None and not (origin and dest):
            continue
        orders.append(
            {
                "depart_at": dep.strftime("%Y-%m-%d %H:%M"),
                "origin": origin,
                "dest": dest,
                "price_yuan": price,
                "seat_type": seat,
                "anchor_y": y,  # 卡片锚点在截图里的像素 y，供自动进详情点击用
            }
        )
    if orders:
        status = "parsed"
    else:
        status = "empty" if not usable else "failed"
    return orders, status


def detect_platform(lines: list[dict]) -> str | None:
    """从 OCR 文本里识别当前浏览的平台；按品牌词出现次数取最多者。"""
    text = "".join(l["text"] for l in lines)
    best, best_n = None, 0
    for name, kws in PLATFORM_KEYWORDS.items():
        n = sum(text.count(k) for k in kws)
        if n > best_n:
            best, best_n = name, n
    return best


def fingerprint(platform: str, order: dict) -> str:
    price = order.get("price_yuan")
    return "|".join(
        [
            platform,
            order["depart_at"],
            order.get("origin") or "",
            order.get("dest") or "",
            f"{price:g}" if price is not None else "",
        ]
    )
