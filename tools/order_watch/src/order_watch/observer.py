"""观察层：Vision OCR + 把识别行包装成带归一化坐标的 Observation。"""

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from .driver import Shot

_engine = None  # Vision 引擎进程内复用；首次加载约 30 秒，之后 0.25s/张


def _get_engine():
    global _engine
    if _engine is None:
        import Vision

        _engine = Vision
    return _engine


@dataclass
class OcrLine:
    text: str
    x: float  # 归一化 0..1（相对整屏）
    y: float
    w: float
    h: float
    score: float

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2

    def contains(self, nx: float, ny: float) -> bool:
        return self.x <= nx <= self.x + self.w and self.y <= ny <= self.y + self.h


@dataclass
class Observation:
    """一帧截图 + OCR 结果 + 页面分类结论。"""

    shot: Shot
    lines: list[OcrLine] = field(default_factory=list)
    page: str = "unknown"  # 由各 App 模板 classify 填写
    platform: str = ""

    @property
    def text_all(self) -> str:
        return "".join(l.text for l in self.lines)

    def find(self, keyword: str) -> OcrLine | None:
        for l in self.lines:
            if keyword in l.text:
                return l
        return None

    def find_all(self, keyword: str) -> list[OcrLine]:
        return [l for l in self.lines if keyword in l.text]

    def lines_in_band(self, y0: float, y1: float) -> list[OcrLine]:
        return [l for l in self.lines if y0 <= l.y < y1]

    def to_json(self) -> str:
        return json.dumps(
            {
                "page": self.page,
                "platform": self.platform,
                "size": [self.shot.width, self.shot.height],
                "ts": self.shot.ts,
                "lines": [
                    {"t": l.text, "x": round(l.x, 4), "y": round(l.y, 4), "w": round(l.w, 4), "h": round(l.h, 4), "s": l.score}
                    for l in self.lines
                ],
            },
            ensure_ascii=False,
        )


def ocr_png(path: Path) -> tuple[tuple[int, int], list[OcrLine]]:
    """对一张 PNG 跑 Vision OCR，返回 (宽, 高) 与按位置排序的行。坐标归一化到 0..1。"""
    Vision = _get_engine()
    import Quartz
    from Foundation import NSURL

    src = Quartz.CGImageSourceCreateWithURL(NSURL.fileURLWithPath_(str(path)), None)
    img = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)
    w, h = Quartz.CGImageGetWidth(img), Quartz.CGImageGetHeight(img)
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    req.setRecognitionLanguages_(["zh-Hans", "en-US"])
    req.setUsesLanguageCorrection_(False)
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(img, None)
    ok, err = handler.performRequests_error_([req], None)
    if not ok:
        raise RuntimeError(f"Vision OCR 失败: {err}")
    out: list[OcrLine] = []
    for obs in req.results() or []:
        cands = obs.topCandidates_(1)
        if not cands:
            continue
        c = cands[0]
        bb = obs.boundingBox()
        # Vision 的 y 轴朝上；翻成屏幕坐标（y 朝下，取行顶）。
        y_top = (1 - bb.origin.y - bb.size.height) * h
        out.append(
            OcrLine(
                text=str(c.string()),
                score=float(c.confidence()),
                x=bb.origin.x * w / w,
                y=y_top / h,
                w=bb.size.width,
                h=bb.size.height,
            )
        )
    out.sort(key=lambda l: (round(l.y / 0.012), l.x))
    return (w, h), out


def observe(shot: Shot, platform: str = "", classifier=None) -> Observation:
    _, lines = ocr_png(shot.path)
    ob = Observation(shot=shot, lines=lines, platform=platform)
    if classifier is not None:
        ob.page = classifier(ob)
    return ob


def warm_up() -> float:
    """预加载 Vision 引擎（首次调用要 30 秒左右）。返回耗时秒。"""
    t0 = time.time()
    import tempfile

    from PIL import Image

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        Image.new("RGB", (64, 64), "white").save(f.name)
        ocr_png(Path(f.name))
    return time.time() - t0
