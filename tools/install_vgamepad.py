"""手动安装 vgamepad：解包源码包，把模块直接放进 site-packages。

为什么不用 pip：`vgamepad` 在 PyPI 上只有 sdist，pip 装它要起构建隔离环境、
跑 setup.py，在受限网络/受限权限下经常卡住（这台机器上卡了十几分钟）。

实际上 `vgamepad` 是个**纯 Python 包**（`setup.py` 里 `packages=["vgamepad"]`），
没有任何需要编译的东西。所以直接解包把目录拷过去就行。

用法::

    python tools/install_vgamepad.py            # 从 _wheels/ 里的 sdist 装
    python tools/install_vgamepad.py --dry      # 只看不装
"""
from __future__ import annotations

import argparse
import glob
import os
import shutil
import sys
import tarfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def find_sdist() -> str | None:
    pats = [os.path.join(ROOT, "_wheels", "vgamepad-*.tar.gz"),
            os.path.join(ROOT, "_wheels", "vgamepad-*.zip")]
    hits = []
    for p in pats:
        hits.extend(glob.glob(p))
    return max(hits, key=os.path.getmtime) if hits else None


def site_packages() -> str:
    """返回真正的 site-packages 目录。

    坑：`site.getsitepackages()[0]` 在 venv 里可能返回**venv 根目录**而不是
    `Lib/site-packages`，装出来的包虽然当场能 import（因为根目录也在 sys.path
    里），但后续 `pip list` 看不到、升级时会被当成"未安装"。
    所以这里按优先级判断：必须包含 `site-packages` 字样。
    """
    import site
    import sysconfig

    cands = []
    try:
        cands.append(sysconfig.get_paths()["purelib"])
    except Exception:  # noqa: BLE001
        pass
    try:
        cands.extend(site.getsitepackages())
    except Exception:  # noqa: BLE001
        pass
    try:
        cands.append(site.getusersitepackages())
    except Exception:  # noqa: BLE001
        pass

    for c in cands:
        if not c or not os.path.isdir(c):
            continue
        # 必须真的是 site-packages 目录，不能是 venv 根目录
        if "site-packages" in c.replace("\\", "/").lower():
            return c
    for c in cands:
        if c and os.path.isdir(c):
            return c
    return os.path.join(sys.prefix, "Lib", "site-packages")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("install-vgamepad")
    ap.add_argument("--dry", action="store_true", help="只检查，不安装")
    args = ap.parse_args(argv)

    src = find_sdist()
    if not src:
        print("找不到 vgamepad 源码包。先跑：")
        print(f'  "{sys.executable}" "{os.path.join(ROOT, "tools", "fetch_sdist.py")}" vgamepad')
        return 1
    print(f"源码包: {src}")

    dest = site_packages()
    print(f"目标目录: {dest}")

    # 依赖检查
    missing = []
    for m in ("pygame",):
        try:
            __import__(m)
        except ImportError:
            missing.append(m)
    if missing:
        print(f"缺少依赖: {', '.join(missing)}（vgamepad 需要 pygame 处理震动等）")
        print(f'  "{sys.executable}" -m pip install --no-index --find-links _wheels pygame')
        return 1

    with tarfile.open(src) as t:
        member = None
        for m in t.getmembers():
            parts = m.name.split("/")
            if len(parts) >= 3 and parts[1] == "vgamepad" and parts[-1].endswith(".py"):
                member = m
                break
        if member is None:
            print("源码包里没有找到 vgamepad 目录")
            return 1
        print(f"找到模块目录: {member.name.rsplit('/', 1)[0]}")

        if args.dry:
            print("（--dry）不实际安装")
            return 0

        # 清理旧版本
        old = os.path.join(dest, "vgamepad")
        if os.path.isdir(old):
            shutil.rmtree(old, ignore_errors=True)

        count = 0
        for m in t.getmembers():
            parts = m.name.split("/")
            if len(parts) >= 3 and parts[1] == "vgamepad":
                target = os.path.join(dest, *parts[1:])
                if m.isdir():
                    os.makedirs(target, exist_ok=True)
                elif m.isfile():
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with t.extractfile(m) as fsrc, open(target, "wb") as fdst:
                        shutil.copyfileobj(fsrc, fdst)
                    count += 1
        print(f"已复制 {count} 个文件到 {old}")

    # 验证
    try:
        import importlib

        importlib.invalidate_caches()
        import vgamepad as vg

        p = vg.VX360Gamepad()
        p.reset()
        p.update()
        print("验证通过：虚拟手柄创建 + reset + update 都成功")
        print("\n现在可以把手柄后端打开了：")
        print("  configs/app.yaml 里设 input.backend: gamepad")
        print("  或 python -m bso_gi capabilities 确认")
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"验证失败: {e}")
        print("可能缺少 ViGEmBus 驱动。检查：python tools/gamepad_setup.py")
        return 1


if __name__ == "__main__":
    sys.exit(main())
