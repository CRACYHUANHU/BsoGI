# BsoGI · 蓝色星原：旅谣 自动化助手

<div align="center">

**《蓝色星原：旅谣》PC 端的键鼠自动化助手**  
抓画面 → 识别 → 发键鼠，一套完整的视觉自动化流程

> 🛠️ **正在积极开发完善中** —— 本工具仅做「截屏识别 + 模拟键鼠」的自动化，**不是外挂**：不读游戏内存、不注入代码、不修改游戏文件、不绕过反作弊。定位是方便日常游玩的自动化助手。

[![GitHub stars](https://img.shields.io/github/stars/CRACYHUANHU/BsoGI?style=flat-square&color=E30)](https://github.com/CRACYHUANHU/BsoGI/stargazers)
[![GitHub release](https://img.shields.io/github/v/release/CRACYHUANHU/BsoGI?style=flat-square&color=4f8cff)](https://github.com/CRACYHUANHU/BsoGI/releases)
[![GitHub issues](https://img.shields.io/github/issues/CRACYHUANHU/BsoGI?style=flat-square&color=4f8cff)](https://github.com/CRACYHUANHU/BsoGI/issues)
[![platform](https://img.shields.io/badge/platform-Windows-1E9BFA?style=flat-square&logo=windows)](https://github.com/CRACYHUANHU/BsoGI)
[![license](https://img.shields.io/github/license/CRACYHUANHU/BsoGI?style=flat-square&color=4c8dff)](LICENSE)

</div>

---

## 功能

* **启动游戏**
  * 点「启动」自动拉起启动器 → 点「启动游戏」→ 等游戏窗口 → 点「开始旅程」→ 进入游戏
* **实时任务**
  * 识别当前画面（模板 / 颜色 / 蓝图 / OCR），按预设流程自动执行
  * 抓图后端自动降级（WGC / DXGI / PrintWindow / mss / BitBlt），黑屏自动换后端；抓图方式可在「截图器设置 → 截屏模式」或 `configs/app.yaml` 的 `capture.backend` 切换
  * 输入后端自动探测（SendInput / PostMessage / 虚拟手柄）
* **独立任务**
  * 邮件 / 签到 / 活跃 / 免费礼包一键领取
  * 委托选关、开战、结算、连刷
  * 家园收菜、耕种、投喂、工作台
  * 任务调度器：按配置的间隔自动跑，也可手动「立即跑一次」
* **操控辅助**
  * **透明叠加层（HUD）**：在游戏窗口上显示状态与热键，置顶、点击穿透，可在「设置」里开关
  * 键鼠录制与回放（logs/flow.json）
* **一条龙**
  * 按顺序执行：预检 → 启动游戏 → 开始托管
* **环境检测**
  * 一键体检：窗口、抓图后端实测、输入后端实测、配置校验
  * 模板采集、窗口标定、战斗标定、离线自测、靶机试跑

## 截图

> 待补充：启动页 / 任务页 / 工具页

## 下载

> [!NOTE]
> 下载地址：[⚡GitHub 下载](https://github.com/CRACYHUANHU/BsoGI/releases)
>
> 网盘下载：
> - 夸克网盘：https://pan.quark.cn/s/b099dccb8c11 （口令：`/~825e3d2qGr~:/`）
> - 百度网盘：https://pan.baidu.com/s/5U6Ikmg9tKNwInohq-uWmmQ
>
> QQ 群：536119763

或者直接克隆：

```powershell
git clone https://github.com/CRACYHUANHU/BsoGI.git
cd BsoGI
start.bat
```

## 使用方法

你的系统需要满足以下条件：

* Windows 10 或更高版本的 64 位系统
* Python 3.10+（`start.bat` 会自动找装好 opencv 的解释器）
* 依赖：`pip install -r requirements.txt`

**⚠️ 注意：**

1. 游戏请用**窗口模式**或**无边框窗口**运行
2. 窗口大小变化、切换游戏分辨率、切换显示器时，请重启本软件
3. 建议在 `1920x1080` 下使用
4. **模拟操作可能被部分安全软件拦截，请把本程序加入白名单**

**打开软件后，在「启动」页确认游戏路径，点击“启动”按钮即可自动进入游戏。**

详细使用说明见 [docs/GUIDE.md](docs/GUIDE.md)。

## FAQ

* **为什么需要管理员权限？**
  * 游戏以管理员权限启动；软件不以管理员权限运行，就没有权限给游戏窗口发送输入和点击。首次确认一次 UAC 即可。
* **会不会封号？**
  * 理论上不会被封。**BsoGI 不会修改游戏文件，也不会读写游戏内存**，单纯依靠视觉算法与模拟操作实现。但用户协议里明确写了第三方软件/模拟操作属于封号理由之一，当前方案仍存在被检测的可能，只能说请低调使用，请不要跳脸官方。
* **需要游戏在后台运行吗？**
  * 不需要，但游戏窗口需要可见（不能最小化），工具靠截图识别。
* **抓图全是黑的？**
  * 部分显卡/窗口模式下 BitBlt 拿不到帧，在「环境检测」里把抓图后端换成 `dxgi` 或 `mss`。

## 致谢

* [OpenCV](https://opencv.org/) / [RapidOCR](https://github.com/RapidAI/RapidOCR) / [onnxruntime](https://onnxruntime.ai/) —— 图像识别

## 开发者

```powershell
python tools/all_checks.py --no-ui --fast   # 离线自检全量回归
python -m bso_gi doctor                      # 体检：窗口 / 抓图 / 输入
python -m bso_gi gui                         # 启动 GUI
```

### 目录结构

- `bso_gi/`：程序运行时代码（识别、流程引擎、任务、协调器）
- `templates/`、`configs/`、`assets/`：模板/锚点、任务与流程配置、图标资源
- `tools/`：GUI 运行期模块（`gui_tk.py`、`gui_overlay.py` 等）与自检/构建入口（`all_checks.py`）
- `devtools/`：开发/诊断脚本（`build_exe.py`、`replay_flow.py`、`check_templates.py`、`diagnose_logs.py`、录制/标定工具），不随 exe 分发
- `tests/`：离线测试；`docs/`：使用文档与行为对照（`docs/research/BETTERGI_BEHAVIOR.md`）

架构与设计取舍见 [docs/NOTES.md](docs/NOTES.md)。欢迎 PR。

## 许可证

[GPL-3.0](LICENSE)

## 问题反馈

提 [Issue](https://github.com/CRACYHUANHU/BsoGI/issues)
