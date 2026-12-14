"""诊断：直接启动 AzurPromilia.exe 为什么秒退。

用法::

    python tools/diag_launch.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

GAME = r"E:\AzurPromilia\AzurPromilia_Game\AzurPromilia.exe"
WD = os.path.dirname(GAME)


def main() -> int:
    print(f"启动: {GAME}")
    print(f"工作目录: {WD}")

    env = dict(os.environ)
    try:
        p = subprocess.Popen([GAME], cwd=WD, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        print(f"启动失败: {e}")
        return 1

    print(f"pid={p.pid}")
    t0 = time.time()
    last_mb = 0
    for i in range(40):
        time.sleep(0.5)
        rc = p.poll()
        alive = rc is None
        try:
            import psutil
            proc = psutil.Process(p.pid)
            mem = proc.memory_info().rss / 1024 / 1024
            threads = proc.num_threads()
        except Exception:
            mem = threads = 0
        if i % 2 == 0:
            print(f"  t={time.time()-t0:4.1f}s alive={alive} rc={rc} "
                  f"mem={mem:.0f}MB threads={threads}")
        if not alive:
            print(f"  -> 退出码: {rc}  存活 {time.time()-t0:.1f}s")
            break

    try:
        out, err = p.communicate(timeout=2)
        if out:
            print("stdout:", out[:800].decode("utf-8", "ignore"))
        if err:
            print("stderr:", err[:800].decode("utf-8", "ignore"))
    except Exception:
        pass

    # 检查游戏日志
    logdir = os.path.join(WD, "PersistentDataPath", "Log")
    if os.path.isdir(logdir):
        fs = sorted(os.listdir(logdir), key=lambda f: os.path.getmtime(
            os.path.join(logdir, f)), reverse=True)[:3]
        print("\n最近日志文件:")
        for f in fs:
            print(f"  {f}  {time.strftime('%H:%M:%S', time.localtime(os.path.getmtime(os.path.join(logdir, f))))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
