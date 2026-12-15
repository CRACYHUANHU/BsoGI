"""流程加载：YAML（``configs/flows/*.yaml``）与 Python dict → Flow。"""
from __future__ import annotations

import os
from typing import Any, Mapping

from .schema import Flow, Step


def flow_from_dict(data: Mapping[str, Any], *, source: str = "") -> Flow:
    """把 dict（Python 构造 / YAML 解析结果）转成 Flow，并做基本校验。"""
    if not isinstance(data, Mapping):
        raise ValueError(f"flow 顶层必须是映射：{data!r}")
    name = str(data.get("name") or "").strip()
    if not name:
        raise ValueError("flow 缺少 name")
    steps_raw = data.get("steps") or []
    if not isinstance(steps_raw, list):
        raise ValueError(f"flow {name} 的 steps 必须是列表")
    steps = [Step.from_dict(s) for s in steps_raw]
    defaults = data.get("defaults") or {}
    if not isinstance(defaults, Mapping):
        defaults = {}
    flow = Flow(
        name=name,
        steps=steps,
        description=str(data.get("description") or ""),
        defaults=dict(defaults),
        done_message=str(data.get("done_message") or ""),
        defer_seconds=float(data.get("defer_seconds", 600.0) or 600.0),
        fail_prefix=str(data.get("fail_prefix") or ""),
        source=source,
    )
    flow.validate()
    return flow


def load_flow_text(text: str, *, source: str = "<text>") -> Flow:
    """从 YAML 文本加载流程。"""
    try:
        import yaml  # type: ignore
    except ImportError as e:  # pragma: no cover - requirements 里已有 PyYAML
        raise RuntimeError("加载 YAML 流程需要 PyYAML") from e
    data = yaml.safe_load(text)
    if not isinstance(data, Mapping):
        raise ValueError(f"流程 YAML 顶层必须是映射：{source}")
    return flow_from_dict(data, source=source)


def load_flow(path: str) -> Flow:
    """从 YAML 文件加载流程。"""
    path = os.path.abspath(path)
    with open(path, "r", encoding="utf-8") as f:
        return load_flow_text(f.read(), source=path)


def load_flows_dir(directory: str) -> dict[str, Flow]:
    """加载目录下所有 ``*.yaml`` / ``*.yml`` 流程，返回 ``{name: Flow}``。"""
    out: dict[str, Flow] = {}
    if not os.path.isdir(directory):
        return out
    for fn in sorted(os.listdir(directory)):
        if not fn.lower().endswith((".yaml", ".yml")):
            continue
        flow = load_flow(os.path.join(directory, fn))
        out[flow.name] = flow
    return out
