"""输入自检任务：确认「点击真的送到游戏里」。

这是整个项目最关键的一步——通道通不等于游戏认。
做法：往画面一个安全位置点一下，比较前后帧差异。

几种可能：
- `click_effective: true` → 输入有效，可以开始采集模板做任务
- `false` + 差异为 0 → 要么点在了纯色区域，要么这个后端游戏不认
- `false` + 有差异但不够 → 阈值定太高，调 `change_threshold`

如果当前后端无效，会**自动逐个试其它后端**，找到第一个有效的写进
`configs/devices.json` 和 `logs/selftest.json`，下次启动直接用。

结果同时写进 `logs/selftest.json`，GUI 和 CLI 都能读。
"""
from __future__ import annotations

import json
import os
import time
from typing import Optional

import numpy as np

from ..base import ParamSpec, Task, TaskContext, TaskResult
from ...config import ROOT
from . import get_actions


class SelfCheckTask(Task):
    name = "self_check"
    label = "输入自检"
    description = "验证抓图与输入是否真的送达游戏（无害点击 + 画面变化检测）"
    default_interval = 24 * 3600
    default_enabled = True
    hide_in_task_list = True  # 隐藏的前置任务，一条龙全局默认运行
    param_schema = (
        ParamSpec("probe_point", "探测点（x,y，0~1）", "point", hint="画面相对坐标"),
        ParamSpec("change_threshold", "画面变化阈值", "float", minimum=0.0),
        ParamSpec("try_all_backends", "自动尝试所有抓图后端", "bool"),
        ParamSpec("anchors", "锚点检查（逗号分隔）", "csv", hint="留空 = 跳过"),
    )

    def __init__(self, config=None):
        super().__init__(config)
        self.probe_point = tuple(self.config.get("probe_point", (0.5, 0.35)))
        self.change_threshold = float(self.config.get("change_threshold", 1.2))
        # 只有这些名字会参与"找锚点"
        self.anchor_names = list(self.config.get("anchors", []) or [])
        # 是否在后端无效时自动换别的后端试
        self.try_all_backends = bool(self.config.get("try_all_backends", True))

    def run(self, ctx: TaskContext) -> TaskResult:
        report: dict = {"time": time.strftime("%Y-%m-%d %H:%M:%S")}

        # ① 抓图
        f = ctx.grab()
        report["capture"] = {
            "backend": getattr(ctx.capture.backend, "name", "?"),
            "size": [f.width, f.height],
            "blank": f.is_blank(),
        }
        if f.is_blank():
            self._write(report)
            return TaskResult.retry(300, "抓到的是空白帧，抓图后端不适用（改窗口化 / 换后端）")

        # ② 锚点（只看配置里列出的）
        anchors_found = []
        for n in self.anchor_names:
            try:
                m = ctx.find_on(f, n)
            except FileNotFoundError:
                continue
            if m is not None:
                anchors_found.append({"name": n, "score": round(m.score, 3)})
        report["anchors_checked"] = self.anchor_names
        report["anchors"] = anchors_found

        # ③ 点击探针
        px = int(f.width * self.probe_point[0])
        py = int(f.height * self.probe_point[1])
        report["probe_point"] = [px, py]
        report["threshold"] = self.change_threshold

        used_backend = ctx.input.backend_name
        ok, diff = self._probe(ctx, px, py)
        report["backend_used"] = used_backend
        report["click_diff"] = round(diff, 3)
        report["click_effective"] = ok

        # ④ 无效就换后端再试
        if not ok and self.try_all_backends:
            tried = []
            for name in self._other_backends(used_backend):
                ctx.log.info("当前后端无效，换 %s 再试", name)
                try:
                    ok2, diff2, backend = self._probe_with(ctx, name, px, py)
                except Exception as e:  # noqa: BLE001
                    tried.append({"backend": name, "error": str(e)[:80]})
                    continue
                tried.append({"backend": name, "ok": ok2, "diff": round(diff2, 3)})
                if ok2:
                    ok, diff, used_backend = ok2, diff2, backend
                    report["backend_used"] = backend
                    report["click_diff"] = round(diff, 3)
                    report["click_effective"] = True
                    break
                ctx.sleep(0.3)
            report["fallback_tried"] = tried

        # ⑤ 点击无效时，再试三种按键模式——
        #    有些游戏不认鼠标合成事件，但键盘认；也有的只认扫描码。
        if not ok:
            kb = self._try_keyboard(ctx)
            report.update(kb)
            if kb.get("keyboard_effective"):
                ok = True
                report["click_effective"] = True
                report["backend_used"] = kb.get("backend_used", used_backend)

        self._write(report)
        self._save_backend(report.get("backend_used")) if ok else None

        if ok and report.get("click_effective"):
            msg = f"输入有效（后端 {report['backend_used']}，画面变化 {report['click_diff']:.2f}）"
            if report.get("fallback_tried"):
                msg += "，已从默认后端切换过来"
            return TaskResult.done(msg, **report)
        if ok and report.get("keyboard_effective"):
            mode = report.get("key_mode_used", "?")
            return TaskResult.done(
                f"鼠标点击无效，但键盘有效（key_mode={mode}）；"
                "建议在 app.yaml 里把 input.backend 设为 sendinput 并调 key_mode",
                **report)
        return TaskResult.defer(
            1800,
            f"点击和键盘都没引起画面变化（diff={diff:.2f}）；"
            "可能点在空白处，或所有输入方式游戏都不认",
            **report,
        )

    # ── 内部 ────────────────────────────────────────────────────────────
    def _probe(self, ctx: TaskContext, px: int, py: int) -> tuple[bool, float]:
        """点一下，比较前后帧。

        **不能**用 ``ctx.grab()``/``ctx.frame()``：它们有帧缓存，点完之后再取
        会拿到点击前的画面，diff 永远是 0。这里强制抓新帧。

        另外：只有点完之后画面**变了**才算"送到"。所以在点之前先确认画面稳定，
        否则如果画面本来就一直在动（滚动、动画），diff 会虚高。
        """
        ctx.invalidate()
        f0 = ctx.grab()
        time.sleep(0.15)
        f0b = ctx.grab()
        if f0b is not None and f0b.image.shape == f0.image.shape:
            idle = float(np.abs(f0b.image.astype(np.int16) - f0.image.astype(np.int16)).mean())
            if idle > self.change_threshold:
                ctx.log.warn("画面本身在动（差异 %.2f），自检结果不可靠", idle)
        f0 = f0b or f0

        try:
            ctx.input.click(px, py)
        except Exception as e:  # noqa: BLE001
            ctx.log.warn("点击失败: %s", e)
            return False, 0.0
        time.sleep(0.8)
        f1 = ctx.grab()
        if f1 is None or f1.image.shape != f0.image.shape:
            return True, 999.0
        diff = float(np.abs(f1.image.astype(np.int16) - f0.image.astype(np.int16)).mean())
        return diff >= self.change_threshold, diff

    def _probe_with(self, ctx: TaskContext, name: str, px: int, py: int) -> tuple[bool, float, str]:
        """临时切到指定后端做一次探测。"""
        from ...input import create_backend

        be = create_backend(name, ctx.input.hwnd)
        be.start()
        f0 = ctx.grab_or_none()
        if f0 is None:
            be.close()
            return False, 0.0, name
        try:
            if name == "sendinput":
                from ...win32 import api

                api.try_set_foreground(ctx.input.hwnd)
                time.sleep(0.25)
            be.click(px, py)
            time.sleep(0.8)
            f1 = ctx.grab_or_none()
            if f1 is None or f1.image.shape != f0.image.shape:
                return True, 999.0, name
            diff = float(np.abs(f1.image.astype(np.int16) - f0.image.astype(np.int16)).mean())
            return diff >= self.change_threshold, diff, name
        finally:
            be.close()

    @staticmethod
    def _other_backends(current: str) -> list[str]:
        from ...input import AUTO_ORDER, available_backends

        return [b for b in AUTO_ORDER if b != current and b in available_backends()]

    # ── 键盘兜底 ────────────────────────────────────────────────────────
    def _try_keyboard(self, ctx: TaskContext, vk: Optional[int] = None) -> dict:
        """鼠标点不动时，试三种按键模式看键盘通道通不通。

        默认用动作表里的 escape（VK 27 = Esc）而不是别的键：它通常不会触发什么
        不可逆的操作（最多关掉一个面板，再按一次就回来）。这里要逐种 key_mode
        新建原始 SendInputBackend 探针（测的是通道本身），所以直接用 VK 值发、
        不经过 ctx；VK 从 configs/actions.yaml 的 escape 动作取，不再写死。
        """
        import time as _t

        from ...input.sendinput import SendInputBackend
        from ...win32 import api

        if vk is None:
            vk = get_actions().get_spec("escape").vk
        out: dict = {"keyboard_tried": [], "keyboard_effective": False}
        hwnd = ctx.input.hwnd
        ctx.invalidate()
        f0 = ctx.grab()
        for mode in ("vk", "scancode", "both"):
            api.try_set_foreground(hwnd)
            _t.sleep(0.3)
            try:
                be = SendInputBackend(hwnd, key_mode=mode)
                be.start()
                be.key_press(vk, hold=0.06)
                be.close()
            except Exception as e:  # noqa: BLE001
                out["keyboard_tried"].append({"mode": mode, "error": str(e)[:60]})
                continue
            _t.sleep(0.7)
            f1 = ctx.grab()
            if f1.image.shape != f0.image.shape:
                diff = 999.0
            else:
                diff = float(np.abs(f1.image.astype(np.int16)
                                    - f0.image.astype(np.int16)).mean())
            hit = diff >= self.change_threshold
            out["keyboard_tried"].append({"mode": mode, "diff": round(diff, 2), "ok": hit})
            ctx.log.info("键盘模式 %s: 差异 %.2f %s", mode, diff, "有效" if hit else "无效")
            if hit:
                out["keyboard_effective"] = True
                out["key_mode_used"] = mode
                out["keyboard_diff"] = round(diff, 3)
                # 有效就写进配置，下次直接用
                self._save_key_mode(mode)
                break
            _t.sleep(0.3)
        return out

    @staticmethod
    def _save_key_mode(mode: str) -> None:
        try:
            import yaml
        except ImportError:  # pragma: no cover
            return
        path = os.path.join(ROOT, "configs", "app.yaml")
        if not os.path.exists(path):
            return
        try:
            with open(path, encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            if (data.get("input") or {}).get("key_mode") == mode:
                return
            data.setdefault("input", {})["key_mode"] = mode
            with open(path, "w", encoding="utf-8") as f:
                yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _save_backend(name: str | None) -> None:
        """把验证有效的后端写进 configs/app.yaml，下次直接用。"""
        if not name:
            return
        try:
            import yaml
        except ImportError:  # pragma: no cover
            return
        path = os.path.join(ROOT, "configs", "app.yaml")
        if not os.path.exists(path):
            return
        try:
            with open(path, encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            current = (data.get("input") or {}).get("backend", "auto")
            if current == name:
                return
            data.setdefault("input", {})["backend"] = name
            with open(path, "w", encoding="utf-8") as f:
                yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _write(report: dict) -> None:
        os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
        path = os.path.join(ROOT, "logs", "selftest.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
