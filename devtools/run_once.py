"""通过 GUI run_tool 调用：一次性跑某个任务（管理员子进程），并等调度器跑完。"""
from __future__ import annotations

import os
import sys
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
OUT = os.path.join(ROOT, "logs", "_run_once_out.txt")


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    try:
        with open(OUT, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        pass


def main() -> int:
    task = sys.argv[1] if len(sys.argv) > 1 else "claim_rewards"
    deadline = float(sys.argv[2]) if len(sys.argv) > 2 else 240.0
    log(f"run_once start task={task}")

    def on_event(ev):
        res = getattr(ev, "result", None)
        extra = ""
        if res is not None:
            extra = (f" verb={getattr(res, 'verb', '')} msg={getattr(res, 'message', '')}"
                     f" stats={getattr(res, 'stats', '')}")
        log(f"EVENT {ev.kind} task={ev.task} {ev.message}{extra}")

    try:
        from bso_gi.app import App
        app = App(only_tasks=[task], on_event=on_event,
                  input_backend="sendinput")
        app.start(run_once=True)
        t0 = time.time()
        while app.scheduler and app.scheduler.is_running and time.time() - t0 < deadline:
            time.sleep(0.5)
        alive = bool(app.scheduler and app.scheduler.is_running)
        log(f"run_once wait done alive={alive}")
        app.stop()
        log("run_once done")
        return 0
    except Exception as e:  # noqa: BLE001
        log(f"run_once failed: {e}")
        log(traceback.format_exc()[-1500:])
        return 1


if __name__ == "__main__":
    sys.exit(main())
