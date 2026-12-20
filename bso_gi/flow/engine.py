"""声明式流程引擎（FlowRunner）。

每个步骤：抓新帧 → 轮询 ``recognize`` 直到命中（超时/重试）→ 执行 ``action`` →
``invalidate`` → 若配置了 ``expect`` 则继续轮询确认；下一步的 ``recognize`` 本身也是
上一步的确认。识别结果/点击/确认/未确认全部写日志（带 ``[流]`` / ``[确认]`` /
``[未确认]`` / ``[没找到]`` 前缀），GUI 的日志与遮罩直接可见。
"""
from __future__ import annotations

import logging
import math
import re
import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable, Mapping, Optional, Sequence

from ..tasks.base import TaskResult, Verb

log = logging.getLogger(__name__)

#: 默认识别超时 / 轮询间隔（可被 flow.defaults 或 step 覆盖；切页等待 25–40s）
DEFAULT_TIMEOUT = 30.0
DEFAULT_POLL = 0.5
#: 等待期间「[没找到]」日志的最小间隔（秒）
MISS_LOG_INTERVAL = 3.0


@dataclass
class Hit:
    """一次识别结果。"""

    ok: bool = False
    kind: str = ""
    desc: str = ""
    center: Optional[tuple[int, int]] = None
    box: Optional[tuple[int, int, int, int]] = None
    text: str = ""
    score: float = 0.0
    state: str = ""
    value: Optional[float] = None
    raw: Any = None
    items: list["Hit"] = field(default_factory=list)

    @classmethod
    def miss(cls, desc: str) -> "Hit":
        return cls(ok=False, desc=desc)


@dataclass
class ActionOutcome:
    ok: bool
    message: str = ""
    value: Any = None
    skip: bool = False


@dataclass
class StepOutcome:
    ok: bool
    message: str = ""
    cancelled: bool = False
    value: Any = None
    skip: bool = False


# ── 小工具 ─────────────────────────────────────────────────────────────────
def _safe_invalidate(ctx: Any) -> None:
    try:
        ctx.invalidate()
    except Exception:  # noqa: BLE001
        pass


def _fresh_frame(ctx: Any) -> Any:
    """抓新帧：invalidate → frame(force=True)（失败再退回 grab_or_none）。"""
    _safe_invalidate(ctx)
    frame = None
    fn = getattr(ctx, "frame", None)
    if callable(fn):
        try:
            frame = fn(force=True)
        except TypeError:
            try:
                frame = fn()
            except Exception:  # noqa: BLE001
                frame = None
        except Exception:  # noqa: BLE001
            frame = None
    if frame is None:
        g = getattr(ctx, "grab_or_none", None)
        if callable(g):
            try:
                frame = g()
            except Exception:  # noqa: BLE001
                frame = None
    return frame


def _box_of(obj: Any) -> Optional[tuple[int, int, int, int]]:
    b = getattr(obj, "box", None)
    if b is not None:
        try:
            if len(b) >= 4:
                return (int(b[0]), int(b[1]), int(b[2]), int(b[3]))
        except (TypeError, ValueError):
            pass
    x, y, w, h = (getattr(obj, k, None) for k in ("x", "y", "w", "h"))
    if None not in (x, y, w, h):
        try:
            return (int(x), int(y), int(w), int(h))
        except (TypeError, ValueError):
            pass
    return None


def _center_of(obj: Any) -> Optional[tuple[int, int]]:
    c = getattr(obj, "center", None)
    if c is not None:
        try:
            if len(c) >= 2:
                return (int(c[0]), int(c[1]))
        except (TypeError, ValueError):
            pass
    box = _box_of(obj)
    if box is not None:
        return (box[0] + box[2] // 2, box[1] + box[3] // 2)
    return None


def _spec_has_type(spec: Any, typ: str) -> bool:
    """识别规格（含 any/all 嵌套）里是否出现某个 type。"""
    if not isinstance(spec, Mapping):
        return False
    if str(spec.get("type") or "").strip().lower() == typ:
        return True
    for sub in spec.get("of") or []:
        if _spec_has_type(sub, typ):
            return True
    return False


def _keywords(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple, set)):
        return [str(v) for v in value if str(v)]
    return [str(value)]


def describe(spec: Optional[Mapping[str, Any]]) -> str:
    """识别规格 → 人类可读描述（日志/失败信息用）。"""
    if not spec:
        return "（空）"
    if not isinstance(spec, Mapping):
        return str(spec)
    t = str(spec.get("type") or "").strip()
    if t in ("template", "template_all"):
        nm = spec.get("name", "?")
        th = spec.get("threshold")
        return (f"模板{'列表' if t == 'template_all' else ''} {nm}"
                + (f"(阈值 {float(th):.2f})" if th is not None else ""))
    if t == "color":
        return f"颜色 {spec.get('name', '')} {spec.get('region', '')} 占比≥{spec.get('min_ratio', 0)}"
    if t == "yolo":
        nm = spec.get("name", "")
        md = spec.get("model", "")
        return ("YOLO " + ("/".join(_keywords(nm)) if isinstance(nm, (list, tuple)) else str(nm or "任意类别"))
                + (f" @{md}" if md else "")
                + (f" conf≥{float(spec.get('min_conf', 0)):.2f}" if spec.get("min_conf") is not None else ""))
    if t in ("ocr_text", "ocr_all"):
        kws = _keywords(spec.get("keywords"))
        if kws:
            return "OCR「" + "/".join(kws) + "」"
        if spec.get("regex") or spec.get("pattern"):
            return f"OCR /{spec.get('regex') or spec.get('pattern')}/"
        return "OCR 文本"
    if t == "state":
        states = spec.get("states", spec.get("state"))
        if isinstance(states, str):
            return f"状态 {states}"
        return "状态 " + "/".join(str(s) for s in (states or []))
    if t == "numeric":
        return "OCR 数值" + (f" /{spec.get('regex') or spec.get('pattern')}/"
                             if (spec.get("regex") or spec.get("pattern")) else "")
    if t == "shape":
        kind = spec.get("kind", "bright")
        extra = f" near={spec.get('near')} max_dist={spec.get('max_dist')}" if spec.get("near") else ""
        return f"形状 {kind}{extra}"
    if t == "frame_diff":
        return f"画面变化 {spec.get('region', '全屏')} ≥{spec.get('min_changed', 0.03):.0%}"
    if t == "always":
        d = spec.get("delay", spec.get("seconds"))
        return f"立即（延时 {d}s）" if d else "立即"
    if t in ("any", "all"):
        parts = [describe(s) for s in (spec.get("of") or [])]
        return ("任一(" if t == "any" else "全部(") + " 或 ".join(parts) + ")"
    return str(spec)


class FlowRunner:
    """流程执行器。"""

    def __init__(
        self,
        flow: Any,
        *,
        callbacks: Optional[Mapping[str, Callable[..., Any]]] = None,
        state_detector: Optional[Callable[[Any], Any]] = None,
        default_timeout: Optional[float] = None,
        default_poll: Optional[float] = None,
        ai_assist: Any = None,
        yolo_backend: Any = None,
    ):
        self.flow = flow
        self.callbacks: dict[str, Callable[..., Any]] = dict(callbacks or {})
        self.state_detector = state_detector
        self.yolo_backend = yolo_backend
        self.ai_assist = ai_assist
        self._ai_obj: Any = None
        self._ai_loaded = False
        defaults = getattr(flow, "defaults", {}) or {}
        self.default_timeout = float(
            defaults.get("timeout", DEFAULT_TIMEOUT if default_timeout is None else default_timeout))
        self.default_poll = float(
            defaults.get("poll_interval", DEFAULT_POLL if default_poll is None else default_poll))
        try:
            self.default_retry = max(0, int(defaults.get("retry", 0) or 0))
        except (TypeError, ValueError):
            self.default_retry = 0
        # 每轮流程运行重置：interrupt 处理次数 / nudge 次数 / 单帧 OCR 缓存
        self._interrupt_counts: dict[int, int] = {}
        self._nudges_used = 0
        self._fallback_esc_used = 0
        self._ocr_frame_ref: Any = None
        self._ocr_cache: dict[tuple[Any, ...], list[Any]] = {}
        # 动作前画面（frame_diff 期望用：点完后和这张图比变化）
        self._pre_frame: Any = None

    # ── 日志 ──────────────────────────────────────────────────────────────
    @staticmethod
    def _log(ctx: Any, level: str, msg: str, *args: Any) -> None:
        logger = getattr(ctx, "log", None)
        fn = getattr(logger, level, None) if logger is not None else None
        if callable(fn):
            try:
                fn(msg, *args)
                return
            except Exception:  # noqa: BLE001
                pass
        lvl = {"warn": logging.WARNING, "warning": logging.WARNING,
               "info": logging.INFO, "debug": logging.DEBUG}.get(level, logging.INFO)
        log.log(lvl, msg, *args)

    # ── 识别 ──────────────────────────────────────────────────────────────
    def _recognize(self, ctx: Any, spec: Mapping[str, Any], frame: Any) -> Hit:
        if not isinstance(spec, Mapping):
            return Hit.miss(str(spec))
        # 统一识别对象别名：roi → region，params 字段并入顶层（不覆盖已写字段）
        if "roi" in spec and "region" not in spec:
            spec = dict(spec)
            spec["region"] = spec["roi"]
        if isinstance(spec.get("params"), Mapping):
            spec = dict(spec)
            for _k, _v in spec["params"].items():
                spec.setdefault(_k, _v)
        t = str(spec.get("type") or "").strip().lower()
        try:
            if t == "template":
                if spec.get("all_results"):
                    return self._recognize_template_all(ctx, spec, frame)
                return self._recognize_template(ctx, spec, frame)
            if t == "template_all":
                return self._recognize_template_all(ctx, spec, frame)
            if t == "ocr_all":
                return self._recognize_ocr_all(ctx, spec, frame)
            if t == "color":
                return self._recognize_color(ctx, spec, frame)
            if t == "yolo":
                return self._recognize_yolo(ctx, spec, frame)
            if t == "ocr_text":
                items = self._ocr_items(ctx, spec, frame)
                hit = _match_ocr_text(items, spec)
                return hit or Hit.miss(describe(spec))
            if t == "numeric":
                items = self._ocr_items(ctx, spec, frame)
                hit = _match_numeric(items, spec)
                return hit or Hit.miss(describe(spec))
            if t == "state":
                return self._recognize_state(ctx, spec, frame)
            if t == "shape":
                return self._recognize_shape(ctx, spec, frame)
            if t == "frame_diff":
                return self._recognize_frame_diff(ctx, spec, frame)
            if t == "always":
                delay = float(spec.get("delay", spec.get("seconds", 0)) or 0)
                if delay > 0:
                    ctx.sleep(delay)
                return Hit(ok=True, kind="always", desc=describe(spec))
            if t == "any":
                subs = list(spec.get("of") or [])
                # 文字按钮优先 OCR（读字→点文字框中心），模板只作兜底：ocr_text 子项排前面
                ordered = [sub for sub in subs if isinstance(sub, Mapping)
                           and str(sub.get("type") or "") == "ocr_text"] + \
                          [sub for sub in subs if not (isinstance(sub, Mapping)
                           and str(sub.get("type") or "") == "ocr_text")]
                misses: list[str] = []
                for sub in ordered:
                    hit = self._recognize(ctx, sub, frame)
                    if hit.ok:
                        return hit
                    misses.append(describe(sub))
                return Hit.miss("任一(" + " / ".join(misses) + ")")
            if t == "all":
                hits: list[Hit] = []
                for sub in spec.get("of") or []:
                    hit = self._recognize(ctx, sub, frame)
                    if not hit.ok:
                        return Hit.miss(f"缺少 {hit.desc}")
                    hits.append(hit)
                if not hits:
                    return Hit.miss("全部(空)")
                center = next((h.center for h in hits if h.center is not None), None)
                box = next((h.box for h in hits if h.box is not None), None)
                return Hit(ok=True, kind="all", desc=" + ".join(h.desc for h in hits),
                           center=center, box=box, raw=hits)
            return Hit.miss(f"未知识别类型: {t}")
        except Exception as e:  # noqa: BLE001
            return Hit.miss(f"{describe(spec)} 识别异常: {e}")

    def _recognize_template_all(self, ctx: Any, spec: Mapping[str, Any], frame: Any) -> Hit:
        name = str(spec.get("name") or "").strip()
        if not name:
            return Hit.miss("模板(缺少 name)")
        kwargs: dict[str, Any] = {"threshold": float(spec.get("threshold", 0.82))}
        if spec.get("region") is not None:
            kwargs["region"] = tuple(int(v) for v in spec["region"])
        if spec.get("scales") is not None:
            kwargs["scales"] = tuple(float(v) for v in spec["scales"])
        limit = max(1, int(spec.get("max_results", spec.get("limit", 10)) or 10))
        matches = []
        fn = getattr(ctx, "find_all", None)
        if callable(fn):
            try:
                matches = list(fn(name, limit=limit, **kwargs) or [])
            except TypeError:
                try:
                    matches = list(fn(name, **kwargs) or [])
                except Exception:  # noqa: BLE001
                    matches = []
            except Exception:  # noqa: BLE001
                matches = []
        if not matches and frame is not None:
            try:
                from ..vision.match import find_all as _find_all
                tpl = getattr(ctx, "template", None)
                if callable(tpl):
                    sp = tpl(name, **kwargs)
                    matches = list(_find_all(frame, sp, max_results=limit) or [])
            except Exception:  # noqa: BLE001
                matches = []
        items = []
        for m in matches:
            center = _center_of(m)
            box = _box_of(m)
            score = float(getattr(m, "score", 0.0) or 0.0)
            if center is None:
                continue
            items.append(Hit(ok=True, kind="template", desc=f"模板 {name} ({score:.2f}) @{center[0]},{center[1]}",
                             center=center, box=box, score=score, raw=m))
        if not items:
            return Hit.miss(describe(spec))
        items.sort(key=lambda h: (-h.score, h.center[1] if h.center else 0,
                                  h.center[0] if h.center else 0))
        items = items[:limit]
        first = items[0]
        return Hit(ok=True, kind="template_all", desc=f"{name}×{len(items)}（最佳 {first.score:.2f}）",
                   center=first.center, box=first.box, score=first.score, raw=matches, items=items)

    def _recognize_ocr_all(self, ctx: Any, spec: Mapping[str, Any], frame: Any) -> Hit:
        items_raw = self._ocr_items(ctx, spec, frame)
        min_conf = float(spec.get("min_conf", 0.4))
        hits: list[Hit] = []
        for raw in items_raw:
            try:
                conf = float(getattr(raw, "confidence", 0.0) or 0.0)
            except Exception:  # noqa: BLE001
                conf = 0.0
            if conf < min_conf:
                continue
            one = _match_ocr_text([raw], spec)
            if one is None or not one.ok:
                continue
            one.kind = "ocr_all"
            hits.append(one)
        if not hits:
            return Hit.miss(describe(spec))
        sort = str(spec.get("sort") or "row")
        if sort == "score":
            hits.sort(key=lambda h: -h.score)
        elif sort == "x":
            hits.sort(key=lambda h: (h.center[0] if h.center else 0,
                                     h.center[1] if h.center else 0))
        else:
            hits.sort(key=lambda h: (h.center[1] if h.center else 0,
                                     h.center[0] if h.center else 0))
        limit = max(1, int(spec.get("max_results", spec.get("limit", 20)) or 20))
        hits = hits[:limit]
        first = hits[0]
        return Hit(ok=True, kind="ocr_all", desc=f"OCR×{len(hits)}（首个 {first.text!r}）",
                   center=first.center, box=first.box, text=first.text, score=first.score,
                   raw=items_raw, items=hits)

    def _recognize_yolo(self, ctx: Any, spec: Mapping[str, Any], frame: Any) -> Hit:
        """YOLO 检测识别：返回与 template 同级的 Hit（框中心可点击）。"""
        try:
            from ..vision.yolo import get_registry
            registry = get_registry()
            model_key = str(spec.get("model") or "").strip() or None
            backend = self.yolo_backend if self.yolo_backend is not None else getattr(ctx, "yolo_backend", None)
            det = registry.detector(model_key, backend=backend)
            model_spec = det.spec
            conf_kw = {"conf": float(spec["min_conf"])} if spec.get("min_conf") is not None else {}
            if frame is None:
                frame = _fresh_frame(ctx)
            raw_name = spec.get("name")
            if raw_name is None or raw_name == "":
                names = []
            elif isinstance(raw_name, (list, tuple, set)):
                names = [str(x).strip() for x in raw_name if str(x).strip()]
            else:
                names = [x.strip() for x in str(raw_name).split(",") if x.strip()]
            want = {n.lower() for n in names}
            region = spec.get("region")
            if region is not None:
                rx, ry, rw, rh = [int(v) for v in region]
            else:
                rx = ry = rw = rh = None
            dets = det.detect(frame, **conf_kw)
            picked = []
            for d in dets:
                if want and str(d.cls).lower() not in want and str(d.label).lower() not in want:
                    continue
                if rx is not None:
                    cx, cy = d.center
                    if not (rx <= cx <= rx + rw and ry <= cy <= ry + rh):
                        continue
                picked.append(d)
            if not picked:
                return Hit.miss(describe(spec))
            picked.sort(key=lambda d: d.conf, reverse=True)
            items = [
                Hit(ok=True, kind="yolo", desc=f"YOLO {d.cls}({d.label}) {d.conf:.2f} @{d.center[0]},{d.center[1]}",
                    center=d.center, box=d.box, text=d.cls, score=float(d.conf), raw=d)
                for d in picked
            ]
            first = items[0]
            first.kind = "yolo"
            first.desc = f"YOLO {first.desc[len('YOLO '):] if first.desc.startswith('YOLO ') else first.desc}"
            return Hit(ok=True, kind="yolo", desc=first.desc, center=first.center, box=first.box,
                       text=first.text, score=first.score, raw=first.raw, items=items)
        except Exception as e:  # noqa: BLE001
            return Hit.miss(f"YOLO 不可用/未命中: {e}")

    def _recognize_color(self, ctx: Any, spec: Mapping[str, Any], frame: Any) -> Hit:
        try:
            from ..vision.color import find_color
        except Exception as e:  # noqa: BLE001
            return Hit.miss(f"颜色识别不可用: {e}")
        if frame is None:
            return Hit.miss(describe(spec))
        matches = find_color(frame, spec, max_results=int(spec.get("max_results", 10) or 10))
        items: list[Hit] = []
        for m in matches:
            items.append(Hit(ok=True, kind="color", desc=f"颜色 {m.name} 占比 {m.score:.3f} @{m.center[0]},{m.center[1]}",
                             center=m.center, box=m.box, score=float(m.score), raw=m))
        if not items:
            return Hit.miss(describe(spec))
        first = items[0]
        return Hit(ok=True, kind="color", desc=first.desc, center=first.center,
                   box=first.box, score=first.score, raw=matches, items=items)

    def _pick_action_item(self, hit: Hit, act: Mapping[str, Any]) -> Optional[Hit]:
        """click 的 index / filter：列表第 N 个；filter 支持 region/region 内、exclude、sort。"""
        items = list(getattr(hit, "items", []) or [])
        if not items:
            return hit
        flt = act.get("filter") or {}
        if isinstance(flt, Mapping):
            region = flt.get("region")
            if region is not None:
                rx, ry, rw, rh = [int(v) for v in region]
                items = [h for h in items if h.center and rx <= h.center[0] <= rx + rw
                         and ry <= h.center[1] <= ry + rh]
            excl = flt.get("exclude") or []
            if isinstance(excl, str):
                excl = [excl]
            if excl:
                items = [h for h in items if not any(str(x) in (h.text or "") for x in excl)]
            sort = str(flt.get("sort") or "")
            if sort in ("y", "-y", "x", "-x"):
                rev = sort.startswith("-")
                if sort.endswith("y"):
                    items.sort(key=lambda h: ((h.center[1] if h.center else 0),
                                              (h.center[0] if h.center else 0)), reverse=rev)
                else:
                    items.sort(key=lambda h: ((h.center[0] if h.center else 0),
                                              (h.center[1] if h.center else 0)), reverse=rev)
        index = int(act.get("index", 0) or 0)
        if not items:
            return None
        if index < 0:
            index += len(items)
        if index < 0 or index >= len(items):
            return None
        return items[index]

    def _recognize_template(self, ctx: Any, spec: Mapping[str, Any], frame: Any) -> Hit:
        name = str(spec.get("name") or "").strip()
        if not name:
            return Hit.miss("模板(缺少 name)")
        kwargs: dict[str, Any] = {"threshold": float(spec.get("threshold", 0.82))}
        if spec.get("region") is not None:
            kwargs["region"] = tuple(int(v) for v in spec["region"])
        if spec.get("scales") is not None:
            kwargs["scales"] = tuple(float(v) for v in spec["scales"])
        m = None
        find_on = getattr(ctx, "find_on", None)
        if callable(find_on):
            try:
                m = find_on(frame, name, **kwargs)
            except Exception:  # noqa: BLE001
                m = None
        if m is None:
            find = getattr(ctx, "find", None)
            if callable(find):
                try:
                    m = find(name, **kwargs)
                except Exception:  # noqa: BLE001
                    m = None
        if m is None:
            # 兼容 ctx.wait（有些测试/旧上下文只实现 wait）
            wait = getattr(ctx, "wait", None)
            if callable(wait):
                try:
                    m = wait(name, timeout=0.05, **kwargs)
                except Exception:  # noqa: BLE001
                    m = None
        low_candidate = None
        if m is None:
            # 模板只是参考不是判决：严格阈值没命中时用放宽阈值找候选，但低分候选
            # 不单独成立（不点击/不判完成），交给 OCR / 形状 / 颜色或下一步画面确认。
            strict = float(kwargs.get("threshold", 0.82))
            relaxed = max(0.55, strict * 0.78)
            if relaxed < strict:
                kw2 = dict(kwargs)
                kw2["threshold"] = relaxed
                for fn_name in ("find_on", "find"):
                    fn = getattr(ctx, fn_name, None)
                    if not callable(fn):
                        continue
                    try:
                        cand = fn(frame, name, **kw2) if fn_name == "find_on" else fn(name, **kw2)
                    except Exception:  # noqa: BLE001
                        cand = None
                    if cand is not None:
                        low_candidate = cand
                        break
                if low_candidate is not None:
                    self._log(ctx, "warn",
                              "[复核] 模板 %s 严格阈值 %.2f 未命中，低分候选 score=%.2f @%s"
                              "（不单独作判决，换 OCR/形状/颜色或等画面确认）",
                              name, strict,
                              float(getattr(low_candidate, "score", 0.0) or 0.0),
                              _center_of(low_candidate))
        if m is None:
            desc = describe(spec)
            if low_candidate is not None:
                desc += f" 低分候选 score={float(getattr(low_candidate, 'score', 0.0) or 0.0):.2f}"
            return Hit.miss(desc)
        score = float(getattr(m, "score", 0.0) or 0.0)
        center = _center_of(m)
        box = _box_of(m)
        desc = f"模板 {name} (score={score:.2f})"
        if center is not None:
            desc += f" @{center[0]},{center[1]}"
        return Hit(ok=True, kind="template", desc=desc, center=center, box=box,
                   score=score, raw=m)

    def _ocr_items(self, ctx: Any, spec: Mapping[str, Any], frame: Any) -> list[Any]:
        region = spec.get("region")
        if region is not None:
            region = tuple(int(v) for v in region)
        min_conf = float(spec.get("min_conf", 0.4))
        # 同一帧内 OCR 结果缓存：多个 interrupt + 原目标共用一次全屏 OCR（显著提速）
        if frame is not None and frame is not self._ocr_frame_ref:
            self._ocr_frame_ref = frame
            self._ocr_cache = {}
        cache_key = (region, round(min_conf, 3))
        if frame is not None and cache_key in self._ocr_cache:
            return self._ocr_cache[cache_key]
        ocr = getattr(ctx, "ocr", None)
        items: list[Any] = []
        done = False
        if frame is not None and ocr is not None:
            try:
                if getattr(ocr, "available", True):
                    items = list(ocr.read(frame, region, min_conf=min_conf) or [])
                    done = True
            except Exception:  # noqa: BLE001
                done = False
        if not done:
            read = getattr(ctx, "read_text", None)
            if callable(read):
                try:
                    if region is None:
                        items = read((0, 0, 1920, 1080), min_conf=min_conf)
                    else:
                        items = read(region, min_conf=min_conf)
                    items = list(items or [])
                except Exception:  # noqa: BLE001
                    items = []
        if frame is not None:
            self._ocr_cache[cache_key] = items
        return items

    def _recognize_state(self, ctx: Any, spec: Mapping[str, Any], frame: Any) -> Hit:
        raw_states = spec.get("states", spec.get("state", ""))
        if isinstance(raw_states, str):
            wanted = [raw_states] if raw_states else []
        else:
            wanted = [str(s) for s in (raw_states or [])]
        state = ""
        try:
            if self.state_detector is not None:
                res = self.state_detector(frame)
            else:
                from ..vision.screen_state import detect_state
                if frame is None:
                    res = ("unknown", 0.0, [])
                else:
                    res = detect_state(frame)
            if isinstance(res, (tuple, list)):
                state = str(res[0] if res else "")
            else:
                state = str(res or "")
        except Exception as e:  # noqa: BLE001
            return Hit.miss(f"状态识别异常: {e}")
        if not state:
            return Hit.miss(describe(spec))
        if wanted and state not in wanted:
            return Hit.miss(f"状态 {state}（期望 {'/'.join(wanted)}）")
        return Hit(ok=True, kind="state", desc=f"状态 {state}", state=state)

    def _recognize_shape(self, ctx: Any, spec: Mapping[str, Any], frame: Any) -> Hit:
        """颜色/形状定位（bso_gi.vision.shapes）：与 OCR/模板并列的读图手段。"""
        try:
            from ..vision import shapes as _sh
        except Exception as e:  # noqa: BLE001
            return Hit.miss(f"形状识别不可用: {e}")
        if frame is None:
            return Hit.miss(describe(spec))
        kind = str(spec.get("kind") or "bright").strip().lower()
        region = spec.get("region")
        if region is not None:
            region = tuple(int(v) for v in region)
        try:
            if kind in ("close_x", "close"):
                hh = _sh.find_close_x(frame, region=region)
                hits = [hh] if hh is not None else []
            elif kind == "envelope":
                hh = _sh.find_envelope(frame, region=region)
                hits = [hh] if hh is not None else []
            else:
                near = spec.get("near")
                hits = list(_sh.find_bright_targets(
                    frame, region=region,
                    near=tuple(int(v) for v in near) if near else None,
                    max_dist=float(spec.get("max_dist", 120))) or [])
        except Exception as e:  # noqa: BLE001
            return Hit.miss(f"{describe(spec)} 识别异常: {e}")
        if not hits:
            return Hit.miss(describe(spec))
        best = hits[0]
        center = (int(best.center[0]), int(best.center[1]))
        items = [Hit(ok=True, kind="shape", desc=h.describe(),
                     center=(int(h.center[0]), int(h.center[1])), box=h.box,
                     score=float(h.confidence), raw=h) for h in hits]
        return Hit(ok=True, kind="shape",
                   desc=f"形状 {kind} ({best.confidence:.2f}) @{center[0]},{center[1]}",
                   center=center, box=best.box, score=float(best.confidence),
                   raw=best, items=items)

    def _recognize_frame_diff(self, ctx: Any, spec: Mapping[str, Any], frame: Any) -> Hit:
        """动作前后同一区域画面变化（截图对比）：确认点击真的让界面变了。"""
        pre = getattr(self, "_pre_frame", None)
        cur_img = getattr(frame, "image", None)
        pre_img = getattr(pre, "image", None)
        if cur_img is None or pre_img is None:
            return Hit.miss(describe(spec))
        try:
            import numpy as _np
            region = spec.get("region")
            if region is not None:
                rx, ry, rw, rh = [int(v) for v in region]
                a = pre_img[ry:ry + rh, rx:rx + rw, :3]
                b = cur_img[ry:ry + rh, rx:rx + rw, :3]
            else:
                a = pre_img[:, :, :3]
                b = cur_img[:, :, :3]
            if a.size == 0 or b.size == 0 or a.shape != b.shape:
                return Hit.miss(describe(spec))
            diff = _np.abs(a.astype("int16") - b.astype("int16")).max(axis=2)
            changed = float((diff > int(spec.get("pixel_delta", 25))).mean())
        except Exception as e:  # noqa: BLE001
            return Hit.miss(f"{describe(spec)} 识别异常: {e}")
        min_changed = float(spec.get("min_changed", 0.03))
        if changed < min_changed:
            return Hit.miss(f"画面变化 {changed:.1%}（需要 ≥{min_changed:.0%}）")
        return Hit(ok=True, kind="frame_diff",
                   desc=f"画面变化 {changed:.1%} ≥ {min_changed:.0%}", score=changed)

    # ── 中断 / 空白点击 ───────────────────────────────────────────────────
    def _blank_xy(self, ctx: Any, act: Optional[Mapping[str, Any]] = None) -> Optional[tuple[int, int]]:
        """blank_click / nudge 的安全空白点：act.point → x/y_ratio → flow.blank_point → 当前帧均匀空白块。

        所有来源都拿不到时返回 None：调用方不点击（绝不退到写死坐标）。
        """
        act = act or {}
        pt = act.get("point")
        if pt is not None:
            try:
                return int(pt[0]), int(pt[1])
            except (TypeError, ValueError, IndexError):
                pass
        frame = None
        try:
            frame = _fresh_frame(ctx)
        except Exception:  # noqa: BLE001
            frame = None
        img = getattr(frame, "image", None)
        w = h = 0
        if img is not None and len(getattr(img, "shape", ())) >= 2:
            h, w = int(img.shape[0]), int(img.shape[1])
        xr, yr = act.get("x_ratio"), act.get("y_ratio")
        if xr is not None and yr is not None and w > 0 and h > 0:
            return int(w * float(xr)), int(h * float(yr))
        bp = getattr(self.flow, "blank_point", None)
        if bp is not None:
            try:
                return int(bp[0]), int(bp[1])
            except (TypeError, ValueError, IndexError):
                pass
        # 无固定空白点：在当前帧中央/下半部找颜色最均匀的一块（截图判断）点它中心
        try:
            if img is not None and getattr(img, "size", 0) > 0 and w > 0 and h > 0:
                import numpy as _np
                patch = max(16, int(min(w, h) * 0.03))
                step = max(16, patch)
                y0 = int(h * 0.45)
                y1 = max(y0 + patch, int(h * 0.90))
                x0 = int(w * 0.15)
                x1 = max(x0 + patch, int(w * 0.85))
                best = None
                for cy in range(y0 + patch // 2, y1 - patch // 2 + 1, step):
                    for cx in range(x0 + patch // 2, x1 - patch // 2 + 1, step):
                        blk = img[cy - patch // 2:cy + patch // 2,
                                  cx - patch // 2:cx + patch // 2, :3]
                        sd = float(_np.asarray(blk, dtype="float32").std())
                        if best is None or sd < best[0]:
                            best = (sd, cx, cy)
                if best is not None:
                    return int(best[1]), int(best[2])
        except Exception:  # noqa: BLE001
            pass
        return None

    def _describe_interrupt_action(self, act: Mapping[str, Any], hit: Hit) -> str:
        t = str(act.get("type") or "").strip().lower()
        if t in ("blank_click", "click_blank"):
            return "点空白处关闭"
        if t == "close_popup":
            return "关弹窗（popup_close 模板 → OCR X → 点空白）"
        if t == "click_tab":
            return "点 tab 图标（OCR 文字框上方/旁边的图标中心）"
        if t == "click":
            if act.get("template"):
                return f"点模板 {act['template']}"
            if act.get("ocr") is not None or act.get("keywords") is not None or act.get("text"):
                o = act.get("ocr")
                kws = act.get("keywords") or act.get("text")
                if isinstance(o, Mapping):
                    kws = o.get("keywords") or o.get("text") or kws
                elif isinstance(o, (str, list, tuple)):
                    kws = o
                return f"点 OCR「{'/'.join(_keywords(kws)) or '目标'}」"
            if hit.center is not None:
                return f"点 {hit.text or hit.desc} ({hit.center[0]},{hit.center[1]})"
            return "点击"
        if t == "key":
            return f"按 {act.get('name') or act.get('action') or act.get('key')}"
        if t == "call":
            return f"调用 {act.get('name') or act.get('callback')}"
        if t == "wait":
            return f"等待 {act.get('seconds', 0)}s"
        if t in ("", "none"):
            return "忽略"
        return t

    def _check_interrupts(self, ctx: Any, frame: Any, step_id: str) -> bool:
        """每轮先检查 interrupts：命中 → 日志 → 执行 then → invalidate，然后继续等原目标。"""
        interrupts = list(getattr(self.flow, "interrupts", []) or [])
        for idx, intr in enumerate(interrupts):
            if not getattr(intr, "enabled", True):
                continue
            used = int(self._interrupt_counts.get(idx, 0))
            max_times = int(getattr(intr, "max_times", 1) or 0)
            if max_times > 0 and used >= max_times:
                continue
            try:
                hit = self._recognize(ctx, intr.when, frame)
            except Exception:  # noqa: BLE001
                continue
            if not hit.ok:
                continue
            self._interrupt_counts[idx] = used + 1
            label = str(getattr(intr, "log", "") or "") or hit.text or hit.desc or describe(intr.when)
            act_desc = self._describe_interrupt_action(intr.then or {}, hit)
            self._log(ctx, "action", "[中断] 看到 %s → %s", label, act_desc)
            pseudo = SimpleNamespace(id=f"interrupt:{intr.id or idx}", action=dict(intr.then or {}))
            try:
                out = self._do_action(ctx, pseudo, hit)
            except Exception as e:  # noqa: BLE001
                out = ActionOutcome(False, str(e))
            if not out.ok:
                self._log(ctx, "warn", "[中断] 处理失败（%s）：%s", label, out.message)
            _safe_invalidate(ctx)
            # 处理后再抓新帧确认弹窗是否真的消失；没消失交给下一轮重新确认（不在同一帧连按第二次）
            still = None
            try:
                ctx.sleep(0.25)
                verify_frame = _fresh_frame(ctx)
                still = self._recognize(ctx, intr.when, verify_frame)
            except Exception:  # noqa: BLE001
                still = None
            if still is not None and still.ok:
                self._log(ctx, "warn", "[中断] 处理后画面仍有该弹窗 → 本轮不连按，下一轮重新抓帧确认（步骤 %s）",
                          step_id)
            self._log(ctx, "debug", "中断处理完成，继续等原目标（步骤 %s）", step_id)
            return True
        return False

    def _fallback_try(self, ctx: Any, cfg: Mapping[str, Any], esc_in_wait: int) -> str:
        """目标一直没出现时的兜底轮：popup_close 模板 → ESC → 点空白。返回做了什么。"""
        template = str(cfg.get("template") or "")
        if template:
            spec: dict[str, Any] = {
                "type": "template", "name": template,
                "threshold": float(cfg.get("threshold", 0.82)),
            }
            if cfg.get("region") is not None:
                spec["region"] = cfg["region"]
            frame = _fresh_frame(ctx)
            hit = self._recognize(ctx, spec, frame)
            if hit.ok and hit.center is not None:
                x, y = hit.center
                self._log(ctx, "action",
                          "[兜底] 目标没出现，尝试关弹窗 → 点到 %s (%d,%d)", template, x, y)
                try:
                    ctx.click(x, y)
                except Exception as e:  # noqa: BLE001
                    self._log(ctx, "warn", "[兜底] 点 %s 失败: %s", template, e)
                    return "click_failed"
                try:
                    ctx.sleep(float(cfg.get("wait", self.flow.nudge.get("wait", 0.3)) or 0.3))
                except Exception:  # noqa: BLE001
                    pass
                _safe_invalidate(ctx)
                return "template"
        esc_max = int(cfg.get("esc_max", 2) or 0)
        esc_total = int(cfg.get("esc_total", 4) or 0)
        if esc_in_wait < esc_max and self._fallback_esc_used < esc_total:
            self._fallback_esc_used += 1
            n = self._fallback_esc_used
            self._log(ctx, "action", "[兜底] 目标没出现，按 ESC 试关闭 (第%d次)", n)
            try:
                from ..tasks.builtin import get_actions
                get_actions().press(ctx, "escape")
            except Exception as e:  # noqa: BLE001
                self._log(ctx, "warn", "[兜底] 按 ESC 失败: %s", e)
                return "esc_failed"
            try:
                ctx.sleep(float(cfg.get("wait", 0.3) or 0.3))
            except Exception:  # noqa: BLE001
                pass
            _safe_invalidate(ctx)
            return "esc"
        # ESC 次数用尽仍未关掉：点空白处再试（nudge 语义）
        xy = self._blank_xy(ctx, cfg)
        if xy is None:
            self._log(ctx, "warn", "[兜底] 拿不到当前画面，找不到安全空白点（不盲点）")
            return "blank_failed"
        x, y = xy
        self._log(ctx, "action", "[兜底] 目标没出现，尝试点空白处 (%d,%d)", x, y)
        try:
            ctx.click(x, y)
        except Exception as e:  # noqa: BLE001
            self._log(ctx, "warn", "[兜底] 点空白处失败: %s", e)
            return "blank_failed"
        try:
            ctx.sleep(float(cfg.get("wait", 0.3) or 0.3))
        except Exception:  # noqa: BLE001
            pass
        _safe_invalidate(ctx)
        return "blank"

    # ── 轮询识别 ──────────────────────────────────────────────────────────
    def _wait_recognize(self, ctx: Any, spec: Mapping[str, Any], timeout: float,
                        poll: float, *, step_id: str) -> Hit:
        timeout = max(0.0, float(timeout))
        poll = max(0.01, float(poll))
        start = time.time()
        deadline = start + timeout
        desc = describe(spec)
        fb_cfg = getattr(self.flow, "fallback", {}) or {}
        fb_enabled = bool(fb_cfg.get("enabled", False))
        fb_after = max(0.05, float(fb_cfg.get("after", 4.5) or 4.5))
        fb_max = max(0, int(fb_cfg.get("max_times", 0) or 0))
        fb_events = 0
        esc_in_wait = 0
        next_fb_at = start + fb_after
        first_logged = False
        last_log = 0.0
        while True:
            if ctx.should_stop():
                return Hit.miss("已取消")
            frame = _fresh_frame(ctx)
            # 1) 每轮先检查中断弹窗：命中 → 处理 → 重新抓帧继续等原目标（并重置超时）
            if self._check_interrupts(ctx, frame, step_id):
                deadline = time.time() + timeout
                next_fb_at = time.time() + fb_after
                ctx.sleep(min(poll, 0.2))
                continue
            # 2) 再判原识别目标
            hit = self._recognize(ctx, spec, frame)
            if hit.ok:
                return hit
            now = time.time()
            # 3) 目标一直没出现 → 兜底轮（popup_close 模板 → ESC → 点空白），关弹窗后重试原目标
            if fb_enabled and fb_events < fb_max and now >= next_fb_at:
                fb_events += 1
                what = self._fallback_try(ctx, fb_cfg, esc_in_wait)
                if what == "esc":
                    esc_in_wait += 1
                extend = max(fb_after, float(fb_cfg.get("timeout_add", 0) or 0))
                deadline = max(deadline, time.time() + extend)
                next_fb_at = time.time() + fb_after
                if what in ("esc_failed", "click_failed", "blank_failed"):
                    # 动作失败也继续等，但避免立刻死循环（next_fb_at 已推后）
                    pass
                continue
            if now >= deadline:
                self._save_fail_frame(ctx, step_id)
                return Hit.miss(hit.desc or desc)
            if (not first_logged) or (now - last_log >= MISS_LOG_INTERVAL):
                self._log(ctx, "warn", "[没找到] %s，等待重试（步骤 %s）", desc, step_id)
                first_logged = True
                last_log = now
            remaining = deadline - now
            ctx.sleep(min(poll, max(0.01, remaining)))

    # ── 动作 ──────────────────────────────────────────────────────────────
    def _do_action(self, ctx: Any, step: Any, hit: Hit) -> ActionOutcome:
        act = step.action if isinstance(step.action, Mapping) else {}
        typ = str(act.get("type") or "none").strip().lower()
        if typ in ("", "none"):
            return ActionOutcome(True, "")
        if typ in ("blank_click", "click_blank"):
            xy = self._blank_xy(ctx, act)
            if xy is None:
                self._log(ctx, "warn", "[没找到] 拿不到当前画面，找不到安全空白点（不盲点）")
                return ActionOutcome(False, "找不到安全空白点（没有画面）")
            x, y = xy
            self._log(ctx, "action", "[流] 点击空白处 (%d,%d)", x, y)
            try:
                ctx.click(x, y)
            except Exception as e:  # noqa: BLE001
                return ActionOutcome(False, f"点击空白处失败: {e}")
            try:
                ctx.sleep(float(act.get("wait", self.flow.nudge.get("wait", 0.3)) or 0.3))
            except Exception:  # noqa: BLE001
                pass
            _safe_invalidate(ctx)
            return ActionOutcome(True, f"点击空白处 ({x},{y})")
        if typ == "click_shape":
            w, h = 1920, 1080
            frame = None
            try:
                frame = _fresh_frame(ctx)
                img = getattr(frame, "image", None)
                if img is not None and len(getattr(img, "shape", ())) >= 2:
                    h, w = int(img.shape[0]), int(img.shape[1])
            except Exception:  # noqa: BLE001
                pass
            kind = str(act.get("kind") or "bright")
            hits = []
            try:
                from ..vision import shapes as _sh
                if kind in ("close_x", "close"):
                    hh = _sh.find_close_x(frame, region=act.get("region"))
                    hits = [hh] if hh is not None else []
                elif kind == "envelope":
                    reg = act.get("region") or (200, 75, 420, 80)
                    hh = _sh.find_envelope(frame, region=tuple(reg))
                    hits = [hh] if hh is not None else []
                else:
                    near = act.get("near")
                    hits = list(_sh.find_bright_targets(
                        frame, near=tuple(near) if near else None,
                        max_dist=float(act.get("max_dist", 120))) or [])
            except Exception:  # noqa: BLE001
                hits = []
            if not hits:
                self._log(ctx, "warn", "[没找到] 形状目标 %s（不盲点，等待重试/换手段）", kind)
                return ActionOutcome(False, f"形状目标 {kind} 未命中")
            best = hits[0]
            x, y = int(best.center[0]), int(best.center[1])
            self._log(ctx, "action", "[流] 形状定位 %s 命中 → 点 (%d,%d)、候选 %d 个", kind, x, y, len(hits))
            try:
                ctx.click(x, y)
            except Exception as e:  # noqa: BLE001
                return ActionOutcome(False, f"点击失败: {e}")
            try:
                ctx.sleep(0.4)
            except Exception:  # noqa: BLE001
                pass
            _safe_invalidate(ctx)
            return ActionOutcome(True, f"形状点击 {kind} ({x},{y})")
        if typ == "close_popup":
            return self._do_close_popup(ctx, act, step)
        if typ == "reward_popup_close":
            return self._do_reward_popup_close(ctx)
        if typ == "click_tab":
            return self._do_click_tab(ctx, step, act, hit)
        if typ == "click":
            return self._do_click(ctx, act, hit)
        if typ == "key":
            name = str(act.get("name") or act.get("action") or act.get("key") or "").strip()
            if not name:
                return ActionOutcome(False, "key 动作缺少 name")
            try:
                from ..tasks.builtin import get_actions
                get_actions().press(ctx, name)
            except Exception as e:  # noqa: BLE001
                return ActionOutcome(False, f"按键 {name} 失败: {e}")
            self._log(ctx, "action", "[流] 按键 %s", name)
            _safe_invalidate(ctx)
            return ActionOutcome(True, f"按键 {name}")
        if typ == "type_text":
            text = str(act.get("text", ""))
            try:
                ctx.input.type_text(text)
            except Exception as e:  # noqa: BLE001
                return ActionOutcome(False, f"输入文字失败: {e}")
            self._log(ctx, "action", "[流] 输入文字 %r", text)
            _safe_invalidate(ctx)
            return ActionOutcome(True, f"输入 {text}")
        if typ == "wait":
            seconds = float(act.get("seconds", 1.0) or 0.0)
            ctx.sleep(seconds)
            return ActionOutcome(True, f"等待 {seconds}s")
        if typ == "snapshot":
            name = str(act.get("name") or step.id)
            try:
                path = ctx.snapshot(name)
            except Exception as e:  # noqa: BLE001
                return ActionOutcome(False, f"截图失败: {e}")
            self._log(ctx, "info", "[流] 截图 %s → %s", name, path)
            return ActionOutcome(True, str(path))
        if typ == "call":
            return self._do_call(ctx, step, act)
        return ActionOutcome(False, f"未知动作类型: {typ}")

    def _popup_present(self, ctx: Any, spec: Any, frame: Any) -> bool:
        """弹窗识别规格当前是否命中；spec 为空/always 时按「一直在」处理。"""
        if not isinstance(spec, Mapping) or str(spec.get("type") or "").strip().lower() == "always":
            return True
        try:
            return self._recognize(ctx, spec, frame).ok
        except Exception:  # noqa: BLE001
            return False

    def _locate_close_x(self, ctx: Any, act: Mapping[str, Any], frame: Any):
        """在给定帧上找弹窗关闭 X：模板 popup_close → 形状 find_close_x → OCR X。"""
        x: Optional[int] = None
        y: Optional[int] = None
        target = ""
        template = str(act.get("template") or "popup_close")
        spec: dict[str, Any] = {
            "type": "template", "name": template,
            "threshold": float(act.get("threshold", 0.82)),
        }
        if act.get("region") is not None:
            spec["region"] = act["region"]
        hit = self._recognize(ctx, spec, frame)
        if hit.ok and hit.center is not None:
            x, y = hit.center
            target = f"模板 {template} ({x},{y})"
        if x is None:
            try:
                from ..vision.shapes import find_close_x
                hx = find_close_x(frame, region=act.get("shape_region"))
            except Exception:  # noqa: BLE001
                hx = None
            if hx is not None:
                x, y = int(hx.center[0]), int(hx.center[1])
                target = f"形状 find_close_x ({x},{y}) conf={hx.confidence:.2f}"
        if x is None:
            xspec: dict[str, Any] = {
                "type": "ocr_text",
                "keywords": list(act.get("ocr_x", ["X", "×", "✕", "╳"])),
                "min_conf": float(act.get("ocr_x_min_conf", 0.35)),
            }
            if act.get("ocr_x_region") is not None:
                xspec["region"] = act["ocr_x_region"]
            hit = self._recognize(ctx, xspec, frame)
            if hit.ok and hit.center is not None:
                x, y = hit.center
                target = f"OCR「{hit.text or 'X'}」({x},{y})"
        return x, y, target

    def _do_close_popup(self, ctx: Any, act: Mapping[str, Any],
                        step: Any = None) -> ActionOutcome:
        """关弹窗（收获物品等）：弹窗出现后等固定 1.0–1.5s 再点 X；点后按 OCR 锚点连续确认。

        弹窗刚出现/开启动画期间就点 X 会让游戏崩（Player.log：PageHomeReapRewards.OnCloseBtn
        KeyNotFoundException: key '0'）——所以点击前先确认弹窗 OCR 已连续出现 ≥min_age（默认
        1.2s，按 poll 计数，不要求整帧像素不再变化：家园场景/弹窗粒子一直动，整帧差永远超阈）。
        点后不要求整帧静止：用 OCR 连续 confirm_need 次（默认 2，且保持 ≥after_hold 约 1s）
        看不到弹窗文字且看到上一页锚点（step.expect）才返回；弹窗消失又出现 → 重新等稳定再点
        （最多 max_closes 次）。关闭入口仍是 模板 popup_close → 形状 find_close_x → OCR X，
        都不命中不点（不盲点）。
        """
        popup_spec = act.get("recognize")
        if popup_spec is None and step is not None:
            popup_spec = getattr(step, "recognize", None)
        expect_spec = act.get("expect")
        if expect_spec is None and step is not None:
            expect_spec = getattr(step, "expect", None)
        has_popup_spec = (isinstance(popup_spec, Mapping)
                          and str(popup_spec.get("type") or "").strip().lower() != "always")
        poll = max(0.05, float(act.get("poll", 0.4) or 0.4))
        min_age = max(0.0, float(act.get("min_age", 1.2)))
        after_hold = max(0.0, float(act.get("after_hold", 1.0)))
        confirm_need = max(1, int(act.get("confirm_need", 2) or 2))
        wait_timeout = max(poll, float(act.get("wait_timeout", 12.0)))
        confirm_timeout = max(poll, float(act.get("confirm_timeout", 10.0)))
        max_closes = max(1, int(act.get("max_closes", 2) or 2))
        pre_need = max(1, int(math.ceil(min_age / poll)) + 1)
        hold_need = max(confirm_need, int(math.ceil(after_hold / poll)))
        pre_max = max(pre_need, int(math.ceil(wait_timeout / poll)))
        conf_max = max(hold_need, int(math.ceil(confirm_timeout / poll)))
        template_name = str(act.get("template") or "popup_close")
        last_reason = ""

        def _present(frame: Any, post_click: bool = False) -> bool:
            if not has_popup_spec:
                return not post_click        # spec 为空/always：点后不再当弹窗存在
            return self._popup_present(ctx, popup_spec, frame)

        for attempt in range(1, max_closes + 1):
            # ── 1) 等弹窗 OCR 连续出现 ≥min_age（不看整帧像素差：场景/粒子一直在动）──
            self._log(ctx, "info",
                      "[流] 关闭弹窗：弹窗出现后先等 %.1fs 再点 X（按 OCR 连续出现计数，不要求整帧静止）",
                      min_age)
            seen = 0
            ready = False
            for _ in range(pre_max):
                if ctx.should_stop():
                    return ActionOutcome(False, "已取消")
                frame = _fresh_frame(ctx)
                if not _present(frame):
                    if seen > 0:
                        self._log(ctx, "info", "[流] 弹窗消失 → 重新等它出现（第%d次）", attempt)
                    seen = 0
                    ctx.sleep(poll)
                    continue
                seen += 1
                if seen >= pre_need:
                    ready = True
                    break
                ctx.sleep(poll)
            if not ready:
                self._log(ctx, "warn",
                          "[未确认] 弹窗没连续出现 %.1fs（%.0fs 内没满足），不点 X（避免动画中关闭崩溃）",
                          min_age, wait_timeout)
                return ActionOutcome(False, "弹窗未稳定出现，不点关闭 X")
            # ── 2) 找 X 并点击 ──────────────────────────────────────────
            frame = _fresh_frame(ctx)
            x, y, target = self._locate_close_x(ctx, act, frame)
            if x is None or y is None:
                self._log(ctx, "warn",
                          "[没找到] 弹窗关闭入口（模板 %s / 形状 close_x / OCR X 都没命中），不盲点",
                          template_name)
                return ActionOutcome(False, "没找到弹窗关闭入口（模板/形状/OCR 都没确认到）")
            self._log(ctx, "action", "[流] 关闭弹窗：%s（弹窗已出现≥%.1fs）", target, min_age)
            try:
                ctx.click(int(x), int(y))
            except Exception as e:  # noqa: BLE001
                return ActionOutcome(False, f"点击弹窗关闭入口失败: {e}")
            # ── 3) 点后按 OCR 连续确认：看不到弹窗文字 + 看到上一页锚点（不要求整帧静止）──
            ok_count = 0
            confirmed = False
            reopened = False
            for _ in range(conf_max):
                if ctx.should_stop():
                    return ActionOutcome(False, "已取消")
                ctx.sleep(poll)
                frame = _fresh_frame(ctx)
                if _present(frame, post_click=True):
                    reopened = True
                    break
                expect_ok = True
                if expect_spec is not None:
                    try:
                        expect_ok = self._recognize(ctx, expect_spec, frame).ok
                    except Exception:  # noqa: BLE001
                        expect_ok = False
                if expect_ok:
                    ok_count += 1
                    if ok_count >= hold_need:
                        confirmed = True
                        break
                else:
                    ok_count = 0
            if confirmed:
                self._log(ctx, "info",
                          "[确认] 点 X 后连续 %d 次 OCR 确认弹窗消失并看到上一页锚点（保持≥%.1fs；"
                          "未要求整帧静止）", ok_count, after_hold)
                _safe_invalidate(ctx)
                return ActionOutcome(True, f"关闭弹窗（{target}）")
            if reopened:
                last_reason = "点 X 后弹窗还在/又出现"
                self._log(ctx, "warn",
                          "[未确认] 点 X 后弹窗还在/又出现 → 重新等它出现再关（第%d/%d次）",
                          attempt, max_closes)
                _safe_invalidate(ctx)
                continue
            last_reason = "点 X 后没确认到弹窗消失并回到上一页"
            self._log(ctx, "warn", "[未确认] %s（第%d/%d次）", last_reason, attempt, max_closes)
            _safe_invalidate(ctx)
            if not _present(_fresh_frame(ctx), post_click=True):
                break       # 弹窗已关但 expect 没确认到：再点 X 无用，交给步骤重试/失败
        return ActionOutcome(False, last_reason or "弹窗没关掉")

    @staticmethod
    def _ocr_box(items, keywords):
        for it in items or []:
            txt = str(getattr(it, "text", "") or "")
            if not any(k in txt for k in keywords):
                continue
            box = getattr(it, "box", None)
            if box is not None and len(box) >= 4:
                return (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
        return None

    @staticmethod
    def _has_reward_popup(items) -> bool:
        for it in items or []:
            txt = str(getattr(it, "text", "") or "")
            if ("点击下方空白处关闭" in txt or "恭喜获得" in txt or "族得" in txt
                    or txt.strip() == "获得"):
                return True
        return False

    def _do_reward_popup_close(self, ctx: Any) -> ActionOutcome:
        """关「获得」奖励弹窗（中断用）：提示文字 → 关闭 X → 都没有才确认后按 1 次 ESC 并抓新帧确认。

        优先不按 ESC（活跃页上 ESC 会把活跃页一起关掉）；ESC 只在没有提示文字/关闭 X 时，
        且按前先抓新帧确认当前画面确实是弹窗；按后 invalidate + 抓新帧确认弹窗消失，不连按
        （同一帧连按两次 ESC 会把活跃页一起关掉）。
        """
        def _scan():
            _safe_invalidate(ctx)
            try:
                return list(ctx.read_text((0, 0, 1920, 1080), min_conf=0.35) or [])
            except Exception:  # noqa: BLE001
                return []

        items = _scan()
        if not self._has_reward_popup(items):
            return ActionOutcome(True, "当前画面不是奖励弹窗（无需处理）")
        # ① 点「点击下方空白处关闭」提示文字
        hint = self._ocr_box(items, ("点击下方空白处关闭",))
        if hint is not None:
            cx, cy = hint[0] + hint[2] // 2, hint[1] + hint[3] // 2
            self._log(ctx, "action", "奖励弹窗：点提示文字「点击下方空白处关闭」(%d,%d) 关闭（不按 ESC）",
                      cx, cy)
            try:
                ctx.click(cx, cy)
            except Exception as e:  # noqa: BLE001
                return ActionOutcome(False, f"点奖励弹窗提示文字失败: {e}")
            ctx.sleep(0.6)
            after = _scan()
            if not self._has_reward_popup(after):
                self._log(ctx, "info", "[确认] 奖励弹窗已关闭（点提示文字，新帧确认弹窗消失）")
                return ActionOutcome(True, "奖励弹窗已关闭（点提示文字）")
            self._log(ctx, "warn", "[未确认] 点提示文字后奖励弹窗仍在 → 本轮不连点，下一轮重新抓帧确认")
            return ActionOutcome(False, "点提示文字后奖励弹窗仍在")
        # ② 弹窗关闭 X（模板 popup_close → 形状 find_close_x → OCR X）
        try:
            frame = _fresh_frame(ctx)
            x, y, target = self._locate_close_x(ctx, {"template": "popup_close"}, frame)
        except Exception:  # noqa: BLE001
            x = y = None
            target = ""
        if x is not None and y is not None:
            self._log(ctx, "action", "奖励弹窗：点关闭 X %s (%d,%d)（不按 ESC）", target, int(x), int(y))
            try:
                ctx.click(int(x), int(y))
            except Exception as e:  # noqa: BLE001
                return ActionOutcome(False, f"点奖励弹窗关闭 X 失败: {e}")
            ctx.sleep(0.6)
            after = _scan()
            if not self._has_reward_popup(after):
                self._log(ctx, "info", "[确认] 奖励弹窗已关闭（点关闭 X，新帧确认弹窗消失）")
                return ActionOutcome(True, "奖励弹窗已关闭（点关闭 X）")
            self._log(ctx, "warn", "[未确认] 点关闭 X 后奖励弹窗仍在 → 本轮不连点，下一轮重新抓帧确认")
            return ActionOutcome(False, "点关闭 X 后奖励弹窗仍在")
        # ③ 没有提示文字 / X：确认当前画面确实是弹窗后，按 1 次 ESC，再抓新帧确认
        confirm_items = _scan()
        if not self._has_reward_popup(confirm_items):
            self._log(ctx, "info", "奖励弹窗：再抓一帧已看不到弹窗文字 → 不按 ESC")
            return ActionOutcome(True, "奖励弹窗已消失（无需 ESC）")
        self._log(ctx, "action", "奖励弹窗：无提示文字/关闭 X，确认当前画面是弹窗后按 1 次 ESC")
        try:
            from ..tasks.builtin import get_actions
            get_actions().press(ctx, "escape")
        except Exception as e:  # noqa: BLE001
            return ActionOutcome(False, f"按 ESC 关奖励弹窗失败: {e}")
        _safe_invalidate(ctx)
        ctx.sleep(0.7)
        after = _scan()
        if not self._has_reward_popup(after):
            self._log(ctx, "info", "[确认] 奖励弹窗已关闭（ESC 后抓新帧确认弹窗消失，只按 1 次）")
            return ActionOutcome(True, "奖励弹窗已关闭（ESC）")
        self._log(ctx, "warn", "[未确认] 按 1 次 ESC 后奖励弹窗仍在 → 本轮不再按（不连按），下一轮重新抓帧确认")
        return ActionOutcome(False, "按 1 次 ESC 后奖励弹窗仍在（本轮不连按）")

    def _do_click_tab(self, ctx: Any, step: Any, act: Mapping[str, Any],
                      hit: Hit) -> ActionOutcome:
        """点带文字的图标 tab：OCR 文字框 → 图标中心（不点文字）；点后再抓帧看目标还在不在。

        - 图标位置由 `shapes.find_tab_icon` 在文字框上方/旁边定位（形状/颜色）；
          识别结果若是模板/形状（整个 tab 块），取其下沿当文字带再找图标；都没找到不点文字。
        - 点后短窗口（≤verify_timeout 默认 2s，每 0.4s 抓新帧）重新识别目标：目标（tab 文字/
          模板）消失 = 切页成功；还在 = 重新识别文字框+图标再点，最多 max_clicks（默认 3）次；
          不用整帧像素差。
        """
        max_clicks = max(1, int(act.get("max_clicks", 3) or 3))
        verify_timeout = min(2.0, max(0.2, float(act.get("verify_timeout", 2.0))))
        poll = max(0.05, float(act.get("verify_poll", 0.4)))
        grabs = max(1, int(round(verify_timeout / poll)))
        button = str(act.get("button") or "left")
        rec_spec = act.get("recognize") or (step.recognize if step is not None else None)
        cur_hit = hit
        last_err = ""
        for click_no in range(1, max_clicks + 1):
            if ctx.should_stop():
                return ActionOutcome(False, "已取消")
            frame = _fresh_frame(ctx)
            if click_no > 1 and rec_spec is not None:
                cur_hit = self._recognize(ctx, rec_spec, frame)
            box = getattr(cur_hit, "box", None) if cur_hit is not None else None
            kind = str(getattr(cur_hit, "kind", "") or "") if cur_hit is not None else ""
            point: Optional[tuple[int, int]] = None
            if box is not None:
                text_box = tuple(int(v) for v in box)
                if kind != "ocr_text":
                    # 模板/形状命中的是整个 tab 块（图标+文字）：取块的下沿当文字带
                    bx, by, bw, bh = text_box
                    text_box = (bx, by + int(bh * 0.72), bw, max(1, int(bh * 0.28)))
                try:
                    from ..vision.shapes import find_tab_icon
                    icon = find_tab_icon(frame, text_box)
                except Exception:  # noqa: BLE001
                    icon = None
                if icon is not None:
                    point = (int(icon.center[0]), int(icon.center[1]))
                    self._log(ctx, "info",
                              "[流] tab 图标定位：文字框 %s 上方/旁边图标 %s conf=%.2f（不点文字中心）",
                              tuple(text_box), point, icon.confidence)
            if point is None and kind != "ocr_text" and cur_hit is not None \
                    and cur_hit.center is not None:
                point = (int(cur_hit.center[0]), int(cur_hit.center[1]))
            if point is None:
                last_err = "没找到 tab 图标（文字框上方/旁边没有图标），不点文字"
                self._log(ctx, "warn", "[没找到] %s（第%d/%d次）", last_err, click_no, max_clicks)
                continue
            x, y = point
            self._log(ctx, "action", "[流] 点击 tab 图标 (%d,%d)（第%d/%d次，不点文字中心）",
                      x, y, click_no, max_clicks)
            try:
                ctx.click(x, y, button=button)
            except TypeError:
                try:
                    ctx.click(x, y)
                except Exception as e:  # noqa: BLE001
                    return ActionOutcome(False, f"点击 tab 图标失败: {e}")
            except Exception as e:  # noqa: BLE001
                return ActionOutcome(False, f"点击 tab 图标失败: {e}")
            # 点后再抓帧：目标（tab 文字/模板）消失 = 切页成功；还在 = 重识别再点
            still = True
            for _ in range(grabs):
                try:
                    ctx.sleep(poll)
                except Exception:  # noqa: BLE001
                    pass
                _safe_invalidate(ctx)
                post = _fresh_frame(ctx)
                if rec_spec is None:
                    still = False
                    break
                try:
                    still = self._recognize(ctx, rec_spec, post).ok
                except Exception:  # noqa: BLE001
                    still = False
                if not still:
                    break
            if not still:
                self._log(ctx, "info",
                          "[确认] 点 tab 图标 (%d,%d) → 目标已消失（切页成功，不靠整帧像素差）", x, y)
                _safe_invalidate(ctx)
                return ActionOutcome(True, f"点击 tab 图标 ({x},{y})，目标已消失")
            last_err = f"点 tab 图标 ({x},{y}) 后 {verify_timeout:.1f}s 内目标还在"
            self._log(ctx, "warn", "[未确认] %s，重新识别图标再点（第%d/%d次）",
                      last_err, click_no, max_clicks)
        return ActionOutcome(False, f"tab 图标点了 {max_clicks} 次目标仍在：{last_err}")

    def _do_click(self, ctx: Any, act: Mapping[str, Any], hit: Hit) -> ActionOutcome:
        center: Optional[tuple[int, int]] = None
        target_desc = ""
        # 1) 显式模板目标
        if act.get("template"):
            spec: dict[str, Any] = {
                "type": "template",
                "name": act["template"],
                "threshold": act.get("threshold", 0.82),
            }
            for key in ("region", "scales"):
                if act.get(key) is not None:
                    spec[key] = act[key]
            frame = _fresh_frame(ctx)
            th = self._recognize(ctx, spec, frame)
            if not th.ok:
                return ActionOutcome(False, f"没找到点击目标 {describe(spec)}")
            center, target_desc = th.center, th.desc
        # 2) 显式 OCR 目标
        elif act.get("ocr") is not None or act.get("keywords") is not None or act.get("text"):
            spec = {"type": "ocr_text"}
            o = act.get("ocr")
            if isinstance(o, Mapping):
                spec.update(dict(o))
            elif isinstance(o, str):
                spec["keywords"] = [o]
            elif isinstance(o, (list, tuple)):
                spec["keywords"] = list(o)
            if act.get("keywords") is not None and spec.get("keywords") is None:
                spec["keywords"] = act["keywords"]
            if act.get("text"):
                spec["keywords"] = [act["text"]]
            for key in ("region", "min_conf", "regex", "exclude"):
                if act.get(key) is not None and spec.get(key) is None:
                    spec[key] = act[key]
            frame = _fresh_frame(ctx)
            th = self._recognize(ctx, spec, frame)
            if not th.ok:
                return ActionOutcome(False, f"没找到点击目标 {describe(spec)}")
            center, target_desc = th.center, th.desc
        # 3) 用 recognize 命中的元素中心（列表结果可按 index/filter 选）
        else:
            if not hit.ok or hit.center is None:
                return ActionOutcome(False, f"识别结果没有可点击的坐标（{hit.desc}）")
            chosen = self._pick_action_item(hit, act)
            if chosen is None:
                return ActionOutcome(False, f"列表结果里没有 index/filter 选中的目标（共 {len(hit.items)} 个）")
            center, target_desc = chosen.center, chosen.desc
        if center is None:
            return ActionOutcome(False, f"点击目标没有坐标（{target_desc}）")
        button = str(act.get("button") or "left")
        x, y = int(center[0]), int(center[1])
        self._log(ctx, "action", "[流] 点击 %s (%d,%d)", target_desc, x, y)
        try:
            ctx.click(x, y, button=button)
        except TypeError:
            try:
                ctx.click(x, y)
            except Exception as e:  # noqa: BLE001
                return ActionOutcome(False, f"点击失败: {e}")
        except Exception as e:  # noqa: BLE001
            return ActionOutcome(False, f"点击失败: {e}")
        _safe_invalidate(ctx)
        return ActionOutcome(True, f"点击 {target_desc} ({x},{y})")

    def _do_call(self, ctx: Any, step: Any, act: Mapping[str, Any]) -> ActionOutcome:
        name = str(act.get("name") or act.get("callback") or "").strip()
        fn = self.callbacks.get(name)
        if fn is None:
            return ActionOutcome(False, f"回调不存在: {name}")
        self._log(ctx, "info", "[流] 调用 %s（步骤 %s）", name, step.id)
        try:
            res = fn(ctx, step)
        except Exception as e:  # noqa: BLE001
            self._log(ctx, "warn", "[流] 回调 %s 异常: %s", name, e)
            return ActionOutcome(False, f"回调 {name} 异常: {e}")
        if isinstance(res, TaskResult):
            ok = res.verb is Verb.DONE
            msg = res.message or res.verb.value
            return ActionOutcome(ok, msg, value=(res.message if ok else None))
        if isinstance(res, Mapping):
            ok = bool(res.get("ok", True))
            msg = str(res.get("message", ""))
            if ok and res.get("skip"):
                # 回调判定「本步无需执行」（如收获箱全是 0/100）→ 记 [跳过] 并跳到 skip_to
                return ActionOutcome(True, msg, value=res.get("value"), skip=True)
            return ActionOutcome(ok, msg, value=res.get("value"))
        if res is None:
            return ActionOutcome(False, f"回调 {name} 未返回结果（不默认成功）")
        ok = bool(res)
        return ActionOutcome(ok, "" if ok else f"回调 {name} 返回 False")
        # 注：成功时调用方会记录 [流] 完成；失败由 _run_step 记录 [未确认]

    # ── 单步执行 ──────────────────────────────────────────────────────────
    def _step_timeout(self, step: Any) -> float:
        return float(step.timeout) if step.timeout is not None else self.default_timeout

    def _step_poll(self, step: Any) -> float:
        return float(step.poll_interval) if step.poll_interval is not None else self.default_poll

    def _step_attempts(self, step: Any) -> int:
        r = int(step.retry) if getattr(step, "retry", 0) else self.default_retry
        return 1 + max(0, r)

    def _emit_recognition(self, ctx: Any, step_id: str, phase: str, hit: Hit) -> None:
        """可选识别可视化钩子：把命中结果（框/文字/分数/中心）交给 Overlay 绘制。"""
        cb = getattr(ctx, "on_recognition", None) or getattr(ctx, "recognition_sink", None)
        if not callable(cb) or not getattr(hit, "ok", False):
            return
        try:
            cb({"flow": getattr(self.flow, "name", ""), "step": step_id, "phase": phase,
                "kind": getattr(hit, "kind", ""), "desc": getattr(hit, "desc", ""),
                "box": getattr(hit, "box", None), "center": getattr(hit, "center", None),
                "text": getattr(hit, "text", ""), "score": getattr(hit, "score", None)})
        except Exception:  # noqa: BLE001
            pass

    def _get_ai(self, ctx: Any) -> Any:
        if self._ai_loaded:
            return self._ai_obj
        self._ai_loaded = True
        self._ai_obj = self.ai_assist
        if self._ai_obj is None:
            try:
                from ..vision.ai_assist import get_assist
                self._ai_obj = get_assist(getattr(ctx, "config", None))
            except Exception:  # noqa: BLE001
                self._ai_obj = None
        return self._ai_obj

    def _try_ai_fallback(self, ctx: Any, step: Any, stage: str) -> Optional[dict[str, Any]]:
        """现有识别/动作/expect 重试用尽后，若 ai.enabled：截图问 AI → 点 → 新帧确认。"""
        ai = self._get_ai(ctx)
        if ai is None or not bool(getattr(ai, "available", False)):
            return None
        if getattr(ctx, "_ai_fallback_active", False):
            return None
        try:
            ctx._ai_fallback_active = True
        except Exception:  # noqa: BLE001
            pass
        try:
            before = _fresh_frame(ctx)
            if before is None:
                before = ctx.grab_or_none() if hasattr(ctx, "grab_or_none") else None
            goal = describe(step.recognize) if stage == "recognize" else (
                describe(step.expect) if step.expect is not None else describe(step.recognize))
            res = ai.assist(before, step=str(step.id), goal=goal,
                            allowed_actions=("click", "key", "wait", "none"))
            if not isinstance(res, Mapping):
                self._log(ctx, "warn", "[AI兜底] 步骤 %s（%s）AI 无结果：%s → 照旧 defer",
                          step.id, stage, getattr(ai, "last_error", "") or "无返回")
                self._save_fail_frame(ctx, f"{step.id}-ai")
                return None
            if str(res.get("action")) != "click":
                self._log(ctx, "info", "[AI兜底] 步骤 %s（%s）AI 建议 %s（conf=%.2f，%s）→ 不执行",
                          step.id, stage, res.get("action"), float(res.get("confidence", 0.0) or 0.0),
                          res.get("reason", ""))
                self._save_fail_frame(ctx, f"{step.id}-ai")
                return None
            x, y = int(res["x"]), int(res["y"])
            # 坐标范围校验（1920x1080，或当前帧实际尺寸）
            max_w, max_h = 1920, 1080
            img = getattr(before, "image", None)
            if img is not None and len(getattr(img, "shape", ())) >= 2:
                max_h, max_w = int(img.shape[0]), int(img.shape[1])
            if x < 0 or y < 0 or x >= max_w or y >= max_h:
                self._log(ctx, "warn", "[AI兜底] 步骤 %s：AI 返回坐标 (%d,%d) 越界 → 照旧 defer",
                          step.id, x, y)
                self._save_fail_frame(ctx, f"{step.id}-ai")
                return None
            self._log(ctx, "action",
                      "[AI兜底] 步骤 %s（%s）：AI 建议点击 (%d,%d) conf=%.2f reason=%s",
                      step.id, stage, x, y, float(res.get("confidence", 0.0) or 0.0),
                      res.get("reason", ""))
            try:
                ctx.click(x, y)
            except TypeError:
                ctx.click(x, y)
            try:
                ctx.sleep(0.4)
            except Exception:  # noqa: BLE001
                pass
            _safe_invalidate(ctx)
            try:
                after = _fresh_frame(ctx)
            except Exception:  # noqa: BLE001
                after = None
            confirmed = False
            detail = ""
            if step.expect is not None:
                try:
                    exp_to = min(max(1.0, float(self._step_timeout(step))), 5.0)
                    exp = self._wait_recognize(ctx, step.expect, exp_to,
                                               self._step_poll(step), step_id=step.id)
                    if exp.ok:
                        confirmed = True
                        detail = f"expect: {exp.desc}"
                except Exception:  # noqa: BLE001
                    pass
            if not confirmed:
                try:
                    b_img = getattr(before, "image", None)
                    a_img = getattr(after, "image", None) if after is not None else None
                    if b_img is not None and a_img is not None and getattr(b_img, "shape", None) == getattr(a_img, "shape", None):
                        import numpy as np
                        diff = float(np.abs(np.asarray(a_img, dtype=np.int16)
                                            - np.asarray(b_img, dtype=np.int16)).mean())
                        if diff >= 0.8:
                            confirmed = True
                            detail = f"新帧画面变化 diff={diff:.2f}"
                except Exception:  # noqa: BLE001
                    pass
            if not confirmed:
                try:
                    rhit = self._recognize(ctx, step.recognize, after)
                    if rhit.ok:
                        confirmed = True
                        detail = f"目标出现: {rhit.desc}"
                except Exception:  # noqa: BLE001
                    pass
            if not confirmed:
                self._log(ctx, "warn",
                          "[AI兜底] 步骤 %s：AI 点击 (%d,%d) 后新帧未确认变化 → 照旧 defer",
                          step.id, x, y)
                self._save_fail_frame(ctx, f"{step.id}-ai")
                return None
            self._log(ctx, "info", "[AI兜底] 步骤 %s 由 AI 定位点击 (%d,%d) 成功（%s）",
                      step.id, x, y, detail)
            return {"action": "click", "x": x, "y": y,
                    "confidence": res.get("confidence", 0.0), "detail": detail}
        except Exception as e:  # noqa: BLE001
            self._log(ctx, "warn", "[AI兜底] 步骤 %s 异常：%s → 照旧 defer", step.id, e)
            try:
                self._save_fail_frame(ctx, f"{step.id}-ai")
            except Exception:  # noqa: BLE001
                pass
            return None
        finally:
            try:
                ctx._ai_fallback_active = False
            except Exception:  # noqa: BLE001
                pass

    def _save_fail_frame(self, ctx: Any, step_id: str) -> None:
        """失败/没命中时把 fresh frame 存进 logs/frames（名字带流程名与步骤），便于重裁模板。"""
        try:
            _fresh_frame(ctx)
        except Exception:  # noqa: BLE001
            pass
        fn = getattr(ctx, "snapshot", None)
        if not callable(fn):
            return
        try:
            path = fn(f"flow-fail-{self.flow.name}-{step_id}")
            if path:
                self._log(ctx, "warn", "[截图] 失败画面已保存: %s", path)
        except Exception:  # noqa: BLE001
            pass

    def _nudge_enabled(self) -> bool:
        n = getattr(self.flow, "nudge", {}) or {}
        return bool(n.get("enabled", False)) and int(n.get("max_times", 0) or 0) > 0

    def _nudge(self, ctx: Any) -> bool:
        """expect 超时前轻推：点空白处一次，日志 [轻推] 页面没跳转，点空白处再试。"""
        n = getattr(self.flow, "nudge", {}) or {}
        limit = int(n.get("max_times", 0) or 0)
        if not self._nudge_enabled() or self._nudges_used >= limit:
            return False
        xy = self._blank_xy(ctx, n)
        if xy is None:
            self._log(ctx, "warn", "[轻推] 找不到安全空白点（没有画面），不盲点")
            return False
        x, y = xy
        self._nudges_used += 1
        self._log(ctx, "warn", "[轻推] 页面没跳转，点空白处再试 (%d,%d)（第%d/%d次）",
                  x, y, self._nudges_used, limit)
        try:
            ctx.click(x, y)
        except Exception as e:  # noqa: BLE001
            self._log(ctx, "warn", "[轻推] 点空白失败: %s", e)
            return False
        try:
            ctx.sleep(float(n.get("wait", 0.4) or 0.4))
        except Exception:  # noqa: BLE001
            pass
        _safe_invalidate(ctx)
        return True

    def _run_step(self, ctx: Any, step: Any) -> StepOutcome:
        timeout = self._step_timeout(step)
        poll = self._step_poll(step)
        attempts = self._step_attempts(step)
        last_err = ""
        for attempt in range(1, attempts + 1):
            if ctx.should_stop():
                return StepOutcome(False, "已取消", cancelled=True)
            rec_spec = step.recognize
            hit = self._wait_recognize(ctx, rec_spec, timeout, poll, step_id=step.id)
            if not hit.ok:
                if hit.desc == "已取消":
                    return StepOutcome(False, "已取消", cancelled=True)
                desc = describe(rec_spec)
                last_err = f"没等到 {desc}"
                self._log(ctx, "warn", "[未确认] 步骤 %s 没等到%s（超时 %.1fs）",
                          step.id, desc, timeout)
                if attempt < attempts:
                    self._log(ctx, "warn", "[未确认] 步骤 %s 未就绪，重试 %d/%d",
                              step.id, attempt, attempts - 1)
                    ctx.sleep(poll)
                    continue
                ai_res = self._try_ai_fallback(ctx, step, "recognize")
                if ai_res is not None:
                    return StepOutcome(True, f"AI兜底点击 ({ai_res['x']},{ai_res['y']})",
                                       value="AI兜底")
                return StepOutcome(False, last_err)
            self._log(ctx, "info", "[流] 命中 %s: %s", step.id, hit.desc)
            self._emit_recognition(ctx, step.id, "recognize", hit)
            self._pre_frame = None
            if step.expect is not None and _spec_has_type(step.expect, "frame_diff"):
                try:
                    self._pre_frame = _fresh_frame(ctx)
                except Exception:  # noqa: BLE001
                    self._pre_frame = None
            act_out = self._do_action(ctx, step, hit)
            if not act_out.ok:
                last_err = act_out.message or "动作失败"
                self._log(ctx, "warn", "[未确认] 步骤 %s 动作失败：%s", step.id, last_err)
                if attempt < attempts:
                    self._log(ctx, "warn", "[未确认] 步骤 %s 动作未成功，重试 %d/%d",
                              step.id, attempt, attempts - 1)
                    ctx.sleep(poll)
                    continue
                ai_res = self._try_ai_fallback(ctx, step, "action")
                if ai_res is not None:
                    return StepOutcome(True, f"AI兜底点击 ({ai_res['x']},{ai_res['y']})",
                                       value="AI兜底")
                self._save_fail_frame(ctx, step.id)
                return StepOutcome(False, f"动作失败: {last_err}")
            if getattr(act_out, "skip", False):
                return StepOutcome(True, act_out.message or "跳过", value=act_out.value, skip=True)
            if step.expect is not None:
                exp = self._wait_recognize(ctx, step.expect, timeout, poll, step_id=step.id)
                if not exp.ok and exp.desc != "已取消" and self._nudge_enabled() \
                        and self._nudges_used < int((self.flow.nudge or {}).get("max_times", 0) or 0):
                    # 页面没跳转：先轻点空白处（nudge）再重新等 expect
                    if self._nudge(ctx):
                        exp = self._wait_recognize(ctx, step.expect, timeout, poll,
                                                   step_id=step.id)
                if not exp.ok:
                    if exp.desc == "已取消":
                        return StepOutcome(False, "已取消", cancelled=True,
                                           value=act_out.value)
                    desc = describe(step.expect)
                    last_err = f"点{step.id}后没确认到 {desc}"
                    self._log(ctx, "warn", "[未确认] 点%s后没出现%s，重试%d",
                              step.id, desc, attempt)
                    if attempt < attempts:
                        ctx.sleep(poll)
                        continue
                    ai_res = self._try_ai_fallback(ctx, step, "expect")
                    if ai_res is not None:
                        return StepOutcome(True, f"AI兜底点击 ({ai_res['x']},{ai_res['y']})",
                                           value=act_out.value or "AI兜底")
                    self._save_fail_frame(ctx, step.id)
                    return StepOutcome(False, last_err, value=act_out.value)
                self._log(ctx, "info", "[确认] 点%s → 看到%s", step.id, exp.desc)
                self._emit_recognition(ctx, step.id, "expect", exp)
            else:
                self._log(ctx, "info", "[流] 步骤 %s 完成：%s", step.id,
                          act_out.message or hit.desc)
            return StepOutcome(True, act_out.message or hit.desc, value=act_out.value)
        return StepOutcome(False, last_err or "失败")

    # ── 流程执行 ──────────────────────────────────────────────────────────
    def run(self, ctx: Any) -> TaskResult:
        flow = self.flow
        self._interrupt_counts = {}
        self._nudges_used = 0
        self._fallback_esc_used = 0
        self._ocr_frame_ref = None
        self._ocr_cache = {}
        self._pre_frame = None
        steps: Sequence[Any] = list(flow.steps)
        by_id = {s.id: s for s in steps}
        order = {s.id: i for i, s in enumerate(steps)}
        stats: dict[str, Any] = {}
        for s in steps:
            if s.stats_key:
                stats.setdefault(s.stats_key, "×")
        idx: Optional[int] = 0
        executed: list[dict[str, Any]] = []
        timings: list[tuple[str, float]] = []
        steps_run = 0
        max_steps = max(50, len(steps) * 20)
        while idx is not None and steps_run < max_steps:
            if ctx.should_stop():
                msg = f"{flow.fail_prefix}{'被中断'}"
                self._log(ctx, "warn", "[流] 中断：%s", msg)
                return TaskResult.defer(60, msg, reason="cancelled", **stats)
            step = steps[idx]
            steps_run += 1
            # 条件跳过：命中 skip_if（如收获箱空空如也）→ 不点击/不等待，直接跳到 skip_to
            if getattr(step, "skip_if", None):
                try:
                    sframe = _fresh_frame(ctx)
                    shit = self._recognize(ctx, step.skip_if, sframe)
                except Exception:  # noqa: BLE001
                    shit = Hit.miss("skip_if 识别异常")
                if shit.ok:
                    self._log(ctx, "info", "[跳过] 步骤 %s：%s → 跳到 %s",
                              step.id, shit.desc, step.skip_to or "下一步")
                    if step.stats_key:
                        stats[step.stats_key] = "跳过"
                    executed.append({"id": step.id, "ok": True, "message": "跳过"})
                    tgt = step.skip_to or ""
                    if tgt in ("end", "END"):
                        idx = None
                    elif tgt:
                        if tgt not in by_id:
                            return self._fail(ctx, f"skip_to 指向不存在的步骤: {tgt}", stats)
                        idx = order[tgt]
                    else:
                        idx = idx + 1 if idx + 1 < len(steps) else None
                    continue
            _t0 = time.perf_counter()
            out = self._run_step(ctx, step)
            _ms = (time.perf_counter() - _t0) * 1000.0
            timings.append((step.id, _ms))
            self._log(ctx, "info", "[耗时] 步骤 %s：%.0f ms（%s）",
                      step.id, _ms, "ok" if out.ok else "fail")
            executed.append({"id": step.id, "ok": bool(out.ok), "message": out.message})
            if out.ok:
                if getattr(out, "skip", False):
                    if step.stats_key:
                        stats[step.stats_key] = out.value if out.value not in (None, "") else "跳过"
                    self._log(ctx, "info", "[跳过] 步骤 %s：%s → 跳到 %s",
                              step.id, out.message or "", step.skip_to or "下一步")
                    target = step.skip_to or ""
                    if target in ("end", "END"):
                        idx = None
                    elif target:
                        if target not in by_id:
                            return self._fail(ctx, f"skip_to 指向不存在的步骤: {target}", stats)
                        idx = order[target]
                    else:
                        idx = idx + 1 if idx + 1 < len(steps) else None
                    continue
                if step.stats_key:
                    stats[step.stats_key] = out.value if out.value not in (None, "") else "✓"
                self._log(ctx, "info", "[流] 步骤 %s ✓ %s", step.id, out.message or "")
                target = step.branch.success
                if target in ("end", "END"):
                    idx = None
                elif target:
                    if target not in by_id:
                        return self._fail(ctx, f"分支指向不存在的步骤: {target}", stats)
                    idx = order[target]
                else:
                    idx = idx + 1 if idx + 1 < len(steps) else None
            else:
                if step.stats_key:
                    # call 动作已经产生计数（例如领取了 N 项后恰好被取消）→ 保留计数；
                    # 其它动作失败一律记 ×。
                    if str(step.action.get("type") or "").strip().lower() == "call" \
                            and out.value not in (None, ""):
                        stats[step.stats_key] = out.value
                    else:
                        stats[step.stats_key] = "×"
                if out.cancelled:
                    msg = f"{flow.fail_prefix}被中断"
                    self._log(ctx, "warn", "[流] 中断：%s", msg)
                    return TaskResult.defer(60, msg, reason="cancelled", **stats)
                if step.optional:
                    self._log(ctx, "info", "[流] 步骤 %s 可选，跳过（%s）", step.id, out.message)
                    target = step.branch.success
                    if target in ("end", "END"):
                        idx = None
                    elif target:
                        if target not in by_id:
                            return self._fail(ctx, f"分支指向不存在的步骤: {target}", stats)
                        idx = order[target]
                    else:
                        idx = idx + 1 if idx + 1 < len(steps) else None
                    continue
                if step.branch.failure:
                    target = step.branch.failure
                    self._log(ctx, "warn", "[流] 步骤 %s 失败（%s）→ 失败分支 %s",
                              step.id, out.message, target)
                    if target in ("end", "END"):
                        return self._fail(ctx, f"步骤 {step.id}: {out.message}", stats)
                    if target not in by_id:
                        return self._fail(ctx, f"分支指向不存在的步骤: {target}", stats)
                    idx = order[target]
                    continue
                return self._fail(ctx, f"步骤 {step.id}: {out.message}", stats)
        if steps_run >= max_steps:
            return self._fail(ctx, "步骤数超过上限（可能分支死循环）", stats)
        if ctx.should_stop():
            msg = f"{flow.fail_prefix}被中断"
            return TaskResult.defer(60, msg, reason="cancelled", **stats)
        msg = flow.done_message or f"{flow.name} 完成"
        if timings:
            total_ms = sum(ms for _, ms in timings)
            top = sorted(timings, key=lambda x: -x[1])[:3]
            self._log(ctx, "info", "[耗时] %s 共 %d 步 %.0f ms；最慢：%s", flow.name,
                      len(timings), total_ms,
                      "、".join(f"{sid} {ms:.0f}ms" for sid, ms in top))
        self._log(ctx, "info", "[流] 完成 %s：%s", flow.name, msg)
        return TaskResult.done(msg, **stats)

    def _fail(self, ctx: Any, message: str, stats: dict[str, Any]) -> TaskResult:
        flow = self.flow
        msg = f"{flow.fail_prefix}{message}" if flow.fail_prefix else f"{flow.name} 未完成：{message}"
        self._log(ctx, "warn", "[流] 失败：%s", msg)
        return TaskResult.defer(float(flow.defer_seconds), msg, **stats)


# ── OCR 文本 / 数值匹配 ────────────────────────────────────────────────────
def _match_ocr_text(items: Sequence[Any], spec: Mapping[str, Any]) -> Optional[Hit]:
    kws = _keywords(spec.get("keywords"))
    regex = spec.get("regex") or spec.get("pattern")
    exclude = _keywords(spec.get("exclude"))
    min_conf = float(spec.get("min_conf", 0.4))
    fallback: Optional[Hit] = None
    for it in items or []:
        text = str(getattr(it, "text", "") or "")
        try:
            conf = float(getattr(it, "confidence", 1.0) or 1.0)
        except (TypeError, ValueError):
            conf = 1.0
        if conf < min_conf or not text:
            continue
        compact = "".join(text.split())
        if any(e in text or e in compact for e in exclude):
            continue
        matched = False
        if kws and any(k in text or k in compact for k in kws):
            matched = True
        if regex:
            try:
                if re.search(str(regex), text) or re.search(str(regex), compact):
                    matched = True
            except re.error:
                pass
        if not matched:
            continue
        center = _center_of(it)
        box = _box_of(it)
        desc = f"OCR「{text}」"
        if center is not None:
            desc += f" @{center[0]},{center[1]}"
        hit = Hit(ok=True, kind="ocr_text", desc=desc, center=center, box=box,
                  text=text, score=conf, raw=it)
        if center is not None:
            return hit
        fallback = fallback or hit
    return fallback


def _match_numeric(items: Sequence[Any], spec: Mapping[str, Any]) -> Optional[Hit]:
    pattern = spec.get("regex") or spec.get("pattern") or r"(-?\d+(?:\.\d+)?)"
    min_conf = float(spec.get("min_conf", 0.4))
    min_v = spec.get("min")
    max_v = spec.get("max")
    eq_v = spec.get("equals")
    fallback: Optional[Hit] = None
    for it in items or []:
        text = str(getattr(it, "text", "") or "")
        try:
            conf = float(getattr(it, "confidence", 1.0) or 1.0)
        except (TypeError, ValueError):
            conf = 1.0
        if conf < min_conf or not text:
            continue
        m = re.search(str(pattern), text)
        if not m:
            continue
        raw_num = m.group(1) if m.groups() else m.group(0)
        try:
            val = float(raw_num)
        except (TypeError, ValueError):
            continue
        if min_v is not None and val < float(min_v):
            continue
        if max_v is not None and val > float(max_v):
            continue
        if eq_v is not None and val != float(eq_v):
            continue
        center = _center_of(it)
        box = _box_of(it)
        desc = f"OCR 数值 {val:g}（{text}）"
        if center is not None:
            desc += f" @{center[0]},{center[1]}"
        hit = Hit(ok=True, kind="numeric", desc=desc, center=center, box=box,
                  text=text, score=conf, value=val, raw=it)
        if center is not None:
            return hit
        fallback = fallback or hit
    return fallback


# ── 对外入口 ───────────────────────────────────────────────────────────────
def run_flow(ctx: Any, flow: Any, *, callbacks: Optional[Mapping[str, Callable[..., Any]]] = None,
             state_detector: Optional[Callable[[Any], Any]] = None,
             **runner_kwargs: Any) -> TaskResult:
    """执行一条流程（flow 可为 Flow / dict / YAML 路径），返回 TaskResult。

    - 成功：``TaskResult.done(flow.done_message 或 "<name> 完成")``，stats 含各 step.stats_key
    - 失败/超时/取消：``TaskResult.defer(...)``，消息写明哪一步没确认到
    """
    if isinstance(flow, Mapping):
        from .loaders import flow_from_dict
        flow = flow_from_dict(flow)
    elif isinstance(flow, str):
        from .loaders import load_flow
        flow = load_flow(flow)
    runner = FlowRunner(flow, callbacks=callbacks, state_detector=state_detector,
                        **runner_kwargs)
    return runner.run(ctx)
