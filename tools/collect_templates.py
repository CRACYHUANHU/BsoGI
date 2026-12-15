"""模板采集工具：从截图里裁一块存成 ``templates/<名字>.png``，并登记到 anchors.yaml。

单张::

    python tools/collect_templates.py --src logs/b_esc_menu.png --name menu_btn_mail \\
        --box 250,82,72,68 --desc "菜单顶部信封（邮件）"

    # 输出：
    #   已保存 ...\templates\menu_btn_mail.png  (72x68)
    #   anchors.yaml: menu_btn_mail -> have: true  scales=[0.9, 1.0, 1.1]  threshold=0.85

批量（JSON 清单）::

    python tools/collect_templates.py --manifest tools/templates_manifest.json

清单格式（顶层可以直接是列表，或带默认底图的对象）::

    {
      "src": "logs/b_esc_menu.png",
      "items": [
        {"name": "menu_btn_mail", "box": [250, 82, 72, 68], "desc": "菜单顶部信封"},
        {"name": "menu_btn_activity", "box": "1430,15,95,95", "desc": "菜单顶部活动",
         "scales": [0.9, 1.0, 1.1], "threshold": 0.85},
        {"name": "menu_btn_home", "box": [700, 950, 100, 80],
         "src": "logs/b_esc_menu.png", "desc": "菜单底部家园"}
      ]
    }

每一条会：

1. 按框 1:1 裁剪（不缩放），保存为 ``<template-dir>/<name>.png``；
2. 更新 ``<anchors>.yaml``：``have: true``，并按需更新 ``desc`` / ``scales`` / ``threshold``；
   anchors 里没有的项会新建；已有但没传的字段保持原值。

约定：

- ``box`` 是截图上的像素框 ``x,y,w,h``（原图像素，不是客户区逻辑坐标）；
- ``scales`` 可以写 ``"0.9,1.0,1.1"`` 或 ``[0.9, 1.0, 1.1]``，总会补上 ``1.0``；
  新建项默认 ``[0.9, 1.0, 1.1]``；
- 相对路径按「清单所在目录 → 项目根目录 → 当前目录」依次尝试；
- ``--template-dir`` / ``--anchors`` 可以改写到别的目录（测试用临时目录，不碰真模板）；
- 写 anchors.yaml 时先写临时文件再原子替换，写一半失败不会把登记表弄坏；
- 某一条失败不影响批量里的其它条，最终有失败就返回退出码 1。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from typing import Any, Optional, Sequence

try:
    import yaml
except ImportError:  # pragma: no cover - 本机一般都有 pyyaml
    yaml = None

#: 项目根目录（tools/collect_templates.py → 上一级）
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE_DIR = os.path.join(ROOT, "templates")
ANCHORS_FILE = os.path.join(TEMPLATE_DIR, "anchors.yaml")

DEFAULT_SCALES = [0.9, 1.0, 1.1]
DEFAULT_THRESHOLD = 0.85

#: 模板名只能是字母数字下划线连字符（它会直接当文件名 + YAML 键，别让路径跑出去）
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]*$")


# ── 基础工具 ──────────────────────────────────────────────────────────────
def _resolve_path(path: str, bases: Sequence[str]) -> str:
    """相对路径依次在 bases 里找；找到了返回绝对路径，找不到也返回第一个候选（留给调用方报错）。"""
    path = os.path.expanduser(str(path))
    if os.path.isabs(path):
        return os.path.normpath(path)
    candidates = [os.path.abspath(os.path.join(b, path)) for b in bases if b]
    for cand in candidates:
        if os.path.exists(cand):
            return cand
    return candidates[0] if candidates else os.path.abspath(path)


def _imread(path: str) -> Any:
    """读图（兼容中文路径，读不到返回 None）。"""
    try:
        import cv2
        import numpy as np
    except ImportError:  # pragma: no cover
        return None
    if not os.path.exists(path):
        return None
    img = None
    try:
        img = cv2.imread(path, cv2.IMREAD_COLOR)
    except Exception:  # noqa: BLE001
        img = None
    if img is None:
        # cv2.imread 在 Windows 上对非 ASCII 路径不可靠，退回 imdecode
        try:
            buf = np.fromfile(path, dtype=np.uint8)
            if buf.size:
                img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        except Exception:  # noqa: BLE001
            img = None
    return img


def _imwrite(path: str, image: Any) -> bool:
    """写 PNG（兼容中文路径）。成功返回 True。"""
    try:
        import cv2
    except ImportError:  # pragma: no cover
        return False
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    ext = os.path.splitext(path)[1] or ".png"
    try:
        ok, buf = cv2.imencode(ext, image)
    except Exception:  # noqa: BLE001
        return False
    if not ok:
        return False
    try:
        buf.tofile(path)
    except Exception:  # noqa: BLE001
        return False
    return True


def parse_box(box: Any) -> tuple[int, int, int, int]:
    """把 ``"x,y,w,h"`` 或 ``[x, y, w, h]`` 解析成 4 个整数，并做基本校验。"""
    if isinstance(box, str):
        text = box.strip().replace("，", ",").replace(" ", ",")
        parts: list[Any] = [p.strip() for p in text.split(",") if p.strip()]
    elif isinstance(box, (list, tuple)):
        parts = list(box)
    else:
        raise ValueError(f"框格式不对: {box!r}（应为 x,y,w,h 或 [x,y,w,h]）")
    if len(parts) != 4:
        raise ValueError(f"框需要 4 个数 x,y,w,h，收到 {box!r}")
    try:
        x, y, w, h = (int(round(float(p))) for p in parts)
    except (TypeError, ValueError):
        raise ValueError(f"框里有不是数字的值: {box!r}") from None
    if x < 0 or y < 0:
        raise ValueError(f"框坐标不能为负: {x},{y}")
    if w <= 0 or h <= 0:
        raise ValueError(f"框宽高必须 > 0: {w}x{h}")
    return x, y, w, h


def parse_scales(value: Any) -> list[float]:
    """把 scales 解析成排好序的正浮点列表（保证含 1.0）。"""
    if value is None:
        return list(DEFAULT_SCALES)
    if isinstance(value, str):
        parts: list[Any] = [p.strip() for p in value.replace("，", ",").split(",") if p.strip()]
    elif isinstance(value, (list, tuple)):
        parts = list(value)
    else:
        raise ValueError(f"scales 格式不对: {value!r}（应为 [0.9, 1.0, 1.1] 或 \"0.9,1.0,1.1\"）")
    out: set[float] = set()
    for p in parts:
        try:
            s = float(p)
        except (TypeError, ValueError):
            raise ValueError(f"scales 里有不是数字的值: {p!r}") from None
        if s <= 0:
            raise ValueError(f"scales 必须都 > 0: {p!r}")
        out.add(round(s, 3))
    if not out:
        raise ValueError("scales 不能为空")
    out.add(1.0)  # 原始尺寸总该试一下
    return sorted(out)


def check_name(name: str) -> str:
    """校验模板名，返回去掉首尾空白后的名字。"""
    text = str(name or "").strip()
    if not text:
        raise ValueError("模板名不能为空")
    if not NAME_RE.match(text):
        raise ValueError(
            f"模板名不合法: {name!r}（只允许字母/数字/下划线/连字符，且不能以连字符开头）"
        )
    return text


# ── anchors.yaml 读写 ─────────────────────────────────────────────────────
def _require_yaml() -> None:
    if yaml is None:
        raise RuntimeError("需要 pyyaml：pip install pyyaml")


def load_anchors(path: str = ANCHORS_FILE) -> dict[str, Any]:
    """读 anchors.yaml；文件不存在返回空字典。"""
    _require_yaml()
    if not path or not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} 顶层不是映射（{type(data).__name__}），不敢改")
    return data


def save_anchors(path: str, data: dict[str, Any]) -> None:
    """原子写回 anchors.yaml（保留中文与原有键顺序）。"""
    _require_yaml()
    text = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".anchors-", suffix=".yaml", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


# ── 采集 ──────────────────────────────────────────────────────────────────
def collect_one(
    src: str,
    name: str,
    box: Any,
    *,
    desc: Optional[str] = None,
    scales: Any = None,
    threshold: Optional[float] = None,
    template_dir: str = TEMPLATE_DIR,
    anchors_path: Optional[str] = None,
    dry_run: bool = False,
    path_bases: Optional[Sequence[str]] = None,
) -> dict[str, Any]:
    """采集一个模板：裁剪保存 png + 登记 anchors.yaml。

    Returns:
        ``{"name", "src", "out", "box", "entry", "dry_run"}``，
        ``entry`` 是写进 anchors.yaml 的那条定义（副本）。

    Raises:
        FileNotFoundError: 底图不存在。
        ValueError: 名字/框/scales/阈值不合法，或框超出图像范围。
        OSError / RuntimeError: 写图、写 anchors.yaml、缺 pyyaml。
    """
    _require_yaml()
    name = check_name(name)
    bases = list(path_bases or [os.getcwd(), ROOT])
    src_path = _resolve_path(src, bases)
    if not os.path.exists(src_path):
        raise FileNotFoundError(f"底图不存在: {src}（找过 {bases}）")
    img = _imread(src_path)
    if img is None:
        raise ValueError(f"读不了图: {src_path}")

    x, y, w, h = parse_box(box)
    img_h, img_w = img.shape[:2]
    if x + w > img_w or y + h > img_h:
        raise ValueError(
            f"框超出图像范围（图 {img_w}x{img_h}，请求 x={x} y={y} w={w} h={h}）"
        )

    sc: Optional[list[float]] = parse_scales(scales) if scales is not None else None
    thr: Optional[float] = None
    if threshold is not None:
        thr = float(threshold)
        if not (0 < thr <= 1):
            raise ValueError(f"threshold 应在 (0, 1] 内，收到 {threshold!r}")
        thr = round(thr, 4)

    template_dir = os.path.abspath(template_dir or TEMPLATE_DIR)
    anchors_path = os.path.abspath(anchors_path or os.path.join(template_dir, "anchors.yaml"))
    out_path = os.path.join(template_dir, f"{name}.png")

    # 先读 anchors（读不了就早失败），在内存里改好，png 写成功后再落盘
    anchors = load_anchors(anchors_path)
    entry = anchors.get(name)
    if not isinstance(entry, dict):
        entry = {}
        anchors[name] = entry
    entry["have"] = True
    if desc is not None:
        entry["desc"] = str(desc)
    elif not entry.get("desc"):
        entry["desc"] = name
    if sc is not None:
        entry["scales"] = sc
    elif not entry.get("scales"):
        entry["scales"] = list(DEFAULT_SCALES)
    if thr is not None:
        entry["threshold"] = thr
    elif "threshold" not in entry:
        entry["threshold"] = DEFAULT_THRESHOLD

    crop = img[y:y + h, x:x + w].copy()
    if not dry_run:
        if not _imwrite(out_path, crop):
            raise OSError(f"写不了模板图: {out_path}")
        save_anchors(anchors_path, anchors)

    return {
        "name": name,
        "src": src_path,
        "out": out_path,
        "box": (x, y, w, h),
        "entry": dict(entry),
        "dry_run": bool(dry_run),
    }


def _load_manifest(path: str) -> tuple[Optional[str], list[Any]]:
    """读 JSON 清单，返回 ``(默认 src, items)``。"""
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    if isinstance(raw, list):
        return None, raw
    if isinstance(raw, dict):
        items = raw.get("items", raw.get("templates"))
        default_src = raw.get("src") or raw.get("image") or raw.get("screenshot")
        if not isinstance(items, list):
            raise ValueError("清单对象里需要有 items 列表")
        return default_src, items
    raise ValueError("清单顶层应为列表或带 items 的对象")


def run_manifest(
    manifest_path: str,
    *,
    template_dir: str = TEMPLATE_DIR,
    anchors_path: Optional[str] = None,
    dry_run: bool = False,
) -> int:
    """按 JSON 清单批量采集，返回退出码（有失败条目 → 1）。"""
    manifest_abs = os.path.abspath(manifest_path)
    if not os.path.exists(manifest_abs):
        print(f"清单不存在: {manifest_path}")
        return 1
    try:
        default_src, items = _load_manifest(manifest_abs)
    except (ValueError, json.JSONDecodeError, OSError) as e:
        print(f"清单读不了: {manifest_path}: {e}")
        return 1
    if not items:
        print(f"清单里没有条目: {manifest_path}")
        return 1

    bases = [os.path.dirname(manifest_abs), ROOT, os.getcwd()]
    ok_count = 0
    fail_count = 0
    for i, raw in enumerate(items, 1):
        label = f"第 {i} 条"
        try:
            if not isinstance(raw, dict):
                raise ValueError("条目应为对象（含 name / box）")
            name = str(raw.get("name", "") or "")
            label = name or label
            if "box" not in raw:
                raise ValueError("缺少 box（x,y,w,h）")
            src = raw.get("src") or default_src
            if not src:
                raise ValueError("缺少 src（条目里没有，清单顶层也没有默认 src）")
            res = collect_one(
                str(src),
                name,
                raw["box"],
                desc=raw.get("desc"),
                scales=raw.get("scales"),
                threshold=raw.get("threshold"),
                template_dir=template_dir,
                anchors_path=anchors_path,
                dry_run=dry_run,
                path_bases=bases,
            )
        except Exception as e:  # noqa: BLE001 - 单条失败不拖累其它条
            fail_count += 1
            print(f"  FAIL  {label}: {e}")
            continue
        ok_count += 1
        _print_result(res, template_dir=template_dir, anchors_path=anchors_path)
    print(f"完成：成功 {ok_count} 个，失败 {fail_count} 个")
    return 0 if fail_count == 0 else 1


def _print_result(res: dict[str, Any], *, template_dir: str, anchors_path: Optional[str]) -> None:
    x, y, w, h = res["box"]
    prefix = "（dry-run）将保存" if res["dry_run"] else "已保存"
    print(f"  ok    {prefix} {res['out']}  ({w}x{h}, 来自 {res['src']} 的 x={x} y={y})")
    entry = res["entry"]
    anchors_file = anchors_path or os.path.join(template_dir, "anchors.yaml")
    print(
        f"        anchors.yaml: {res['name']} -> have: true  "
        f"scales={entry.get('scales')}  threshold={entry.get('threshold')}"
    )
    if entry.get("desc"):
        print(f"        desc: {entry.get('desc')}")
    print(f"        ({anchors_file})")


# ── CLI ───────────────────────────────────────────────────────────────────
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="collect_templates",
        description="从截图裁剪模板图到 templates/<名字>.png，并登记到 templates/anchors.yaml",
    )
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--src", help="底图路径（单张模式）")
    mode.add_argument("--manifest", help="JSON 批量清单路径")

    ap.add_argument("--name", help="模板名（单张模式必填），同时是 templates/<name>.png 的文件名")
    ap.add_argument("--box", help="裁剪框 x,y,w,h（单张模式必填）")
    ap.add_argument("--desc", help="模板说明（写进 anchors.yaml 的 desc）")
    ap.add_argument("--scales", help="匹配缩放倍数，逗号分隔，如 0.9,1.0,1.1（默认自动补 1.0）")
    ap.add_argument("--threshold", type=float, help="匹配阈值 (0,1]，默认 0.85")
    ap.add_argument("--template-dir", default=TEMPLATE_DIR,
                    help="模板目录（默认项目的 templates/）")
    ap.add_argument("--anchors", help="anchors.yaml 路径（默认 <template-dir>/anchors.yaml）")
    ap.add_argument("--dry-run", action="store_true", help="只演算并打印，不写任何文件")
    return ap


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    if yaml is None:
        print("缺少 pyyaml：pip install pyyaml")
        return 2

    template_dir = os.path.abspath(args.template_dir or TEMPLATE_DIR)
    anchors_path = os.path.abspath(args.anchors) if args.anchors else None

    if args.manifest:
        return run_manifest(
            args.manifest,
            template_dir=template_dir,
            anchors_path=anchors_path,
            dry_run=args.dry_run,
        )

    if not args.name or not args.box:
        ap.error("单张模式需要同时给 --name 和 --box")
    try:
        res = collect_one(
            args.src,
            args.name,
            args.box,
            desc=args.desc,
            scales=args.scales,
            threshold=args.threshold,
            template_dir=template_dir,
            anchors_path=anchors_path,
            dry_run=args.dry_run,
            path_bases=[os.getcwd(), ROOT],
        )
    except (ValueError, FileNotFoundError, OSError, RuntimeError) as e:
        print(f"FAIL  {args.name}: {e}")
        return 1
    _print_result(res, template_dir=template_dir, anchors_path=anchors_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
