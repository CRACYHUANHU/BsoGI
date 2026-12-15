"""把 launcher.exe 的 manifest 从 highestAvailable 改成 asInvoker（等长字节替换）。

关键教训（踩了两次）：
1. **属性值里不能填空格**。把 `highestAvailable` 换成 `asInvoker       ` 会报
   `The value "asInvoker       " of attribute "level" is invalid` → side-by-side 失败。
2. 必须**保持整个文件长度不变**（PE 资源记录的是字节偏移），所以要在别处补足。
   XML 的属性之间允许空白，所以把多出来的字节放到标签之间最安全。

做法：
    原: level="highestAvailable" uiAccess="false"
    新: level="asInvoker"        uiAccess="false"
        （引号外补 10 个空格，XML 合法，值不变）

用法::

    python tools/patch_launcher.py
"""
from __future__ import annotations

import os
import shutil
import sys

LAUNCH_DIR = r"E:\AzurPromilia\1.0.2.2"
SRC = os.path.join(LAUNCH_DIR, "launcher.exe")
DST = os.path.join(LAUNCH_DIR, "launcher_noadmin.exe")


def main(argv=None) -> int:
    if not os.path.exists(SRC):
        print(f"找不到 {SRC}")
        return 1

    shutil.copy2(SRC, DST)
    data = bytearray(open(DST, "rb").read())

    old = b'level="highestAvailable"'
    new = b'level="asInvoker"'
    delta = len(old) - len(new)  # 10
    i = data.find(old)
    if i < 0:
        print("没找到 level=\"highestAvailable\"")
        return 1

    # 把差值补到引号外面（紧跟右引号后的位置加空格）
    replacement = new + b" " * delta
    data[i:i + len(old)] = replacement[:len(old)]
    open(DST, "wb").write(data)
    print(f"替换: {old.decode()} -> {new.decode()} + {delta} 个空格")
    print(f"位置: {i}  文件长度不变: {len(data)}")
    print(f"输出: {DST}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
