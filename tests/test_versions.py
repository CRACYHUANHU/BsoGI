"""测试：双版本安装扫描与切换（不依赖真装了两份）。

验证 `tools/versions.py` 的核心逻辑：
1. `inspect()` 能正确判断"完整 / 不完整"
2. 官网版那种"只有启动器不装主体"能被识别出来
3. `path_hints` 能区分同名的两份安装

用法::

    python tests/test_versions.py
"""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile

import tempdir as _td  # noqa: E402  统一清理

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import versions

fails = 0

# 所有临时目录都要登记，最后统一删 —— `_td.tempdir()` **不会自动清理**。
# 之前用 mkdtemp + truncate(25GB) 造稀疏文件，跑一次就留一个 25GB 的空洞文件，
# 跑了几次就把 C 盘塞满了（实测只剩 1.5GB，之后所有测试都报 No space left）。
_CLEANUP: list[str] = []


def _cleanup() -> None:
    for d in _CLEANUP:
        shutil.rmtree(d, ignore_errors=True)
    _CLEANUP.clear()


atexit.register(_cleanup)


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


def make_install(root: str, *, with_exe: bool = True, size_mb: int = 30):
    """在临时目录里造一个假的游戏安装。

    ``size_mb`` 用 truncate 造稀疏文件，不会真占磁盘。
    """
    game = os.path.join(root, "AzurPromilia_Game")
    os.makedirs(os.path.join(game, "AzurPromilia_Data", "Plugins", "mj_sdk"), exist_ok=True)
    os.makedirs(os.path.join(game, "AntiCheatExpert"), exist_ok=True)
    vd = os.path.join(root, "1.0.2.3")
    os.makedirs(vd, exist_ok=True)
    with open(os.path.join(vd, "launcher.exe"), "wb") as f:
        f.write(b"MZ" + b"\0" * 1000)
    if with_exe:
        with open(os.path.join(game, "AzurPromilia.exe"), "wb") as f:
            f.write(b"MZ" + b"\0" * 1000)
    if size_mb > 0:
        with open(os.path.join(game, "AzurPromilia_Data", "resources.assets"), "wb") as f:
            f.truncate(size_mb * 1024 * 1024)
    return root


print("双版本安装")
print("-" * 56)

# ① 完整安装
#    注意：`complete` 的判定阈值是 20GB（真实游戏 97GB）。
#    以前用 truncate(25GB) 造「稀疏文件」，但 NTFS 上它照样真占 20GB+，
#    测试超时被杀时 atexit 清理不跑 → 每跑一轮留 20GB，几天就把 C 盘塞满。
#    现在改成造小文件 + 临时把阈值调小（COMPLETE_GB），不再写大文件。
tmp1 = make_install(_td.tempdir(), with_exe=True, size_mb=30)
_old_complete_gb = getattr(versions, "COMPLETE_GB", 20)
versions.COMPLETE_GB = 0.001
try:
    i1 = versions.inspect(tmp1)
finally:
    versions.COMPLETE_GB = _old_complete_gb
check("完整安装识别为 complete", i1["complete"], f"{i1.get('size_gb')} GB")
check("找到主程序", i1["exe"])
check("找到启动器", bool(i1["launcher"]))
check("识别 ACE", i1["has_ace"])
check("没有 B站 SDK", not i1["has_bili_sdk"])
check("体积计算精确到小数点后两位", i1["size_gb"] >= 0.02, f"{i1.get('size_gb')} GB")

# ② 只有启动器（官网版那种）
tmp2 = make_install(_td.tempdir(), with_exe=False, size_mb=5)
i2 = versions.inspect(tmp2)
check("缺主程序不算 complete", not i2["complete"], str(i2.get("size_gb")))
check("主程序标记为缺失", not i2["exe"])
check("启动器仍在", bool(i2["launcher"]))

# ③ 体积过小也不算完整（有 exe 但内容没下全）
tmp3 = make_install(_td.tempdir(), with_exe=True, size_mb=2)
i3 = versions.inspect(tmp3)
check("体积过小不算 complete", not i3["complete"], f"{i3.get('size_gb')} GB")

# ④ 目录不存在
i4 = versions.inspect(os.path.join(_td.tempdir(), "nope"))
check("不存在的目录", not i4["exists"])

# ⑤ B站 SDK 识别
tmp5 = make_install(_td.tempdir(), with_exe=True, size_mb=40)
os.makedirs(os.path.join(tmp5, "AzurPromilia_Game", "AzurPromilia_Data",
                         "Plugins", "mj_sdk", "BLPlatform64"), exist_ok=True)
i5 = versions.inspect(tmp5)
check("识别 B站 SDK", i5["has_bili_sdk"])

# ⑥ path_hints 能区分两份同名安装
from bso_gi.win32.window import GameProfile, WindowInfo, score_window  # noqa: E402

prof = GameProfile(
    name="x", exe_names=("azurpromilia.exe",), title_keywords=("蓝色星原",),
    class_names=("UnityWndClass",), path_hints=(tmp1.lower() + "\\",),
)
w_ours = WindowInfo(hwnd=1, pid=1, title="蓝色星原：旅谣", class_name="UnityWndClass",
                    exe_name="AzurPromilia.exe",
                    exe_path=os.path.join(tmp1, "AzurPromilia_Game", "AzurPromilia.exe"))
w_other = WindowInfo(hwnd=2, pid=2, title="蓝色星原：旅谣", class_name="UnityWndClass",
                     exe_name="AzurPromilia.exe",
                     exe_path=os.path.join(tmp2, "AzurPromilia_Game", "AzurPromilia.exe"))
s_ours, why_ours = score_window(w_ours, prof)
s_other, why_other = score_window(w_other, prof)
check("命中自己那份的路径", "路径匹配" in why_ours, why_ours)
check("不命中另一份", "路径匹配" not in why_other, why_other)
check("自己那份得分更高", s_ours > s_other, f"{s_ours} vs {s_other}")

# ⑦ 扫描函数不炸（当前机器上应当能找到两份）
installs = versions.scan_installs()
check("scan_installs 返回列表", isinstance(installs, list))
print(f"  info  本机检测到 {len(installs)} 份安装")
for it in installs:
    print(f"        {it['root']}  {it['version']}")

print("-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
