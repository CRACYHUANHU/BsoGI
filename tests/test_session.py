"""测试：会话记录的写入、汇总、恢复。

用法::

    python tests/test_session.py
"""
from __future__ import annotations

import os
import sys
import tempfile

import tempdir as _td  # noqa: E402  统一清理
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bso_gi.session import SessionStore

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


print("会话记录")
print("-" * 50)

tmp = _td.tempdir()
path = os.path.join(tmp, "session.jsonl")
s = SessionStore(path=path, keep=100)

# ① 基本写入
r = s.record("self_check", "done", "输入有效", 1.2, {"diff": 10.86})
check("写入返回记录", r.task == "self_check" and r.verb == "done")
check("耗时被四舍五入", r.seconds == 1.2)
check("stats 保留", r.stats.get("diff") == 10.86)

# ② 落盘
check("文件已创建", os.path.exists(path))
with open(path, encoding="utf-8") as f:
    lines = [ln for ln in f.read().splitlines() if ln.strip()]
check("写了一条 JSONL", len(lines) == 1, f"{len(lines)} 行")

# ③ 多条 + recent
for i in range(5):
    s.record("claim_rewards", "defer" if i % 2 else "done", f"第{i}次", 0.5 * (i + 1))
check("recent 返回 3 条", len(s.recent(3)) == 3)
check("recent 是最新的", s.recent(1)[0].message == "第4次")

# ④ 汇总
summ = s.summary()
check("汇总有 self_check", "self_check" in summ)
check("汇总有 claim_rewards", "claim_rewards" in summ)
cr = summ["claim_rewards"]
check("跑了 5 次", cr["runs"] == 5, str(cr["runs"]))
check("结果分布对", cr["verbs"].get("done") == 3 and cr["verbs"].get("defer") == 2,
      str(cr["verbs"]))
check("总耗时 = 7.5s", abs(cr["total_s"] - 7.5) < 0.01, str(cr["total_s"]))

# ⑤ 上限裁剪
s2 = SessionStore(path=os.path.join(tmp, "s2.jsonl"), keep=10)
for i in range(25):
    s2.record("t", "done", str(i))
check("内存里只留 keep 条", len(s2.all()) == 10, f"{len(s2.all())}")

# ⑥ 恢复
s3 = SessionStore(path=path, keep=100)
n = s3.load_today()
check("能恢复今天的记录", n >= 6, f"恢复 {n} 条")
check("恢复后能出汇总", bool(s3.summary()))

# ⑦ 渲染不抛异常
txt = s.render(5)
check("render 有表头", "任务" in txt and "结果" in txt, txt[:40])
check("summary 渲染", "claim_rewards" in s.render_summary())

# ⑧ 空库
s4 = SessionStore(path=os.path.join(tmp, "empty.jsonl"))
check("空库 render 有提示", "没有" in s4.render())
check("空库 summary 有提示", "没有" in s4.render_summary())

# ⑨ 坏行不崩
with open(os.path.join(tmp, "bad.jsonl"), "w", encoding="utf-8") as f:
    f.write('{"task":"x","verb":"done","message":"ok","seconds":1.0,"at":%f}\n' % time.time())
    f.write("这不是 json\n")
    f.write("\n")
s5 = SessionStore(path=os.path.join(tmp, "bad.jsonl"))
check("坏行被跳过", s5.load_today() == 1, str(s5.load_today()))

print("-" * 50)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
