"""重做小尺寸图标：从源图裁出头像（脸），这样 16x16 也看得清。

之前的问题：整张立绘缩到 16px 就糊了（细节全丢）。
解法：给小尺寸做一版「裁脸」的图，另存 ico 给窗口标题栏用。
"""
from __future__ import annotations

import os

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "assets")

SRC = os.path.join(ASSETS, "bso_icon.png")

# 源图 1180x1180，脸占中间偏左下（见 logs/_src_view.png）
# 采用相对坐标：x 0.30~0.76, y 0.16~0.62
FACE_BOX = (0.30, 0.16, 0.76, 0.62)


def main() -> int:
    im = Image.open(SRC).convert("RGBA")
    w, h = im.size

    # 1) 把源图另存为真正的 PNG（原文件扩展名是 .png 但内容是 JPEG）
    im.save(os.path.join(ASSETS, "bso_icon_src.png"), "PNG")

    # 2) 裁出脸部（正方形）
    x0, y0, x1, y1 = FACE_BOX
    box = (int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h))
    face = im.crop(box)
    fw, fh = face.size
    side = min(fw, fh)
    face = face.crop(((fw - side) // 2, (fh - side) // 2,
                      (fw + side) // 2, (fh + side) // 2))
    face.save(os.path.join(ASSETS, "bso_face.png"), "PNG")

    # 3) 小尺寸专用 ico（16/24/32/48），用裁脸版
    face_small = face.resize((256, 256), Image.LANCZOS)
    face_small.save(os.path.join(ASSETS, "bso_small.ico"), format="ICO",
                    sizes=[(16, 16), (24, 24), (32, 32), (48, 48)])

    # 4) 全尺寸 ico 仍用原立绘（大图标好看）
    im.resize((256, 256), Image.LANCZOS).save(
        os.path.join(ASSETS, "bso.ico"), format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])

    print("已生成:")
    print("  assets/bso_icon_src.png  (真实 PNG 源图)")
    print("  assets/bso_face.png      (脸部特写 256x256)")
    print("  assets/bso_small.ico     (16/24/32/48，裁脸版)")
    print("  assets/bso.ico           (全尺寸，含 256)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
