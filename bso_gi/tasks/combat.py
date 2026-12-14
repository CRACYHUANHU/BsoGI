"""战斗控制：不靠游戏自带自动战斗，自己按画面打。

这一层是"能不能真正刷起来"的关键。设计参考 APC 的角色技能控制器，
但简化到可维护的程度：

**观测**  约 15Hz 抓帧 → 识别三类信息
1. 技能按钮图标亮/暗（能放不能放）
2. 血条比例（自己/敌人）
3. 特殊提示（闪避提示、终结技就绪）

**决策**  优先级固定的规则链，不做强化学习：
1. 有闪避提示 → 按闪避
2. 终结技就绪 → 放
3. 主技能亮 → 放
4. 普攻兜底

**执行**  每次只发一个动作，动作后有冷却，避免刷屏。
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Optional

from ..vision.colors import HSV_GREEN, HSV_RED_LOW, bar_fill_ratio

log = logging.getLogger(__name__)


@dataclass
class CombatConfig:
    """战斗参数。坐标全部是客户区坐标，相对比例。"""

    # 技能按钮位置（相对坐标 0~1）
    skill_slots: list[tuple[float, float]] = field(
        default_factory=lambda: [(0.86, 0.78), (0.92, 0.70), (0.80, 0.86)]
    )
    ultimate: tuple[float, float] = (0.94, 0.86)
    dodge: tuple[float, float] = (0.90, 0.90)

    # 键位（键鼠操作时用）
    key_normal_attack: int = 0x20  # 空格
    key_dodge: int = 0x10  # Shift
    key_skill_1: int = 0x45  # E
    key_skill_2: int = 0x51  # Q

    # 血条区域（相对坐标 left, top, w, h）
    self_hp_bar: tuple[float, float, float, float] = (0.30, 0.90, 0.40, 0.012)
    enemy_hp_bar: tuple[float, float, float, float] = (0.38, 0.06, 0.24, 0.012)

    # 节奏
    tick: float = 0.15
    action_cooldown: float = 0.35
    low_hp_ratio: float = 0.35

    def px(self, frame_size: tuple[int, int], rel: tuple[float, float]) -> tuple[int, int]:
        w, h = frame_size
        return int(rel[0] * w), int(rel[1] * h)

    def rect(self, frame_size: tuple[int, int], rel: tuple[float, float, float, float]):
        w, h = frame_size
        return (int(rel[0] * w), int(rel[1] * h), int(rel[2] * w), int(rel[3] * h))


class CombatController:
    """按技能图标亮暗连招的简易控制器。"""

    def __init__(self, ctx, cfg: CombatConfig | None = None):
        self.ctx = ctx
        self.cfg = cfg or CombatConfig()
        self._last_action = 0.0
        self.actions = 0
        self.skills_used = 0
        self.ult_used = 0
        self.dodges = 0

    def _ready(self) -> bool:
        return (time.time() - self._last_action) >= self.cfg.action_cooldown

    def _icon_lit(self, frame, rel: tuple[float, float]) -> bool:
        """技能图标是否亮着（能放）。

        判定：图标中心一小块区域的平均亮度高于阈值。
        暗掉（CD 中）的图标通常会变灰，亮度显著下降。
        """
        cx, cy = self.cfg.px(frame.shape, rel)
        r = 18
        box = (max(0, cx - r), max(0, cy - r), r * 2, r * 2)
        b, g, rr = frame_mean(frame, box)
        return (b + g + rr) / 3 > 110

    def step(self, frame) -> str:
        """执行一次决策，返回做了什么（便于日志与统计）。"""
        if frame is None or not self._ready():
            return "wait"

        size = frame.shape

        # ① 血太低先闪
        hp = bar_fill_ratio(frame, self.cfg.rect(size, self.cfg.self_hp_bar),
                            HSV_GREEN[0], HSV_GREEN[1])
        if 0 < hp < self.cfg.low_hp_ratio:
            self.ctx.key(self.cfg.key_dodge)
            self.dodges += 1
            return self._done("dodge-low-hp")

        # ② 终结技就绪
        if self._icon_lit(frame, self.cfg.ultimate):
            self.ctx.key(self.cfg.key_skill_2)
            self.ult_used += 1
            return self._done("ultimate")

        # ③ 技能亮就放
        for i, slot in enumerate(self.cfg.skill_slots):
            if self._icon_lit(frame, slot):
                self.ctx.key(self.cfg.key_skill_1 if i == 0 else self.cfg.key_skill_2)
                self.skills_used += 1
                return self._done(f"skill{i + 1}")

        # ④ 兜底普攻
        self.ctx.key(self.cfg.key_normal_attack)
        return self._done("attack")

    def _done(self, what: str) -> str:
        self._last_action = time.time()
        self.actions += 1
        return what

    def fight(self, timeout: float = 300.0, finish_check=None) -> str:
        """循环打，直到 finish_check() 为真或超时。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.ctx.should_stop():
                return "stopped"
            if finish_check and finish_check():
                return "finished"
            f = self.ctx.grab_or_none()
            if f is not None:
                what = self.step(f)
                if what not in ("wait",):
                    log.debug("combat: %s", what)
            time.sleep(self.cfg.tick)
        return "timeout"


def frame_mean(frame, box: tuple[int, int, int, int]) -> tuple[int, int, int]:
    from ..vision.colors import average_color

    return average_color(frame, box)
