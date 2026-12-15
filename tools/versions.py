"""双版本安装管理：官网版 / B服版 的路径识别与切换。

背景：这台机器装了两份《蓝色星原：旅谣》，**exe 名完全一样**
（都叫 `AzurPromilia.exe`），只靠窗口标题和类名分不出来。

| 版本 | 安装目录 | 版本号 | 说明 |
|---|---|---|---|
| 官网版 | `E:\\AzurPromilia` | 1.0.2.2 | 蛮啾官方客户端 |
| B服版 | `F:\\AzurPromilia bilibili` | 1.0.2.3 | B 站登录（mj_sdk + BLPlatform64） |

这个工具做三件事：
1. **探测**：扫注册表和盘符，认出装了几份、各自完整不完整
2. **切换**：改 `configs/app.yaml` 的 `window.path_hints` + `configs/tasks/open_game.yaml`
3. **体检**：检查目标版本的主程序在不在（官网版常见的"只装了启动器"）

用法::

    python tools/versions.py                 # 列出所有安装
    python tools/versions.py --use official  # 切到官网版
    python tools/versions.py --use bilibili  # 切到 B服版
    python tools/versions.py --use auto      # 两版都认
"""
from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

KNOWN = {
    "official": {"label": "官网版", "root": r"E:\AzurPromilia", "tag": "official"},
    "bilibili": {"label": "B服版", "root": r"F:\AzurPromilia bilibili", "tag": "bilibili"},
}


def scan_installs() -> list[dict]:
    """扫注册表找出所有《蓝色星原》安装。"""
    out = []
    keys = (
        r"HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*",
        r"HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*",
        r"HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*",
    )
    try:
        import winreg
    except ImportError:  # pragma: no cover
        return out

    seen = set()
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for sub in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                    r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"):
            try:
                h = winreg.OpenKey(root, sub)
            except OSError:
                continue
            for i in range(winreg.QueryInfoKey(h)[0]):
                try:
                    name = winreg.EnumKey(h, i)
                    sk = winreg.OpenKey(h, name)
                except OSError:
                    continue
                try:
                    try:
                        display = winreg.QueryValueEx(sk, "DisplayName")[0]
                    except OSError:
                        continue
                    if "星原" not in display and "Promilia" not in display:
                        continue
                    try:
                        loc = winreg.QueryValueEx(sk, "InstallLocation")[0]
                    except OSError:
                        loc = ""
                    try:
                        ver = winreg.QueryValueEx(sk, "DisplayVersion")[0]
                    except OSError:
                        ver = ""
                finally:
                    winreg.CloseKey(sk)
                if loc in seen:
                    continue
                seen.add(loc)
                out.append({"display": display, "version": ver, "root": loc})
            winreg.CloseKey(h)
    return out


def inspect(root: str) -> dict:
    """检查一份安装的完整性。"""
    info = {"root": root, "exists": os.path.isdir(root)}
    if not info["exists"]:
        return info

    game_dir = os.path.join(root, "AzurPromilia_Game")
    info["game_dir"] = os.path.isdir(game_dir)
    exe = os.path.join(game_dir, "AzurPromilia.exe")
    info["exe"] = os.path.exists(exe)
    info["exe_path"] = exe if info["exe"] else ""

    # 版本目录 + 启动器
    info["launcher"] = ""
    info["version_dir"] = ""
    if os.path.isdir(root):
        vers = [d for d in os.listdir(root)
                if os.path.isdir(os.path.join(root, d)) and d.count(".") == 3]
        if vers:
            vers.sort()
            vd = os.path.join(root, vers[-1])
            info["version_dir"] = vd
            lp = os.path.join(vd, "launcher.exe")
            info["launcher"] = lp if os.path.exists(lp) else ""

    # 体积（官网版常见的"只装了启动器"就是体积特别小）
    # 注意：保留两位小数。保留一位时 40MB 会被四舍五入成 0.0 GB，
    # 看起来像"空目录"，判断完整性时会出错。
    total = 0
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(dirpath, f))
            except OSError:
                pass
    info["size_gb"] = round(total / (1024 ** 3), 2)

    # 渠道特征
    plugins = os.path.join(game_dir, "AzurPromilia_Data", "Plugins")
    info["has_bili_sdk"] = os.path.isdir(os.path.join(plugins, "mj_sdk", "BLPlatform64"))
    info["has_ace"] = os.path.isdir(os.path.join(game_dir, "AntiCheatExpert"))
    info["complete"] = info["exe"] and info["size_gb"] > globals().get("COMPLETE_GB", 20)  # 体积阈值(GB)
    return info


def apply_choice(choice: str) -> int:
    """切换版本：改 app.yaml 的 path_hints 和 open_game.yaml。"""
    import yaml

    if choice == "auto":
        hint = []
        launcher = ""
        exe = ""
    elif choice in KNOWN:
        k = KNOWN[choice]
        info = inspect(k["root"])
        hint = [k["root"].lower() + "\\"]
        launcher = info.get("launcher", "")
        exe = info.get("exe_path", "")
        if not info.get("complete"):
            print(f"!! 警告：{k['label']} 不完整"
                  f"（主程序 {'有' if info.get('exe') else '缺失'}，{info.get('size_gb')} GB）")
    else:
        print(f"未知选项 {choice}，可选: {', '.join(list(KNOWN) + ['auto'])}")
        return 1

    # app.yaml
    apath = os.path.join(ROOT, "configs", "app.yaml")
    data = {}
    if os.path.exists(apath):
        with open(apath, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    data.setdefault("window", {})["path_hints"] = hint
    with open(apath, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
    print(f"app.yaml: window.path_hints = {hint or '[]（两版都认）'}")

    # open_game.yaml
    opath = os.path.join(ROOT, "configs", "tasks", "open_game.yaml")
    ocfg = {}
    if os.path.exists(opath):
        with open(opath, encoding="utf-8") as f:
            ocfg = yaml.safe_load(f) or {}
    if launcher:
        ocfg["launcher"] = launcher
    if exe:
        ocfg["game_exe"] = exe
    with open(opath, "w", encoding="utf-8") as f:
        yaml.safe_dump(ocfg, f, allow_unicode=True, sort_keys=False)
    if launcher:
        print(f"open_game.yaml: launcher = {launcher}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("versions", description="双版本安装管理")
    ap.add_argument("--use", choices=list(KNOWN) + ["auto"], help="切到哪个版本")
    args = ap.parse_args(argv)

    installs = scan_installs()
    print("=" * 74)
    print(" 检测到的安装")
    print("=" * 74)
    if not installs:
        print(" 注册表里没找到《蓝色星原：旅谣》")
        return 1

    rows = []
    for it in installs:
        info = inspect(it["root"])
        tag = "?"
        for k, v in KNOWN.items():
            if os.path.normcase(v["root"]) == os.path.normcase(it["root"]):
                tag = v["label"]
        rows.append((it, info, tag))

    for it, info, tag in rows:
        state = "完整" if info.get("complete") else "不完整"
        print(f"\n [{tag}] {it['display']}  {it['version']}")
        print(f"   目录      {it['root']}")
        print(f"   主程序    {'有' if info.get('exe') else '缺失'}  {info.get('exe_path', '')}")
        print(f"   启动器    {info.get('launcher') or '缺失'}")
        print(f"   体积      {info.get('size_gb', 0)} GB   [{state}]")
        extra = []
        if info.get("has_bili_sdk"):
            extra.append("B站SDK")
        if info.get("has_ace"):
            extra.append("ACE反作弊")
        if extra:
            print(f"   特征      {' / '.join(extra)}")

    print("\n" + "=" * 74)
    if args.use:
        return apply_choice(args.use)

    complete = [(t, i) for _it, i, t in rows if i.get("complete")]
    if complete:
        print(f" 可用的完整版本: {', '.join(t for t, _ in complete)}")
    else:
        print(" 没有一份安装是完整的（主程序缺失或体积过小）")
    print("\n 切换：python tools\\versions.py --use official|bilibili|auto")
    return 0


if __name__ == "__main__":
    sys.exit(main())
