"""检查 vgamepad 的构建依赖是否齐全，并给出安装建议。

背景：`vgamepad` 在 PyPI 上**只有源码包**（没有 wheel），装它要能跑
`setup.py`，也就是需要 `setuptools` + `wheel`。离线安装时还容易卡在
`--no-build-isolation` 的构建后端上。

用法::

    python tools/gamepad_setup.py            # 只看状态
    python tools/gamepad_setup.py --check    # 只检查不安装（同上看）
"""
from __future__ import annotations

import argparse
import importlib
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _have(mod: str) -> bool:
    return importlib.util.find_spec(mod) is not None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("gamepad-setup", description="手柄后端环境检查")
    ap.parse_args(argv)

    print("=" * 60)
    print(" 手柄后端（gamepad）环境检查")
    print("=" * 60)

    ok = True

    # ① 驱动
    svc = None
    try:
        import subprocess

        r = subprocess.run(["sc", "query", "ViGEmBus"], capture_output=True, text=True, timeout=10)
        svc = "RUNNING" if "RUNNING" in (r.stdout or "") else ("存在" if r.returncode == 0 else None)
    except Exception:  # noqa: BLE001
        pass
    print(f" ViGEmBus 驱动 : {svc or '未安装'}")
    if not svc:
        ok = False
        print("   → 需要手动安装 ViGEmBus：https://github.com/nefarius/ViGEmBus/releases")

    # ② vgamepad
    has_vg = _have("vgamepad")
    print(f" vgamepad 包   : {'已安装' if has_vg else '未安装'}")
    if has_vg:
        try:
            import vgamepad as vg

            p = vg.VX360Gamepad()
            p.reset()
            p.update()
            print("   创建虚拟手柄   : 成功")
        except Exception as e:  # noqa: BLE001
            ok = False
            print(f"   创建虚拟手柄   : 失败 {e}")
    else:
        print("   注意：PyPI 上 vgamepad **只有源码包**，安装需要 setuptools + wheel")

    # ③ 构建依赖
    st = _have("setuptools")
    wh = _have("wheel")
    print(f" setuptools    : {'有' if st else '缺'}")
    print(f" wheel         : {'有' if wh else '缺'}")

    # ④ 离线包
    wheels = os.path.join(ROOT, "_wheels")
    pkgs = [f for f in os.listdir(wheels) if "vgamepad" in f.lower()] if os.path.isdir(wheels) else []
    print(f" 本地安装包     : {', '.join(pkgs) if pkgs else '没有（跑 tools/fetch_sdist.py vgamepad）'}")

    print("=" * 60)
    if not has_vg:
        print("\n安装步骤：")
        if not pkgs:
            print(f'  1. python "{os.path.join(ROOT, "tools", "fetch_sdist.py")}" vgamepad')
        else:
            print("  1. 源码包已就绪")
        print('  2. "%PY%" -m pip install vgamepad          # 联网装')
        print('     离线: "%PY%" -m pip install --no-index --find-links _wheels '
              '--no-build-isolation vgamepad')
        print("  3. 重跑本工具确认")
        return 0 if ok else 2

    print("\n手柄后端已就绪。可以在 app.yaml 里设 input.backend: gamepad")
    return 0


if __name__ == "__main__":
    sys.exit(main())
