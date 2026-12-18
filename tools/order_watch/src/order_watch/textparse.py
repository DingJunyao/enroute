"""文本字段解析：时间窗、价格、里程、座位、标签。跨平台共用。"""

import re
from datetime import datetime, timedelta, date

TIME_PAIR_RE = re.compile(
    r"(?P<pre>今天|今晚|今早|明天|明早|后天|大后天|\d{1,2}月\d{1,2}[日号])?\s*"
    r"(?P<h1>[01]?\d|2[0-3])[:：](?P<m1>[0-5]\d)"
    r"(?:\s*[-–—~至]\s*(?P<h2>[01]?\d|2[0-3])[:：](?P<m2>[0-5]\d))?"
)
PRICE_RE = re.compile(r"[¥￥]\s*(?P<v>\d+(?:\.\d+)?)|(?P<v2>\d+(?:\.\d+)?)\s*元")
DIST_RE = re.compile(r"(?P<v>\d+(?:\.\d+)?)\s*k[mM]")
MATCH_RE = re.compile(r"(?P<v>\d{1,3})\s*%?\s*顺路")

REL_DAYS = {"今天": 0, "今晚": 0, "今早": 0, "明天": 1, "明早": 1, "后天": 2, "大后天": 3}
WEEKDAYS = {"周一": 0, "周二": 1, "周三": 2, "周四": 3, "周五": 4, "周六": 5, "周日": 6, "周天": 6}

SEAT_WORDS_EXCLUSIVE = ("独享", "不拼", "包车", "整车", "特快独享")
SEAT_WORDS_SHARED = ("拼座", "拼车", "合拼", "舒适拼")


def resolve_window(text: str, now: datetime) -> tuple[str, str] | None:
    """把「今天15:45-15:55 / 明天22:00 / 12月15日20:50-21:00」解析成 (start, end) ISO 分钟串。

    单点时间 end=None → 返回 (start, "")。
    """
    m = TIME_PAIR_RE.search(text)
    if not m:
        return None
    h1, m1 = int(m.group("h1")), int(m.group("m1"))
    pre = m.group("pre") or ""
    day: date
    if pre in REL_DAYS:
        day = (now + timedelta(days=REL_DAYS[pre])).date()
    elif re.fullmatch(r"\d{1,2}月\d{1,2}[日号]", pre):
        mm, dd = re.findall(r"\d{1,2}", pre)
        try:
            day = date(now.year, int(mm), int(dd))
        except ValueError:
            return None
        if day < now.date():
            # 过期的月日：可能是跨年未来单（12 月中的「1月1日」是 15 天后，不是过期），
            # 也可能真过期。只有 +1 年后落在近处（≤60 天）才认，久远的过去值仍丢弃。
            try:
                rolled = date(now.year + 1, int(mm), int(dd))
            except ValueError:
                return None
            if (rolled - now.date()).days <= 60:
                day = rolled
            else:
                return None  # 过期单（昨天的出发时间）不采，也不要推到明年
    elif pre in WEEKDAYS:
        off = (WEEKDAYS[pre] - now.weekday()) % 7
        day = (now + timedelta(days=off)).date()
    else:
        day = now.date()
    start = datetime(day.year, day.month, day.day, h1, m1)
    if day == now.date() and start < now - timedelta(hours=3):
        start += timedelta(days=1)
        day = start.date()
    if m.group("h2"):
        end = datetime(day.year, day.month, day.day, int(m.group("h2")), int(m.group("m2")))
        if end < start:  # 跨午夜
            end += timedelta(days=1)
        return start.strftime("%Y-%m-%d %H:%M"), end.strftime("%Y-%m-%d %H:%M")
    return start.strftime("%Y-%m-%d %H:%M"), ""


def first_price(text: str) -> float | None:
    m = PRICE_RE.search(text)
    if not m:
        return None
    v = float(m.group("v") or m.group("v2"))
    return v if 0.5 <= v <= 3000 else None


def prices_all(text: str) -> list[float]:
    out = []
    for m in PRICE_RE.finditer(text):
        v = float(m.group("v") or m.group("v2"))
        if 0.5 <= v <= 3000:
            out.append(v)
    return out


def first_dist_km(text: str) -> float | None:
    m = DIST_RE.search(text)
    if not m:
        return None
    v = float(m.group("v"))
    return v if 0.1 <= v <= 5000 else None


def match_pct(text: str) -> int | None:
    m = MATCH_RE.search(text)
    if not m:
        return None
    v = int(m.group("v"))
    if v > 100:
        # OCR 粘连：时间尾数和百分比挤在一起（「…15:45 65%顺路」→「4565%顺路」→ 565）
        v %= 100
    return v


def seat_type(text: str) -> str | None:
    t = text or ""
    if any(w in t for w in SEAT_WORDS_EXCLUSIVE):
        return "独享"
    if any(w in t for w in SEAT_WORDS_SHARED):
        return "拼座"
    return None


def clean_place(text: str) -> str:
    """去掉 OCR 噪声与装饰符，得到尽量干净的地名。"""
    t = text.strip()
    # 圆点符号偶尔被 Vision 读成句号/全角点，一并剥掉
    t = re.sub(r"^[•·●○・･。．\s]+", "", t)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


def norm_place(text: str) -> str:
    """指纹用的地名规范化：去空白、标点与 OCR 截断符差异。"""
    return re.sub(r"[\s·・•●○,，。;；:：()（）\-—_/\\|….*]+", "", text or "")


def fingerprint(platform: str, source: str, dep_start: str, origin: str, dest: str, price: float | None) -> str:
    """同单去重键。地名截断（列表）与全名（详情）用前缀归一后仍可能不同，
    这里再截前 12 个字，配合 store 层的「时间+价格」回填匹配。"""
    return "|".join(
        [
            platform,
            source,
            dep_start,
            norm_place(origin)[:12],
            norm_place(dest)[:12],
            f"{price:g}" if price is not None else "",
        ]
    )
