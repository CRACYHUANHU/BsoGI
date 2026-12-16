"""粘性入口：所有 CLI 子命令都在这里。"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time


def _setup():
    from .config import ROOT, ensure_dirs
    from .logger import setup_logging
    from .win32 import api

    ensure_dirs()
    setup_logging(level="INFO", log_dir=os.path.join(ROOT, "logs"), prefix="BsoGI")
    api.set_process_dpi_aware()


def cmd_doctor(args: argparse.Namespace) -> int:
    """体检：环境、窗口、抓图、输入，全部实测一遍。"""
    import cv2

    from .capture import AUTO_ORDER, ScreenCapture
    from .input import available_backends, probe_all
    from .win32 import api
    from .win32.window import AZUR_PROMILIA, find_game_window, list_candidate_windows

    print("=" * 78)
    print("① 运行环境")
    print(f"   Python      : {sys.version.split()[0]} ({sys.executable})")
    print(f"   opencv      : {cv2.__version__}")
    try:
        import numpy

        print(f"   numpy       : {numpy.__version__}")
    except ImportError:
        pass
    try:
        import psutil

        print(f"   psutil      : {psutil.__version__}")
    except ImportError:
        print("   psutil      : 未安装（不影响核心功能）")
    print(f"   DPI 感知    : 已设置")
    print(f"   管理员权限  : {'是' if api.is_process_elevated() else '否'}")

    print("\n② 游戏窗口")
    wins = list_candidate_windows(AZUR_PROMILIA)
    if not wins:
        print("   没有找到游戏窗口。请先启动《蓝色星原：旅谣》并保持窗口化运行。")
        return 2
    for w in wins[:5]:
        print(f"   [{w.score:5.1f}] {w.describe()}")
    game = find_game_window()
    if game is None:
        print("   候选窗口的可信度都不够，无法锁定游戏窗口。")
        return 2
    print(f"\n   已锁定: {game.describe()}")
    print(f"   目标进程提权: {'是' if api.is_process_elevated_pid(game.pid) else '否'}"
          f"（本进程提权: {'是' if api.is_process_elevated() else '否'}）")
    print(f"   前台: {'是' if game.is_foreground else '否'}")

    print("\n③ 抓图后端")
    results = []
    for cls in AUTO_ORDER:
        name = cls.__name__.replace("Backend", "").lower()
        if not cls.is_available():
            print(f"   {name:12s} 跳过（依赖缺失）")
            continue
        try:
            with cls(game.hwnd) as be:
                ok, why = be.validate()
                fps = 0.0
                if ok:
                    t0 = time.perf_counter()
                    n = 0
                    while time.perf_counter() - t0 < 0.6:
                        be.grab()
                        n += 1
                        time.sleep(0.008)  # 防 dxcam 缓存命中虚高
                    fps = n / (time.perf_counter() - t0)
                results.append((name, ok, why, fps))
                print(f"   {name:12s} {'OK' if ok else 'FAIL':4s}  {why}  {fps:.0f}fps")
        except Exception as e:  # noqa: BLE001
            results.append((name, False, str(e), 0.0))
            print(f"   {name:12s} FAIL  {e}")

    usable = [r for r in results if r[1]]
    if not usable:
        print("   !! 所有抓图后端都不可用 —— 游戏窗口可能是独占全屏，改成窗口化再试")
        return 3
    usable.sort(key=lambda r: r[3], reverse=True)
    print(f"   推荐后端: {usable[0][0]}")

    print("\n④ 输入后端")
    probes = probe_all(game.hwnd)
    for p in probes:
        print(f"   {p.backend:12s} {p.status:9s} {p.latency_ms:6.1f}ms  {p.detail}")
    print(f"   可用后端: {available_backends()}")
    if "gamepad" in available_backends():
        print("   （手柄已就绪：sendinput 都不认时可以试 gamepad）")
    else:
        print("   （手柄未就绪：python tools\\gamepad_setup.py 查看怎么装）")

    print("\n" + "=" * 78)
    print("体检完成。下一步：")
    print("  python -m bso_gi collect --set main_hud     # 采集主界面样板")
    print("  python -m bso_gi run                        # 启动助手")
    return 0


def cmd_collect(args: argparse.Namespace) -> int:
    from .collect import main as collect_main

    return collect_main(args.rest)


def cmd_probe_input(args: argparse.Namespace) -> int:
    """交互式验证输入后端：用哪个后端点一下，看你游戏里有没有反应。"""
    from .input import probe_all
    from .win32.window import find_game_window

    game = find_game_window()
    if game is None:
        print("没有找到游戏窗口")
        return 1
    print(f"游戏窗口: {game.describe()}")
    print("开始探测所有输入后端……\n")
    results = probe_all(game.hwnd)
    ok = [r for r in results if r.ok]
    if not ok:
        print("没有任何输入后端可用。")
        return 2
    print("\n现在逐个发一个无害动作，观察游戏画面有没有反应：")
    from .input import create_backend

    for r in ok:
        be = create_backend(r.backend, game.hwnd)
        try:
            be.start()
            w, h = game.client_size
            print(f"  [{r.backend}] 点击窗口中心 ({w // 2}, {h // 2}) ……")
            be.click(w // 2, h // 2)
            time.sleep(1.0)
        except Exception as e:  # noqa: BLE001
            print(f"  [{r.backend}] 失败: {e}")
        finally:
            be.close()
        ans = input(f"  [{r.backend}] 游戏有反应吗？(y/n/q) ").strip().lower()
        if ans == "y":
            print(f"\n确定使用后端: {r.backend}")
            _save_backend_choice(r.backend)
            return 0
        if ans == "q":
            return 1
    print("\n用户报告没有后端有效。建议：")
    print("  1. 确认游戏在窗口化 / 无边框窗口模式（不要独占全屏）")
    print("  2. 用管理员权限重新运行")
    print("  3. 试一下手柄后端（需先装 ViGEmBus 驱动 + vgamepad）")
    return 1


def _save_backend_choice(name: str) -> None:
    import yaml

    from .config import CONFIG_DIR

    path = os.path.join(CONFIG_DIR, "app.yaml")
    data = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    data.setdefault("input", {})["backend"] = name
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
    print(f"已写入 {path}")


def cmd_run(args: argparse.Namespace) -> int:
    from .app import App

    app = App(
        capture_backend=args.capture or "auto",
        input_backend=args.input or "auto",
        only_tasks=args.task.split(",") if args.task else None,
        dry_run=args.dry_run,
    )
    try:
        app.start(run_once=args.once)
        if args.once:
            return 0
        print("\n助手已启动。Ctrl+C 停止。")
        while app.is_running:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n收到中断，正在停止……")
    finally:
        app.stop()
    return 0


def cmd_selftest(args: argparse.Namespace) -> int:
    """离线自测（不需要游戏）。"""
    import subprocess

    from .config import ROOT

    script = os.path.join(ROOT, "tools", "selftest.py")
    return subprocess.call([sys.executable, script])


def cmd_dry_run(args: argparse.Namespace) -> int:
    """对着真实窗口跑一遍抓图→识别→输入。"""
    import subprocess

    from .config import ROOT

    script = os.path.join(ROOT, "tools", "dry_run.py")
    return subprocess.call([sys.executable, script, *args.rest])


def cmd_calibrate(args: argparse.Namespace) -> int:
    """标定：尺寸一致性、DPI、输入通道。"""
    import subprocess

    from .config import ROOT

    script = os.path.join(ROOT, "tools", "calibrate.py")
    return subprocess.call([sys.executable, script, *args.rest])


def cmd_ocr_test(args: argparse.Namespace) -> int:
    """OCR 实测：抓一张当前画面（或指定图），把识别结果全打出来。

    这是"模板不好用时的第二条路"——先看 OCR 能不能认出界面上的字，
    认得出就可以用 `ocr.contains()` / `read_number()` 代替模板匹配。
    """
    import cv2

    from .capture import ScreenCapture
    from .vision.ocr import Ocr
    from .win32.window import AZUR_PROMILIA, find_game_window

    o = Ocr()
    print(f"OCR 引擎: {o.name}（真实 OCR = {o.is_real}）")
    if not o.available:
        print("没有可用 OCR 引擎。装 onnxruntime 或放一份 PP-OCRv5 模型即可。")
        return 1

    src = getattr(args, "src", None)
    if src:
        img = cv2.imread(src)
        if img is None:
            print(f"读不了图: {src}")
            return 1
        from .capture.frame import Frame
        from .vision.ocr import TextResult  # noqa: F401

        frame = Frame(image=img)
        backend = "file"
    else:
        game = find_game_window(AZUR_PROMILIA)
        if game is None:
            print("找不到游戏窗口。可以用 `--src 图片路径` 对已有截图跑 OCR。")
            return 1
        with ScreenCapture(game.hwnd) as cap:
            frame = cap.grab()
            backend = cap.backend.name if cap.backend else "?"

    import time

    t0 = time.perf_counter()
    results = o.read(frame, min_conf=float(getattr(args, "min_conf", 0.4)))
    dt = (time.perf_counter() - t0) * 1000
    print(f"图源 {backend}  {frame.width}x{frame.height}  耗时 {dt:.0f}ms  识别 {len(results)} 块")
    for r in results[: int(getattr(args, "limit", 40))]:
        print(f"  ({r.x:4d},{r.y:4d}) {r.w:4d}x{r.h:<3d} conf={r.confidence:.2f}  {r.text}")
    if not results:
        print("  （没识别到文本；可能是画面太暗、字太小，或 min_conf 定太高）")
    return 0


def cmd_session(args: argparse.Namespace) -> int:
    """看运行记录：各任务跑了几次、成功几次、最近发生了什么。"""
    from .session import SessionStore

    s = SessionStore()
    n = s.load_today()
    if n:
        print(f"（从 logs/session.jsonl 恢复了今天的 {n} 条记录）\n")
    print("按任务汇总")
    print(s.render_summary())
    print("\n最近记录")
    print(s.render(int(getattr(args, "n", 15))))
    return 0


def cmd_tool(args: argparse.Namespace) -> int:
    """转发到 tools/ 下的脚本（all-checks / readiness / capabilities / bench / ...）。

    这样 `start.bat all-checks`、`start.bat bench` 之类的短命令也能用，
    不用记 `python tools\\xxx.py` 的完整路径。
    """
    import subprocess

    from .config import ROOT

    name = args.tool_name
    script = os.path.join(ROOT, "tools", f"{name.replace('-', '_')}.py")
    if not os.path.exists(script):
        print(f"没有这个工具: {name}（{script}）")
        print("可用的有: " + ", ".join(sorted(
            f[:-3].replace("_", "-") for f in os.listdir(os.path.join(ROOT, "tools"))
            if f.endswith(".py") and not f.startswith("_")
        )))
        return 1
    return subprocess.call([sys.executable, script, *args.rest])


def cmd_onboard(args: argparse.Namespace) -> int:
    """启动自检：这台机器现在能跑到哪一步，下一步该做什么。"""
    import subprocess

    from .config import ROOT

    script = os.path.join(ROOT, "tools", "onboarding.py")
    return subprocess.call([sys.executable, script, *getattr(args, "rest", [])])


def _save_scancode_mode() -> None:
    """把 key_mode 写进 configs/app.yaml。"""
    import yaml

    from .config import CONFIG_DIR

    path = os.path.join(CONFIG_DIR, "app.yaml")
    data = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    data.setdefault("input", {})["key_mode"] = "scancode"
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
    print(f"已写入 {path}（input.key_mode = scancode）")


def cmd_keytest(args: argparse.Namespace) -> int:
    """逐档试 sendinput 的三种按键模式，找出游戏认哪一种。

    "点了没反应"最常见的两种原因：
    ① 游戏不认 PostMessage 的投递；② 游戏只认扫描码，不认虚拟键码。
    这个工具专门排查第 ② 种。

    做法：在画面上画一个可观察的变化（发一个会打开/关闭某处的键），
    或者退化成"发 Shift 看游戏有没有反应"。这里用**安全键** + 画面差异判定。
    """
    import numpy as np

    from .capture import ScreenCapture
    from .input.sendinput import SendInputBackend
    from .win32 import api
    from .win32.window import AZUR_PROMILIA, find_game_window

    game = find_game_window(AZUR_PROMILIA)
    if game is None:
        print("找不到游戏窗口。请先启动游戏。")
        return 1

    px = int(getattr(args, "probe_x", 0.5) * game.client_size[0])
    py = int(getattr(args, "probe_y", 0.35) * game.client_size[1])
    vk = int(getattr(args, "vk", 0x1B))  # 默认 Esc

    print(f"目标: {game.describe()}")
    print(f"探测点: ({px},{py})   测试键: VK=0x{vk:02X}")
    print("注意：这个工具会真的往游戏里发按键，请先切到游戏窗口。\n")

    api.set_process_dpi_aware()
    with ScreenCapture(game.hwnd) as cap:
        for mode in ("vk", "scancode", "both"):
            api.try_set_foreground(game.hwnd)
            time.sleep(0.3)
            f0 = cap.grab()
            try:
                be = SendInputBackend(game.hwnd, key_mode=mode)
                be.start()
                be.key_press(vk, hold=0.06)
                be.close()
            except Exception as e:  # noqa: BLE001
                print(f"  {mode:9s} 发送失败: {e}")
                continue
            time.sleep(0.7)
            f1 = cap.grab()
            if f1.image.shape != f0.image.shape:
                diff = 999.0
            else:
                diff = float(np.abs(f1.image.astype(np.int16)
                                    - f0.image.astype(np.int16)).mean())
            hit = diff >= 0.8
            print(f"  {mode:9s} 画面差异 {diff:6.2f}  {'✅ 有反应' if hit else '· 没反应'}")
            time.sleep(0.4)

    print()
    if getattr(args, "save", False):
        _save_scancode_mode()
    else:
        print("如果只有 scancode 或 both 有反应，说明游戏只认扫描码。建议：")
        print("  start.bat keytest --save     :: 把 key_mode: scancode 写进 app.yaml")
    return 0


def cmd_accept(args: argparse.Namespace) -> int:
    """交付核对：逐条对照目标，看哪些具备证据、哪些还等实机。"""
    import subprocess

    from .config import ROOT

    script = os.path.join(ROOT, "tools", "acceptance.py")
    return subprocess.call([sys.executable, script, *getattr(args, "rest", [])])


def cmd_preflight(args: argparse.Namespace) -> int:
    """启动前检查：权限 / 游戏窗口 / 能不能发输入。"""
    from .preflight import main as _main

    return _main()


def cmd_admin(args: argparse.Namespace) -> int:
    """管理员权限检查 / 自提权。

    游戏的启动器 manifest 是 highestAvailable，在这台（管理员账户）机器上
    它自动变成管理员权限，拉起的游戏也继承管理员权限。
    本工具若是普通权限，Windows UIPI 会静默丢弃所有发给游戏的输入 ——
    表现就是"点了没反应"。所以整个工具必须以管理员运行。
    """
    from .elevation import ensure_admin, is_admin

    if is_admin():
        print("已经是管理员 ✓")
        return 0
    if getattr(args, "relaunch", False):
        rc = ensure_admin(auto=True)
        print("已请求提权（请看 UAC 弹窗）" if rc == 1 else "提权失败或被拒绝")
        return 0 if rc == 1 else 1
    return ensure_admin(auto=False)


def cmd_versions(args: argparse.Namespace) -> int:
    """双版本安装管理：列出、切换（官网版 / B服版）。"""
    import subprocess

    from .config import ROOT

    script = os.path.join(ROOT, "tools", "versions.py")
    return subprocess.call([sys.executable, script, *getattr(args, "rest", [])])


def cmd_gui(args: argparse.Namespace) -> int:
    """默认走 Tkinter（零依赖）；有 PySide6 也可以换成 Qt 版。"""
    try:
        import PySide6  # noqa: F401

        from .gui.app_window import launch
    except ImportError:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
        from gui_tk import launch  # type: ignore[no-redef]

    return launch()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="BsoGI",
        description="蓝色星原：旅谣 键鼠自动化助手",
    )
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("doctor", help="环境体检（窗口 / 抓图 / 输入全测一遍）")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("collect", help="采集模板截图")
    p.add_argument("rest", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_collect)

    p = sub.add_parser("probe-input", help="交互式验证哪个输入后端有效")
    p.set_defaults(func=cmd_probe_input)

    p = sub.add_parser("run", help="启动助手（CLI 模式）")
    p.add_argument("--capture", choices=["auto", "wgc", "bitblt", "printwindow", "dxgi", "mss"])
    p.add_argument("--input", choices=["auto", "postmessage", "sendinput", "gamepad"])
    p.add_argument("--task", help="只跑指定任务，逗号分隔")
    p.add_argument("--once", action="store_true", help="所有任务跑一遍就退出")
    p.add_argument("--dry-run", action="store_true", help="只识别不点击")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("gui", help="启动图形界面")
    p.set_defaults(func=cmd_gui)

    p = sub.add_parser("selftest", help="离线自测（不需要游戏）")
    p.set_defaults(func=cmd_selftest)

    p = sub.add_parser("dry-run", help="用记事本当靶子跑一遍完整链路")
    p.add_argument("rest", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_dry_run)

    p = sub.add_parser("calibrate", help="标定窗口尺寸 / DPI / 输入通道")
    p.add_argument("rest", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_calibrate)

    p = sub.add_parser("ocr", help="OCR 实测（抓当前画面或指定图片）")
    p.add_argument("--src", help="已有图片路径")
    p.add_argument("--min-conf", type=float, default=0.4)
    p.add_argument("--limit", type=int, default=40)
    p.set_defaults(func=cmd_ocr_test)

    p = sub.add_parser("session", help="看运行记录")
    p.add_argument("-n", type=int, default=15, help="显示最近几条")
    p.set_defaults(func=cmd_session)

    p = sub.add_parser("onboard", help="启动自检：现在能跑到哪一步、下一步做什么")
    p.add_argument("rest", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_onboard)

    p = sub.add_parser("keytest", help="逐档试 vk / scancode / both，看游戏认哪种按键")
    p.add_argument("--vk", type=lambda s: int(s, 0), default=0x1B, help="测试用的虚拟键，默认 Esc(0x1B)")
    p.add_argument("--save", action="store_true", help="把 scancode 模式写进 app.yaml")
    p.set_defaults(func=cmd_keytest)

    p = sub.add_parser("accept", help="交付核对：目标逐条对照")
    p.add_argument("rest", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_accept)

    p = sub.add_parser("versions", help="双版本安装管理（官网版 / B服版）")
    p.add_argument("rest", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_versions)

    p = sub.add_parser("admin", help="管理员权限：检查 / 自提权（游戏是管理员，工具也得是）")
    p.add_argument("--relaunch", action="store_true", help="不是管理员就提权重开")
    p.set_defaults(func=cmd_admin)

    p = sub.add_parser("preflight", help="启动前检查：权限/窗口/能否发输入")
    p.set_defaults(func=cmd_preflight)

    # 转发到 tools/ 下的脚本
    p = sub.add_parser("tool", help="转发到 tools/ 下的工具脚本")
    p.add_argument("tool_name", help="工具名，如 all-checks / readiness / capabilities")
    p.add_argument("rest", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_tool)

    args = ap.parse_args(argv)
    if not getattr(args, "func", None):
        ap.print_help()
        return 1

    _setup()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
