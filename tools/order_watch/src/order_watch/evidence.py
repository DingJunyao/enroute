"""核对证据：把整屏帧按订单卡区域裁成小图，供核对网页逐单展示。

截图本来就逐帧落盘（data/frames/会话/NNNN.png），orders 行也记录了列表卡在帧上的
归一化区域（list_bbox）——这里只做「区域 → 压缩 JPEG」这一步，路径写回 orders 行。
"""

from pathlib import Path

# 与 cli.DATA_DIR 同一处（cli → navigator → evidence 会构成环，这里自行推导：
# cli.py → order_watch → src → 工具根/data）
DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"

EVIDENCE_DIR = DATA_DIR / "evidence"

# 输出控制：核对页要看得清卡上小字，宽度 880 + JPEG 62 在可读性和体积间取平衡
MAX_WIDTH = 880
JPEG_QUALITY = 62


def save_crop(frame_path: Path, bbox: list[float], out_rel: str) -> str | None:
    """从整屏帧裁出 bbox [x0,y0,x1,y1]（归一化），压缩保存到 data/<out_rel>。

    返回相对 data/ 的路径；帧文件缺失或 PIL 不可用时返回 None（核对页降级为整帧路径提示）。"""
    if not bbox or len(bbox) != 4:
        return None
    if not Path(frame_path).exists():
        return None
    try:
        from PIL import Image
    except ImportError:
        return None
    with Image.open(frame_path) as im:
        w, h = im.size
        x0, y0, x1, y1 = bbox
        box = (
            max(0, int(x0 * w)), max(0, int(y0 * h)),
            min(w, int(x1 * w)), min(h, int(y1 * h)),
        )
        if box[2] - box[0] < 8 or box[3] - box[1] < 8:
            return None
        crop = im.crop(box)
        if crop.width > MAX_WIDTH:
            crop = crop.resize((MAX_WIDTH, max(1, round(crop.height * MAX_WIDTH / crop.width))))
        out = DATA_DIR / out_rel
        out.parent.mkdir(parents=True, exist_ok=True)
        crop.convert("RGB").save(out, "JPEG", quality=JPEG_QUALITY)
    return out_rel
