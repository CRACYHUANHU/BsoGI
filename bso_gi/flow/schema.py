"""流程数据结构：Flow（流程）/ Step（步骤）/ Branch（分支）。

字段说明（与 YAML 一一对应）::

    name: home_base
    description: 家园收取
    done_message: 家园基础流程完成
    defer_seconds: 600
    defaults: {timeout: 8, poll_interval: 0.5, retry: 1}
    steps:
      - id: basket1
        recognize: {type: template, name: home_hub_basket_buildings, threshold: 0.82}
        action: {type: click}                 # 点 recognize 命中的模板中心
        expect: {type: any, of: [...]}        # 动作后必须看到（上一步确认）
        branch: {success: basket1_popup, failure: fail_step}
        timeout: 8
        poll_interval: 0.5
        retry: 1
        optional: false
        stats_key: 篮1

``recognize`` 支持：
- ``{type: template, name, threshold?, region?, scales?}``
- ``{type: ocr_text, keywords?|regex?, region?, min_conf?, exclude?}``
- ``{type: state, state|states}``（screen_state 状态名）
- ``{type: numeric, region?, regex?/pattern?, min?, max?, equals?, min_conf?}``
- ``{type: any, of: [...]} / {type: all, of: [...]}``（组合）
- ``{type: always, delay?}``

``action`` 支持：
- ``{type: none}``
- ``{type: click, template?|ocr?|region?|button?}``（缺省点 recognize 命中的中心）
- ``{type: key, name: escape}``（走 Actions 动作名）
- ``{type: type_text, text: "..."}``
- ``{type: wait, seconds: 1.0}``
- ``{type: snapshot, name: snap}``
- ``{type: call, name: callback_name}``（Python 回调；返回 bool/None/TaskResult/dict）
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional


@dataclass
class Branch:
    """分支：成功/失败后跳到哪一步；空字符串或 ``end`` 表示结束（默认顺序下一步）。"""

    success: str = ""
    failure: str = ""

    @classmethod
    def from_dict(cls, data: Any) -> "Branch":
        if data is None:
            return cls()
        if isinstance(data, Branch):
            return data
        if isinstance(data, Mapping):
            return cls(
                success=str(data.get("success", data.get("on_success", "")) or ""),
                failure=str(data.get("failure", data.get("on_failure", "")) or ""),
            )
        raise ValueError(f"branch 必须是映射：{data!r}")

    def to_dict(self) -> dict[str, str]:
        return {"success": self.success, "failure": self.failure}


@dataclass
class Step:
    """一个流程步骤。"""

    id: str
    recognize: dict[str, Any] = field(default_factory=lambda: {"type": "always"})
    action: dict[str, Any] = field(default_factory=lambda: {"type": "none"})
    expect: Optional[dict[str, Any]] = None
    branch: Branch = field(default_factory=Branch)
    timeout: Optional[float] = None
    poll_interval: Optional[float] = None
    retry: int = 0
    optional: bool = False
    stats_key: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Step":
        if not isinstance(data, Mapping):
            raise ValueError(f"step 必须是映射：{data!r}")
        sid = str(data.get("id") or "").strip()
        if not sid:
            raise ValueError("step 缺少 id")
        rec = data.get("recognize", data.get("recognizer", {"type": "always"}))
        if isinstance(rec, str):
            rec = _parse_recognize_string(rec)
        if not isinstance(rec, Mapping):
            raise ValueError(f"step {sid} 的 recognize 必须是映射：{rec!r}")
        act = data.get("action", {"type": "none"})
        if act is None:
            act = {"type": "none"}
        elif isinstance(act, str):
            act = _parse_action_string(act)
        if not isinstance(act, Mapping):
            raise ValueError(f"step {sid} 的 action 必须是映射：{act!r}")
        exp = data.get("expect")
        if isinstance(exp, str):
            exp = _parse_recognize_string(exp)
        if exp is not None and not isinstance(exp, Mapping):
            raise ValueError(f"step {sid} 的 expect 必须是映射：{exp!r}")
        timeout = data.get("timeout")
        poll = data.get("poll_interval")
        retry = data.get("retry", 0)
        try:
            retry_n = max(0, int(retry))
        except (TypeError, ValueError):
            retry_n = 0
        return cls(
            id=sid,
            recognize=dict(rec),
            action=dict(act),
            expect=dict(exp) if exp is not None else None,
            branch=Branch.from_dict(data.get("branch")),
            timeout=float(timeout) if timeout is not None else None,
            poll_interval=float(poll) if poll is not None else None,
            retry=retry_n,
            optional=bool(data.get("optional", False)),
            stats_key=str(data.get("stats_key", data.get("stats", "")) or ""),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "recognize": dict(self.recognize),
            "action": dict(self.action),
            "branch": self.branch.to_dict(),
            "retry": self.retry,
            "optional": self.optional,
        }
        if self.expect is not None:
            out["expect"] = dict(self.expect)
        if self.timeout is not None:
            out["timeout"] = self.timeout
        if self.poll_interval is not None:
            out["poll_interval"] = self.poll_interval
        if self.stats_key:
            out["stats_key"] = self.stats_key
        return out


@dataclass
class Flow:
    """一条声明式流程。"""

    name: str
    steps: list[Step] = field(default_factory=list)
    description: str = ""
    defaults: dict[str, Any] = field(default_factory=dict)
    done_message: str = ""
    defer_seconds: float = 600.0
    fail_prefix: str = ""
    source: str = ""

    def step_map(self) -> dict[str, Step]:
        return {s.id: s for s in self.steps}

    def validate(self) -> None:
        if not self.name:
            raise ValueError("flow 缺少 name")
        if not self.steps:
            raise ValueError(f"flow {self.name} 没有 steps")
        seen: set[str] = set()
        for s in self.steps:
            if s.id in seen:
                raise ValueError(f"flow {self.name} 存在重复 step id: {s.id}")
            seen.add(s.id)
            if not str(s.recognize.get("type") or "").strip():
                raise ValueError(f"step {s.id} 的 recognize 缺少 type")
            if not str(s.action.get("type") or "").strip():
                raise ValueError(f"step {s.id} 的 action 缺少 type")
        for s in self.steps:
            for target in (s.branch.success, s.branch.failure):
                if target and target not in ("end", "END") and target not in seen:
                    raise ValueError(f"step {s.id} 分支指向不存在的 step: {target}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "defaults": dict(self.defaults),
            "done_message": self.done_message,
            "defer_seconds": self.defer_seconds,
            "steps": [s.to_dict() for s in self.steps],
        }


def _parse_recognize_string(text: str) -> dict[str, Any]:
    s = str(text or "").strip()
    if s in ("", "always"):
        return {"type": "always"}
    if s.startswith("state:"):
        return {"type": "state", "state": s.split(":", 1)[1].strip()}
    if s.startswith("template:"):
        return {"type": "template", "name": s.split(":", 1)[1].strip()}
    return {"type": "ocr_text", "keywords": [s]}


def _parse_action_string(text: str) -> dict[str, Any]:
    s = str(text or "").strip()
    if s in ("", "none"):
        return {"type": "none"}
    if s in ("click", "wait", "snapshot"):
        return {"type": s}
    # 其余按「动作名按键」处理，如 action: escape
    return {"type": "key", "name": s}
