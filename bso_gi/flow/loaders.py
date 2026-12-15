"""流程加载：YAML（``configs/flows/*.yaml``）与 Python dict → Flow。"""
from __future__ import annotations

import os
from typing import Any, Mapping

from .schema import Flow, Interrupt, Step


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
    interrupts_raw = data.get("interrupts") or []
    if not isinstance(interrupts_raw, list):
        raise ValueError(f"flow {name} 的 interrupts 必须是列表")
    interrupts = [Interrupt.from_dict(i) for i in interrupts_raw]
    nudge = data.get("nudge") or {}
    if not isinstance(nudge, Mapping):
        nudge = {}
    fallback = data.get("fallback") or {}
    if not isinstance(fallback, Mapping):
        fallback = {}
    bp = data.get("blank_point")
    try:
        blank_point = (int(bp[0]), int(bp[1])) if bp is not None else (960, 900)
    except (TypeError, ValueError, IndexError):
        blank_point = (960, 900)
    flow = Flow(
        name=name,
        steps=steps,
        description=str(data.get("description") or ""),
        defaults=dict(defaults),
        done_message=str(data.get("done_message") or ""),
        defer_seconds=float(data.get("defer_seconds", 600.0) or 600.0),
        fail_prefix=str(data.get("fail_prefix") or ""),
        source=source,
        interrupts=interrupts,
        nudge=dict(nudge),
        blank_point=blank_point,
        fallback=dict(fallback),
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


def _load_common(directory: str) -> dict[str, Any]:
    """读同目录下的 ``_common.yaml``（通用 interrupts / nudge / blank_point）。"""
    path = os.path.join(directory, "_common.yaml")
    if not os.path.exists(path):
        return {}
    try:
        import yaml  # type: ignore
    except ImportError:
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f.read())
        return dict(data) if isinstance(data, Mapping) else {}
    except Exception:  # noqa: BLE001
        return {}


def _merge_common(data: Mapping[str, Any], common: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(data)
    if not common:
        return out
    if "blank_point" not in out and "blank_point" in common:
        out["blank_point"] = common["blank_point"]
    if "nudge" not in out and "nudge" in common:
        out["nudge"] = dict(common["nudge"] or {})
    if "fallback" not in out and "fallback" in common:
        out["fallback"] = dict(common["fallback"] or {})
    flow_intr = list(out.get("interrupts") or [])
    seen_ids = {str(i.get("id")) for i in flow_intr
                if isinstance(i, Mapping) and i.get("id")}
    for intr in common.get("interrupts") or []:
        if not isinstance(intr, Mapping):
            continue
        iid = str(intr.get("id") or "")
        if iid and iid in seen_ids:
            continue
        flow_intr.append(dict(intr))
        if iid:
            seen_ids.add(iid)
    out["interrupts"] = flow_intr
    return out


def load_flow(path: str) -> Flow:
    """从 YAML 文件加载流程；自动合并同目录 ``_common.yaml`` 的通用中断/nudge。"""
    path = os.path.abspath(path)
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    try:
        import yaml  # type: ignore
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("加载 YAML 流程需要 PyYAML") from e
    data = yaml.safe_load(text)
    if not isinstance(data, Mapping):
        raise ValueError(f"流程 YAML 顶层必须是映射：{path}")
    common = _load_common(os.path.dirname(path))
    merged = _merge_common(data, common)
    return flow_from_dict(merged, source=path)


def load_flows_dir(directory: str) -> dict[str, Flow]:
    """加载目录下所有 ``*.yaml`` / ``*.yml`` 流程（跳过 ``_`` 开头的公共文件）。"""
    out: dict[str, Flow] = {}
    if not os.path.isdir(directory):
        return out
    for fn in sorted(os.listdir(directory)):
        if not fn.lower().endswith((".yaml", ".yml")) or fn.startswith("_"):
            continue
        flow = load_flow(os.path.join(directory, fn))
        out[flow.name] = flow
    return out
