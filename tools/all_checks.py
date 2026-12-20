"""一键自检：把所有检查和端到端试跑串成一条命令。

`selftest` 是纯单元检查；这个把**所有能自动跑的都跑一遍**，包括：
1. 语法检查（全部 .py）
2. 离线单元自检（selftest）
3. 各专项测试脚本
4. 配置一致性（check_config）
5. 能力矩阵（capabilities）
6. 黑盒彩排（rehearse，需要桌面）
7. 抓图输入全链路（dry_run，需要桌面）

每项独立跑，一项失败不中断后面的。最后汇总。

用法::

    python tools/all_checks.py              # 全跑
    python tools/all_checks.py --no-ui      # 跳过需要桌面的（彩排/试跑）
    python tools/all_checks.py --fast       # 跳过耗时项（OCR 专项/彩排）
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def run(script: str, args: list[str] | None = None, timeout: int = 240) -> tuple[bool, str, float]:
    """跑一个脚本，返回 (成功?, 末尾输出, 耗时秒)。"""
    cmd = [sys.executable, os.path.join(ROOT, script)] + (args or [])
    t0 = time.perf_counter()
    try:
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        dt = time.perf_counter() - t0
        out = (r.stdout or "").strip().splitlines()
        tail = " | ".join(out[-2:]) if out else (r.stderr or "")[-160:]
        return r.returncode == 0, tail, dt
    except subprocess.TimeoutExpired:
        return False, "超时", time.perf_counter() - t0
    except Exception as e:  # noqa: BLE001
        return False, str(e)[:120], time.perf_counter() - t0


def syntax_check() -> tuple[bool, str, float]:
    """所有 .py 语法检查（比每个文件起一次快得多）。"""
    import ast
    import glob

    t0 = time.perf_counter()
    bad = []
    files = [f for f in glob.glob(os.path.join(ROOT, "**", "*.py"), recursive=True)
             if "_wheels" not in f and "__pycache__" not in f]
    for f in files:
        try:
            with open(f, encoding="utf-8") as fh:
                ast.parse(fh.read())
        except SyntaxError as e:
            bad.append(f"{os.path.basename(f)}:{e.lineno}")
    dt = time.perf_counter() - t0
    if bad:
        return False, f"{len(bad)} 个文件有语法错误: {', '.join(bad[:3])}", dt
    return True, f"{len(files)} 个文件全部通过", dt


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("all-checks", description="一键跑全部检查")
    ap.add_argument("--no-ui", action="store_true", help="跳过需要桌面的项")
    ap.add_argument("--fast", action="store_true", help="跳过耗时项")
    args = ap.parse_args(argv)

    checks: list[tuple[str, object]] = [("语法检查", syntax_check)]

    checks.append(("离线自检 selftest", lambda: run("tools/selftest.py")))
    checks.append(("配置一致性", lambda: run("tools/check_config.py")))
    checks.append(("批处理格式", lambda: run("tools/check_scripts.py")))
    checks.append(("能力矩阵", lambda: run("tools/capabilities.py", ["--json"])))
    checks.append(("交付核对", lambda: run("tools/acceptance.py", ["--json"])))
    # 自检/回归：模板体检 + 日志自诊断 + 真实帧回放（真实帧回放用 --quick 限量跑）
    checks.append(("模板体检", lambda: run("devtools/check_templates.py", ["--quick"])))
    checks.append(("日志自诊断", lambda: run("devtools/diagnose_logs.py")))
    checks.append(("真实帧回放", lambda: run("devtools/replay_flow.py", ["--quick"])))

    for t in ("tests/test_ocr.py", "tests/test_ocr_region.py", "tests/test_hotkey.py",
              "tests/color_cases.py", "tests/test_buffer.py", "tests/test_uid.py",
              "tests/test_frame_reuse.py", "tests/test_gui.py", "tests/test_session.py",
              "tests/test_input.py", "tests/test_record.py",
              "tests/test_combat_analyze.py", "tests/test_minimap.py",
              "tests/test_window_rule.py", "tests/test_key_modes.py",
              "tests/test_gamepad.py", "tests/test_device.py",
              "tests/test_versions.py", "tests/test_install_state.py",
              "tests/test_elevation.py", "tests/test_order_board.py",
              "tests/test_task_contract.py", "tests/test_coordinator.py",
              "tests/test_config_store.py", "tests/test_canvas.py",
              "tests/test_triggers.py", "tests/test_onedragon.py",
              "tests/test_pipeline_v2.py", "tests/test_launcher.py",
              "tests/test_actions.py", "tests/test_builtin_actions.py",
              "tests/test_window_binding.py", "tests/test_notify.py",
              "tests/test_activity_daily.py", "tests/test_flow.py", "tests/test_click_coords.py", "tests/test_shapes.py", "tests/test_capture_leak.py", "tests/test_capture_wgc.py"):
        name = os.path.basename(t)
        checks.append((name, (lambda p=t: run(p))))
    for t in ("tests/test_automation_framework.py", "tests/test_second_batch.py",
              "tests/test_framework_batch3.py", "tests/test_gui_update.py", "tests/test_world_route.py", "tests/test_navigation.py"):
        name = os.path.basename(t)
        checks.append((name, (lambda p=t: run(p))))

    if not args.no_ui:
        checks.append(("黑盒彩排 rehearse", lambda: run("tools/rehearse.py", timeout=300)))
        checks.append(("全链路 dry_run", lambda: run("tools/dry_run.py")))
    if not args.fast:
        checks.append(("性能基准 bench", lambda: run("tools/bench.py", ["--repeat", "1"], 400)))

    print("=" * 66)
    print(" BsoGI 一键自检")
    print("=" * 66)

    results = []
    for name, fn in checks:
        print(f"  …  {name}", end="", flush=True)
        ok, detail, dt = fn()  # type: ignore[operator]
        results.append((name, ok, detail, dt))
        flag = "✓" if ok else "✗"
        print(f"\r  {flag}  {name:<28s} {dt:6.1f}s   {detail[:60]}")

    print("=" * 66)
    passed = sum(1 for _n, ok, _d, _t in results if ok)
    total_s = sum(t for _n, _o, _d, t in results)
    print(f" {passed}/{len(results)} 项通过    总耗时 {total_s:.1f}s")

    # 收尾：清理自检过程中起过的记事本靶子，避免它盖住后面的抓图
    _cleanup_notepad()

    failed = [(n, d) for n, ok, d, _t in results if not ok]
    if failed:
        print("\n 失败项：")
        for n, d in failed:
            print(f"   - {n}: {d}")
        return 1
    print("\n 全部通过。")
    return 0


def _cleanup_notepad() -> None:
    """关掉 dry_run 起的记事本（没关掉会挡住后续抓图）。"""
    try:
        import psutil

        killed = 0
        for p in psutil.process_iter(["pid", "name"]):
            if (p.info.get("name") or "").lower() == "notepad.exe":
                try:
                    p.kill()
                    killed += 1
                except Exception:  # noqa: BLE001
                    pass
        if killed:
            print(f"\n（清理了 {killed} 个遗留的记事本窗口）")
    except Exception:  # noqa: BLE001
        pass


if __name__ == "__main__":
    sys.exit(main())
