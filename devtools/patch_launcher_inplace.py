"""就地修改 launcher.exe 的 manifest（先自动备份）。

为什么改原文件而不是副本：
    launcher.exe 可能自检文件名（副本 launcher_noadmin.exe 启动后立刻退出，
    连日志都没写）。所以必须保持原文件名。

先备份成 launcher.exe.bak，再改。
"""
from __future__ import annotations

import os
import shutil
import sys

LAUNCH_DIR = r"E:\AzurPromilia\1.0.2.2"
SRC = os.path.join(LAUNCH_DIR, "launcher.exe")
BAK = SRC + ".bak"

OLD = b'level="highestAvailable"'
NEW = b'level="asInvoker"'


def main() -> int:
    if not os.path.exists(SRC):
        print(f"找不到 {SRC}")
        return 1

    if not os.path.exists(BAK):
        shutil.copy2(SRC, BAK)
        print(f"已备份: {BAK}")

    data = bytearray(open(SRC, "rb").read())
    i = data.find(OLD)
    if i < 0:
        if data.find(NEW) >= 0:
            print("已经改过了（已经是 asInvoker）")
            return 0
        print("没找到 level=\"highestAvailable\"")
        return 1

    delta = len(OLD) - len(NEW)
    data[i:i + len(OLD)] = NEW + b" " * delta
    open(SRC, "wb").write(data)
    print(f"已修改 {SRC}")
    print(f"  {OLD.decode()} -> {NEW.decode()} + {delta} 个空格")
    print(f"  文件长度不变: {len(data)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
