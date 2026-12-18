"""安全层：所有点击的最后闸门。

原则（来自 2026-12-13 实机踩坑）：
- 每次点击前必须有「新鲜」观察，不允许用旧坐标；
- 含接单/确认类字样的文字一律不点；
- 屏幕上的已知危险区（抢单按钮、悬浮按钮、Tab 行中段）一律避开；
- 会话级点击上限 + 连续无变化熔断。
"""

import re
import time
from dataclasses import dataclass, field

# 点不得落进去的矩形（归一化 x0,y0,x1,y1），按页面类型区分。
# - 悬浮「自动抢单」条在中下部（y≈0.83-0.885），车主页底部 Tab 行（y≈0.897）在它下方，不冲突；
# - 详情页右下是大「立即抢单」按钮，范围更大；
# - 底部 Tab 行（y≥0.92）一律不点，页面切换走导航白名单。
DANGER_ZONES_DEFAULT = [
    (0.28, 0.83, 0.72, 0.885),   # 自动抢单悬浮条
    (0.82, 0.66, 1.00, 0.82),    # 列表右下 刷新/顶部 悬浮钮
    (0.00, 0.92, 1.00, 1.00),    # 底部 Tab 行
]
DANGER_ZONES_DETAIL = DANGER_ZONES_DEFAULT + [
    (0.60, 0.82, 1.00, 0.97),    # 详情页右下「立即抢单」大按钮
]

def _zones_for(page: str) -> list[tuple[float, float, float, float]]:
    return DANGER_ZONES_DETAIL if page == "detail" else DANGER_ZONES_DEFAULT

# 这些词出现在待点文字里就拒绝点击（宁可少采一单，不碰交易动作）。
FORBIDDEN_WORDS = re.compile(
    r"抢单|接单|立即|确认|邀请|同行|拨打电话|联系|发布|支付|预订|开通会员|去查看|查看更多"
)

# 会话熔断。
MAX_TAPS_PER_SESSION = 400
MAX_STALLS = 3  # 连续 N 次「点击后画面无变化」就中止会话


class SafetyError(RuntimeError):
    """点击被安全层拒绝。"""


@dataclass
class SafetyContext:
    taps: int = 0
    stalls: int = 0
    last_tap_ts: float = 0.0
    events: list[str] = field(default_factory=list)

    def note(self, msg: str) -> None:
        self.events.append(f"[{time.strftime('%H:%M:%S')}] {msg}")

    @property
    def exhausted(self) -> bool:
        return self.taps >= MAX_TAPS_PER_SESSION or self.stalls >= MAX_STALLS


def check_tap(nx: float, ny: float, target_text: str = "", page: str = "",
              zones: list[tuple[float, float, float, float]] | None = None) -> None:
    """在真正发点击之前调用；不通过就抛 SafetyError。

    zones 不传时用默认危险区；导航器会传模板针对当前页面的危险区。"""
    if not 0.0 <= nx <= 1.0 or not 0.0 <= ny <= 1.0:
        raise SafetyError(f"坐标越界 ({nx:.3f},{ny:.3f})")
    if FORBIDDEN_WORDS.search(target_text or ""):
        raise SafetyError(f"目标文字含禁词: {target_text!r}")
    for (x0, y0, x1, y1) in (zones if zones is not None else _zones_for(page)):
        if x0 <= nx <= x1 and y0 <= ny <= y1:
            raise SafetyError(f"坐标 ({nx:.3f},{ny:.3f}) 落在危险区 {(x0, y0, x1, y1)} (page={page})")


def screen_diff_ratio(img_a, img_b, threshold: int = 24) -> float:
    """两帧的粗粒度差异占比（0..1）。用于确认「点击是否生效」。"""
    a = img_a.convert("L").resize((117, 253))
    b = img_b.convert("L").resize((117, 253))
    changed = sum(1 for p, q in zip(a.getdata(), b.getdata()) if abs(p - q) > threshold)
    return changed / (117 * 253)
