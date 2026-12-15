"""通用 UI 操作：弹窗处理、菜单导航、加载等待。

这些是几乎所有任务都会用到的"积木"，放在这里是为了不重复写。
"""
from __future__ import annotations

import time
from typing import Optional

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # 只在类型检查时导入，运行时不拉 cv2
    from ...vision.match import Match

from ..base import TaskContext, TaskResult, Verb

# 常见的"什么都点不动"的状态识别：黑屏、加载条、转圈
LOADING_TTL = 45.0


def dismiss_popups(ctx: TaskContext, known: tuple[str, ...] = (), max_rounds: int = 6) -> int:
    """连续关掉已知弹窗（关到找不到为止）。

    返回关掉的个数。``known`` 是模板名列表，按顺序尝试。
    """
    closed = 0
    for _ in range(max_rounds):
        hit = None
        for name in known:
            m = ctx.find(name, threshold=0.82)
            if m is not None:
                hit = (name, m)
                break
        if hit is None:
            break
        name, m = hit
        ctx.log.action("关闭弹窗 %s (%.2f)", name, m.score)
        ctx.click_match(m)
        ctx.sleep(0.6)
        closed += 1
    return closed


def wait_until_any(ctx: TaskContext, names: tuple[str, ...], timeout: float = 20.0,
                   interval: float = 0.3) -> Optional[tuple[str, Match]]:
    """等到其中任一模板出现，返回 (名字, Match)。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if ctx.should_stop():
            return None
        frame = ctx.grab_or_none()
        if frame is not None:
            for n in names:
                try:
                    m = ctx.find_on(frame, n)
                except FileNotFoundError:
                    continue
                if m is not None:
                    return n, m
        time.sleep(interval)
    return None


def wait_gone(ctx: TaskContext, name: str, timeout: float = 20.0, interval: float = 0.3) -> bool:
    """等某个模板消失。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if ctx.should_stop():
            return False
        if not ctx.has(name):
            return True
        time.sleep(interval)
    return False


def navigate(ctx: TaskContext, path: tuple[str, ...], *, close_on_fail: bool = True) -> bool:
    """依次点击一串按钮进入目标界面。

    每一步都会等下一步要点的东西出现；中途失败会尝试返回主界面。
    """
    for i, step in enumerate(path):
        m = ctx.wait(step, timeout=12.0)
        if m is None:
            ctx.log.warn("导航失败：找不到 %s", step)
            if close_on_fail:
                back_to_main(ctx)
            return False
        ctx.log.action("点击 %s", step)
        ctx.click_match(m)
        ctx.sleep(0.8)
    return True


def back_to_main(ctx: TaskContext, esc_times: int = 3, anchor: str = "main_hud") -> bool:
    """反复按 ESC 直到回到可操作的主界面附近。

    ``anchor`` 是主界面的锚点模板。它**还没采集**是常态（项目刚起步），
    这种情况下不能反复按 ESC 骂人，直接判定成功并返回——
    因为没有任何证据说明我们卡在子界面里。
    """
    import os

    # 键位不写死：ESC 走动作键位表（configs/actions.yaml 的 escape；延迟导入避免包级循环）
    from ..builtin import get_actions

    anchor_path = os.path.join(ctx.template_dir, f"{anchor}.png")
    if not os.path.exists(anchor_path):
        ctx.log.debug("主界面锚点 %s 未采集，跳过 ESC 回退", anchor)
        return True

    for _ in range(esc_times):
        if ctx.should_stop():
            return False
        frame = ctx.grab_or_none()
        if frame is not None:
            try:
                if ctx.find_on(frame, anchor, threshold=0.8) is not None:
                    return True
            except FileNotFoundError:
                return True
        get_actions().press(ctx, "escape")  # ESC
        ctx.sleep(0.5)
    return False


def click_if_found(ctx: TaskContext, name: str, *, threshold: float = 0.85,
                   wait: float = 0.0) -> bool:
    """找得到就点，找不到就算了。"""
    if wait > 0:
        m = ctx.wait(name, timeout=wait, threshold=threshold)
    else:
        m = ctx.find(name, threshold=threshold)
    if m is None:
        return False
    ctx.log.action("点击 %s (%.2f)", name, m.score)
    ctx.click_match(m)
    return True
