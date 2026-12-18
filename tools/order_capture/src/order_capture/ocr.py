"""本地 OCR（RapidOCR，离线，模型随包分发，首次加载稍慢）。"""

import json
from pathlib import Path

_engine = None


def get_engine():
    global _engine
    if _engine is None:
        from rapidocr_onnxruntime import RapidOCR

        _engine = RapidOCR()
    return _engine


def ocr_image(path: Path) -> list[dict]:
    result, _ = get_engine()(str(path))
    lines: list[dict] = []
    for item in result or []:
        box, text, score = item[0], item[1], item[2]
        if not text or box is None:
            continue
        try:
            score = float(score)
        except (TypeError, ValueError):
            score = 0.0
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        lines.append(
            {
                "text": str(text),
                "score": score,
                "x": min(xs),
                "y": min(ys),
                "w": max(xs) - min(xs),
                "h": max(ys) - min(ys),
            }
        )
    lines.sort(key=lambda l: (l["y"], l["x"]))
    return lines


def dumps_lines(lines: list[dict]) -> str:
    return json.dumps(lines, ensure_ascii=False)


def loads_lines(raw: str) -> list[dict]:
    return json.loads(raw or "[]")
