"""自定义 YAML 流程 / 任务配置 / 一条龙配置的导入导出（json 或 zip）。

格式（json）::

    {"format": "bso_gi.bundle", "version": 1, "kind": "flow|task|onedragon",
     "name": "文件名（不含扩展名）", "data": {...}}

zip 里按相对路径放：``files/flows/<name>.yaml``、``files/tasks/<name>.yaml``、
``files/onedragon.yaml``、``manifest.json``。导入时**先全部校验**（路径、
YAML 解析、flow 结构、一条龙校验），有任何错误直接抛 BundleError，
现有配置一个字节都不动；全部通过后才写入 configs。
"""
from __future__ import annotations

import json
import os
import re
import time
import zipfile
from dataclasses import dataclass, field
from typing import Any, Optional

import yaml

from .config import atomic_write_text
from .flow.loaders import flow_from_dict
from .onedragon import OneDragonConfig, OneDragonError
from .paths import CONFIG_DIR

BUNDLE_FORMAT = "bso_gi.bundle"
BUNDLE_VERSION = 1
_NAME_RE = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fff][A-Za-z0-9_.\-\u4e00-\u9fff]{0,63}$")


class BundleError(ValueError):
    """导入/导出包不合法。"""


@dataclass
class ImportResult:
    kinds: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    names: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return f"已导入 {len(self.files)} 个文件：" + "、".join(self.files)


def _safe_name(name: Any, what: str = "名称") -> str:
    s = str(name or "").strip()
    if not s or not _NAME_RE.match(s) or s.startswith("."):
        raise BundleError(f"{what}不合法：{name!r}（只能用中文/字母/数字/_/-，不含路径）")
    return s


def _validate_task_data(data: Any, name: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise BundleError(f"任务配置 {name} 不是 YAML 映射")
    if not data:
        raise BundleError(f"任务配置 {name} 是空的")
    return data


def _validate_flow_data(data: Any, name: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise BundleError(f"流程 {name} 不是 YAML 映射")
    try:
        flow_from_dict(data, source=name)
    except Exception as e:  # noqa: BLE001
        raise BundleError(f"流程 {name} 校验失败：{e}") from e
    return data


def _validate_onedragon_data(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise BundleError("一条龙配置不是 YAML 映射")
    try:
        cfg = OneDragonConfig.from_dict(data)
    except OneDragonError as e:
        raise BundleError(f"一条龙配置校验失败：{e}") from e
    errs = cfg.validate()
    if errs:
        raise BundleError("一条龙配置校验失败：" + "；".join(errs[:5]))
    return data


def _write_text_atomic(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atomic_write_text(path, text)


def _dump_yaml(data: dict[str, Any], title: str = "") -> str:
    body = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False)
    header = f"# {title}\n" if title else ""
    return header + body


# ── 导出 ────────────────────────────────────────────────────────────────
def export_bundle(config_dir: Optional[str] = None, kind: str = "all",
                  name: str = "", out_path: str = "", *, task_dir: Optional[str] = None,
                  flows_dir: Optional[str] = None) -> str:
    """导出任务/流程/一条龙配置到 json 或 zip；返回实际写出的文件路径。"""
    base = os.path.abspath(config_dir or CONFIG_DIR)
    tdir = os.path.abspath(task_dir or os.path.join(base, "tasks"))
    fdir = os.path.abspath(flows_dir or os.path.join(base, "flows"))
    kind = str(kind or "all").lower()
    if kind not in ("all", "task", "flow", "onedragon"):
        raise BundleError(f"不支持的导出类型：{kind}")
    if not out_path:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        out_path = os.path.join(base, "exports", f"bundle-{kind}-{stamp}.json")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    entries: list[tuple[str, str, Any]] = []  # (kind, name, data)

    if kind in ("task", "all"):
        if kind == "task":
            nm = _safe_name(name)
            p = os.path.join(tdir, nm + ".yaml")
            if not os.path.isfile(p):
                raise BundleError(f"找不到任务配置：{p}")
            with open(p, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f)
            entries.append(("task", nm, _validate_task_data(data, nm)))
        elif os.path.isdir(tdir):
            for fn in sorted(os.listdir(tdir)):
                if fn.startswith(("_", ".")) or not fn.lower().endswith((".yaml", ".yml")):
                    continue
                p = os.path.join(tdir, fn)
                if not os.path.isfile(p):
                    continue
                with open(p, "r", encoding="utf-8") as f:
                    data = yaml.safe_load(f)
                nm = os.path.splitext(fn)[0]
                entries.append(("task", nm, _validate_task_data(data, nm)))
    if kind in ("flow", "all"):
        if kind == "flow":
            nm = _safe_name(name)
            p = os.path.join(fdir, nm + ".yaml")
            if not os.path.isfile(p):
                raise BundleError(f"找不到流程：{p}")
            with open(p, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f)
            entries.append(("flow", nm, _validate_flow_data(data, nm)))
        elif os.path.isdir(fdir):
            for fn in sorted(os.listdir(fdir)):
                if fn.startswith(("_", ".")) or not fn.lower().endswith((".yaml", ".yml")):
                    continue
                p = os.path.join(fdir, fn)
                if not os.path.isfile(p):
                    continue
                with open(p, "r", encoding="utf-8") as f:
                    data = yaml.safe_load(f)
                nm = os.path.splitext(fn)[0]
                entries.append(("flow", nm, _validate_flow_data(data, nm)))
    if kind in ("onedragon", "all"):
        p = os.path.join(base, "onedragon.yaml")
        if os.path.isfile(p):
            with open(p, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f)
            entries.append(("onedragon", "onedragon", _validate_onedragon_data(data)))
        elif kind == "onedragon":
            raise BundleError(f"找不到一条龙配置：{p}")

    if kind != "all":
        if not entries:
            raise BundleError("没有可导出的内容")
        k, nm, data = entries[0]
        if out_path.lower().endswith(".zip"):
            manifest = {"format": BUNDLE_FORMAT, "version": BUNDLE_VERSION, "kind": k,
                        "name": nm, "files": [_entry_rel(k, nm)]}
            with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
                zf.writestr("files/" + _entry_rel(k, nm), _dump_yaml(data, f"BsoGI 导出：{k} {nm}"))
            return out_path
        bundle = {"format": BUNDLE_FORMAT, "version": BUNDLE_VERSION, "kind": k,
                  "name": nm, "data": data}
        _write_text_atomic(out_path, json.dumps(bundle, ensure_ascii=False, indent=2))
        return out_path

    # all：zip 或 json 都行
    if not entries:
        raise BundleError("没有可导出的内容")
    if out_path.lower().endswith(".json"):
        bundle = {"format": BUNDLE_FORMAT, "version": BUNDLE_VERSION, "kind": "all",
                  "entries": [{"kind": k, "name": nm, "data": data} for k, nm, data in entries]}
        _write_text_atomic(out_path, json.dumps(bundle, ensure_ascii=False, indent=2))
        return out_path
    manifest = {"format": BUNDLE_FORMAT, "version": BUNDLE_VERSION, "kind": "all",
                "files": [_entry_rel(k, nm) for k, nm, _d in entries]}
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for k, nm, data in entries:
            zf.writestr("files/" + _entry_rel(k, nm), _dump_yaml(data, f"BsoGI 导出：{k} {nm}"))
    return out_path


def _entry_rel(kind: str, name: str) -> str:
    if kind == "task":
        return f"tasks/{name}.yaml"
    if kind == "flow":
        return f"flows/{name}.yaml"
    if kind == "onedragon":
        return "onedragon.yaml"
    raise BundleError(f"未知条目类型：{kind}")


def _parse_rel(rel: str) -> tuple[str, str]:
    """相对路径 → (kind, name)；非法抛 BundleError。"""
    rel = rel.replace("\\", "/").lstrip("/")
    parts = rel.split("/")
    if ".." in parts or not rel or rel.startswith("/"):
        raise BundleError(f"非法路径：{rel}")
    if rel == "onedragon.yaml":
        return "onedragon", "onedragon"
    if len(parts) == 2 and parts[0] in ("tasks", "flows") and parts[1].lower().endswith((".yaml", ".yml")):
        nm = _safe_name(os.path.splitext(parts[1])[0])
        return ("task" if parts[0] == "tasks" else "flow"), nm
    raise BundleError(f"不支持的条目路径：{rel}（只允许 tasks/*.yaml、flows/*.yaml、onedragon.yaml）")


def _collect_bundle(path: str) -> list[tuple[str, str, Any]]:
    if not os.path.isfile(path):
        raise BundleError(f"找不到文件：{path}")
    low = path.lower()
    entries: list[tuple[str, str, Any]] = []
    if low.endswith(".json"):
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except Exception as e:  # noqa: BLE001
            raise BundleError(f"JSON 解析失败：{e}") from e
        if not isinstance(raw, dict) or raw.get("format") != BUNDLE_FORMAT:
            raise BundleError("不是 BsoGI 配置包（缺少 format=bso_gi.bundle）")
        if int(raw.get("version", 0) or 0) > BUNDLE_VERSION:
            raise BundleError("配置包版本比当前程序新，无法导入")
        if raw.get("kind") == "all":
            items = raw.get("entries")
            if not isinstance(items, list) or not items:
                raise BundleError("配置包没有 entries")
            for item in items:
                if not isinstance(item, dict):
                    raise BundleError("entries 条目不是对象")
                entries.append((str(item.get("kind")), str(item.get("name")), item.get("data")))
        else:
            entries.append((str(raw.get("kind")), str(raw.get("name")), raw.get("data")))
        out = []
        for k, nm, data in entries:
            if k == "onedragon":
                out.append((k, "onedragon", _validate_onedragon_data(data)))
            elif k == "task":
                nm = _safe_name(nm, "任务名")
                out.append((k, nm, _validate_task_data(data, nm)))
            elif k == "flow":
                nm = _safe_name(nm, "流程名")
                out.append((k, nm, _validate_flow_data(data, nm)))
            else:
                raise BundleError(f"未知条目类型：{k}")
        return out
    if low.endswith(".zip"):
        try:
            zf = zipfile.ZipFile(path, "r")
        except zipfile.BadZipFile as e:
            raise BundleError(f"不是有效的 zip：{e}") from e
        parsed: list[tuple[str, str, Any]] = []
        with zf:
            names = [n for n in zf.namelist() if not n.endswith("/")]
            candidates = [n for n in names if n.replace("\\", "/").startswith("files/")]
            if not candidates:
                candidates = [n for n in names if n.replace("\\", "/") not in ("manifest.json",)]
            if not candidates:
                raise BundleError("zip 里没有配置文件")
            for n in candidates:
                rel = n.replace("\\", "/")
                if rel.startswith("files/"):
                    rel = rel[len("files/"):]
                kind, nm = _parse_rel(rel)
                try:
                    text = zf.read(n).decode("utf-8")
                    data = yaml.safe_load(text)
                except Exception as e:  # noqa: BLE001
                    raise BundleError(f"YAML 解析失败（{rel}）：{e}") from e
                if kind == "task":
                    data = _validate_task_data(data, nm)
                elif kind == "flow":
                    data = _validate_flow_data(data, nm)
                else:
                    data = _validate_onedragon_data(data)
                parsed.append((kind, nm, data))
        return parsed
    raise BundleError("只支持 .json 或 .zip 配置包")


# ── 导入 ────────────────────────────────────────────────────────────────
def import_bundle(path: str, config_dir: Optional[str] = None, *,
                  task_dir: Optional[str] = None, flows_dir: Optional[str] = None) -> ImportResult:
    """导入配置包：先全部校验，通过后写入 configs；非法时抛 BundleError 且不改动现状。"""
    base = os.path.abspath(config_dir or CONFIG_DIR)
    tdir = os.path.abspath(task_dir or os.path.join(base, "tasks"))
    fdir = os.path.abspath(flows_dir or os.path.join(base, "flows"))
    entries = _collect_bundle(path)  # 任一错误在此抛出，还没写任何文件
    res = ImportResult()
    for kind, nm, data in entries:
        if kind == "task":
            dst = os.path.join(tdir, nm + ".yaml")
            _write_text_atomic(dst, _dump_yaml(data, f"BsoGI 导入的任务配置：{nm}"))
        elif kind == "flow":
            dst = os.path.join(fdir, nm + ".yaml")
            _write_text_atomic(dst, _dump_yaml(data, f"BsoGI 导入的流程：{nm}"))
        else:
            dst = os.path.join(base, "onedragon.yaml")
            _write_text_atomic(dst, _dump_yaml(data, "BsoGI 导入的一条龙配置"))
        rel = os.path.relpath(dst, base).replace(os.sep, "/")
        res.kinds.append(kind)
        res.names.append(nm)
        res.files.append(rel)
    return res


def list_flows(config_dir: Optional[str] = None) -> list[str]:
    base = os.path.abspath(config_dir or CONFIG_DIR)
    d = os.path.join(base, "flows")
    if not os.path.isdir(d):
        return []
    return sorted(os.path.splitext(fn)[0] for fn in os.listdir(d)
                  if not fn.startswith(("_", ".")) and fn.lower().endswith((".yaml", ".yml")))


def list_task_configs(config_dir: Optional[str] = None) -> list[str]:
    base = os.path.abspath(config_dir or CONFIG_DIR)
    d = os.path.join(base, "tasks")
    if not os.path.isdir(d):
        return []
    return sorted(os.path.splitext(fn)[0] for fn in os.listdir(d)
                  if not fn.startswith(("_", ".")) and fn.lower().endswith((".yaml", ".yml")))


def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="BsoGI 流程/配置导入导出")
    ap.add_argument("--config-dir", default=None)
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("export"); p.add_argument("kind", choices=("all", "task", "flow", "onedragon"))
    p.add_argument("--name", default=""); p.add_argument("--out", required=True)
    p = sub.add_parser("import"); p.add_argument("path")
    p = sub.add_parser("list")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "export":
            print("已导出：", export_bundle(args.config_dir, args.kind, args.name, args.out))
        elif args.cmd == "import":
            print(import_bundle(args.path, args.config_dir).summary())
        elif args.cmd == "list":
            print("flows:", ", ".join(list_flows(args.config_dir)) or "（空）")
            print("tasks:", ", ".join(list_task_configs(args.config_dir)) or "（空）")
        else:
            ap.print_help()
        return 0
    except BundleError as e:
        print("错误：" + str(e))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
