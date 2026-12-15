"""真实帧扫描共用：收集截图、模板匹配、OCR 规格匹配（replay_flow / check_templates 用）。"""
from __future__ import annotations

import glob
import os
import re
from typing import Any

import cv2
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATES_DIR = os.path.join(ROOT, "templates")
ANCHORS_PATH = os.path.join(TEMPLATES_DIR, "anchors.yaml")


def load_anchors() -> dict[str, Any]:
    try:
        with open(ANCHORS_PATH, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except Exception:  # noqa: BLE001
        return {}


def collect_frames(quick: bool = False, max_frames: int | None = None) -> list[str]:
    """真实帧：精选实测截图（各页面）+ 失败快照 + lead_* + rec v3/v4/v5 抽样。"""
    cand: list[str] = []
    # 1) 精选代表帧（先放，quick 也能覆盖各页面）
    curated = [
        "lead_menu.png", "b_esc_menu.png", "b_f5.png", "b_mail_1.png",
        "lead_orders_page.png", "r2_workshop.png", "g5_workshop.png",
        "lead_home_1.png", "lead_hub2.png", "lead_home_center_1.png",
        "lead_sell_page.png", "r8_sellpage.png", "lead_farm_1.png",
        "lead_commission.png", "lead_daily_commission.png", "lead_comm_solo.png",
        "lead_battle_1.png", "g4_orders.png", "r2_qty_38.png", "lead_feed_1.png",
    ]
    curated_paths = [os.path.join(ROOT, "logs", name) for name in curated]
    curated_paths = [p for p in curated_paths if os.path.isfile(p)]
    snapshots = sorted(glob.glob(os.path.join(ROOT, "logs", "frames", "*.png")),
                       key=os.path.getmtime, reverse=True)
    reals = sorted(glob.glob(os.path.join(ROOT, "logs", "real", "*.png")))
    # quick 也先放代表帧 + logs/real 用户新截图 + 最新失败快照，避免漏掉新 UI 画面报假警
    cand += curated_paths[:6] + reals + snapshots[:3] + curated_paths[6:]
    # 2) 其余失败快照
    cand += snapshots[3:]
    # 2.5) 用户实机新截图 logs/real
    cand += sorted(glob.glob(os.path.join(ROOT, "logs", "real", "*.png")))
    # 3) 其余实测截图
    if quick:
        for pat in ("lead_*.png", "r2_*.png", "r8_*.png", "b_*.png", "g4_*.png", "g5_*.png"):
            files = sorted(glob.glob(os.path.join(ROOT, "logs", pat)),
                           key=os.path.getmtime, reverse=True)
            cand += files[:3]
    else:
        for pat in ("lead_*.png", "r2_*.png", "r8_*.png", "b_*.png", "g4_*.png", "g5_*.png",
                    "game-*.png"):
            cand += sorted(glob.glob(os.path.join(ROOT, "logs", pat)))
    # 4) 录屏抽帧
    if quick:
        for ver, step in (("v5", 40), ("v4", 30), ("v3", 30)):
            files = sorted(glob.glob(os.path.join(ROOT, "logs", "rec", ver, "*.png")))
            cand += files[::step]
    else:
        for ver in ("v2", "v3", "v4", "v5"):
            cand += sorted(glob.glob(os.path.join(ROOT, "logs", "rec", ver, "*.png")))
    seen, out = set(), []
    for p in cand:
        if p in seen or not os.path.isfile(p):
            continue
        seen.add(p)
        out.append(p)
    if max_frames is None:
        max_frames = 48 if quick else 0   # 0 = 全量（quick 含 curated + 全部 logs/real + 全部 logs/frames 快照）
    if max_frames and int(max_frames) > 0:
        out = out[:int(max_frames)]
    return out


_gray_cache: dict[str, Any] = {}
_tpl_cache: dict[str, Any] = {}


def gray(path: str):
    if path not in _gray_cache:
        im = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
        _gray_cache[path] = im
    return _gray_cache[path]


def template_gray(name: str):
    if name not in _tpl_cache:
        path = os.path.join(TEMPLATES_DIR, f"{name}.png")
        _tpl_cache[name] = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    return _tpl_cache[name]


def match_template(name: str, frame_path: str, threshold: float = 0.82,
                   scale: float = 1.0):
    """返回 (score, (cx, cy)) 或 (None, None)。单尺度（默认 1.0）灰度 TM_CCOEFF_NORMED。"""
    img = gray(frame_path)
    tpl = template_gray(name)
    if img is None or tpl is None:
        return None, None
    if abs(scale - 1.0) > 1e-6:
        tpl = cv2.resize(tpl, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    th, tw = tpl.shape[:2]
    if th > img.shape[0] or tw > img.shape[1] or th < 2 or tw < 2:
        return None, None
    r = cv2.matchTemplate(img, tpl, cv2.TM_CCOEFF_NORMED)
    _, mx, _, loc = cv2.minMaxLoc(r)
    return float(mx), (int(loc[0] + tw / 2), int(loc[1] + th / 2))


_ocr_engine = None
_ocr_cache: dict[tuple[str, Any], list[Any]] = {}


def ocr_items(frame_path: str, region=None, min_conf: float = 0.4) -> list[Any]:
    global _ocr_engine
    try:
        from bso_gi.capture.frame import Frame
        from bso_gi.vision.ocr import Ocr
    except Exception:  # noqa: BLE001
        return []
    if _ocr_engine is None:
        try:
            _ocr_engine = Ocr()
        except Exception:  # noqa: BLE001
            _ocr_engine = False
    if not _ocr_engine:
        return []
    key = (frame_path, tuple(region) if region else None, round(float(min_conf), 2))
    if key in _ocr_cache:
        return _ocr_cache[key]
    im = cv2.imread(frame_path)
    if im is None:
        return []
    try:
        items = list(_ocr_engine.read(Frame(image=im), region, min_conf=min_conf) or [])
    except Exception:  # noqa: BLE001
        items = []
    _ocr_cache[key] = items
    return items


def collect_template_names(spec: Any, out: list[str] | None = None) -> list[str]:
    """递归收集识别规格里的模板名。"""
    if out is None:
        out = []
    if isinstance(spec, dict):
        if str(spec.get("type") or "") == "template" and spec.get("name"):
            out.append(str(spec["name"]))
        for k in ("of", "not"):
            v = spec.get(k)
            if isinstance(v, list):
                for s in v:
                    collect_template_names(s, out)
            elif isinstance(v, dict):
                collect_template_names(v, out)
    return out


def collect_color_specs(spec: Any, out: list[dict] | None = None) -> list[dict]:
    if out is None:
        out = []
    if isinstance(spec, dict):
        if str(spec.get("type") or "") == "color":
            out.append(spec)
        for v in spec.get("of") or []:
            collect_color_specs(v, out)
    return out


def collect_ocr_specs(spec: Any, out: list[dict] | None = None) -> list[dict]:
    if out is None:
        out = []
    if isinstance(spec, dict):
        if str(spec.get("type") or "") == "ocr_text":
            out.append(spec)
        for v in spec.get("of") or []:
            collect_ocr_specs(v, out)
    return out


def ocr_spec_hit(spec: dict, frame_path: str) -> dict | None:
    """用简化规则匹配 OCR 规格（keywords/regex/exclude/region/min_conf）。返回命中信息。

    全帧 OCR 一次（min_conf=0.2）缓存后按规格过滤（region 用 box 中心判断），
    避免每个 spec/region 重复跑 OCR。
    """
    region = spec.get("region")
    region = tuple(region) if region else None
    min_conf = float(spec.get("min_conf", 0.4))
    items = ocr_items(frame_path, None, 0.2)
    exclude = tuple(spec.get("exclude") or ())
    kws = [str(x) for x in (spec.get("keywords") or [])]
    rx = spec.get("regex")
    rx_c = re.compile(rx) if rx else None
    for it in items:
        try:
            text = str(getattr(it, "text", "") or "")
            conf = float(getattr(it, "confidence", 0.0) or 0.0)
            box = getattr(it, "box", None)
        except Exception:  # noqa: BLE001
            continue
        if conf < min_conf or not text:
            continue
        if exclude and any(x in text for x in exclude):
            continue
        if region and box:
            bx, by, bw, bh = [int(v) for v in box]
            cx, cy = bx + bw // 2, by + bh // 2
            if not (region[0] <= cx <= region[0] + region[2]
                    and region[1] <= cy <= region[1] + region[3]):
                continue
        hit = (any(k in text for k in kws) if kws else False) or bool(rx_c and rx_c.search(text))
        if hit:
            return {"text": text, "confidence": conf, "box": tuple(int(v) for v in box) if box else None,
                    "frame": os.path.basename(frame_path)}
    return None
