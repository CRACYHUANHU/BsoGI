# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller one-dir 打包配置（BsoGI.exe）。

用法（推荐走一键脚本，它会先准备模型/校验环境）::

    E:\\sd-stack\\venv310\\Scripts\\python.exe devtools\\build_exe.py

也可直接::

    E:\\sd-stack\\venv310\\Scripts\\python.exe -m PyInstaller --noconfirm --clean BsoGI.spec

产物：dist/BsoGI/BsoGI.exe + dist/BsoGI/_internal/（只读资源、运行库）
可写数据（logs/ configs/ templates/ assets/）运行时放 exe 同级，由 bso_gi.paths 处理。
"""
import os

from PyInstaller.utils.hooks import collect_all, collect_dynamic_libs, collect_submodules

ROOT = os.path.abspath(SPECPATH)

# ── 随包资源（--add-data）───────────────────────────────────────────────
datas = []
for _src, _dest in (
    (os.path.join(ROOT, "assets"), "assets"),
    (os.path.join(ROOT, "templates"), "templates"),
    (os.path.join(ROOT, "configs"), "configs"),
    (os.path.join(ROOT, "tools"), "tools"),   # gui_widgets.py 等 GUI 运行期需要的脚本/模块
    (os.path.join(ROOT, "LICENSE"), "."),
    (os.path.join(ROOT, "README.md"), "."),
):
    if os.path.exists(_src):
        datas.append((_src, _dest))

# ppocrv5 模型：build_exe.py 会复制到 build/_bundle/models/ppocrv5；也允许放仓库 models/ppocrv5
_model_src = os.path.join(ROOT, "build", "_bundle", "models", "ppocrv5")
if not os.path.isdir(_model_src):
    _model_src = os.path.join(ROOT, "models", "ppocrv5")
if os.path.isdir(_model_src):
    datas.append((_model_src, "models/ppocrv5"))
else:
    print("!! 警告：没有找到 ppocrv5 模型（build/_bundle/models/ppocrv5 或 models/ppocrv5）；"
          "打包后 OCR 将不可用。请先运行 devtools/build_exe.py 或把模型放到 models/ppocrv5。")

binaries = []
hiddenimports = collect_submodules("bso_gi") + [
    "gui_tk",
    "gui_widgets",
    "PIL.Image",
    "PIL.ImageTk",
    "tkinter",
]

# onnxruntime：只用官方 hook 收集 capi 的 provider dll，**不要 collect_all**
# （collect_all 会把 onnxruntime.transformers 等全拉进来，连带 torch/transformers 2GB+）
hiddenimports += ["onnxruntime", "onnxruntime.capi._pybind_state"]
try:
    binaries += collect_dynamic_libs("onnxruntime")
except Exception as _e:  # noqa: BLE001
    print(f"!! collect_dynamic_libs(onnxruntime) 失败（忽略）: {_e}")

# 其余第三方包：收集子模块/数据/动态库（dxcam 带 d3d11 pyd/dll；PIL 带 ImageTk）
for _pkg in ("cv2", "PIL", "yaml", "psutil", "dxcam", "mss", "comtypes"):
    try:
        _d, _b, _h = collect_all(_pkg)
        datas += _d
        binaries += _b
        hiddenimports += _h
    except Exception as _e:  # noqa: BLE001
        print(f"!! collect_all({_pkg}) 失败（忽略）: {_e}")

a = Analysis(
    [os.path.join(ROOT, "start.py")],
    pathex=[ROOT, os.path.join(ROOT, "tools")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "PySide6", "PyQt5", "PyQt6", "scipy", "matplotlib", "pandas", "pytest",
        "IPython", "notebook", "torch", "torchvision", "tensorflow", "sklearn",
        "sympy", "transformers", "tokenizers", "skimage", "timm", "llvmlite",
        "numba", "altair", "pydantic", "onnxruntime.transformers",
        "onnxruntime.tools", "onnxruntime.quantization", "onnxruntime.datasets",
        "onnxruntime.backend",
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="BsoGI",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,              # --windowed / --noconsole
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[os.path.join(ROOT, "assets", "bso.ico")],
    version=os.path.join(ROOT, "tools", "win_version_info.txt"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="BsoGI",
)
