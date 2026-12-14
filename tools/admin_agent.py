"""常驻的管理员 agent：在管理员权限下持续执行自动化命令。

为什么需要它：
    launcher.exe 的 manifest 是 highestAvailable → 本机（管理员账户）自动管理员
    launcher 拉起的 AzurPromilia.exe 继承管理员权限
    Windows UIPI 会**静默丢弃**低权限进程发给高权限窗口的一切输入
      - SendInput / SetCursorPos+MouseEvent：点到别处，无反应
      - PostMessage：返回 0（ACCESS_DENIED）
      - SetForegroundWindow：返回 0

    而抓图不受限（dxgi/printwindow 都能读），所以看起来能抓图但点不动。

用法（提权后运行）::

    Start-Process powershell -Verb RunAs -ArgumentList '-File tools\\admin_agent.ps1'

协议：轮询 `logs/admin_cmd.json`，里面写 {id, action, args}，执行后把结果写
`logs/admin_result.json`，并把 id 回显。调用方（普通权限的 python）只需要写
命令文件、读结果文件 —— 文件 I/O 不受 UIPI 限制。
"""
from __future__ import annotations

import json
import os
import sys
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

CMD = os.path.join(ROOT, "logs", "admin_cmd.json")
RES = os.path.join(ROOT, "logs", "admin_result.json")
LOG = os.path.join(ROOT, "logs", "admin_agent.log")


def log(msg: str) -> None:
    try:
        os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%H:%M:%S')}] {msg}\n")
    except OSError:
        pass
    try:
        print(msg, flush=True)
    except UnicodeEncodeError:
        pass


def is_admin() -> bool:
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def run_action(action: str, args: dict) -> dict:
    """执行一条动作，返回结果 dict。"""
    from bso_gi.win32 import api

    api.set_process_dpi_aware()

    if action == "ping":
        return {"ok": True, "admin": is_admin()}

    if action == "focus":
        hwnd = int(args["hwnd"])
        ok = api.try_set_foreground(hwnd)
        time.sleep(0.4)
        return {"ok": bool(ok), "foreground": int(api.user32.GetForegroundWindow() or 0)}

    if action == "click":
        hwnd = int(args["hwnd"])
        x, y = int(args["x"]), int(args["y"])
        hold = float(args.get("hold", 0.06))
        backend = args.get("backend", "sendinput")
        api.try_set_foreground(hwnd)
        time.sleep(0.25)
        from bso_gi.input import InputController

        with InputController(hwnd, backend=backend) as ctrl:
            ctrl.move_to(x, y)
            time.sleep(0.15)
            ctrl.click(x, y, hold=hold)
        return {"ok": True}

    if action == "key":
        hwnd = int(args["hwnd"])
        vk = int(args["vk"])
        hold = float(args.get("hold", 0.05))
        api.try_set_foreground(hwnd)
        time.sleep(0.2)
        from bso_gi.input import InputController

        with InputController(hwnd, backend=args.get("backend", "sendinput")) as ctrl:
            ctrl.key_press(vk, hold=hold)
        return {"ok": True}

    if action == "shot":
        # 写文件路径由调用方给（也可不填，返回 base64——太大，改用文件）
        outp = args.get("out", os.path.join(ROOT, "logs", "admin_shot.png"))
        import cv2

        from bso_gi.capture import ScreenCapture

        with ScreenCapture(int(args["hwnd"])) as cap:
            f = cap.grab()
            cv2.imwrite(outp, f.image)
            return {"ok": True, "path": outp, "size": [f.width, f.height],
                    "backend": cap.backend.name if cap.backend else "?"}

    if action == "ocr":
        from bso_gi.capture import ScreenCapture
        from bso_gi.vision.ocr import Ocr

        with ScreenCapture(int(args["hwnd"])) as cap:
            f = cap.grab()
        o = Ocr()
        res = o.read_text(f.image)
        return {"ok": True,
                "texts": [{"text": getattr(r, "text", ""),
                           "conf": float(getattr(r, "conf", 0) or 0),
                           "box": getattr(r, "box", None)} for r in res]}

    if action == "probe_input":
        from bso_gi.input import probe_all

        ps = probe_all(int(args["hwnd"]))
        return {"ok": True,
                "results": [{"backend": p.backend, "ok": p.ok,
                             "status": p.status, "detail": p.detail}
                            for p in ps]}

    if action == "self_check":
        # 跑一次自检：点画面安全点看前后变化
        pass

    return {"ok": False, "error": f"未知动作 {action}"}


def main() -> int:
    if not is_admin():
        log("!! 不是管理员权限，跑不了")
        return 2

    log("=" * 50)
    log("admin_agent 启动（管理员）")
    last_id = ""

    deadline = time.time() + float(os.environ.get("AP_AGENT_TTL", "7200"))
    while time.time() < deadline:
        if os.path.exists(CMD):
            try:
                with open(CMD, "r", encoding="utf-8") as f:
                    cmd = json.load(f)
            except (OSError, json.JSONDecodeError):
                time.sleep(0.2)
                continue

            cid = str(cmd.get("id", ""))
            if cid and cid != last_id:
                last_id = cid
                action = cmd.get("action", "")
                args = cmd.get("args", {}) or {}
                log(f"执行 {cid}: {action}")
                t0 = time.time()
                try:
                    result = run_action(action, args)
                except Exception as e:  # noqa: BLE001
                    result = {"ok": False, "error": str(e)[:200],
                              "tb": traceback.format_exc()[-500:]}
                result["id"] = cid
                result["elapsed"] = round(time.time() - t0, 2)
                try:
                    with open(RES + ".tmp", "w", encoding="utf-8") as f:
                        json.dump(result, f, ensure_ascii=False)
                    os.replace(RES + ".tmp", RES)
                except OSError as e:
                    log(f"写结果失败: {e}")
                log(f"  -> {result.get('ok')} {str(result.get('error', ''))[:80]}")

        time.sleep(0.25)

    log("admin_agent 到期退出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
