"""官服 / B服 的启动器路径解析。

同一台机器装了两份《蓝色星原：旅谣》（官服 E:\\AzurPromilia、B服 F:\\AzurPromilia bilibili），
路径由 configs/servers.yaml 描述。这里负责：

- ``list_servers()``    列出所有服务器（GUI 下拉框用）
- ``get_server(key)``   按 key（official / bilibili）或显示名（官服 / B服）取一项
- ``resolve_launcher(path)``  给根目录或 exe，返回真正的 launcher.exe
- ``default_server()``  读 servers.yaml 的 ``default``（没写就第一个）
"""
from __future__ import annotations

import glob
import os

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVERS_PATH = os.path.join(ROOT, "configs", "servers.yaml")


def load_servers() -> dict:
    try:
        with open(SERVERS_PATH, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except Exception:  # noqa: BLE001
        return {"default": None, "servers": {}}
    if not isinstance(data, dict):
        return {"default": None, "servers": {}}
    data.setdefault("servers", {})
    return data


def list_servers() -> list[dict]:
    """返回 [{'key','name','root','launcher','game_exe'}]，保持 yaml 里的顺序。"""
    out: list[dict] = []
    for key, v in (load_servers().get("servers") or {}).items():
        if not isinstance(v, dict):
            continue
        out.append({
            "key": key,
            "name": v.get("name") or key,
            "root": v.get("root") or "",
            "launcher": v.get("launcher") or "",
            "game_exe": v.get("game_exe") or "",
        })
    return out


def get_server(key_or_name: str | None) -> dict | None:
    if not key_or_name:
        return None
    key_or_name = str(key_or_name).strip()
    for s in list_servers():
        if key_or_name in (s["key"], s["name"]):
            return s
    return None


def default_server() -> dict | None:
    data = load_servers()
    key = data.get("default")
    s = get_server(key) if key else None
    if s:
        return s
    servers = list_servers()
    return servers[0] if servers else None


def _version_key(path: str) -> list:
    """从 .../1.0.2.3/launcher.exe 里提取 [1,0,2,3] 用于排序。"""
    d = os.path.basename(os.path.dirname(path))
    nums = [int(x) for x in d.split(".") if x.isdigit()]
    return nums or [0]


def resolve_launcher(path: str | None) -> str | None:
    """把「根目录 / 版本目录 / launcher.exe」统一解析成 launcher.exe 的完整路径。"""
    if not path:
        return None
    p = str(path).strip().strip('"')
    if not p:
        return None
    if os.path.isfile(p):
        return p
    if os.path.isdir(p):
        direct = os.path.join(p, "launcher.exe")
        if os.path.isfile(direct):
            return direct
        cands = [x for x in glob.glob(os.path.join(p, "*", "launcher.exe")) if os.path.isfile(x)]
        if cands:
            cands.sort(key=_version_key, reverse=True)
            return cands[0]
    return None


def server_launcher(server: dict | None) -> str | None:
    """服务器配置 → 可用的 launcher.exe（先看配置里的 launcher，再扫根目录）。"""
    if not server:
        return None
    lp = server.get("launcher")
    if lp and os.path.isfile(lp):
        return lp
    return resolve_launcher(server.get("root"))


def default_launcher() -> str | None:
    return server_launcher(default_server())


def server_for_path(path: str | None) -> dict | None:
    """按给到的路径猜它属于哪个服务器（用于 GUI 反选下拉框）。"""
    if not path:
        return None
    low = str(path).lower().replace("/", "\\")
    for s in list_servers():
        root = (s.get("root") or "").lower().replace("/", "\\")
        if root and (low.startswith(root) or root in low):
            return s
        lp = (s.get("launcher") or "").lower().replace("/", "\\")
        if lp and low == lp:
            return s
    return None


def _looks_like_install(name: str) -> bool:
    low = name.lower()
    return ("azurpromilia" in low or "azur promilia" in low
            or "蓝色星原" in name or "promilia" in low)


def _classify(root: str, name: str) -> tuple[str, str]:
    low = root.lower()
    if "bilibili" in low or "bili" in low or "b服" in name or "b站" in root:
        return "bilibili", "B服"
    return "official", "官服"


def discover_servers() -> list[dict]:
    """扫描各磁盘，找出所有装了 launcher.exe 的蓝色星原目录（官服 / B服）。

    只扫磁盘根目录的一层目录（不递归全盘），速度可接受：
    E:\\AzurPromilia、F:\\AzurPromilia bilibili 这类。
    """
    import string

    found: dict[str, dict] = {}

    # 1) 配置文件里写的、且磁盘上真实存在的先放进去
    for s in list_servers():
        root = s.get("root") or ""
        lp = server_launcher(s)
        if lp and root:
            found[s["key"]] = {**s, "launcher": lp}

    # 2) 扫各盘根目录
    for drv in string.ascii_uppercase:
        base = f"{drv}:\\"
        if not os.path.isdir(base):
            continue
        try:
            entries = os.listdir(base)
        except OSError:
            continue
        for n in entries:
            if not _looks_like_install(n):
                continue
            root = os.path.join(base, n)
            if not os.path.isdir(root):
                continue
            lp = resolve_launcher(root)
            if not lp:
                continue
            key, name = _classify(root, n)
            game_exe = os.path.join(root, "AzurPromilia_Game", "AzurPromilia.exe")
            if not os.path.isfile(game_exe):
                game_exe = ""
            # 同类（official / bilibili）只留第一个找到的（配置优先）
            found.setdefault(key, {
                "key": key, "name": name, "root": root,
                "launcher": lp, "game_exe": game_exe,
            })

    # 3) 保持配置里的顺序（official、bilibili），未配置的附在后面
    order = [s["key"] for s in list_servers()]
    out = [found[k] for k in order if k in found]
    for k, v in found.items():
        if k not in order:
            out.append(v)
    return out

