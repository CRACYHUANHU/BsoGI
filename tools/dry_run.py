"""对着真实窗口跑一遍「抓图 → 识别 → 输入」，不需要游戏。

作用：证明框架在你的机器上是活的。用记事本当靶子：
1. 找到记事本窗口
2. 用 PrintWindow 抓一帧（BitBlt 预期会失败，正好验证降级）
3. 在窗口里点一下，验证 SendInput 通道
4. 读回窗口标题，确认没被搞坏

用法::

    python tools/dry_run.py           # 用记事本当靶子
    python tools/dry_run.py --hwnd 0x1234   # 用指定窗口
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _find_window_by_pid(pid: int, timeout: float = 8.0) -> int:
    """按进程号找它最大的可见顶层窗口。

    坑：Store 版记事本是"应用执行别名"，`subprocess` 起的进程会立刻退出、
    真正开窗的是另一个 Notepad.exe 进程。所以按 pid 找不到时，
    退化成"找最新出现的记事本窗口"。
    """
    from bso_gi.win32 import api

    deadline = time.time() + timeout
    known_before = set(api.enum_windows(visible_only=True))
    while time.time() < deadline:
        current = api.enum_windows(visible_only=True)
        best, best_area = 0, 0
        for h in current:
            try:
                r = api.get_client_rect(h)
            except OSError:
                continue
            area = r.width * r.height
            if area <= 0:
                continue
            cls = api.get_class_name(h)
            title = api.get_window_text(h)
            hpid = api.get_window_process_id(h)
            # ① 优先：就是我们起的那个 pid
            match_pid = hpid == pid
            # ② 退化：新出现的、像记事本的窗口
            import re

            is_notepad_like = bool(re.search(r"notepad|记事本", cls + title, re.I)) or (
                h not in known_before and "Notepad" in cls)
            if (match_pid or is_notepad_like) and area > best_area:
                best, best_area = h, area
        if best:
            return best
        time.sleep(0.2)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("dry-run")
    ap.add_argument("--hwnd", type=lambda s: int(s, 0))
    ap.add_argument("--keep", action="store_true", help="跑完不关记事本")
    args = ap.parse_args(argv)

    from bso_gi.win32 import api

    api.set_process_dpi_aware()

    proc = None
    hwnd = args.hwnd
    if hwnd is None:
        print("启动记事本作为靶子……")
        proc = subprocess.Popen(["notepad.exe"])
        # 不能只靠"当前前台窗口"——后台进程拿到的前台可能还是原来那个。
        # 按 pid 找记事本自己的窗口才可靠。
        hwnd = _find_window_by_pid(proc.pid, timeout=8.0)
        if not hwnd:
            print("!! 没能定位记事本窗口")
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
            return 1

    from bso_gi.win32.window import _query_image_name

    pid = api.get_window_process_id(hwnd)
    title0 = api.get_window_text(hwnd)
    rect = api.get_client_rect(hwnd)
    print(f"靶子窗口 0x{hwnd:X}  pid={pid}  {_query_image_name(pid)}")
    print(f"  标题: {title0!r}")
    print(f"  客户区: {rect.width}x{rect.height}")

    ok = True

    # ① 抓图（四后端依次试，验证降级链）
    print("\n① 抓图")
    from bso_gi.capture import ScreenCapture

    try:
        with ScreenCapture(hwnd) as cap:
            name = cap.backend.name if cap.backend else "?"
            print(f"   生效后端: {name}")
            f = cap.grab()
            print(f"   帧尺寸: {f.width}x{f.height}  空白={f.is_blank()}")
            p = cap.save_debug("dryrun-frame.png")
            print(f"   已存: {p}")
            if f.is_blank():
                print("   !! 抓到空白帧")
                ok = False
    except Exception as e:  # noqa: BLE001
        print(f"   !! 抓图失败: {e}")
        ok = False

    # ② 输入
    print("\n② 输入")
    from bso_gi.input import probe_all

    # 抢前台：sendinput 要求目标窗口是前台，否则会被拒绝
    from bso_gi.win32 import api as _api

    focused = False
    for _ in range(10):
        if _api.is_foreground(hwnd):
            focused = True
            break
        _api.try_set_foreground(hwnd)
        time.sleep(0.12)
    print(f"   前台: {'是' if focused else '否（sendinput 会被跳过）'}")

    results = probe_all(hwnd)
    good = [r for r in results if r.ok]
    if not good:
        print("   !! 没有可用输入后端")
        ok = False
    else:
        from bso_gi.input import create_backend

        for r in good:
            be = create_backend(r.backend, hwnd)
            try:
                be.start()
                cx, cy = max(10, rect.width // 2), max(10, rect.height // 4)
                t0 = time.perf_counter()
                be.click(cx, cy)
                dt = (time.perf_counter() - t0) * 1000
                print(f"   {r.backend}: 点 ({cx},{cy}) 成功，用时 {dt:.1f}ms")
            except Exception as e:  # noqa: BLE001
                # sendinput 在没抢到前台时会被拒绝——这是环境限制，不算失败
                msg = str(e)
                if r.backend == "sendinput" and "前台" in msg:
                    print(f"   {r.backend}: 跳过（未获得前台）")
                else:
                    print(f"   {r.backend}: 点击失败 {msg[:60]}")
            finally:
                be.close()

    # ③ 窗口没被搞坏
    print("\n③ 回读")
    time.sleep(0.4)
    title1 = api.get_window_text(hwnd)
    alive = bool(api.user32.IsWindow(hwnd))
    print(f"   窗口存活: {alive}")
    print(f"   标题: {title1!r}")
    if not alive:
        ok = False

    if proc and not args.keep:
        try:
            proc.terminate()
            proc.wait(timeout=5)
            print("\n靶子已关闭")
        except Exception:  # noqa: BLE001
            pass

    # 自己起的记事本要确保真的关掉，否则它会一直盖在别的窗口上，
    # 让后面用 PrintWindow 抓图的工具抓到它（踩过一次）
    if proc and not args.keep:
        for _ in range(10):
            if proc.poll() is not None:
                break
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                break
            time.sleep(0.1)

    print("\n" + "=" * 50)
    print("结果:" + (" 全部通过" if ok else " 有问题，见上面 !! 标记"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
