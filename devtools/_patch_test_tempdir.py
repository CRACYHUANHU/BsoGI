"""给所有用 mkdtemp 的测试加上清理登记（批量改）。

改动方式：在每个测试的 `import tempfile` 之后插入
    import tempdir as _td
    _td.track_on_create()

并把 `tempfile.mkdtemp` 的调用包起来 —— 更简单：直接替换成 `_td.tempdir_same()`。
"""
from __future__ import annotations

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(ROOT, "tests")

# 只改这几个已知会残留的
TARGETS = ["test_install_state.py", "test_minimap.py", "test_record.py",
           "test_session.py", "test_versions.py"]


def patch(fn: str) -> bool:
    path = os.path.join(TESTS, fn)
    if not os.path.exists(path):
        return False
    txt = open(path, "r", encoding="utf-8").read()
    if "_td.track" in txt:
        return False  # 已经改过

    # 1) 在 import tempfile 之后插入 import
    if "import tempfile" not in txt:
        return False
    txt = txt.replace(
        "import tempfile\n",
        "import tempfile\n\nimport tempdir as _td  # noqa: E402  统一清理\n",
        1,
    )

    # 2) 把 tempfile.mkdtemp(...) 换成 _td.tempdir(...)（自动登记）
    #    tempfile.mkdtemp() 无参数；常见是 tempfile.mkdtemp()
    txt = re.sub(r"tempfile\.mkdtemp\(\)", "_td.tempdir()", txt)

    open(path, "w", encoding="utf-8").write(txt)
    return True


def main() -> int:
    n = 0
    for fn in TARGETS:
        if patch(fn):
            print(f"  已改 {fn}")
            n += 1
    print(f"共改 {n} 个测试文件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
