"""声明式流程引擎（Flow）：用 YAML / Python 描述「识别 → 动作 → 确认 → 下一步」。

对外入口::

    from bso_gi.flow import load_flow, run_flow, Flow, Step

    flow = load_flow("configs/flows/home_base.yaml")
    result = run_flow(ctx, flow, callbacks={...})

目录：
- ``schema.py``  ：Flow / Step / Branch 数据结构与 dict 解析
- ``loaders.py`` ：YAML 加载（``configs/flows/*.yaml``）
- ``engine.py``  ：识别（模板 / OCR / 画面状态 / 数值 / always）、动作、确认、分支、重试
"""
from __future__ import annotations

from .schema import Branch, Flow, Interrupt, Step
from .loaders import flow_from_dict, load_flow, load_flow_text, load_flows_dir
from .engine import FlowRunner, Hit, run_flow

__all__ = [
    "Branch", "Flow", "Interrupt", "Step",
    "flow_from_dict", "load_flow", "load_flow_text", "load_flows_dir",
    "FlowRunner", "Hit", "run_flow",
]
