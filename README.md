。# BsoGI · 蓝色星原：旅谣 自动化助手

<div align="center">

**《蓝色星原：旅谣》PC 端的键鼠自动化助手**  
抓画面 → 识别 → 发键鼠，一套完整流程

[![GitHub stars](https://img.shields.io/github/stars/CRACYHUANHU/BsoGI?style=flat-square&color=E30)](https://github.com/CRACYHUANHU/BsoGI/stargazers)
[![GitHub release](https://img.shields.io/github/v/release/CRACYHUANHU/BsoGI?style=flat-square&color=4f8cff)](https://github.com/CRACYHUANHU/BsoGI/releases)
[![GitHub issues](https://img.shields.io/github/issues/CRACYHUANHU/BsoGI?style=flat-square&color=4f8cff)](https://github.com/CRACYHUANHU/BsoGI/issues)
[![platform](https://img.shields.io/badge/platform-Windows-1E9BFA?style=flat-square&logo=windows)](https://github.com/CRACYHUANHU/BsoGI)
[![license](https://img.shields.io/github/license/CRACYHUANHU/BsoGI?style=flat-square&color=4c8dff)](LICENSE)

</div>

> [!NOTE]
---

## 功能

- **启动游戏**：点「启动」→ 拉起启动器 → 自动点「启动游戏」→ 点「开始旅程」→ 进入游戏
- **实时任务**：抓图识别界面，自动完成重复操作
- **独立任务**：邮件 / 签到 / 活跃 / 免费礼包一键领取
- **游戏内叠加层（HUD）**：透明、置顶、点击穿透的状态显示
- **多后端自动降级**：抓图（DXGI / PrintWindow / BitBlt / mss）、输入（SendInput / PostMessage / 手柄）
- **任务调度器**：按配置的间隔自动跑，也可手动「立即跑一次」
- **插件机制**：任务可热插拔

### 边界

只做「截屏 + 模拟输入」，不读游戏内存、不注入、不改游戏文件 —— 尽量远离封号风险。

## 截图

> 待补充：启动页 / 状态页 / 工具页

## 下载

> [!NOTE]
> 下载地址：[GitHub Releases](https://github.com/CRACYHUANHU/BsoGI/releases)

需要 **Windows 10 / 11** 和 **Python 3.10+**。

```powershell
git clone https://github.com/CRACYHUANHU/BsoGI.git
cd BsoGI
start.bat
```

## 使用方法

1. 双击 `start.bat`（首次会弹一次 UAC，之后不需要）
2. 主界面点「启动」→ 自动拉起启动器、点「启动游戏」、点「开始旅程」
3. 左侧「独立任务」查看/启用任务；「环境检测」验证抓图/输入后端
4. 游戏内会有一个透明叠加层（HUD），可在「设置」里关闭

详细说明见 [docs/GUIDE.md](docs/GUIDE.md)。

### 环境要求

- Windows 10/11（游戏请用**窗口模式**或**无边框窗口**）
- Python 3.10+（`start.bat` 会自动找装着 opencv 的解释器）
- 依赖：`pip install -r requirements.txt`
- 可选：`pip install -r requirements-optional.txt`

依赖装不上（pip 慢）时，本项目带了离线方案：

```bat
python tools\deps.py --fetch      :: 走镜像下载到 _wheels\
python tools\deps.py --install    :: 离线安装
python tools\deps.py --check      :: 只检查缺什么
```

## 常见问题

- **为什么需要管理员权限？**
  游戏以管理员权限启动，非管理员的程序会被 UIPI 拦掉给游戏的输入。一次确认即可。
- **会不会封号？**
  只做「截屏 + 模拟输入」，不读内存、不注入、不改游戏文件。但第三方工具始终有风险，请自行判断。
- **游戏可以最小化吗？**
  不行，工具靠截图识别，需要窗口可见。
- **抓图全是黑的？**
  有些显卡/窗口模式下 BitBlt 拿不到帧，在「环境检测」里把抓图后端换成 `dxgi` 或 `mss`。

## 致谢

- [OpenCV](https://opencv.org/) / [RapidOCR](https://github.com/RapidAI/RapidOCR) / [onnxruntime](https://onnxruntime.ai/) —— 图像识别

## 开发者

```powershell
python tools/all_checks.py     # 跑全部自检（29 项）
python -m bso_gi doctor        # 体检：窗口 / 抓图 / 输入
python -m bso_gi gui           # 启动 GUI
```

架构与设计取舍见 [docs/NOTES.md](docs/NOTES.md)。欢迎 PR。

## 许可证

[GPL-3.0](LICENSE)。

## 问题反馈

提 [Issue](https://github.com/CRACYHUANHU/BsoGI/issues)。
