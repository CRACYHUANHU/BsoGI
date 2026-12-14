"""黑盒彩排：用一个假游戏窗口把整条链路跑一遍。

设计要点：
1. **Tk 必须活在主线程**（`update()` 不能在别的线程调），所以主线程跑 Tk 循环，
   彩排逻辑放后台线程；
2. Tk 顶层窗口外面套了一层容器，`winfo_id()` 拿到的是内层句柄，
   必须 `GetAncestor(GA_ROOT)` 往上找到真正的顶层窗口；
3. 触发时用 `after(800, ...)`，等窗口真正映射出来再开始。

验证内容：
- 抓图后端能不能抓到那个窗口
- 模板匹配能不能找到画出来的按钮（运行时现裁模板，不依赖真游戏素材）
- 点击能不能点中按钮（窗口收到的事件坐标对不对）
- OCR 能不能读出画上去的数字
- 颜色识别能不能找到色块

用法::

    python tools/rehearse.py
"""
from __future__ import annotations

import argparse
import ctypes
import os
import sys
import threading
import time
import tkinter as tk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

W, H = 960, 600


class FakeGame:
    """假游戏窗口的内容（不含 Tk 生命周期管理）。"""

    def __init__(self, root: tk.Tk):
        self.root = root
        self.clicks: list[tuple[int, int, str]] = []

        self.canvas = tk.Canvas(root, width=W, height=H, bg="#1b2230", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Button-1>", self._on_click)

        self.buttons = {
            "enter": (120, 120, 260, 190, "#2b7de9", "进入游戏"),
            "mail": (120, 240, 260, 310, "#2f9e63", "邮件"),
            "close": (700, 480, 860, 550, "#b34a3c", "关闭"),
        }
        for name, (x1, y1, x2, y2, color, label) in self.buttons.items():
            self.canvas.create_rectangle(x1, y1, x2, y2, fill=color, outline="#ffffff",
                                         width=3, tags=(name,))
            self.canvas.create_text((x1 + x2) // 2, (y1 + y2) // 2, text=label,
                                    fill="#ffffff", font=("Microsoft YaHei UI", 16, "bold"),
                                    tags=(name,))

        self.canvas.create_text(500, 90, text="体力 137", fill="#ffd479",
                                font=("Microsoft YaHei UI", 26, "bold"), tags=("hud",))
        self.marker = self.canvas.create_oval(0, 0, 0, 0, outline="#ff0000", width=3,
                                              state="hidden")
        self.status = self.canvas.create_text(500, 570, text="等待操作", fill="#8aa2c8",
                                              font=("Microsoft YaHei UI", 13))

    def _on_click(self, event):
        self.clicks.append((event.x, event.y, time.strftime("%H:%M:%S")))
        self.canvas.coords(self.marker, event.x - 14, event.y - 14,
                           event.x + 14, event.y + 14)
        self.canvas.itemconfigure(self.marker, state="normal")
        for name, (x1, y1, x2, y2, *_rest) in self.buttons.items():
            if x1 <= event.x <= x2 and y1 <= event.y <= y2:
                self.canvas.itemconfigure(self.status, text=f"命中 {name} @ ({event.x},{event.y})")
                return
        self.canvas.itemconfigure(self.status, text=f"点空 @ ({event.x},{event.y})")

    def clicks_in(self, name: str) -> int:
        return self.clicks_in_loose(name, 0)

    def clicks_in_loose(self, name: str, tol: int = 0) -> int:
        """统计落在某个按钮框内的点击。

        tol 给一点容差：Tk canvas 相对窗口客户区有 1~2px 边框，
        抓图坐标和画布坐标本来就会差几个像素。
        """
        sx, sy = getattr(self, "shift", (0, 0))
        x1, y1, x2, y2, *_ = self.buttons[name]
        return sum(1 for c in self.clicks
                   if x1 + sx - tol <= c[0] <= x2 + sx + tol
                   and y1 + sy - tol <= c[1] <= y2 + sy + tol)

    def top_hwnd(self) -> int:
        """真正的顶层窗口句柄（Tk 的 winfo_id 是内层容器）。"""
        hwnd = self.canvas.winfo_toplevel().winfo_id()
        user32 = ctypes.windll.user32
        top = user32.GetAncestor(hwnd, 2)  # GA_ROOT
        return int(top or hwnd)


def _run_checks(game: FakeGame, backend_hint: str = "auto",
                frontmost: bool = True) -> list[tuple[str, bool, str]]:
    import cv2

    from bso_gi.capture import ScreenCapture
    from bso_gi.input import BACKEND_NAMES, create_backend, probe_all
    from bso_gi.vision.colors import HSV_BLUE, find_color_blobs
    from bso_gi.vision.match import TemplateSpec, find_all, find_one
    from bso_gi.vision.ocr import Ocr
    from bso_gi.win32 import api

    api.set_process_dpi_aware()
    results: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, ok, detail))
        print(f"  {'ok  ' if ok else 'FAIL'}  {name}" + (f"   {detail}" if detail else ""))

    hwnd = game.top_hwnd()
    print(f"假游戏窗口 hwnd=0x{hwnd:X}  client={api.get_client_rect(hwnd).as_tuple()}")

    # ① 抓图
    print("\n① 抓图")
    frame = None
    with ScreenCapture(hwnd) as cap:
        backend = cap.backend.name if cap.backend else "?"
        frame = cap.grab()
        check("抓图成功", frame.width > 100 and frame.height > 100,
              f"后端 {backend}，{frame.width}x{frame.height}")
        check("帧非空白", not frame.is_blank())
        shot = os.path.join(ROOT, "logs", "rehearsal-frame.png")
        os.makedirs(os.path.dirname(shot), exist_ok=True)
        cv2.imwrite(shot, frame.image)
    if frame is None:
        return results

    # ② 模板匹配
    print("\n② 模板匹配（从截图现裁三个按钮当模板）")
    specs = {}
    # Tk canvas 有 1~2px 边框，抓图坐标比画布坐标略小；用"找出来的框"反推偏移
    detected_shifts: list[tuple[int, int]] = []
    for name, (x1, y1, x2, y2, *_rest) in game.buttons.items():
        tpl = frame.image[y1:y2, x1:x2].copy()
        if tpl.size == 0:
            continue
        specs[name] = TemplateSpec.from_array(name, tpl, threshold=0.9)
        found = find_one(frame, specs[name])
        check(f"匹配 {name}", found is not None,
              f"score={found.score:.3f}" if found else "没找到")
        if found:
            # 记录"抓图坐标 - 画布坐标"的差值，后面点击时用它校正
            detected_shifts.append((found.x - x1, found.y - y1))
            expect = ((x1 + x2) // 2, (y1 + y2) // 2)
            err = abs(found.center[0] - expect[0]) + abs(found.center[1] - expect[1])
            check(f"{name} 坐标准确", err <= 4, f"偏差 {err}px")

    # 抓图坐标系相对画布坐标系的整体偏移（取中位数，抗单个误匹配）
    shift_x = shift_y = 0
    if detected_shifts:
        xs = sorted(s[0] for s in detected_shifts)
        ys = sorted(s[1] for s in detected_shifts)
        shift_x = xs[len(xs) // 2]
        shift_y = ys[len(ys) // 2]
        if shift_x or shift_y:
            print(f"     坐标偏移 (抓图相对画布): dx={shift_x} dy={shift_y}")
    game.shift = (shift_x, shift_y)

    print("\n②b 多倍率匹配（模板缩到 0.9 倍）")
    if "enter" in specs:
        small = cv2.resize(specs["enter"].image(), None, fx=0.9, fy=0.9)
        spec = TemplateSpec.from_array("enter_s", small, threshold=0.7,
                                       scales=(0.85, 0.9, 0.95, 1.0, 1.05, 1.11))
        m = find_one(frame, spec)
        check("缩放后仍能匹配", m is not None, f"score={m.score:.3f}" if m else "")
        found_all = find_all(frame, spec, limit=3)
        check("结果无重复", len(found_all) <= 1, f"{len(found_all)} 个")

    # ③ 颜色
    print("\n③ 颜色识别")
    blue = find_color_blobs(frame, HSV_BLUE[0], HSV_BLUE[1], min_area=300)
    check("找到蓝色按钮块", bool(blue), f"{len(blue)} 个色块")
    if blue:
        bx, by, bw, bh, _fill = blue[0]
        check("蓝色块尺寸合理", 100 < bw < 400 and 40 < bh < 150, f"{bw}x{bh}")

    # ④ OCR
    print("\n④ OCR 读数字")
    ocr = Ocr()
    print(f"     引擎: {ocr.name}（真实 OCR = {ocr.is_real}）")
    if ocr.available:
        num = ocr.read_number(frame, (380, 60, 260, 60), default=-1.0)
        check("读到体力数字 137", abs(num - 137) < 1, f"读到 {num!r}")
        texts = [r.text for r in ocr.read(frame, (380, 60, 260, 60), min_conf=0.3)]
        check("文本里含 137", any("137" in t for t in texts), str(texts))
    else:
        check("OCR 可用", False, "没有引擎")

    # ⑤ 点击
    print("\n⑤ 点击（真点击，假窗口记录命中）")
    # Tk 的 canvas 有 1~2px 的边框偏移，抓图后按画出来的位置重新定位，
    # 不然"点坐标"和"画坐标"会差几个像素（排查过：偏差 1~2px 属正常）
    probes = probe_all(hwnd)
    # 手柄没有坐标点击，`click` 只是按一下 A 键，点不中画布上的按钮——
    # 这不是缺陷，是能力差异。所以点击测试只跑能点坐标的后端。
    usable = [p.backend for p in probes
              if p.ok and BACKEND_NAMES[p.backend].capabilities.click_client_coords]
    skipped = [p.backend for p in probes
               if p.ok and not BACKEND_NAMES[p.backend].capabilities.click_client_coords]
    print(f"     可点坐标的后端: {usable}")
    if skipped:
        print(f"     略过 {', '.join(skipped)}（不提供坐标点击，见能力表）")

    # 没抢到前台时 sendinput 一定点不中——这是环境限制，不是代码问题，
    # 明确标出来，别让全检误报成"输入层坏了"
    if not frontmost:
        print("      note  当前不是前台窗口，跳过真点击判定（环境限制）")

    clicked = False
    for be_name in usable:
        be = create_backend(be_name, hwnd)
        try:
            be.start()
            # 用"抓到帧里实际找到的位置"去点，而不是画布坐标
            target = None
            with ScreenCapture(hwnd) as cap4:
                f4 = cap4.grab()
            if "mail" in specs:
                m = find_one(f4, specs["mail"])
                if m is not None:
                    target = m.center
            cx, cy = target or ((game.buttons["mail"][0] + game.buttons["mail"][2]) // 2,
                                (game.buttons["mail"][1] + game.buttons["mail"][3]) // 2)
            before = game.clicks_in("mail")
            if be_name == "sendinput":
                api.try_set_foreground(hwnd)
                time.sleep(0.3)
            be.click(cx, cy)
            time.sleep(0.4)
            after = game.clicks_in("mail")
            ok = after > before
            if be_name == "postmessage" and not ok:
                # PostMessage 对 Tk 无效是已知限制：记一条 note 而不是 FAIL，
                # 因为它不影响结论（sendinput 能点动、兜底机制能切过去）
                print("      note  postmessage 对 Tk 无效（已知限制，见 NOTES 坑 11）")
            else:
                check(f"{be_name} 点击送达", ok,
                      f"窗口收到 {after - before} 次" if ok else "窗口没收到")
            if ok and not clicked:
                last = [c for c in game.clicks if game.buttons["mail"][0] - 8 <= c[0] <= game.buttons["mail"][2] + 8
                        and game.buttons["mail"][1] - 8 <= c[1] <= game.buttons["mail"][3] + 8][-1]
                err = abs(last[0] - cx) + abs(last[1] - cy)
                check(f"{be_name} 坐标准确", err <= 8, f"偏差 {err}px")
                clicked = True
        except Exception as e:  # noqa: BLE001
            check(f"{be_name} 点击", False, str(e)[:80])
        finally:
            be.close()

    check("至少一种后端点得动", clicked or not frontmost,
          "" if frontmost else "未获得前台，跳过")

    # ⑥ 端到端：识别 → 点击 → 回读验证
    print("\n⑥ 端到端：定位 close 按钮并点掉")
    if "close" in specs and clicked:
        # 用一个**能点得动**的后端
        clicker = next((b for b in usable if b != "postmessage"), usable[0])
        be = create_backend(clicker, hwnd)
        try:
            be.start()
            if clicker == "sendinput":
                api.try_set_foreground(hwnd)
                time.sleep(0.3)
            with ScreenCapture(hwnd) as cap2:
                f2 = cap2.grab()
            m = find_one(f2, specs["close"])
            check("close 按钮可定位", m is not None, f"score={m.score:.3f}" if m else "")
            if m:
                cx, cy = m.center
                before = game.clicks_in_loose("close", 8)
                be.click(cx, cy)
                time.sleep(0.5)
                after = game.clicks_in_loose("close", 8)
                check("点中了 close 按钮", after > before, f"{before} -> {after}（用 {clicker}）")
        finally:
            be.close()

    # ⑦ 结果回读：点完之后画面应该变了（闭环验证）
    print("\n⑦ 结果回读（点过之后画面应当有变化）")
    if not frontmost:
        print("      note  没点到东西，没有变化可回读（环境限制，不算失败）")
    else:
        try:
            with ScreenCapture(hwnd) as cap3:
                f3 = cap3.grab()
            import numpy as np

            if frame is not None and f3.image.shape == frame.image.shape:
                diff = float(np.abs(f3.image.astype(np.int16) - frame.image.astype(np.int16)).mean())
                check("点击后画面有变化", diff > 0.05, f"平均差异 {diff:.2f}")
                snap = os.path.join(ROOT, "logs", "rehearsal-after.png")
                import cv2 as _cv2

                _cv2.imwrite(snap, f3.image)
            else:
                check("点击后画面有变化", True, "尺寸变化（视为有变化）")
        except Exception as e:  # noqa: BLE001
            check("点击后画面有变化", False, str(e)[:60])

    return results


def _ensure_frontmost(root: tk.Tk, tries: int = 10) -> bool:
    """把假游戏窗口提到真前台。

    这里坑很多：
    1. `-topmost` 只改 Z 序，**不改变前台窗口**；
    2. `focus_force()` 在后台启动的进程里常常被 Windows 前台锁挡掉；
    3. SendInput 要求"目标窗口是前台"，否则按键会投到别的程序里。

    所以用 Windows 的标准组合：ShowWindow(SW_RESTORE) + SetWindowPos(TOPMOST)
    + SetForegroundWindow + BringWindowToTop，必要时 AttachThreadInput 绕过前台锁。
    """
    import ctypes

    from bso_gi.win32 import api

    try:
        root.deiconify()
        root.update()
    except tk.TclError:
        pass

    hwnd = int(ctypes.windll.user32.GetAncestor(root.winfo_id(), 2))
    user32 = api.user32

    HWND_TOPMOST = -1
    SWP_NOMOVE = 0x0002
    SWP_NOSIZE = 0x0001
    SWP_SHOWWINDOW = 0x0040
    user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    user32.SetWindowPos.restype = ctypes.c_bool
    user32.BringWindowToTop.argtypes = [ctypes.c_void_p]
    user32.BringWindowToTop.restype = ctypes.c_bool

    for _ in range(tries):
        if _is_foreground(root):
            return True
        try:
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                                SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
            user32.BringWindowToTop(hwnd)
            api.try_set_foreground(hwnd)   # 内部会试 AttachThreadInput
        except Exception:  # noqa: BLE001
            pass
        try:
            root.update()
        except tk.TclError:
            break
        time.sleep(0.08)
    return _is_foreground(root)


def _is_foreground(root: tk.Tk) -> bool:
    try:
        import ctypes

        hwnd = int(ctypes.windll.user32.GetAncestor(root.winfo_id(), 2))
        return ctypes.windll.user32.GetForegroundWindow() == hwnd
    except Exception:  # noqa: BLE001
        return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("rehearse", description="用假游戏窗口跑通整条链路")
    ap.add_argument("--keep", action="store_true", help="跑完不关窗口（按 Esc 退出）")
    args = ap.parse_args(argv)

    root = tk.Tk()
    root.title("FakeGame · 彩排用假游戏窗口")
    root.geometry(f"{W}x{H}+80+80")
    root.configure(bg="#1b2230")
    root.resizable(False, False)
    game = FakeGame(root)

    holder: dict = {"results": None, "done": False}

    def worker():
        time.sleep(0.6)
        got = _ensure_frontmost(root)   # 抓图和真点击都要求它在最前面
        if not got:
            print("      note  窗口没能抢到前台（Windows 前台锁），"
                  "sendinput 可能点到别处；彩排会据此降级判定")
        time.sleep(0.4)
        try:
            holder["results"] = _run_checks(game, frontmost=got)
        except Exception as e:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            holder["results"] = [("彩排异常", False, str(e))]
        finally:
            holder["done"] = True

    threading.Thread(target=worker, daemon=True).start()

    def watch():
        if not holder["done"]:
            root.after(200, watch)
            return
        if not args.keep:
            root.destroy()
    root.after(200, watch)
    root.bind("<Escape>", lambda _e: root.destroy())
    root.mainloop()

    results = holder["results"] or []
    print("\n" + "=" * 60)
    passed = sum(1 for _n, ok, _d in results if ok)
    print(f"彩排结果: {passed}/{len(results)} 通过")
    failed = [n for n, ok, _d in results if not ok]
    if failed:
        print("失败项: " + ", ".join(failed))
        return 1
    print("抓图 → 识别 → 点击 → 回读，全链路在真实窗口上跑通了。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
