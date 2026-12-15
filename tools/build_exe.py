#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""一键构建 BsoGI.exe（PyInstaller one-dir）。

做的事：
1. 检查 PyInstaller（缺就提示安装；`--install-pyinstaller` 可自动 pip install）；
2. 找 PP-OCRv5 模型（AP_LITE_OCR_MODEL / models/ppocrv5 / E:\\YanYunHelper... / F:\\BsoGI\\Models），
   复制到 build/_bundle/models/ppocrv5（约 22MB；det/rec 必需，cls 可选，字典必需）；
3. 调 PyInstaller 用仓库根目录的 BsoGI.spec 构建 one-dir：
   dist/BsoGI/BsoGI.exe + dist/BsoGI/_internal/
4. 打印产物路径、体积与下一步提示。

用法::

    E:\\sd-stack\\venv310\\Scripts\\python.exe tools\\build_exe.py
    ... tools\\build_exe.py --install-pyinstaller
    ... tools\\build_exe.py --allow-missing-ocr

说明：构建产物不进 git（.gitignore 已忽略 dist/ 与 build/）；BsoGI.spec 与
tools/win_version_info.txt 进 git。运行时 logs/ configs/ templates/ assets/ 放 exe 同级，
只读资源在 _internal（bso_gi/paths.py 处理复制与覆盖）。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = os.path.join(ROOT, "BsoGI.spec")
DIST_DIR = os.path.join(ROOT, "dist")
WORK_DIR = os.path.join(ROOT, "build")
BUNDLE_MODEL = os.path.join(WORK_DIR, "_bundle", "models", "ppocrv5")

#: 模型候选目录（含 det/rec 的那一级）
MODEL_CANDIDATES = [
    os.environ.get("AP_LITE_OCR_MODEL", ""),
    os.path.join(ROOT, "models", "ppocrv5"),
    r"E:\YanYunHelper\_internal\onnxocr\models\ppocrv5",
    r"F:\BsoGI\Models\ppocrv5",
]


def _find_model() -> str:
    for cand in MODEL_CANDIDATES:
        if not cand:
            continue
        if (os.path.exists(os.path.join(cand, "det", "det.onnx"))
                and os.path.exists(os.path.join(cand, "rec", "rec.onnx"))):
            return os.path.abspath(cand)
    return ""


def _prepare_model(allow_missing: bool) -> str:
    src = _find_model()
    if not src:
        if allow_missing:
            print("!! 未找到 ppocrv5 模型，继续构建（OCR 将不可用）")
            return ""
        raise SystemExit(
            "找不到 PP-OCRv5 模型（需要 det/det.onnx、rec/rec.onnx、ppocrv5_dict.txt）。\n"
            "  请把模型放到 models/ppocrv5/，或设置环境变量 AP_LITE_OCR_MODEL 指向模型目录。\n"
            "  已知位置（自动尝试）:\n    "
            + "\n    ".join(p for p in MODEL_CANDIDATES if p)
            + "\n  确实要无 OCR 构建：加 --allow-missing-ocr"
        )
    dst = BUNDLE_MODEL
    if os.path.isdir(dst):
        shutil.rmtree(dst, ignore_errors=True)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copytree(src, dst)
    total = 0
    for dirpath, _d, files in os.walk(dst):
        for fn in files:
            total += os.path.getsize(os.path.join(dirpath, fn))
    print(f"模型已复制: {src} -> {dst} ({total / 1024 / 1024:.1f} MB)")
    return dst


def _size_mb(path: str) -> float:
    total = 0
    for dirpath, _d, files in os.walk(path):
        for fn in files:
            try:
                total += os.path.getsize(os.path.join(dirpath, fn))
            except OSError:
                pass
    return total / 1024 / 1024


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="一键构建 BsoGI.exe（PyInstaller one-dir）")
    ap.add_argument("--install-pyinstaller", action="store_true",
                    help="未安装 PyInstaller 时自动 pip install pyinstaller")
    ap.add_argument("--allow-missing-ocr", action="store_true",
                    help="找不到 ppocrv5 模型也继续构建（不推荐）")
    ap.add_argument("--skip-clean", action="store_true", help="不清理 build/dist 缓存（更快）")
    args = ap.parse_args(argv)

    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        if args.install_pyinstaller:
            cmd = [sys.executable, "-m", "pip", "install", "pyinstaller"]
            print("安装 PyInstaller:", " ".join(cmd))
            rc = subprocess.call(cmd)
            if rc != 0:
                print("pip install pyinstaller 失败")
                return rc
        else:
            print("未安装 PyInstaller。请先运行（或加 --install-pyinstaller）：")
            print(f'  "{sys.executable}" -m pip install pyinstaller')
            return 2

    if not os.path.exists(SPEC):
        print(f"找不到 {SPEC}")
        return 2
    if not os.path.exists(os.path.join(ROOT, "assets", "bso.ico")):
        print("找不到 assets/bso.ico（窗口/任务管理器图标）")
        return 2

    _prepare_model(args.allow_missing_ocr)

    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm",
           "--distpath", DIST_DIR, "--workpath", WORK_DIR]
    if not args.skip_clean:
        cmd.append("--clean")
    cmd.append(SPEC)
    print("运行:", " ".join(cmd))
    rc = subprocess.call(cmd, cwd=ROOT)
    if rc != 0:
        print(f"PyInstaller 失败（exit={rc}）")
        return rc

    exe = os.path.join(DIST_DIR, "BsoGI", "BsoGI.exe")
    if not os.path.exists(exe):
        print(f"构建结束但没找到 {exe}")
        return 1
    total = _size_mb(os.path.join(DIST_DIR, "BsoGI"))
    exe_mb = os.path.getsize(exe) / 1024 / 1024
    print("=" * 62)
    print(f"构建完成：{exe}")
    print(f"体积：dist/BsoGI = {total:.1f} MB（BsoGI.exe {exe_mb:.1f} MB + _internal）")
    print(f"启动测试：\"{exe}\"")
    print("分发：把 dist/BsoGI 整个目录压缩成 zip；不要只发 BsoGI.exe。")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(main())
