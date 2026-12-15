"""测试：录制/回放的数据格式与安全检查。

不需要真游戏，用样例 JSON 验证解析、描述、校验逻辑。

用法::

    python tests/test_record.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

import tempdir as _td  # noqa: E402  统一清理

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "devtools"))

import replay

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


print("录制/回放格式")
print("-" * 52)

steps = [
    {"t": 0.0, "kind": "click", "x": 800, "y": 400, "button": "left"},
    {"t": 1.0, "kind": "key", "vk": 27},
    {"t": 1.5, "kind": "wait", "seconds": 0.5},
    {"t": 2.0, "kind": "scroll", "clicks": -2, "x": 900, "y": 500},
]

desc = replay.describe(steps)
check("描述含序号", "#" in desc and "1 " in desc)
check("描述含 click", "click" in desc)
check("描述含坐标", "(800, 400)" in desc)
check("描述含 VK", "0x1B" in desc)
check("描述含滚动", "-2 格" in desc)

# 空列表
check("空列表描述有表头", "#" in replay.describe([]))

# 未知步骤
odd = [{"t": 0.0, "kind": "teleport", "x": 1}]
check("未知步骤不崩", "teleport" in replay.describe(odd))

# 缺字段
partial = [{"kind": "click"}]  # 没坐标
d = replay.describe(partial)
check("缺字段不崩", "click" in d)

# dry 模式不执行、不抛
rc = replay.replay(steps, hwnd=0, dry=True)
check("dry 模式返回 0", rc == 0)

# 落盘/读回往返
tmp = _td.tempdir()
p = os.path.join(tmp, "flow.json")
with open(p, "w", encoding="utf-8") as f:
    json.dump(steps, f, ensure_ascii=False)
back = replay.load(p)
check("往返一致", back == steps, str(back)[:60])

# 时间轴：倍速换算
check("倍速参数存在", "speed" in replay.replay.__code__.co_varnames)

# record 模块能导入且暴露两种模式
import record

check("record 有 pynput 模式", hasattr(record, "record_pynput"))
check("record 有轮询兜底", hasattr(record, "record_poll"))
check("record 能检测 pynput", isinstance(record._has_pynput(), bool))
print(f"  info  pynput 已安装: {record._has_pynput()}")

print("-" * 52)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
