"""游戏资源更新：标题画面前弹「需要更新xxx的游戏资源」时点「确定」，等它更新完、重启后回到标题。"""
from __future__ import annotations

import time

from ..base import ParamSpec, Task, TaskContext, TaskResult

UPDATE_TEXTS = ("需要更新", "游戏资源", "资源更新", "更新资源", "下载资源")
RESTART_TEXTS = ("游戏即将重启", "检测到更新内容")
CONCLUSION_TEXTS = ("开始旅程", "始旅程", "開始旅程")
CONFIRM_TEXTS = ("确定", "確認", "确认")


class GameUpdateTask(Task):
    name = "game_update"
    label = "游戏资源更新"
    description = "标题画面提示需要更新游戏资源 → 点确定 → 等更新完、重启 → 到标题"
    default_interval = 3600
    default_enabled = False
    hide_in_task_list = True  # 隐藏的前置任务，一条龙全局默认运行
    param_schema = ()

    @staticmethod
    def _center(it):
        c = getattr(it, "center", None)
        b = getattr(it, "box", None)
        try:
            if c is not None:
                return int(c[0]), int(c[1])
            if b is not None and len(b) >= 4:
                return int(b[0] + b[2] // 2), int(b[1] + b[3] // 2)
        except Exception:  # noqa: BLE001
            pass
        return None

    def _ocr(self, ctx: TaskContext):
        try:
            return list(ctx.read_text((0, 0, 1920, 1080), min_conf=0.5) or [])
        except Exception:  # noqa: BLE001
            return []

    def _find_confirm(self, ctx: TaskContext, items, anchors):
        for it in items:
            text = str(getattr(it, "text", "") or "")
            if any(k in text for k in CONFIRM_TEXTS):
                c = self._center(it)
                if c is not None:
                    return c
        # 全屏 OCR 读不出「确定」（✓ 图标挡着）→ 把弹窗区域放大再读一次
        anchor_box = None
        for it in items:
            if any(k in str(getattr(it, "text", "") or "") for k in anchors):
                anchor_box = getattr(it, "box", None)
                break
        if not anchor_box:
            return None
        try:
            import cv2
            from ...capture.frame import Frame
            frame = ctx.frame(force=False)
            img = getattr(frame, "image", None)
            h, w = int(img.shape[0]), int(img.shape[1])
            x0 = max(0, int(anchor_box[0]) - 350)
            x1 = min(w, int(anchor_box[0]) + int(anchor_box[2]) + 350)
            y0 = max(0, int(anchor_box[1]) - 130)
            y1 = min(h, int(anchor_box[1]) + 200)
            big = cv2.resize(img[y0:y1, x0:x1], None, fx=2.0, fy=2.0,
                             interpolation=cv2.INTER_CUBIC)
            for it in ctx.ocr.read(Frame(image=big), None, min_conf=0.4) or []:
                text = str(getattr(it, "text", "") or "")
                box = getattr(it, "box", None)
                if "定" not in text or box is None or len(box) < 4:
                    continue
                cx = int(x0 + (box[0] + box[2] / 2) / 2.0)
                cy = int(y0 + (box[1] + box[3] / 2) / 2.0)
                return cx, cy
        except Exception:  # noqa: BLE001
            pass
        return None

    def run(self, ctx: TaskContext) -> TaskResult:
        t0 = time.time()
        clicked_update = False
        clicked_restart = False
        while time.time() - t0 < 1800:
            if ctx.should_stop():
                return TaskResult.defer(60, "游戏更新被中止")
            items = self._ocr(ctx)
            joined = " | ".join(str(getattr(it, "text", "") or "") for it in items)
            if not clicked_update and not clicked_restart \
                    and not any(k in joined for k in UPDATE_TEXTS + RESTART_TEXTS):
                return TaskResult.done("没有游戏资源更新提示，无需更新")
            if not clicked_update and any(k in joined for k in UPDATE_TEXTS) \
                    and "即将重启" not in joined:
                c = self._find_confirm(ctx, items, UPDATE_TEXTS)
                if c is not None:
                    ctx.log.action("[更新] 看到「需要更新游戏资源」提示 → 点「确定」(%d,%d)", c[0], c[1])
                    ctx.click(c[0], c[1])
                    clicked_update = True
                    ctx.sleep(2.0)
                    if hasattr(ctx, "invalidate"):
                        ctx.invalidate()
                    continue
            if not clicked_restart and any(k in joined for k in RESTART_TEXTS):
                c = self._find_confirm(ctx, items, RESTART_TEXTS)
                if c is not None:
                    ctx.log.action("[更新] 更新完成，提示「游戏即将重启」→ 点「确定」(%d,%d)", c[0], c[1])
                    ctx.click(c[0], c[1])
                    clicked_restart = True
                    ctx.sleep(3.0)
                    if hasattr(ctx, "invalidate"):
                        ctx.invalidate()
                    continue
            if clicked_update and any(k in joined for k in CONCLUSION_TEXTS):
                ctx.log.info("游戏资源更新完成 → 已回到标题画面（开始旅程）")
                return TaskResult.done("游戏资源更新完成")
            ctx.sleep(3.0)
        if not clicked_update:
            return TaskResult.done("没有游戏资源更新提示，无需更新")
        return TaskResult.defer(60, "游戏资源更新等待超时")
