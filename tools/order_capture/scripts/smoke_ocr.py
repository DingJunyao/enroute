"""生成一张中文测试图，验证「截图 → OCR → 解析」链路可用（不需要真手机）。"""

from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from order_capture.ocr import ocr_image
from order_capture.parse import parse_capture

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "smoke.png"
OUT.parent.mkdir(parents=True, exist_ok=True)

img = Image.new("RGB", (720, 380), "white")
draw = ImageDraw.Draw(img)
font = None
for path in (
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
):
    try:
        font = ImageFont.truetype(path, 34)
        break
    except OSError:
        continue
assert font is not None, "没找到可用的系统中文字体"
for i, row in enumerate(["哈啰顺风车", "今天 18:30", "软件园二期", "厦门北站", "¥38  拼座"]):
    draw.text((30, 20 + i * 70), row, fill="black", font=font)
img.save(OUT)

lines = ocr_image(OUT)
print(f"OCR 识别 {len(lines)} 行：")
for l in lines:
    print(f"  {l['text']!r}  score={l['score']:.2f}")

orders, status = parse_capture(lines, datetime.now())
print(f"解析状态：{status}")
for o in orders:
    print(f"  {o}")

assert status == "parsed", "解析失败，链路有问题"
print("smoke 通过。")
