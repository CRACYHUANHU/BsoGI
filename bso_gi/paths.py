"""路径解析：源码运行与 PyInstaller 冻结（one-dir）通用。

冻结（``PyInstaller --onedir``）布局::

    BsoGI/
      BsoGI.exe                ← 可写根 APP_DIR（exe 同级：logs/ configs/ templates/ assets/）
      _internal/               ← sys._MEIPASS = 只读资源根 BUNDLE_DIR
        configs/ templates/ assets/ tools/ models/ppocrv5/ ...

- **可写数据**（logs/、用户改的 configs/、用户采集/覆盖的 templates/、assets/）放 exe 同级；
- **只读资源**（打包进去的 configs/ templates/ assets/ tools/ models/）在 ``_internal``；
- 启动时 :func:`ensure_user_data` 把 ``_MEIPASS`` 里的 configs/templates/assets
  **只补缺失**地复制到 exe 同级（不覆盖用户已改的文件，升级时新增的默认文件会被补进来）；
- OCR 模型（约 22MB）较大，默认直接从 ``_MEIPASS/models/ppocrv5`` 读取；用户也可在
  exe 同级放一份 ``models/ppocrv5`` 覆盖（``find_ppocr_model`` 优先外部）。

源码运行时 ``APP_DIR == BUNDLE_DIR == 仓库根``，行为与以前完全一致。
"""
from __future__ import annotations

import os
import shutil
import sys
from typing import Optional


def is_frozen() -> bool:
    """是否运行在 PyInstaller 冻结环境（``sys.frozen`` / ``sys._MEIPASS``）。"""
    return bool(getattr(sys, "frozen", False)) or bool(getattr(sys, "_MEIPASS", ""))


#: 打包时的源码根（bso_gi/paths.py 的上两级）；冻结后仅作兜底，不用于写
_SOURCE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: 只读资源根：冻结 = sys._MEIPASS（one-dir 的 _internal）；源码 = 仓库根
BUNDLE_DIR = (os.path.abspath(getattr(sys, "_MEIPASS"))
              if is_frozen() and getattr(sys, "_MEIPASS", "")
              else _SOURCE_ROOT)

#: 可写根：冻结 = exe 同级目录；源码 = 仓库根
APP_DIR = (os.path.dirname(os.path.abspath(sys.executable))
           if is_frozen() and getattr(sys, "executable", "")
           else _SOURCE_ROOT)

#: 兼容旧名：``ROOT`` 一律指可写根（exe 同级 / 仓库根）
ROOT = APP_DIR

CONFIG_DIR = os.path.join(APP_DIR, "configs")
TASK_DIR = os.path.join(CONFIG_DIR, "tasks")
LOG_DIR = os.path.join(APP_DIR, "logs")
TEMPLATE_DIR = os.path.join(APP_DIR, "templates")
ASSET_DIR = os.path.join(APP_DIR, "assets")

#: tools/ 脚本只读（源码=仓库 tools；冻结=_MEIPASS/tools）
TOOLS_DIR = os.path.join(BUNDLE_DIR, "tools")
#: OCR 模型（优先外部 exe 同级/models/ppocrv5，其次 _MEIPASS/models/ppocrv5）
MODEL_DIR = os.path.join(APP_DIR, "models", "ppocrv5")
BUNDLE_MODEL_DIR = os.path.join(BUNDLE_DIR, "models", "ppocrv5")

#: _MEIPASS 里的默认资源（用来复制到 APP_DIR）
BUNDLE_CONFIG_DIR = os.path.join(BUNDLE_DIR, "configs")
BUNDLE_TEMPLATE_DIR = os.path.join(BUNDLE_DIR, "templates")
BUNDLE_ASSET_DIR = os.path.join(BUNDLE_DIR, "assets")

_sync_done = False


def _copy_missing_tree(src: str, dst: str) -> int:
    """把 ``src`` 下**目标不存在**的文件复制到 ``dst``（不覆盖用户文件）。返回复制数。"""
    if not os.path.isdir(src):
        return 0
    copied = 0
    for dirpath, _dirnames, filenames in os.walk(src):
        rel = os.path.relpath(dirpath, src)
        out_dir = dst if rel == "." else os.path.join(dst, rel)
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError:
            continue
        for fn in filenames:
            s = os.path.join(dirpath, fn)
            d = os.path.join(out_dir, fn)
            if os.path.exists(d):
                continue
            try:
                shutil.copy2(s, d)
                copied += 1
            except OSError:
                pass
    return copied


def ensure_user_data(force: bool = False) -> int:
    """冻结运行时：创建可写目录，并把 _MEIPASS 的 configs/templates/assets
    只补缺失地复制到 exe 同级。源码运行直接返回 0。

    返回本次复制的文件数（并发/重复调用安全：只跑一次，除非 force=True）。
    """
    global _sync_done
    if not is_frozen():
        return 0
    if _sync_done and not force:
        return 0
    _sync_done = True
    copied = 0
    for base in (APP_DIR, CONFIG_DIR, TASK_DIR, LOG_DIR, TEMPLATE_DIR, ASSET_DIR,
                 os.path.join(LOG_DIR, "frames")):
        try:
            os.makedirs(base, exist_ok=True)
        except OSError:
            pass
    for src, dst in ((BUNDLE_CONFIG_DIR, CONFIG_DIR),
                     (BUNDLE_TEMPLATE_DIR, TEMPLATE_DIR),
                     (BUNDLE_ASSET_DIR, ASSET_DIR)):
        copied += _copy_missing_tree(src, dst)
    return copied


def resource_path(*parts: str) -> str:
    """资源路径（源码 = 仓库根；冻结 = _MEIPASS）。"""
    return os.path.join(BUNDLE_DIR, *parts)


def app_path(*parts: str) -> str:
    """可写数据路径（源码 = 仓库根；冻结 = exe 同级）。"""
    return os.path.join(APP_DIR, *parts)


def find_model_dir() -> Optional[str]:
    """找可用的 ppocrv5 模型目录（含 det/rec onnx）。"""
    cands = [os.environ.get("AP_LITE_OCR_MODEL", ""), MODEL_DIR, BUNDLE_MODEL_DIR]
    for c in cands:
        if c and os.path.exists(os.path.join(c, "det", "det.onnx")) and \
                os.path.exists(os.path.join(c, "rec", "rec.onnx")):
            return c
    return None


__all__ = [
    "is_frozen", "BUNDLE_DIR", "APP_DIR", "ROOT", "CONFIG_DIR", "TASK_DIR",
    "LOG_DIR", "TEMPLATE_DIR", "ASSET_DIR", "TOOLS_DIR", "MODEL_DIR",
    "BUNDLE_MODEL_DIR", "BUNDLE_CONFIG_DIR", "BUNDLE_TEMPLATE_DIR",
    "BUNDLE_ASSET_DIR", "ensure_user_data", "resource_path", "app_path",
    "find_model_dir",
]
