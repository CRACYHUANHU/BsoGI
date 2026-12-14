"""任务框架自测：调度排期、结果语义、注册表、配置加载。

不碰游戏，纯逻辑，任何环境都能跑。
"""
from __future__ import annotations

import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bso_gi.tasks.base import Task, TaskResult, Verb


class DummyTask(Task):
    name = "dummy"
    label = "哑任务"
    default_interval = 100.0

    def __init__(self, config=None, result=None):
        super().__init__(config)
        self._result = result or TaskResult.done("ok")

    def run(self, ctx):  # noqa: ANN001
        return self._result


def test_result_helpers():
    assert TaskResult.done("x").verb is Verb.DONE
    d = TaskResult.defer(600, "等体力")
    assert d.verb is Verb.DEFER and d.defer_seconds == 600
    assert TaskResult.retry().verb is Verb.RETRY
    assert TaskResult.skip().defer_seconds == 86400


def test_schedule_done_uses_interval():
    t = DummyTask()
    before = time.time()
    t.schedule(TaskResult.done("ok"))
    assert t.next_run >= before + 99


def test_schedule_defer_uses_defer_seconds():
    t = DummyTask()
    before = time.time()
    t.schedule(TaskResult.defer(120, "no energy"))
    assert before + 119 <= t.next_run <= before + 200


def test_schedule_retry_short():
    t = DummyTask()
    before = time.time()
    t.schedule(TaskResult.retry(30, "boom"))
    assert t.next_run - before <= 31


def test_due_flag():
    t = DummyTask()
    t.next_run = time.time() - 1
    assert t.due
    t.next_run = time.time() + 1000
    assert not t.due
    t.enabled = False
    t.next_run = 0
    assert not t.due


def test_run_count_increments():
    t = DummyTask()
    for _ in range(3):
        t.schedule(TaskResult.done())
    assert t.run_count == 3


def test_to_dict():
    t = DummyTask()
    d = t.to_dict()
    assert d["name"] == "dummy" and d["enabled"] is True and "next_run" in d


def test_registry_has_builtins():
    from bso_gi.tasks.registry import all_tasks

    reg = all_tasks()
    for name in ("open_game", "self_check", "claim_rewards", "daily_commission", "home_base"):
        assert name in reg, f"缺少内置任务 {name}"
        assert issubclass(reg[name], Task)


def test_registry_describe():
    from bso_gi.tasks.registry import describe_tasks

    rows = describe_tasks()
    assert rows and all("name" in r and "label" in r for r in rows)


def test_appconfig_defaults():
    from bso_gi.config import AppConfig

    cfg = AppConfig()
    assert cfg.capture.backend in ("auto", "bitblt")
    assert cfg.behavior.jitter >= 0
    assert cfg.window.exe_names


def test_device_store_roundtrip(tmp_path):
    from bso_gi.config import DeviceProfile, DeviceStore

    store = DeviceStore(path=str(tmp_path / "devices.json"))
    prof = DeviceProfile(exe_name="azurpromilia.exe", client_size=(1920, 1080),
                         capture_backend="printwindow", input_backend="sendinput")
    store.put(prof)
    assert store.get(prof) is not None
    store2 = DeviceStore(path=str(tmp_path / "devices.json"))
    got = store2.get(prof)
    assert got.capture_backend == "printwindow"
    assert tuple(got.client_size) == (1920, 1080)


def test_load_blueprints():
    from bso_gi.vision.blueprint import load_blueprints

    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "templates", "blueprints.yaml")
    bps = load_blueprints(path)
    assert "main_hud" in bps
    assert bps["main_hud"].anchors


def test_capabilities_describe():
    from bso_gi.input.base import Capabilities

    c = Capabilities(background=True, key=True)
    s = c.describe()
    assert "background" in s and "key" in s
