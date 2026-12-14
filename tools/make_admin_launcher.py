"""做一个带 requireAdministrator 的 python 副本：BsoGI.exe。

原理（和燕云小助手 / 三月七小助手的 manifest 一样）：
    .bat 没有 PE manifest，Windows 不会为它提权。
    所以复制一份 python.exe，用 mt.exe 把 requireAdministrator 的 manifest
    嵌进去，命名 BsoGI.exe。双击它 → 系统自动弹 UAC → 以管理员运行。

用法::

    python tools/make_admin_launcher.py
    python tools/make_admin_launcher.py --run     # 顺便启动
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
DST = os.path.join(ROOT, "BsoGI.exe")
MAN = os.path.join(ROOT, "bso_gi", "manifest.xml")
MT_CANDIDATES = [
    r"C:\Program Files (x86)\Windows Kits\10\bin\10.0.26100.0\x64\mt.exe",
]


def find_mt() -> str | None:
    for p in MT_CANDIDATES:
        if os.path.exists(p):
            return p
    import glob

    hits = glob.glob(r"C:\Program Files (x86)\Windows Kits\10\bin\*\x64\mt.exe")
    return hits[0] if hits else None


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if not os.path.exists(PY):
        print(f"找不到 python: {PY}")
        return 1
    if not os.path.exists(MAN):
        print(f"找不到 manifest: {MAN}")
        return 1

    shutil.copy2(PY, DST)
    print(f"复制: {PY} -> {DST}")

    mt = find_mt()
    if not mt:
        print("找不到 mt.exe（Windows SDK），无法嵌 manifest")
        return 1
    print(f"mt.exe: {mt}")

    # mt.exe 用 -manifest + -outputresource 即可
    r = subprocess.run([mt, f"-manifest:{MAN}", f"-outputresource:{DST};#1"],
                       capture_output=True, text=True)
    print("mt.exe 返回:", r.returncode)
    if r.stdout.strip():
        print(r.stdout.strip()[:300])
    if r.stderr.strip():
        print(r.stderr.strip()[:300])
    if r.returncode != 0:
        return 1

    print(f"已生成 {DST}（带 requireAdministrator，双击会自动提权）")
    print("\n用法：")
    print(f'  "{DST}" -m bso_gi gui')
    print(f'  "{DST}" start.py')
    print("\n或者：右键 start.bat → 以管理员身份运行")
    return 0


if __name__ == "__main__":
    sys.exit(main())
