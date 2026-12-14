"""测试用临时目录的统一管理（解决 mkdtemp 残留问题）。

背景（真踩过）：
    `tempfile.mkdtemp()` 建的目录**不会自动清理**。`test_versions.py` 为了
    测"安装完整度"用 truncate 造了 25GB 稀疏文件，全检跑了几轮之后
    C 盘只剩 1.5GB 可用，之后所有测试都报 No space left on device。

用法::

    from tempdir import tempdir
    d = tempdir()          # 自动登记，退出时删

或者给已有测试做最小改动：

    import tempfile
    import tempdir as _td
    tmp = _td.track(tempfile.mkdtemp())   # 把它登记进清理列表
"""
from __future__ import annotations

import atexit
import shutil
import tempfile

_TRACKED: list[str] = []


def _cleanup() -> None:
    for d in _TRACKED:
        shutil.rmtree(d, ignore_errors=True)
    _TRACKED.clear()


atexit.register(_cleanup)


def track(path: str) -> str:
    """登记一个目录，进程退出时删除。返回该路径（方便链式调用）。"""
    if path and path not in _TRACKED:
        _TRACKED.append(path)
    return path


def tempdir(prefix: str = "bso_") -> str:
    """创建并登记一个临时目录。"""
    return track(tempfile.mkdtemp(prefix=prefix))
