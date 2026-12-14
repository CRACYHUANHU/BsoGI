"""把用户给的图片做成项目图标（.ico 多尺寸 + .png）。

用法::

    python tools/make_icon.py <source.jpg>
"""
from __future__ import annotations

import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if not argv:
        print("用法: python tools/make_icon.py <source.jpg>")
        return 1
    src = argv[0]
    if not os.path.exists(src):
        print(f"找不到 {src}")
        return 1

    from PIL import Image

    out_dir = os.path.join(ROOT, "assets")
    os.makedirs(out_dir, exist_ok=True)

    img = Image.open(src).convert("RGBA")
    # 居中裁成正方形（原图就是正方形，这里兼容非方形输入）
    w, h = img.size
    side = min(w, h)
    left = (w - side) // 2
    top = (h - side) // 2
    img = img.crop((left, top, left + side, top + side))

    # 保存 PNG（多尺寸，给界面用）
    for size in (256, 128, 64, 48, 32, 16):
        img.resize((size, size), Image.LANCZOS).save(
            os.path.join(out_dir, f"bso_icon_{size}.png"))

    # 保存 ICO（多尺寸，给快捷方式用）
    ico_path = os.path.join(out_dir, "bso.ico")
    img.save(ico_path, format="ICO",
             sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])

    # 也留一份原图副本
    shutil.copy2(src, os.path.join(out_dir, "bso_icon.png"))

    print(f"图标已生成: {ico_path}")
    print(f"PNG 尺寸: 256 / 128 / 64 / 48 / 32 / 16")
    return 0


if __name__ == "__main__":
    sys.exit(main())
