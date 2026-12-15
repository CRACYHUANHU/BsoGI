"""测试：一条龙配置 v2（bso_gi/onedragon.py）。

不碰游戏、不碰真实 configs/：所有任务 yaml 与写出的 onedragon.yaml 都在临时目录里。
覆盖：
1. v1 → v2 迁移（不丢数据、幂等、真实仓库 configs/onedragon.yaml 只读校验）
2. 缺字段默认（order / enabled / params / after_action / on_failure / current / configs）
3. 未知字段保留（顶层 + 每套配置 + enabled 里的额外键 + params 里不在 order 的任务）
4. 非法输入报错（结构 / 类型 / 取值 / 坏 YAML），save 前校验且不动原文件
5. 配置集 API：current / set_current / get_config / add_config / rename / delete
6. resolve_plan：顺序、启用过滤、参数合并（任务 yaml ← 一条龙 params 覆盖）、
   enabled 缺条目回退、自定义 task_loader、返回副本
7. 原子写（无 .tmp 残留、header、UTF-8 中文）

用法::

    python tests/test_onedragon.py
"""
from __future__ import annotations

import copy
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import tempdir as _td  # noqa: E402  统一清理临时目录
import yaml  # noqa: E402

import bso_gi.config as config  # noqa: E402
from bso_gi.onedragon import (  # noqa: E402
    AFTER_ACTIONS,
    DEFAULT_CONFIG_NAME,
    ONEDRAGON_SCHEMA_VERSION,
    ON_FAILURE_CHOICES,
    OneDragonConfig,
    OneDragonEntry,
    OneDragonError,
    default_enabled_for_task,
    migrate_onedragon,
)

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


def raises(exc, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc:
        return True
    except Exception:  # noqa: BLE001
        return False
    return False


def read_text(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def tmp_leftovers(dirpath):
    return sorted(n for n in os.listdir(dirpath) if n.endswith(".tmp"))


tmp = _td.tempdir()
task_dir = os.path.join(tmp, "tasks")
os.makedirs(task_dir, exist_ok=True)
orig_task_dir = config.TASK_DIR
config.TASK_DIR = task_dir


def write_task(name, data):
    with open(os.path.join(task_dir, f"{name}.yaml"), "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


# 任务 yaml 夹具（模拟 configs/tasks/）
write_task("open_game", {"enabled": True, "server": "bilibili", "launch_timeout": 120})
write_task("self_check", {"enabled": True, "threshold": 0.9})
write_task("claim_rewards", {"enabled": True, "max_rounds": 3})
write_task("home_base", {"enabled": True, "feed_enabled": True, "load_timeout": 60,
                         "ocr": {"enabled": True, "min_stamina": 20}})
write_task("combat", {"enabled": False, "max_runs": 2})
write_task("order_board", {"enabled": True, "max_orders": 3})
write_task("list_task", {"enabled": True, "items": [1, 2, 3]})


def od_path(name):
    return os.path.join(tmp, name)


# v1 夹具（和现有 configs/onedragon.yaml 同构：current + configs.<name>.order/.enabled）
V1 = {
    "current": "默认配置",
    "configs": {
        "默认配置": {
            "order": ["open_game", "self_check", "claim_rewards", "home_base"],
            "enabled": {"open_game": True, "self_check": True, "claim_rewards": False,
                        "home_base": True},
        },
        "晚间": {
            "order": ["home_base", "combat", "order_board"],
            "enabled": {"home_base": True, "combat": False, "order_board": True},
        },
    },
}

try:
    # ════════════════════════════════════════════════════════════════════
    print("v1 → v2 迁移")
    print("-" * 56)

    v1_before = copy.deepcopy(V1)
    migrated = migrate_onedragon(V1)
    check("migrate_onedragon 不修改入参", V1 == v1_before)
    check("迁移后 schema_version = 2", migrated.get("schema_version") == ONEDRAGON_SCHEMA_VERSION == 2)
    check("迁移后 current 不变", migrated.get("current") == "默认配置")
    check("迁移后配置集顺序不变", list(migrated["configs"]) == ["默认配置", "晚间"])
    e0 = migrated["configs"]["默认配置"]
    e1 = migrated["configs"]["晚间"]
    check("迁移后 order 不丢", e0["order"] == ["open_game", "self_check", "claim_rewards", "home_base"]
          and e1["order"] == ["home_base", "combat", "order_board"])
    check("迁移后 enabled 不丢", e0["enabled"] == V1["configs"]["默认配置"]["enabled"]
          and e1["enabled"] == V1["configs"]["晚间"]["enabled"])
    check("迁移补默认字段（params/after_action/on_failure）",
          e0["params"] == {} and e0["after_action"] == "" and e0["on_failure"] == "continue"
          and e1["params"] == {} and e1["after_action"] == "" and e1["on_failure"] == "continue")
    check("迁移幂等（migrate(migrate(v1)) == migrate(v1)）",
          migrate_onedragon(migrated) == migrated)
    check("v1 数据无丢失（order/enabled/current 一致）",
          all(migrated["configs"][n]["order"] == V1["configs"][n]["order"]
              and migrated["configs"][n]["enabled"] == V1["configs"][n]["enabled"]
              for n in V1["configs"]))

    cfg = OneDragonConfig.from_dict(V1)
    check("from_dict：schema_version / current / 配置名",
          cfg.schema_version == 2 and cfg.current() == "默认配置"
          and cfg.config_names() == ["默认配置", "晚间"])
    check("from_dict：to_dict 等于迁移结果", cfg.to_dict() == migrated)
    check("from_dict：entry 字段正确",
          cfg.get_config("默认配置").order == V1["configs"]["默认配置"]["order"]
          and cfg.get_config("晚间").enabled == V1["configs"]["晚间"]["enabled"]
          and cfg.get_config("晚间").after_action == ""
          and cfg.get_config("晚间").on_failure == "continue")
    check("迁移后 validate 无问题", cfg.validate() == [], str(cfg.validate()))

    # 写盘（v2）→ 回读一致
    p_v1 = od_path("v1_migrated.yaml")
    ret = cfg.save(p_v1)
    check("save 返回绝对路径", os.path.isabs(ret) and os.path.normcase(ret) == os.path.normcase(os.path.abspath(p_v1)))
    check("on-disk 是 v2：schema_version / 字段齐全",
          (lambda r: r["schema_version"] == 2 and r["current"] == "默认配置"
           and r["configs"]["默认配置"]["order"] == V1["configs"]["默认配置"]["order"]
           and r["configs"]["默认配置"]["enabled"] == V1["configs"]["默认配置"]["enabled"]
           and r["configs"]["默认配置"]["params"] == {}
           and r["configs"]["默认配置"]["after_action"] == ""
           and r["configs"]["默认配置"]["on_failure"] == "continue")(yaml.safe_load(read_text(p_v1))))
    check("保存文件带 v2 注释头", read_text(p_v1).startswith("# 一条龙配置 v2"))
    check("保存后目录无 .tmp 残留", tmp_leftovers(tmp) == [], str(tmp_leftovers(tmp)))
    back = OneDragonConfig.load(p_v1)
    check("v1 → v2 → 回读一致（to_dict 相等）", back.to_dict() == cfg.to_dict())
    check("回读后 current/order/enabled 一致",
          back.current() == "默认配置"
          and back.get_config("默认配置").order == V1["configs"]["默认配置"]["order"]
          and back.get_config("默认配置").enabled == V1["configs"]["默认配置"]["enabled"])
    back.save(p_v1)
    check("v2 再保存一次仍是同一份数据",
          OneDragonConfig.load(p_v1).to_dict() == back.to_dict())

    # 真实仓库的 configs/onedragon.yaml（只读！）
    real_path = os.path.join(ROOT, "configs", "onedragon.yaml")
    if os.path.exists(real_path):
        real_raw = yaml.safe_load(read_text(real_path)) or {}
        real_cfg = OneDragonConfig.load(real_path)
        real_ok = real_cfg.schema_version == 2 and real_cfg.validate() == []
        if isinstance(real_raw.get("configs"), dict) and real_raw["configs"]:
            real_ok = real_ok and real_cfg.current() == real_raw.get("current", next(iter(real_raw["configs"])))
            for rname, rspec in real_raw["configs"].items():
                entry = real_cfg.get_config(rname)
                if entry.order != list(rspec.get("order") or []):
                    real_ok = False
                raw_enabled = rspec.get("enabled")
                if isinstance(raw_enabled, dict) and any(
                        entry.enabled.get(k) != v for k, v in raw_enabled.items()):
                    real_ok = False
        check("仓库 configs/onedragon.yaml 可按 v1 读并迁成 v2（不丢数据）", real_ok)
        p_real_copy = od_path("real_copy.yaml")
        real_cfg.save(p_real_copy)
        check("仓库配置另存后回读一致",
              OneDragonConfig.load(p_real_copy).to_dict() == real_cfg.to_dict())
    else:
        check("仓库 configs/onedragon.yaml 存在", False, real_path)

    # 简式：顶层直接写 order / enabled
    simple = migrate_onedragon({"order": ["open_game", "home_base"],
                                "enabled": {"open_game": True, "home_base": False}})
    check("顶层简式包成一套「默认配置」",
          list(simple["configs"]) == [DEFAULT_CONFIG_NAME] and simple["current"] == DEFAULT_CONFIG_NAME
          and simple["configs"][DEFAULT_CONFIG_NAME]["order"] == ["open_game", "home_base"]
          and simple["configs"][DEFAULT_CONFIG_NAME]["enabled"] == {"open_game": True, "home_base": False})

    # v1 enabled 列表写法（名单语义）
    listed = migrate_onedragon({"order": ["open_game", "self_check", "home_base"],
                                "enabled": ["open_game", "home_base"]})
    check("enabled 列表写法：名单里 true、order 里没列出的 false",
          listed["configs"][DEFAULT_CONFIG_NAME]["enabled"]
          == {"open_game": True, "self_check": False, "home_base": True},
          str(listed["configs"][DEFAULT_CONFIG_NAME]["enabled"]))
    listed2 = migrate_onedragon({"enabled": ["open_game", "ghost"]})
    check("enabled 列表写法：缺 order 时用名单当 order；名单里任务之外的也保留",
          listed2["configs"][DEFAULT_CONFIG_NAME]["order"] == ["open_game", "ghost"]
          and listed2["configs"][DEFAULT_CONFIG_NAME]["enabled"] == {"open_game": True, "ghost": True})

    # ════════════════════════════════════════════════════════════════════
    print()
    print("缺字段默认 / 未知字段保留 / 版本")
    print("-" * 56)

    empty = migrate_onedragon({})
    check("空输入 → 一套空的「默认配置」",
          empty["schema_version"] == 2 and empty["current"] == DEFAULT_CONFIG_NAME
          and empty["configs"][DEFAULT_CONFIG_NAME] == {
              "order": [], "enabled": {}, "params": {},
              "after_action": "", "on_failure": "continue"})
    check("configs 为空映射 → 同样给默认配置",
          migrate_onedragon({"configs": {}})["configs"][DEFAULT_CONFIG_NAME]["order"] == [])
    check("configs 为空 + current 指向别处 → 回退第一套",
          migrate_onedragon({"current": "X", "configs": {}})["current"] == DEFAULT_CONFIG_NAME)

    cfg_default_order = OneDragonConfig.from_dict(
        {"configs": {"空": {}}}, default_order=["open_game", "combat", "ghost"])
    ed = cfg_default_order.get_config("空")
    check("缺 order → 用 default_order，enabled 按任务 yaml 默认补（combo: combat=false）",
          ed.order == ["open_game", "combat", "ghost"]
          and ed.enabled == {"open_game": True, "combat": False, "ghost": True},
          str(ed.enabled))

    only_order = migrate_onedragon({"configs": {"A": {"order": ["home_base", "combat"]}}})
    check("只写 order → enabled 按任务默认补、其余字段默认",
          only_order["configs"]["A"]["enabled"] == {"home_base": True, "combat": False}
          and only_order["configs"]["A"]["params"] == {}
          and only_order["configs"]["A"]["after_action"] == ""
          and only_order["configs"]["A"]["on_failure"] == "continue")

    only_enabled = migrate_onedragon({"configs": {"A": {"enabled": {"home_base": False, "open_game": True}}}})
    check("只写 enabled（映射）→ order 取它的键",
          only_enabled["configs"]["A"]["order"] == ["home_base", "open_game"]
          and only_enabled["configs"]["A"]["enabled"] == {"home_base": False, "open_game": True})

    nulls = migrate_onedragon({"configs": {"A": {
        "order": None, "enabled": None, "params": None,
        "after_action": None, "on_failure": None}}})
    check("字段写 null 当缺省处理",
          nulls["configs"]["A"] == {"order": [], "enabled": {}, "params": {},
                                    "after_action": "", "on_failure": "continue"})

    no_current = migrate_onedragon({"configs": {"甲": {"order": []}, "乙": {"order": []}}})
    check("缺 current → 用第一套", no_current["current"] == "甲")
    stale_current = migrate_onedragon({"current": "不存在",
                                       "configs": {"甲": {"order": []}, "乙": {"order": []}}})
    check("current 指向不存在的配置 → 回退第一套（告警不报错）", stale_current["current"] == "甲")

    # 未知字段保留
    raw_extra = {
        "schema_version": 2,
        "current": "A",
        "note": "顶层备注",
        "start_task": "home_base",
        "future_section": {"x": [1, 2], "y": "中文"},
        "configs": {
            "A": {
                "order": ["open_game", "home_base"],
                "enabled": {"open_game": True, "home_base": False, "ghost_task": True},
                "params": {"home_base": {"feed_enabled": False},
                           "not_in_order": {"keep": 1}},
                "after_action": "wait",
                "on_failure": "stop",
                "start_task": "home_base",
                "custom_blob": {"k": [1, 2, 3]},
            },
        },
    }
    cfg_extra = OneDragonConfig.from_dict(copy.deepcopy(raw_extra))
    d_extra = cfg_extra.to_dict()
    check("顶层未知字段保留",
          d_extra.get("note") == "顶层备注" and d_extra.get("start_task") == "home_base"
          and d_extra.get("future_section") == {"x": [1, 2], "y": "中文"})
    check("配置内未知字段保留",
          d_extra["configs"]["A"].get("start_task") == "home_base"
          and d_extra["configs"]["A"].get("custom_blob") == {"k": [1, 2, 3]})
    check("enabled 里不在 order 的任务保留",
          d_extra["configs"]["A"]["enabled"].get("ghost_task") is True)
    check("params 里不在 order 的任务保留",
          d_extra["configs"]["A"]["params"].get("not_in_order") == {"keep": 1})
    check("after_action / on_failure 读入正确",
          cfg_extra.get_config("A").after_action == "wait"
          and cfg_extra.get_config("A").on_failure == "stop")
    p_extra = od_path("extra.yaml")
    cfg_extra.save(p_extra)
    check("未知字段写盘后回读仍在（to_dict 相等）",
          OneDragonConfig.load(p_extra).to_dict() == cfg_extra.to_dict())

    # 版本
    check("schema_version: 1 → 升级成 2",
          migrate_onedragon({"schema_version": 1,
                             "configs": {"A": {"order": [], "enabled": {}}}})["schema_version"] == 2)
    future = migrate_onedragon({"schema_version": 9, "current": "A",
                               "configs": {"A": {"order": [], "enabled": {}}},
                               "new_thing": 1})
    check("未来版本：版本号保留、未知字段保留",
          future["schema_version"] == 9 and future.get("new_thing") == 1)
    cfg_future = OneDragonConfig.from_dict({"schema_version": 9, "current": "A",
                                            "configs": {"A": {"order": [], "enabled": {}}}})
    check("未来版本经模型保存后版本号不降级",
          cfg_future.schema_version == 9
          and yaml.safe_load(read_text(cfg_future.save(od_path("future.yaml"))))["schema_version"] == 9)

    # after_action / on_failure 规范化
    norm = migrate_onedragon({"configs": {"A": {"order": [], "enabled": {},
                                                "after_action": " STOP ", "on_failure": " Continue "}}})
    check("枚举值 strip + 小写规范化",
          norm["configs"]["A"]["after_action"] == "stop"
          and norm["configs"]["A"]["on_failure"] == "continue")
    check("after_action 可选值集合", AFTER_ACTIONS == ("", "stop", "wait"))
    check("on_failure 可选值集合", ON_FAILURE_CHOICES == ("continue", "stop"))
    check("default_enabled_for_task：任务 yaml 的 enabled 生效",
          default_enabled_for_task("combat") is False
          and default_enabled_for_task("home_base") is True
          and default_enabled_for_task("no_such_task") is True)
    check("default_enabled_for_task：自定义 loader",
          default_enabled_for_task("x", lambda n: {"enabled": False}) is False
          and default_enabled_for_task("x", lambda n: {}) is True)

    # ════════════════════════════════════════════════════════════════════
    print()
    print("非法输入报错")
    print("-" * 56)

    bad_cases = [
        ("顶层是列表", []),
        ("顶层是字符串", "x"),
        ("schema_version 字符串", {"schema_version": "2"}),
        ("schema_version 布尔", {"schema_version": True}),
        ("schema_version 0", {"schema_version": 0}),
        ("schema_version 负数", {"schema_version": -1}),
        ("configs 是列表", {"configs": []}),
        ("配置不是映射", {"configs": {"A": ["x"]}}),
        ("配置名为空", {"configs": {"": {"order": []}}}),
        ("配置名非字符串", {"configs": {1: {"order": []}}}),
        ("order 是字符串", {"configs": {"A": {"order": "open_game"}}}),
        ("order 有非字符串", {"configs": {"A": {"order": [1]}}}),
        ("order 有空任务名", {"configs": {"A": {"order": [""]}}}),
        ("order 有空白任务名", {"configs": {"A": {"order": ["  "]}}}),
        ("enabled 值不是 bool（字符串）",
         {"configs": {"A": {"order": ["x"], "enabled": {"x": "yes"}}}}),
        ("enabled 值是整数 1",
         {"configs": {"A": {"order": ["x"], "enabled": {"x": 1}}}}),
        ("enabled 是字符串", {"configs": {"A": {"enabled": "x"}}}),
        ("enabled 列表有非字符串", {"configs": {"A": {"enabled": [1]}}}),
        ("enabled 键为空", {"configs": {"A": {"order": ["x"], "enabled": {"": True}}}}),
        ("params 是列表", {"configs": {"A": {"params": []}}}),
        ("params 任务值不是映射", {"configs": {"A": {"params": {"x": "bad"}}}}),
        ("params 任务值是列表", {"configs": {"A": {"params": {"x": [1, 2]}}}}),
        ("params 任务名为空", {"configs": {"A": {"params": {"": {}}}}}),
        ("after_action 非法", {"configs": {"A": {"after_action": "close_game"}}}),
        ("after_action 类型错", {"configs": {"A": {"after_action": 1}}}),
        ("on_failure 非法", {"configs": {"A": {"on_failure": "retry"}}}),
        ("on_failure 类型错", {"configs": {"A": {"on_failure": True}}}),
        ("current 类型错", {"current": 123, "configs": {"A": {}}}),
    ]
    bad_bad = []
    for label, bad_raw in bad_cases:
        if not raises(OneDragonError, migrate_onedragon, copy.deepcopy(bad_raw)):
            bad_bad.append(label)
    check(f"{len(bad_cases)} 种非法结构 / 类型 / 取值都抛 OneDragonError", bad_bad == [], str(bad_bad))
    check("非法输入抛的是 ValueError 子类", issubclass(OneDragonError, ValueError))
    check("default_name 非法报错", raises(OneDragonError, migrate_onedragon, {}, default_name=""))
    check("default_order 类型错报错", raises(OneDragonError, migrate_onedragon, {}, default_order="abc"))
    check("default_order 有非法任务名报错",
          raises(OneDragonError, migrate_onedragon, {}, default_order=["ok", ""]))

    # 坏 YAML 文件 / 顶层非映射的 YAML 文件
    p_broken = od_path("broken.yaml")
    with open(p_broken, "w", encoding="utf-8") as f:
        f.write("current: [unclosed\n")
    check("坏 YAML 抛 OneDragonError", raises(OneDragonError, OneDragonConfig.load, p_broken))
    p_list_yaml = od_path("list.yaml")
    with open(p_list_yaml, "w", encoding="utf-8") as f:
        f.write("- 1\n- 2\n")
    check("顶层是列表的 YAML 抛 OneDragonError", raises(OneDragonError, OneDragonConfig.load, p_list_yaml))
    p_null_yaml = od_path("null.yaml")
    with open(p_null_yaml, "w", encoding="utf-8") as f:
        f.write("null\n")
    check("空 YAML 文档 → 默认配置（不报错）",
          OneDragonConfig.load(p_null_yaml).to_dict()["configs"][DEFAULT_CONFIG_NAME]["order"] == [])

    # ════════════════════════════════════════════════════════════════════
    print()
    print("配置集 API（current / set_current / get_config / add_config / rename / delete）")
    print("-" * 56)

    base = OneDragonConfig()
    check("新建模型：一套「默认配置」、空 order、可保存",
          base.current() == DEFAULT_CONFIG_NAME and base.config_names() == [DEFAULT_CONFIG_NAME]
          and base.get_config().order == [] and base.validate() == []
          and base.resolve_plan() == [])

    c = OneDragonConfig.from_dict(copy.deepcopy(V1))
    c.set_current("晚间")
    check("set_current 切换当前配置", c.current() == "晚间" and c.get_config() is c.configs["晚间"])
    check("set_current 不存在的配置抛 KeyError", raises(KeyError, c.set_current, "不存在"))
    check("get_config 不存在的配置抛 KeyError", raises(KeyError, c.get_config, "不存在"))

    p_api = od_path("api.yaml")
    c.save(p_api)
    c = OneDragonConfig.load(p_api)
    check("set_current 后 save/load 保持 current", c.current() == "晚间")

    # 给「晚间」加点参数 / 动作，再 add_config 复制
    c.get_config("晚间").params["home_base"] = {"feed_enabled": False}
    c.get_config("晚间").after_action = "stop"
    c.get_config("晚间").on_failure = "stop"
    c.get_config("晚间")._extras["custom"] = {"a": 1}
    new_entry = c.add_config("新配置")
    check("add_config 默认复制当前配置（当前仍是 晚间）",
          c.current() == "晚间" and c.config_names() == ["默认配置", "晚间", "新配置"]
          and new_entry.order == c.get_config("晚间").order
          and new_entry.enabled == c.get_config("晚间").enabled
          and new_entry.params == {"home_base": {"feed_enabled": False}}
          and new_entry.after_action == "stop" and new_entry.on_failure == "stop"
          and new_entry.to_dict().get("custom") == {"a": 1})
    new_entry.params["home_base"]["feed_enabled"] = True
    new_entry.order.append("open_game")
    check("add_config 是独立副本（改新配置不影响来源）",
          c.get_config("晚间").params["home_base"]["feed_enabled"] is False
          and c.get_config("晚间").order == V1["configs"]["晚间"]["order"])
    copied = c.add_config("  带空格  ", copy_from="默认配置")
    check("add_config 可指定 copy_from、名字去首尾空格",
          "带空格" in c.config_names()
          and copied.order == V1["configs"]["默认配置"]["order"]
          and copied.enabled == V1["configs"]["默认配置"]["enabled"]
          and copied.after_action == "")
    check("add_config 重名抛 OneDragonError", raises(OneDragonError, c.add_config, "晚间"))
    check("add_config 空名抛 OneDragonError", raises(OneDragonError, c.add_config, "   "))
    check("add_config copy_from 不存在抛 KeyError", raises(KeyError, c.add_config, "另一个", "不存在"))

    # 改名
    c.rename("晚间", "深夜")
    check("rename：键顺序保持、current 跟着改",
          c.config_names() == ["默认配置", "深夜", "新配置", "带空格"]
          and c.current() == "深夜" and c.get_config("深夜").after_action == "stop")
    c.rename("默认配置", "备用")
    check("rename 非当前配置：current 不变", c.current() == "深夜" and "备用" in c.config_names())
    check("rename 到已存在名字抛 OneDragonError", raises(OneDragonError, c.rename, "备用", "深夜"))
    check("rename 不存在的配置抛 KeyError", raises(KeyError, c.rename, "没有", "随便"))
    check("rename 成空名抛 OneDragonError", raises(OneDragonError, c.rename, "备用", "  "))
    c.rename("备用", "备用")
    check("rename 成同名是空操作", "备用" in c.config_names())

    # 删除
    c.delete("新配置")
    check("delete 非当前配置", c.config_names() == ["备用", "深夜", "带空格"] and c.current() == "深夜")
    c.delete("深夜")
    check("delete 当前配置 → current 切到第一套剩下的",
          c.current() == "备用" and c.config_names() == ["备用", "带空格"])
    c.delete("带空格")
    check("delete 到只剩一套仍合法", c.config_names() == ["备用"] and c.validate() == [])
    check("delete 最后一套抛 OneDragonError", raises(OneDragonError, c.delete, "备用"))
    check("delete 不存在的配置抛 KeyError", raises(KeyError, c.delete, "没有"))

    # 保存前校验
    v = OneDragonConfig.from_dict(copy.deepcopy(V1))
    p_val = od_path("validated.yaml")
    v.save(p_val)
    before = read_text(p_val)

    def save_must_fail(label, mutate):
        obj = OneDragonConfig.from_dict(copy.deepcopy(V1))
        obj.save(p_val)
        mutate(obj)
        problems = obj.validate()
        failed_clean = raises(OneDragonError, obj.save, p_val)
        unchanged = read_text(p_val) == before
        if not (problems and failed_clean and unchanged):
            check(label, False, f"problems={problems} failed={failed_clean} unchanged={unchanged}")
            return False
        return True

    bad_saves = []
    def _m_after(c): c.get_config().after_action = "close_game"
    def _m_onfail(c): c.get_config().on_failure = "retry"
    def _m_enabled(c): c.get_config().enabled["open_game"] = 1
    def _m_params(c): c.get_config().params["home_base"] = "not-a-dict"
    def _m_order(c): c.get_config().order = "open_game,home_base"
    def _m_current(c): c.current_name = "不存在"
    def _m_empty(c): c.configs = {}
    def _m_schema(c): c.schema_version = "2"
    def _m_version0(c): c.schema_version = 0
    for label, mut in [("after_action 非法", _m_after), ("on_failure 非法", _m_onfail),
                       ("enabled 值非 bool", _m_enabled), ("params 值非映射", _m_params),
                       ("order 非列表", _m_order), ("current 指向不存在", _m_current),
                       ("configs 为空", _m_empty), ("schema_version 类型错", _m_schema),
                       ("schema_version = 0", _m_version0)]:
        if not save_must_fail(f"save 校验失败：{label}", mut):
            bad_saves.append(label)
    check("save 前校验：9 种非法状态都抛 OneDragonError 且不动原文件", bad_saves == [], str(bad_saves))
    check("entry.validate 单独可用",
          OneDragonEntry(order=["a"], enabled={"a": True}, params={"a": {"k": 1}},
                         after_action="wait", on_failure="stop").validate() == []
          and len(OneDragonEntry(after_action="x", on_failure="y").validate()) == 2)

    # ════════════════════════════════════════════════════════════════════
    print()
    print("resolve_plan：顺序 / 启用过滤 / 参数合并")
    print("-" * 56)

    V2 = {
        "schema_version": 2,
        "current": "主力",
        "configs": {
            "主力": {
                "order": ["open_game", "claim_rewards", "home_base", "combat", "self_check"],
                "enabled": {"open_game": True, "claim_rewards": False, "home_base": True,
                            "combat": True, "self_check": True},
                "params": {
                    "home_base": {"feed_enabled": False, "ocr": {"min_stamina": 5},
                                  "new_key": "x"},
                    "not_in_order": {"a": 1},
                },
                "after_action": "stop",
                "on_failure": "stop",
            },
            "备用": {
                "order": ["home_base", "order_board"],
                "enabled": {"home_base": False, "order_board": True},
                "params": {"order_board": {"max_orders": 1}},
            },
        },
    }
    plan_cfg = OneDragonConfig.from_dict(copy.deepcopy(V2))
    plan = plan_cfg.resolve_plan()
    names = [t for t, _p in plan]
    check("plan 只含 enabled 的任务、按 order 顺序",
          names == ["open_game", "home_base", "combat", "self_check"], str(names))
    check("plan 元素是 (任务名, dict)", all(isinstance(t, str) and isinstance(p, dict) for t, p in plan))
    pd = dict(plan)
    check("open_game：任务 yaml 参数 + enabled=True",
          pd["open_game"] == {"enabled": True, "server": "bilibili", "launch_timeout": 120},
          str(pd.get("open_game")))
    check("home_base：onedragon params 深合并覆盖任务 yaml",
          pd["home_base"] == {
              "enabled": True,
              "feed_enabled": False,            # 被一条龙覆盖
              "load_timeout": 60,               # 任务 yaml 保留
              "ocr": {"enabled": True, "min_stamina": 5},  # 嵌套逐键合并
              "new_key": "x",                   # 一条龙新增
          }, str(pd.get("home_base")))
    check("combat：任务 yaml enabled:false 但一条龙 enabled:true → 进 plan 且 enabled=True",
          pd["combat"] == {"enabled": True, "max_runs": 2}, str(pd.get("combat")))
    check("被禁用的 claim_rewards 不在 plan", "claim_rewards" not in pd)
    check("params 里不在 order 的任务不进 plan", "not_in_order" not in pd)
    plan_bak = plan_cfg.resolve_plan("备用")
    check("resolve_plan(name)：按指定配置",
          [t for t, _p in plan_bak] == ["order_board"]
          and plan_bak[0][1] == {"enabled": True, "max_orders": 1})

    # 结果独立副本
    plan[0][1]["server"] = "mutated"
    plan[1][1]["ocr"]["min_stamina"] = 999
    again = dict(plan_cfg.resolve_plan())
    check("resolve_plan 每次返回独立副本",
          again["open_game"]["server"] == "bilibili" and again["home_base"]["ocr"]["min_stamina"] == 5)

    # 列表整体替换 / 嵌套合并
    list_cfg = OneDragonConfig.from_dict({
        "order": ["list_task"], "enabled": {"list_task": True},
        "params": {"list_task": {"items": [9], "extra": {"a": 1}}},
        "schema_version": 2,
    })
    lp = dict(list_cfg.resolve_plan())
    check("params 覆盖：列表整体替换",
          lp["list_task"]["items"] == [9] and lp["list_task"]["enabled"] is True
          and lp["list_task"]["extra"] == {"a": 1}, str(lp["list_task"]))

    # enabled 里缺条目（直接改 order 忘了补 enabled）→ 按任务 yaml 默认
    edit_cfg = OneDragonConfig.from_dict(copy.deepcopy(V2))
    entry = edit_cfg.get_config("主力")
    entry.order = ["home_base", "combat", "open_game"]
    entry.enabled = {}
    entry.params = {}
    edited_names = [t for t, _p in edit_cfg.resolve_plan()]
    check("enabled 缺条目：按任务 yaml 的 enabled 回退（home_base=true, combat=false）",
          edited_names == ["home_base", "open_game"], str(edited_names))

    # 任务 yaml 不存在 / 空参数
    ghost_cfg = OneDragonConfig.from_dict({
        "schema_version": 2, "order": ["ghost_task", "ghost_with_params"],
        "enabled": {"ghost_task": True, "ghost_with_params": True},
        "params": {"ghost_with_params": {"k": 1}},
    })
    gp = dict(ghost_cfg.resolve_plan())
    check("任务 yaml 不存在：空参数 + enabled=True",
          gp["ghost_task"] == {"enabled": True}
          and gp["ghost_with_params"] == {"enabled": True, "k": 1})

    # 自定义 task_loader（不读盘）
    loader_calls = []

    def fake_loader(name):
        loader_calls.append(name)
        return {"enabled": False, "a": 1, "deep": {"x": 1}}

    custom_cfg = OneDragonConfig.from_dict({
        "schema_version": 2,
        "order": ["t1", "t2"],
        "enabled": {"t1": True, "t2": True},
        "params": {"t1": {"b": 2, "deep": {"y": 2}}},
    }, task_loader=fake_loader)
    cplan = custom_cfg.resolve_plan(task_loader=fake_loader)
    cd = dict(cplan)
    check("自定义 task_loader 生效（合并 + enabled 置 True）",
          cd["t1"] == {"enabled": True, "a": 1, "b": 2, "deep": {"x": 1, "y": 2}}
          and cd["t2"] == {"enabled": True, "a": 1, "deep": {"x": 1}}, str(cd))
    check("自定义 task_loader 被调用", "t1" in loader_calls and "t2" in loader_calls)

    # order 允许重复（同一任务跑两次）
    dup_cfg = OneDragonConfig.from_dict({
        "schema_version": 2, "order": ["open_game", "open_game"],
        "enabled": {"open_game": True},
    })
    dup_plan = dup_cfg.resolve_plan()
    check("order 允许重复任务（跑两次，参数各自独立）",
          [t for t, _p in dup_plan] == ["open_game", "open_game"]
          and dup_plan[0][1] is not dup_plan[1][1])

    # params 里的 enabled 显式覆盖
    ov_cfg = OneDragonConfig.from_dict({
        "schema_version": 2, "order": ["open_game"],
        "enabled": {"open_game": True},
        "params": {"open_game": {"enabled": False}},
    })
    check("params 显式写 enabled 仍可覆盖",
          dict(ov_cfg.resolve_plan())["open_game"]["enabled"] is False)

    # 缺文件 → 默认配置（可用 default_order）
    p_missing = od_path("missing_on_dragon.yaml")
    miss_cfg = OneDragonConfig.load(p_missing, default_order=["home_base", "combat"])
    check("load 缺文件：默认一套「默认配置」+ default_order + enabled 默认",
          miss_cfg.current() == DEFAULT_CONFIG_NAME and miss_cfg.config_names() == [DEFAULT_CONFIG_NAME]
          and miss_cfg.get_config().order == ["home_base", "combat"]
          and miss_cfg.get_config().enabled == {"home_base": True, "combat": False})
    miss_cfg.save()
    check("缺文件 load 后 save() 写回原路径", os.path.exists(p_missing)
          and OneDragonConfig.load(p_missing).to_dict() == miss_cfg.to_dict())
    miss2 = OneDragonConfig.load(od_path("missing2.yaml"), default_name="我的配置")
    check("default_name 生效", miss2.current() == "我的配置" and miss2.config_names() == ["我的配置"])

    # 自定义 header
    p_head = od_path("header.yaml")
    hcfg = OneDragonConfig.from_dict(copy.deepcopy(V1))
    hcfg.save(p_head, header="# 自定义头\n")
    check("save 支持自定义 header", read_text(p_head).startswith("# 自定义头\n")
          and OneDragonConfig.load(p_head).to_dict() == hcfg.to_dict())
finally:
    config.TASK_DIR = orig_task_dir

print("-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
