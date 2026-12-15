# BsoGI.exe 打包与分发（PyInstaller one-dir）

> 目标：把 BsoGI 打成可发给别人用的 Windows 程序 —— 任务管理器里显示 **BsoGI** + 图标，
> 目标机**不需要装 Python**；配置/日志在 exe 同级可写；只读资源随包放在 `_internal/`。
>
> 当前构建（2026-12-15，PyInstaller 6.22.3，Python 3.10.11）：
> - 产物：`dist/BsoGI/BsoGI.exe`（8.2 MB）+ `dist/BsoGI/_internal/`
> - 整包体积：**260.3 MB**（272,950,508 字节；已清理测试产生的 logs/configs 副本后）
> - 类型：one-dir（**不是** one-file），`--windowed`（无控制台），图标 `assets/bso.ico`

---

## 0. 一页速查

```powershell
# 1) 装 PyInstaller（只需一次；也可让 build_exe.py 自动装）
E:\sd-stack\venv310\Scripts\python.exe -m pip install pyinstaller

# 2) 一键构建（自动准备 PP-OCRv5 模型 → 调 PyInstaller 用 BsoGI.spec）
cd F:\GAMES\BsoGI
E:\sd-stack\venv310\Scripts\python.exe tools\build_exe.py

# 3) 启动测试
.\dist\BsoGI\BsoGI.exe

# 4) 分发：把整个 dist\BsoGI 压成 zip（不要只发 BsoGI.exe）
Compress-Archive -Path dist\BsoGI -DestinationPath dist\BsoGI-v1.0.0-win64.zip
```

`devtools/build_exe.py` 参数：`--install-pyinstaller`（缺 PyInstaller 时自动 pip 安装）、
`--allow-missing-ocr`（找不到模型也继续，不推荐）、`--skip-clean`（不清理 PyInstaller 缓存）。

---

## 1. 构建环境与前置条件

| 项 | 要求 / 本机实际 |
|---|---|
| 源码 | `F:\GAMES\BsoGI`（入口 `start.py` / `start.bat`，GUI `tools/gui_tk.py`） |
| Python | 3.10 64-bit（本机 `E:\sd-stack\venv310\Scripts\python.exe`，3.10.11） |
| PyInstaller | 6.22.3（`pip install pyinstaller`；本机已装） |
| 运行依赖 | numpy 1.26.2、opencv-python 4.11、Pillow 9.5、PyYAML 6.0.3、psutil 5.9.5、onnxruntime 1.23.2、dxcam 0.3.0、mss 10.2.0、comtypes 1.5.0、tkinter（3.10 自带） |
| 图标 | `assets/bso.ico`（已存在；窗口图标也用 `assets/` 下的 png） |
| PP-OCRv5 模型 | 需要 `det/det.onnx`、`rec/rec.onnx`、`ppocrv5_dict.txt`（`cls/cls.onnx` 可选）。自动查找顺序：`AP_LITE_OCR_MODEL` → `models/ppocrv5` → `E:\YanYunHelper\_internal\onnxocr\models\ppocrv5` → `F:\BsoGI\Models\ppocrv5`。`build_exe.py` 会把找到的模型复制到 `build/_bundle/models/ppocrv5` 再打进包。 |
| 模型体积 | 约 20.9 MB（det 4.7MB + rec 15.8MB + cls 0.6MB + 字典 0.09MB） |

> 模型不在 git 仓库里（大文件）；在别的机器上构建时，把 PP-OCRv5 模型放到
> `models/ppocrv5/` 或设 `AP_LITE_OCR_MODEL` 指向模型目录，再跑 `devtools/build_exe.py` 即可。
> 不打包 OCR 模型也能启动 GUI（`--allow-missing-ocr`），但任务里的 OCR 识别会不可用。

---

## 2. 构建做了什么

### 2.1 `BsoGI.spec`（仓库根，已进 git）

- 入口：`start.py`；**one-dir**：`EXE(..., exclude_binaries=True)` + `COLLECT(..., name="BsoGI")`
  → `dist/BsoGI/BsoGI.exe` + `dist/BsoGI/_internal/`。
- `console=False`（`--windowed` / `--noconsole`）、`name="BsoGI"`、`icon="assets/bso.ico"`、
  `version="tools/win_version_info.txt"`（任务管理器/文件属性里显示 BsoGI 与文件描述）。
- `--add-data` 随包资源：`assets/`、`templates/`、`configs/`、`tools/`、`LICENSE`、`README.md`、
  `models/ppocrv5/` → 全部落在 `_internal/` 下。
- 动态导入：`collect_submodules("bso_gi")`（`registry` 是静态 import，但任务/子模块全收集更稳）+
  `hiddenimports` 加入 `gui_tk`、`gui_widgets`、`PIL.Image`、`PIL.ImageTk`、`tkinter`、
  `onnxruntime`、`onnxruntime.capi._pybind_state`。
- 第三方收集：
  - `onnxruntime`：**不要 `collect_all`**（会把 `onnxruntime.transformers` 拉进来，连带
    torch/transformers 2GB+）；只用官方 hook / `collect_dynamic_libs("onnxruntime")` 收集
    `capi` 的 dll/pyd（`onnxruntime.dll`、`onnxruntime_providers_shared.dll`、
    `onnxruntime_pybind11_state.pyd`）。
  - `cv2`、`PIL`、`yaml`、`psutil`、`dxcam`、`mss`、`comtypes`：`collect_all` 收全。
- `excludes`：PySide6/PyQt、scipy、matplotlib、pandas、pytest、torch/torchvision、transformers、
  tokenizers、skimage、timm、llvmlite、numba、altair、pydantic 等未用的大件。
- 构建脚本 `devtools/build_exe.py` 先复制模型，再执行：
  `python -m PyInstaller --noconfirm --clean --distpath dist --workpath build BsoGI.spec`。

### 2.2 产物结构

```
dist/BsoGI/
  BsoGI.exe                 ← 8.2 MB，带图标/版本信息；进程名 BsoGI
  _internal/                ← sys._MEIPASS（只读资源 + 运行库，约 252 MB）
    assets/ templates/ configs/ tools/ models/ppocrv5/
    cv2/ numpy/ numpy.libs/ onnxruntime/ PIL/ dxcam/ mss/ comtypes/ ...
    gui_tk/ gui_widgets/（PYZ 模块）  tcl/tk 运行库  python310.dll ...
```

体积构成（近似）：`cv2` 108 MB、`numpy.libs` 36 MB、`onnxruntime` 33 MB、`models` 21 MB、
`assets` 11 MB、`PIL` 5.7 MB、`templates` 1.6 MB、`tk/tcl` ~6 MB；其余为 Python 运行库与 PYZ。
（第一版曾误用 `collect_all("onnxruntime")` 拉到 torch/llvmlite 变成 2788 MB；已改为官方 hook 方式，
现 260.3 MB。）

### 2.3 冻结后的路径（`bso_gi/paths.py`，新增）

**源码运行与 exe 运行共用一套相对路径**；`paths.py` 统一解析：

| 名称 | 源码运行 | PyInstaller 冻结（one-dir） | 用途 |
|---|---|---|---|
| `BUNDLE_DIR` | 仓库根 | `sys._MEIPASS`（`_internal/`） | 只读资源（打包进去的 configs/templates/assets/tools/models） |
| `APP_DIR` / `ROOT` | 仓库根 | **exe 所在目录**（`dist/BsoGI/`） | 可写数据：`logs/`、`configs/`、`templates/`、`assets/` |
| `CONFIG_DIR` | 根/configs | exe 同级/configs | 用户配置（可改、持久化） |
| `LOG_DIR` | 根/logs | exe 同级/logs | 日志、session、notify |
| `TEMPLATE_DIR` | 根/templates | exe 同级/templates | 模板（首次从 `_internal` 复制） |
| `ASSET_DIR` | 根/assets | exe 同级/assets | GUI 图标/背景（首次从 `_internal` 复制） |
| `TOOLS_DIR` | 根/tools | `_internal/tools` | 只读脚本（打包版 GUI 禁用外部 .py 工具） |
| 模型查找 | 仓库根/models → 本机已知路径 | **优先 exe 同级 `models/ppocrv5`** → `_internal/models/ppocrv5` → `AP_LITE_OCR_MODEL` | 外部可覆盖模型；默认直接用包内模型 |

- **启动时 `ensure_user_data()`**（`start.py` 冻结入口 / `gui_tk` 导入时 / `config.ensure_dirs()` 都会调，幂等）：
  把 `_internal/configs`、`_internal/templates`、`_internal/assets` **只补缺失**地复制到 exe 同级；
  不覆盖用户已改文件；新版本新增的默认文件会自动补进来；目录建不出来的（如无写权限）静默跳过。
- **升级**：解压新 zip 覆盖 exe 与 `_internal/` 即可；exe 同级已有 `configs/`（用户改动）、`templates/`、
  `assets/` 不会被覆盖。若想让新默认模板生效：删掉 exe 同级的对应文件（或整个 `templates/`）再启动。
- **为什么 assets/templates 也复制到 exe 同级**：GUI 与任务大量用 `ROOT/assets`、`ROOT/templates` 相对路径；
  复制到可写根后源码/exe 一套代码；`_internal` 里始终保留只读原件，可随时“覆盖复制”回来。
- 新增/改动的路径代码：`bso_gi/paths.py`（新）、`bso_gi/config.py`、`bso_gi/logger.py`（无控制台时
  不挂 stdout handler）、`bso_gi/session.py`、`bso_gi/notify.py`、`bso_gi/servers.py`、
  `bso_gi/vision/screen_state.py`、`bso_gi/vision/ocr.py`（模型搜索）、`start.py`（冻结入口）、
  `tools/gui_tk.py`（ROOT/TOOLS/资源路径、冻结时禁用外部工具脚本、提权改 ShellExecuteW runas）。
- `start.py` 冻结入口：默认直接开 GUI（不找 Python、不开子进程）；`BsoGI.exe doctor` 等参数仍走
  `bso_gi.cli.main`；`--windowed` 下 `sys.stdout/stderr` 为 None 时兜底到 `os.devnull`；
  日志由冻结入口 `setup_logging(..., log_dir=LOG_DIR, to_console=False)` 写入 exe 同级 `logs/BsoGI-YYYYMMDD.log`。

---

## 3. 本次构建验证记录（2026-12-15）

- `E:\sd-stack\venv310\Scripts\python.exe tools\build_exe.py` → 成功；`dist/BsoGI = 260.3 MB`
  （`BsoGI.exe` 8.2 MB + `_internal`）。构建耗时约 25 秒（不含首次 pip 安装）。
- 启动 `dist\BsoGI\BsoGI.exe`：
  - 进程名 `BsoGI`（`Get-Process` 显示 `BsoGI.exe`），响应正常，工作集约 79 MB；
  - 主窗口标题 `BsoGI · 蓝色星原：旅谣 助手`（TkTopLevel，窗口正常显示，见截图验证）；
  - 冻结日志 `dist/BsoGI/logs/BsoGI-20261215.log` 记录：
    `gui_tk 任务列表：注册 10 个任务` / `gui_tk 任务卡片：已显示 8 张`（隐藏 2 个已并入一条线的子任务）
    → **任务列表加载成功**；
  - exe 同级自动生成 `configs/ templates/ assets/ logs/`（从 `_internal` 只补缺失复制）；
  - `BsoGI.exe` 版本信息：`ProductName=BsoGI`、`OriginalFilename=BsoGI.exe`、
    `FileDescription=BsoGI - 蓝色星原：旅谣 自动化助手`、`FileVersion=1.0.0.0`；
    `ExtractAssociatedIcon` 抽出的 32x32 图标为 `assets/bso.ico` 新图标（任务管理器/资源管理器同源）。
- 测试：`tests/test_gui.py` 全部通过；`tools/all_checks.py --no-ui --fast` → **40/40 项通过（109.6s）**。
- 产物不进 git：`dist/`、`build/` 已在 `.gitignore`；`BsoGI.spec`、`tools/win_version_info.txt`、
  `devtools/build_exe.py` 等构建文件进 git（`.gitignore` 加 `!BsoGI.spec` 例外）。

> 说明：本机验证时宿主前台被别的窗口占着，没能用物理鼠标切到「独立任务」页截图；
> 「任务列表加载」以冻结日志（注册 10 / 显示 8 张）+ GUI 启动无异常为准。

---

## 4. 分发 zip

1. **先清理测试残留**：若你在本机跑过 `dist/BsoGI/BsoGI.exe`，exe 同级会多出 `logs/` 以及复制出来的
   `configs/ templates/ assets/`。打包前删掉它们（首次启动会自动从 `_internal` 重建）：
   ```powershell
   Remove-Item -Recurse -Force dist\BsoGI\logs, dist\BsoGI\configs, dist\BsoGI\templates, dist\BsoGI\assets -ErrorAction SilentlyContinue
   ```
2. 压缩**整个 `dist/BsoGI` 目录**（保留顶层 `BsoGI/` 文件夹）：
   ```powershell
   Compress-Archive -Path dist\BsoGI -DestinationPath dist\BsoGI-v1.0.0-win64.zip
   ```
   zip 约 260 MB（压缩后以实际为准；`_internal` 的 dll 压缩率有限）。
3. 发给别人：解压到一个**可写目录**（如 `D:\BsoGI\`、桌面），双击 `BsoGI.exe`；**不要只发 BsoGI.exe**。
4. 发布前可清掉 exe 同级可能残留的 `logs/`、`configs/`；`_internal/` 与 `BsoGI.exe` 必须一起发。
5. 建议在干净的 Windows 10/11 x64 上做一次“别人机器”验收：解压 → 双击 → 窗口出现 → 任务列表能看 →
   `configs/`/`logs/` 在 exe 同级生成。

---

## 5. Inno Setup 安装包（可选项）

不强制装安装包；zip 绿色版最简单。需要安装向导时可加 Inno Setup（6.x）：

- **安装到用户可写目录**（推荐 `{localappdata}\Programs\BsoGI` 或 `{userpf}\BsoGI`），
  `PrivilegesRequired=lowest`；**不要装进只读的 `C:\Program Files`**（否则 exe 同级写 logs/configs 失败）。
- 安装内容 = `dist\BsoGI\*` 整目录（含 `_internal`）；开始菜单/桌面快捷方式指向 `{app}\BsoGI.exe`，图标 `assets\bso.ico`。
- 升级：覆盖 `BsoGI.exe` + `_internal`，保留 `{app}\configs`（用户配置）与 `logs`；或在安装脚本里
  `[Files]` 只安装 exe/_internal，不碰外部 configs。
- 可选项目：`[Run]` 装完启动 `{app}\BsoGI.exe`；`[UninstallDelete]` 清理 logs；代码签名（Authenticode）
  减少 SmartScreen 拦截（无签名时首次运行会提示“未知发布者”，属正常）。
- 管理员权限：exe 没嵌 `requireAdministrator` manifest；游戏若以管理员运行，输入会被 UIPI 拦截 →
  需要右键 exe「以管理员身份运行」（或 GUI 里提权重启，冻结版用 `ShellExecuteW runas`）。
- 参考片段（自行按需改 AppId/版本）：

```ini
[Setup]
AppName=BsoGI
AppVersion=1.0.0
AppId={{8B1F2E1E-3C6C-4B7E-9C1A-1B0E6F0A9C11}
DefaultDirName={localappdata}\Programs\BsoGI
PrivilegesRequired=lowest
OutputBaseFilename=BsoGI-Setup-1.0.0
SetupIconFile=assets\bso.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Files]
Source: "dist\BsoGI\BsoGI.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "dist\BsoGI\_internal\*"; DestDir: "{app}\_internal"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\BsoGI"; Filename: "{app}\BsoGI.exe"; IconFilename: "{app}\_internal\assets\bso.ico"
Name: "{autodesktop}\BsoGI"; Filename: "{app}\BsoGI.exe"; IconFilename: "{app}\_internal\assets\bso.ico"

[Run]
Filename: "{app}\BsoGI.exe"; Description: "启动 BsoGI"; Flags: nowait postinstall skipifsilent
```

---

## 6. GPL 注意（BsoGI 为 GPL-3.0）

- 仓库 `LICENSE` 是 **GNU GPL-3.0**；分发 `BsoGI.exe`（二进制）时 GPLv3 要求：
  1. 随包附带 `LICENSE` 文本（打包已把 `LICENSE` 放进 `_internal/`；分发 zip 时保留）；
  2. **提供对应源码**：随包附源码压缩包，或给出有效期内的书面源码获取方式（推荐在发布页放
     GitHub 仓库链接 + 对应版本 tag，并附源码 zip）；
  3. 保留版权与许可声明，不得额外限制接收者行使 GPL 权利（不能只发 exe 不给源码）；
  4. 修改版要标明改动并同样以 GPL-3.0 发布。
- PyInstaller 打包器本身是 GPL-2.0-or-later + **bootloader 例外**（允许用它打包非 GPL 程序；
  对本来 GPL 的 BsoGI 无冲突），`_internal` 里的 PyInstaller 运行时代码保留其许可。
- 第三方依赖许可（随包应保留各自许可文本/声明）：
  onnxruntime（MIT）、opencv-python（Apache-2.0）、numpy（BSD-3-Clause）、Pillow（HPND）、
  PyYAML（MIT）、psutil（BSD-3-Clause）、dxcam（MIT）、mss（MIT）、comtypes（MIT）、
  tkinter/Tcl/Tk（Tcl/Tk license）等；PyInstaller 收集时已带入 `onnxruntime/LICENSE` 等文件。
- 不要在 zip 里删掉 `_internal/LICENSE`；如加 Inno 安装包也保留它；发布页写清「BsoGI 及打包的
  二进制遵循 GPL-3.0，源码在 github.com/CRACYHUANHU/BsoGI / 对应版本 tag」。
- 素材（`assets/` 背景图、图标）与游戏相关的名称/美术资源若来自第三方，请确认你有权分发；
  游戏名《蓝色星原：旅谣》等商标属于其权利人（说明工具非官方即可）。

---

## 7. 已知问题 / 限制

1. **打包版禁用外部 `.py` 工具按钮**：GUI 的「环境检测 / 辅助操控」等里需要调用 `tools/*.py`
   的按钮（doctor/probe/screenshot/collect/measure/make_shortcut 等）在 exe 里会提示
   「打包版不提供外部工具脚本（需要时请用源码版/命令行）」。核心任务/GUI/一条龙/触发器等不依赖它们。
2. **CLI 子命令**：`BsoGI.exe` 默认开 GUI；带参数会走 `bso_gi.cli.main`，但 `selftest/dry-run/
   calibrate/onboard/tool/...` 这些转发到 `tools/*.py` 的子命令依赖外部 Python，打包版不可用；
   `doctor` 等纯内置子命令可跑，但 `--windowed` 没有控制台，输出不可见（只写日志）。
3. **exe 目录必须可写**：logs/configs/templates/assets 的复制与写入都发生在 exe 同级；
   放在 `C:\Program Files` 等只读目录会失败（日志/配置写不出）。zip 解压到用户目录，
   Inno 用 per-user 安装目录。
4. **首次启动会复制约 13 MB**（assets 11.35MB + templates 1.57MB + configs）：正常，首启稍慢；
   后续启动不再复制已存在文件。`templates/`、`assets/` 更新后如果要应用新默认文件，需删掉 exe 同级旧文件。
5. **OCR 模型**：默认直接从 `_internal/models/ppocrv5` 读（不复制到外部）；用户可在 exe 同级放
   `models/ppocrv5` 覆盖，或设 `AP_LITE_OCR_MODEL`。构建时若没找到模型（`--allow-missing-ocr`），
   OCR 会退化为 digits/不可用。
6. **没有管理员 manifest**：游戏若管理员运行，需右键 exe「以管理员身份运行」；GUI 的自动提权在冻结版
   用 `ShellExecuteW("runas")` 重启 exe（不带参数，等同于源码版 `start.bat` 提权重开 GUI）。
7. **本机验证时未能物理点击切页**：宿主前台被其他程序占用，无法发送真实鼠标点击；「任务列表加载成功」
   由冻结日志（注册 10 / 卡片 8 张）与 GUI 启动无异常证明。建议在目标机再肉眼确认一次「独立任务」页。
8. **体积**：260 MB 主要来自 opencv(108MB)、numpy(41MB)、onnxruntime(33MB)、模型(21MB)、assets(11MB)；
   想更小可考虑 `opencv-python-headless`（已用 headless？实际 venv 是 opencv-python 4.11，108MB）、
   去掉未用资源图片、或 UPX（可能杀软误报，不建议给普通用户）；one-file 会每次启动解压到临时目录，
   更慢且更容易被杀软拦，所以坚持 one-dir。
9. **`dist/BsoGI` 里不要留本机运行产生的 logs/ 与复制出来的 configs/templates/assets**：发布 zip 前按第 4 节清掉。

---

## 8. 构建相关文件

| 文件 | 说明 |
|---|---|
| `devtools/build_exe.py` | 一键构建脚本（校验 PyInstaller、准备模型、调 PyInstaller、打印体积） |
| `BsoGI.spec` | PyInstaller one-dir 配置（windowed / BsoGI / icon / version / datas / collect / excludes） |
| `tools/win_version_info.txt` | Windows 版本资源（任务管理器/文件属性显示 BsoGI + 描述 + 图标许可说明） |
| `bso_gi/paths.py` | 新增：源码/冻结路径解析、首启资源复制、模型查找 |
| `bso_gi/config.py` 等 | 改用 `bso_gi.paths`（config/logger/session/notify/servers/screen_state/ocr/start/gui_tk） |
| `.gitignore` | 忽略 `dist/`、`build/`，但保留 `!BsoGI.spec` |
| `docs/BUILD.md` | 本文件 |
| `dist/BsoGI/`、`BsoGI-*.zip` | 构建产物（不进 git） |

## 9. 故障排查

| 现象 | 处理 |
|---|---|
| `未安装 PyInstaller` | `python -m pip install pyinstaller` 或 `devtools/build_exe.py --install-pyinstaller` |
| `找不到 PP-OCRv5 模型` | 把模型放 `models/ppocrv5/`（含 det/det.onnx、rec/rec.onnx、ppocrv5_dict.txt），或设 `AP_LITE_OCR_MODEL` |
| 构建特别大（>1GB） | 检查是否有人把 `onnxruntime` 加进 `collect_all`（会拉 torch）；确认 spec 里用的是 `collect_dynamic_libs("onnxruntime")` |
| exe 启动无窗口 | 看 exe 同级 `logs/BsoGI-*.log`；可能是 exe 目录只读/被杀软拦；`--windowed` 无控制台报错 |
| 配置/日志没生成在 exe 旁 | 检查 exe 所在目录是否可写；`_internal/` 是否完整（不要只拷 exe） |
| 任务列表空白/加载失败 | 看日志有没有 `任务列表加载失败`；重新构建（确认 `collect_submodules("bso_gi")` 生效）；源码跑 `tests/test_gui.py` 复核 |
| 任务窗口卡在「打不开/找不到模板」 | 首次启动会把 `_internal/templates` 复制到 exe 同级；删掉 exe 同级 `templates/` 后重启可重新复制；确认 `_internal/templates/anchors.yaml` 在包内 |
| 杀软误报 | one-dir + 未签名 exe 偶尔会被拦；不要用 UPX；加 Authenticode 签名；加白名单 |
| 升级后旧配置还在但新默认缺失 | 新默认只补缺失文件；删掉对应旧文件或 `configs/` 整目录（先备份用户配置）再启动 |
