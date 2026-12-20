"""扩展玩法的 beta 占位任务（声明式流程引用 configs/flows/<name>.yaml）。

这些任务按 OCR 文案导航（菜单 → 功能入口 → 操作按钮），没有实机截图验证过，
默认停用、标 beta；首次运行请人在旁边看着，跑不通会 defer 并写明哪一步没认到。
"""
from __future__ import annotations

import os

from ..base import Task, TaskContext, TaskResult


class _BetaFlowTask(Task):
    default_interval = 6 * 3600
    default_enabled = False
    hide_in_task_list = False
    beta = True

    @staticmethod
    def _flow_path(name: str) -> str:
        candidates = []
        try:
            from ...config import CONFIG_DIR
            candidates.append(os.path.join(CONFIG_DIR, "flows", f"{name}.yaml"))
        except Exception:  # noqa: BLE001
            pass
        try:
            from ...paths import BUNDLE_DIR
            candidates.append(os.path.join(BUNDLE_DIR, "configs", "flows", f"{name}.yaml"))
        except Exception:  # noqa: BLE001
            pass
        for p in candidates:
            if p and os.path.exists(p):
                return p
        return ""

    def run(self, ctx: TaskContext) -> TaskResult:
        path = self._flow_path(self.name)
        if not path:
            return TaskResult.defer(600, f"找不到流程定义 configs/flows/{self.name}.yaml")
        try:
            from ...flow import load_flow, run_flow
            flow = load_flow(path)
        except Exception as e:  # noqa: BLE001
            return TaskResult.defer(600, f"加载 {self.name} 流程失败: {e}")
        try:
            ctx.log.info("任务「%s」是 beta 占位流程：按 OCR 文案导航，未实机验证", self.label)
        except Exception:  # noqa: BLE001
            pass
        return run_flow(ctx, flow)


class HomePlantingTask(_BetaFlowTask):
    name = "home_planting"
    label = "家园播种（beta）"
    description = "家园中枢 → 耕作小屋 → 种子管理 → 一键添加"


class HomeWateringTask(_BetaFlowTask):
    name = "home_watering"
    label = "家园浇水（beta）"
    description = "家园中枢 → 耕作 → 浇水（一键浇水）"


class HomeProcessingTask(_BetaFlowTask):
    name = "home_processing"
    label = "家园加工（beta）"
    description = "家园中枢 → 加工坊 → 开始/领取加工"


class HomeDiningTask(_BetaFlowTask):
    name = "home_dining"
    label = "家园餐桌（beta）"
    description = "家园中枢 → 奇波餐桌 → 添加食物（默认跳过金色）"


class WeeklyTasksTask(_BetaFlowTask):
    name = "weekly_tasks"
    label = "周常任务（beta）"
    description = "菜单 → 任务 → 周常 → 领取奖励"


class AbyssShadeTask(_BetaFlowTask):
    name = "abyss_shade"
    label = "往厄残影（beta）"
    description = "委托 → 往厄残影 → 挑战"


class StarAtlasTask(_BetaFlowTask):
    name = "star_atlas"
    label = "星临图志（beta）"
    description = "菜单 → 星临图志 → 领取奖励"


class AchievementsTask(_BetaFlowTask):
    name = "achievements"
    label = "成就领取（beta）"
    description = "菜单 → 成就 → 一键领取"


class DailyCheckinTask(_BetaFlowTask):
    name = "daily_checkin"
    label = "每日签到（beta）"
    description = "菜单 → 签到 → 领取今日奖励"


class MonthlyCardTask(_BetaFlowTask):
    name = "monthly_card"
    label = "月卡领取（beta）"
    description = "菜单 → 月卡 → 领取每日奖励"


class EventCheckinTask(_BetaFlowTask):
    name = "event_checkin"
    label = "活动签到（beta）"
    description = "菜单 → 活动 → 活动签到 → 领取"


class ExplorationCollectTask(_BetaFlowTask):
    name = "exploration_collect"
    label = "探索收集（beta）"
    description = "菜单 → 探索/图鉴 → 领取探索奖励"


class DungeonEventTask(_BetaFlowTask):
    name = "dungeon_event"
    label = "副本活动（beta）"
    description = "菜单 → 副本/活动 → 进入入口"


class ShopEconomyTask(_BetaFlowTask):
    name = "shop_economy"
    label = "商店兑换（beta）"
    description = "菜单 → 商店 → 兑换所/素材兑换"


class CharacterGrowthTask(_BetaFlowTask):
    name = "character_growth"
    label = "角色养成（beta）"
    description = "菜单 → 角色 → 升级/培养"


class SocialAssociationTask(_BetaFlowTask):
    name = "social_association"
    label = "社交协会（beta）"
    description = "菜单 → 好友/协会 → 赠送/签到"


BETA_TASKS = (
    HomePlantingTask, HomeWateringTask, HomeProcessingTask, HomeDiningTask,
    WeeklyTasksTask, AbyssShadeTask, StarAtlasTask, AchievementsTask,
    DailyCheckinTask, MonthlyCardTask, EventCheckinTask, ExplorationCollectTask,
    DungeonEventTask, ShopEconomyTask, CharacterGrowthTask, SocialAssociationTask,
)
