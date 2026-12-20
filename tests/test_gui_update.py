"""测试：设置页「检查更新」的纯逻辑（版本比较 / 请求解析 / 失败提示），不联网。"""
from __future__ import annotations

import json
import os
import sys
import urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import gui_tk  # noqa: E402

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


class _FakeResp:
    def __init__(self, payload, *, raw_bytes=True):
        self._raw = payload if isinstance(payload, (bytes, bytearray)) else (
            json.dumps(payload).encode("utf-8") if raw_bytes else json.dumps(payload))
        self.closed = False

    def read(self):
        return self._raw

    def close(self):
        self.closed = True


print("GUI 检查更新（单测）")
print("-" * 58)

# 版本比较
check("is_newer_version：v1.2.3 > v1.2.2；v2.0 > v1.9.9；v1.0.0 == v1.0",
      gui_tk.is_newer_version("v1.2.3", "1.2.2")
      and gui_tk.is_newer_version("2.0", "1.9.9")
      and not gui_tk.is_newer_version("v1.0.0", "1.0")
      and not gui_tk.is_newer_version("v0.9", "1.0.0"), "")

cur = gui_tk.app_version()
import bso_gi as _bso_gi
_want_ver = str(getattr(_bso_gi, "__version__", "") or "0.1.0").strip() or "0.1.0"
check("app_version 读取 bso_gi.__version__", cur == _want_ver, f"{cur} != {_want_ver}")

# fetch_latest_release：mock urlopen
_seen = {}


def _fake_urlopen(req, timeout=8.0):
    _seen["url"] = getattr(req, "full_url", str(req))
    _seen["timeout"] = timeout
    _seen["headers"] = dict(getattr(req, "headers", {}) or {})
    return _FakeResp({"tag_name": "v9.9.9", "name": "BsoGI 9.9.9", "html_url": "https://github.com/CRACYHUANHU/BsoGI/releases/tag/v9.9.9",
                      "assets": []})


_rel = gui_tk.fetch_latest_release(opener=_fake_urlopen, timeout=3.5)
check("fetch_latest_release：请求 GitHub API /repos/CRACYHUANHU/BsoGI/releases/latest 并取 tag_name/name/html_url",
      _seen.get("url") == gui_tk.APP_UPDATE_API_URL
      and "/repos/CRACYHUANHU/BsoGI/releases/latest" in _seen.get("url", "")
      and _seen.get("timeout") == 3.5
      and _rel == {"tag_name": "v9.9.9", "name": "BsoGI 9.9.9",
                   "html_url": "https://github.com/CRACYHUANHU/BsoGI/releases/tag/v9.9.9"},
      f"seen={_seen} rel={_rel}")

# 用 mock 替换 urllib.request.urlopen 验证默认路径
_old = gui_tk.urllib.request.urlopen
try:
    gui_tk.urllib.request.urlopen = _fake_urlopen
    _rel2 = gui_tk.fetch_latest_release()
finally:
    gui_tk.urllib.request.urlopen = _old
check("fetch_latest_release：默认用 urllib.request.urlopen（mock urlopen 生效）",
      _rel2.get("tag_name") == "v9.9.9", str(_rel2))

# evaluate_update：发现新版本 / 已是最新 / tag 缺失退回 name
_info = gui_tk.evaluate_update("0.1.0", _rel)
check("evaluate_update：发现新版本 tag → has_update=True + 文案 + html_url",
      _info["has_update"] is True and "发现新版本" in _info["message"] and "v9.9.9" in _info["message"]
      and _info["html_url"].endswith("/v9.9.9"), str(_info))
_info2 = gui_tk.evaluate_update("9.9.9", _rel)
check("evaluate_update：已是最新 v9.9.9", _info2["has_update"] is False and "已是最新 v9.9.9" in _info2["message"], str(_info2))
_info3 = gui_tk.evaluate_update("0.1.0", {"tag_name": "", "name": "v2.0.0", "html_url": "https://x"})
check("evaluate_update：tag_name 空时退回 name 比较", _info3["has_update"] is True and "v2.0.0" in _info3["message"], str(_info3))

# 网络失败：HTTPError / URLError / 坏 JSON / 缺字段 都要抛出让 GUI 提示（不崩）
def _raise_err(req, timeout=8.0):
    raise urllib.error.URLError("offline")


_bad_cases = [
    ("URLError", _raise_err),
    ("HTTPError", lambda req, timeout=8.0: (_ for _ in ()).throw(urllib.error.HTTPError(
        getattr(req, "full_url", "u"), 404, "Not Found", {}, None))),
    ("坏 JSON", lambda req, timeout=8.0: _FakeResp(b"not-json")),
    ("非对象", lambda req, timeout=8.0: _FakeResp([1, 2, 3])),
    ("缺字段", lambda req, timeout=8.0: _FakeResp({"message": "Not Found"})),
]
for name, fn in _bad_cases:
    _raised = False
    try:
        gui_tk.fetch_latest_release(opener=fn)
    except Exception as e:  # noqa: BLE001
        _raised = True
    check(f"fetch_latest_release：{name} 抛异常交给调用方提示（不静默返回坏数据）", _raised)

print("-" * 58)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
