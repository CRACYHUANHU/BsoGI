"""画面状态识别：用 templates/*.png 模板组合判断当前处在哪个界面。

对外主入口 :func:`detect_state`（以及可复用的 :class:`ScreenStateDetector`），
返回 ``(state, confidence, evidence)``：

- ``state``：主界面 / 菜单 / 邮件 / 活动 / 标题 / 加载 / 家园各界面 / 未知之一，
  见 ``STATE_LABELS``；
- ``confidence``：0~1。模板状态取「命中模板分数均值」，OCR 状态取命中 OCR 置信度均值，
  加载画面取启发式强度；
- ``evidence``：:class:`Evidence` 列表，记录支撑这次判断的每一次命中
  （模板名 / 分数 / 阈值 / 框，或 OCR 文本、启发式统计量），方便排查误判。

判定规则（按 :data:`RULES` 的先后顺序，先满足的先返回）::

    mail         mail_claim_all 或 mail_delete_all 命中
    activity     activity_page 命中
    menu         menu_btn_mail 且 menu_btn_activity 同时命中
    main_hud     hud_minimap 命中
    home_farm    home_collect_all / home_seed_manage 命中（耕作小屋）
    home_feed    home_feed_add / home_feed 命中（奇波餐桌）

模板规则都没命中时，全屏 OCR 一次，按 :data:`OCR_RULES` 的顺序匹配关键词
（需要真 OCR 引擎；只有 digits 兜底时整段跳过）::

    title          「开始旅程」
    harvest_popup  「收获物品」（耕作小屋的收获弹窗；它也会出现「耕作小屋」，所以排前面）
    home_hub       「建筑管理 / 货品出售 / 闪亮奇珍 / 奇波管理 / 奇波牧场」（家园中枢）
    home_inside    「离开家园」（3D 家园场景，HUD 还在）
    home_farm      「耕作小屋」（模板没命中的兜底；家园中枢也有这行字，所以排在 hub 后面）
    home_feed      「奇波餐桌」（模板没命中的兜底）

最后是 :meth:`ScreenStateDetector._detect_loading` 启发式与 ``unknown``：

    loading        画面近全黑、亮部集中在中央（启动 logo / 加载画面）
    unknown        以上都不是

模板的 scales / threshold 从 ``templates/anchors.yaml`` 读；anchors 里没有的模板
（例如 activity_page、home_feed_add）用默认 ``(0.9, 1.0, 1.1)`` 和 ``0.85``。
模板 png 不存在就跳过，不抛异常。anchors.yaml 被改动后，下一次 detect 会自动
重新加载（比对 mtime）。

注意：``after_task.png`` 是 **菜单** 界面（含 menu_btn_mail / menu_btn_activity），
不是主画面；``after_task2.png`` 才是主画面（hud_minimap 命中）。

命令行快速看一张图::

    python -m bso_gi.vision.screen_state logs/b_esc_menu.png logs/lead_home_4.png
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Iterable, Optional, Sequence

if TYPE_CHECKING:  # 只在类型检查时导入，运行时不拉 numpy
    from ..capture.frame import Frame

log = logging.getLogger(__name__)

#: 路径：源码 = 仓库根；冻结 = exe 同级（模板已从 _MEIPASS 复制/补全到外部）
from ..paths import BUNDLE_DIR, ROOT, TEMPLATE_DIR  # noqa: E402

ANCHORS_FILE = os.path.join(TEMPLATE_DIR, "anchors.yaml")

#: anchors.yaml 里没写 scales / threshold 时的默认值（与已采集模板的惯例一致）
DEFAULT_SCALES: tuple[float, ...] = (0.9, 1.0, 1.1)
DEFAULT_THRESHOLD = 0.85

#: 标题画面判定用的 OCR 关键词 / 最低置信度
TITLE_KEYWORDS: tuple[str, ...] = ("开始旅程",)
TITLE_MIN_CONF = 0.6
#: OCR 规则默认最低置信度
OCR_MIN_CONF = 0.6

#: 状态名 → 中文说明（给 GUI / 日志用）
STATE_LABELS: dict[str, str] = {
    "main_hud": "游戏主界面",
    "menu": "ESC 菜单",
    "mail": "邮件",
    "activity": "活动",
    "title": "标题画面",
    "loading": "加载 / 启动画面",
    "home_inside": "家园（3D 场景）",
    "home_hub": "家园中枢（俯视地图）",
    "home_farm": "家园·耕作小屋",
    "home_feed": "家园·奇波餐桌",
    "harvest_popup": "收获物品弹窗",
    "reward_popup": "获得奖励弹窗",
    "unknown": "未知界面",
}

# ── loading 启发式阈值（启动/加载画面：近全黑 + 亮部集中在画面中央）──────────
LOADING_MAX_MEAN = 15.0          # 灰度均值上限（越暗越像）
LOADING_MIN_STD = 20.0           # 方差下限（排除纯黑/纯色）
LOADING_BRIGHT_LEVEL = 120       # 灰度超过它算「亮部」
LOADING_BRIGHT_RATIO = (0.01, 0.10)   # 亮部像素占比范围
LOADING_CENTER_SHARE = 0.85      # 亮部落在中央 50% 区域内的比例下限


@dataclass(frozen=True)
class StateRule:
    """一条状态判定规则。

    ``all_of`` 里的模板必须全部命中；``any_of`` 里的模板至少命中一个
    （命中第一个就够，后面的不再匹配，省时间）。两个都填时是「与」关系。
    """

    state: str
    all_of: tuple[str, ...] = ()
    any_of: tuple[str, ...] = ()

    def templates(self) -> tuple[str, ...]:
        return self.all_of + self.any_of


@dataclass(frozen=True)
class OcrRule:
    """一条 OCR 状态规则：全屏 OCR 文本里出现 ``keywords`` 任一（且置信度够）即命中。

    只在前面的模板规则都没命中时才会跑 OCR；整帧只跑一次 OCR，再按规则顺序匹配。
    """

    state: str
    keywords: tuple[str, ...]
    min_conf: float = OCR_MIN_CONF


#: 模板规则，**按顺序匹配，先满足的先返回**。
#: 更具体的界面（邮件 / 活动）排在菜单前面：如果面板打开时菜单按钮还留在画面上，
#: 应当报「邮件 / 活动」而不是「菜单」。家园的耕作小屋 / 奇波餐桌用强特征模板，
#: 排在主画面之后，尽量不拖慢日常主画面 / 菜单的识别。
RULES: tuple[StateRule, ...] = (
    StateRule("mail", any_of=("mail_claim_all", "mail_delete_all")),
    StateRule("activity", any_of=("activity_page",)),
    StateRule("reward_popup", any_of=("reward_gain_title",)),
    StateRule("menu", all_of=("menu_btn_mail", "menu_btn_activity")),
    StateRule("main_hud", any_of=("hud_minimap",)),
    StateRule("home_farm", any_of=("home_collect_all", "home_seed_manage")),
    # anchors 里现在登记的是 home_feed（png 还没补齐），实际 png 叫 home_feed_add，
    # 两个名字都收；资源缺失的那一个会被自动跳过。
    StateRule("home_feed", any_of=("home_feed_add", "home_feed")),
)

#: OCR 状态规则（模板都没命中时才跑），按顺序匹配。
#: 顺序有讲究：
#: - harvest_popup 的弹窗里也会出现「耕作小屋」几个字，必须排在 home_farm 前面；
#: - 家园中枢（home_hub）底部也有「耕作小屋 / 奇波餐桌」，所以 hub 的专属关键词
#:   （建筑管理..）必须排在 home_farm / home_feed 前面；
#: - home_inside 和 home_hub 都可能有「家园中枢」字样，home_inside 用专属的「离开家园」；
#: - 标题画面用「开始旅程」。
OCR_RULES: tuple[OcrRule, ...] = (
    OcrRule("title", TITLE_KEYWORDS, TITLE_MIN_CONF),
    OcrRule("harvest_popup", ("收获物品",)),
    OcrRule("home_hub", ("建筑管理", "货品出售", "闪亮奇珍", "奇波管理", "奇波牧场")),
    OcrRule("home_inside", ("离开家园", "唤回奇波", "动作表情")),
    OcrRule("home_farm", ("耕作小屋",)),
    OcrRule("home_feed", ("奇波餐桌",)),
    OcrRule("reward_popup", ("恭喜获得", "点击下方空白处关闭", "族得")),
)


@dataclass(frozen=True)
class Evidence:
    """一条判断依据。

    - ``kind="template"``：``name`` 是模板名，``score`` 是匹配分数，``threshold`` 是阈值；
    - ``kind="ocr"``：``name`` 是命中的关键词，``text`` 是 OCR 原文，``score`` 是置信度；
    - ``kind="heuristic"``：``name`` 是启发式名字（目前只有 ``boot_splash``），
      ``text`` 里是统计量说明。
    """

    kind: str
    name: str
    score: float
    threshold: float = 0.0
    box: tuple[int, int, int, int] = (0, 0, 0, 0)  # 客户区坐标 x,y,w,h
    text: str = ""

    @property
    def center(self) -> tuple[int, int]:
        return self.box[0] + self.box[2] // 2, self.box[1] + self.box[3] // 2

    def as_dict(self) -> dict[str, Any]:
        """转成可 JSON 序列化的字典。"""
        return {
            "kind": self.kind,
            "name": self.name,
            "score": round(float(self.score), 4),
            "threshold": round(float(self.threshold), 4),
            "box": list(self.box),
            "text": self.text,
        }

    def describe(self) -> str:
        where = f"@{self.box}" if self.box != (0, 0, 0, 0) else ""
        if self.kind == "template":
            return f"template {self.name} score={self.score:.3f} (thr {self.threshold:.2f}) {where}".rstrip()
        if self.kind == "ocr":
            return f"ocr {self.text!r} 命中 {self.name!r} conf={self.score:.2f} {where}".rstrip()
        return f"heuristic {self.name} strength={self.score:.2f} {self.text}".rstrip()


# ── anchors.yaml ──────────────────────────────────────────────────────────
def load_anchors(path: str = ANCHORS_FILE) -> dict[str, dict[str, Any]]:
    """读 anchors.yaml，返回 ``{模板名: 定义}``。文件不存在 / 没装 pyyaml 返回空字典。"""
    try:
        import yaml
    except ImportError:  # pragma: no cover - 本机一般都有 pyyaml
        log.info("没有 pyyaml，anchors.yaml 不生效，全部模板用默认 scales/threshold")
        return {}
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
    except Exception as e:  # noqa: BLE001
        log.warning("anchors.yaml 读不了（%s）: %s", path, e)
        return {}
    if not isinstance(raw, dict):
        log.warning("anchors.yaml 顶层不是映射: %s", path)
        return {}
    return {str(k): v for k, v in raw.items() if isinstance(v, dict)}


def _scales_from_entry(entry: dict[str, Any]) -> tuple[float, ...]:
    scales = entry.get("scales") if isinstance(entry, dict) else None
    if scales:
        try:
            out = tuple(sorted({float(s) for s in scales if float(s) > 0}))
        except (TypeError, ValueError):
            out = ()
        if out:
            return out
    return DEFAULT_SCALES


def _threshold_from_entry(entry: dict[str, Any]) -> float:
    if isinstance(entry, dict) and "threshold" in entry:
        try:
            thr = float(entry["threshold"])
            if 0 < thr <= 1:
                return thr
        except (TypeError, ValueError):
            pass
    return DEFAULT_THRESHOLD


def _evidence_from_match(name: str, match: Any, threshold: float) -> Evidence:
    return Evidence(
        kind="template",
        name=name,
        score=float(match.score),
        threshold=float(threshold),
        box=tuple(int(v) for v in match.box),  # type: ignore[arg-type]
    )


class ScreenStateDetector:
    """可复用的状态识别器：缓存模板图，重复调用只需付出匹配本身的时间。

    Args:
        template_dir: 模板目录，默认项目的 ``templates/``。
        anchors_path: anchors.yaml 路径，默认 ``<template_dir>/anchors.yaml``。
        rules: 模板判定规则，默认 :data:`RULES`。
        ocr_rules: OCR 判定规则，默认 :data:`OCR_RULES`（可传空元组关掉 OCR 状态）。
        use_ocr: 模板都没命中时，是否用 OCR 判断标题 / 家园各界面。
        ocr: 外部传入的 OCR 对象（:class:`bso_gi.vision.ocr.Ocr`），不传就懒加载一个。
    """

    def __init__(
        self,
        template_dir: Optional[str] = None,
        *,
        anchors_path: Optional[str] = None,
        rules: Sequence[StateRule] = RULES,
        ocr_rules: Sequence[OcrRule] = OCR_RULES,
        use_ocr: bool = True,
        ocr: Any = None,
    ):
        self.template_dir = os.path.abspath(template_dir or TEMPLATE_DIR)
        self.anchors_path = os.path.abspath(
            anchors_path or os.path.join(self.template_dir, "anchors.yaml")
        )
        self.rules: tuple[StateRule, ...] = tuple(rules)
        self.ocr_rules: tuple[OcrRule, ...] = tuple(ocr_rules)
        self.use_ocr = bool(use_ocr)
        self._external_ocr = ocr
        self._ocr: Any = None
        self._ocr_failed = False
        self._anchors: dict[str, dict[str, Any]] = {}
        self._anchors_mtime: Optional[float] = None
        self._specs: dict[str, Any] = {}
        self.reload()

    # ── 配置 ──────────────────────────────────────────────────────────────
    def reload(self) -> None:
        """重新读 anchors.yaml 并丢弃已缓存的 TemplateSpec（模板图也会重新读）。"""
        self._anchors = load_anchors(self.anchors_path)
        try:
            self._anchors_mtime = os.path.getmtime(self.anchors_path)
        except OSError:
            self._anchors_mtime = None
        self._specs.clear()

    def _ensure_fresh(self) -> None:
        """anchors.yaml 被采集工具改过就自动重载（mtime 变了）。"""
        try:
            mtime: Optional[float] = os.path.getmtime(self.anchors_path)
        except OSError:
            mtime = None
        if mtime != self._anchors_mtime:
            self.reload()

    @property
    def anchors(self) -> dict[str, dict[str, Any]]:
        return dict(self._anchors)

    def spec_for(self, name: str) -> Any:
        """取（并缓存）一个模板的 TemplateSpec；scales/threshold 来自 anchors.yaml。"""
        spec = self._specs.get(name)
        if spec is not None:
            return spec
        from .match import TemplateSpec

        entry = self._anchors.get(name) or {}
        spec = TemplateSpec(
            name=name,
            path=os.path.join(self.template_dir, f"{name}.png"),
            scales=_scales_from_entry(entry),
            threshold=_threshold_from_entry(entry),
        )
        self._specs[name] = spec
        return spec

    def template_path(self, name: str) -> str:
        return os.path.join(self.template_dir, f"{name}.png")

    # ── 匹配 ──────────────────────────────────────────────────────────────
    def _match_template(self, frame: "Frame", name: str) -> tuple[Any, float]:
        """匹配单个模板，返回 ``(Match 或 None, 阈值)``；模板 png 不存在返回 ``(None, 0.0)``。"""
        # 模板名只允许平铺在模板目录里的名字，防止规则里写错路径
        if not name or "/" in name or "\\" in name:
            return None, 0.0
        spec = self.spec_for(name)
        if not os.path.exists(spec.path):
            return None, 0.0
        from .match import find_one

        try:
            m = find_one(frame, spec)
        except FileNotFoundError:
            return None, 0.0
        return m, float(spec.threshold)

    # ── OCR（标题 / 家园各界面）───────────────────────────────────────────
    def _get_ocr(self) -> Any:
        if self._external_ocr is not None:
            return self._external_ocr
        if self._ocr is not None or self._ocr_failed:
            return self._ocr
        try:
            from .ocr import Ocr

            self._ocr = Ocr(prefer="auto")
        except Exception as e:  # noqa: BLE001
            log.info("OCR 初始化失败，OCR 类状态只能靠模板/启发式: %s", e)
            self._ocr_failed = True
            self._ocr = None
        return self._ocr

    def _detect_ocr_state(self, frame: "Frame") -> Optional[tuple[str, float, list[Evidence]]]:
        """全屏 OCR 一次，按 :data:`OCR_RULES` 顺序匹配关键词。

        没有真 OCR 引擎（只有 digits 兜底）时直接放弃——不猜。
        命中多条关键词时证据全部保留，置信度取这些 OCR 结果的均值。
        """
        rules = [r for r in self.ocr_rules if r.keywords]
        if not rules:
            return None
        ocr = self._get_ocr()
        if ocr is None or getattr(ocr, "is_real", True) is False:
            return None
        min_conf = min(r.min_conf for r in rules)
        try:
            results = ocr.read(frame, None, min_conf=min_conf)
        except Exception as e:  # noqa: BLE001
            log.info("OCR 读取失败: %s", e)
            return None
        normalized = []
        for r in results or []:
            text = str(getattr(r, "text", "")).replace(" ", "").lower()
            if text:
                normalized.append((r, text))
        if not normalized:
            return None

        def _match(norm):
            for rule in rules:
                hits: list[Evidence] = []
                for r, text in norm:
                    if float(r.confidence) < rule.min_conf:
                        continue
                    for kw in rule.keywords:
                        if kw.lower() in text:
                            hits.append(Evidence(
                                kind="ocr",
                                name=kw,
                                score=round(float(r.confidence), 4),
                                threshold=float(rule.min_conf),
                                box=tuple(int(v) for v in r.box),  # type: ignore[arg-type]
                                text=str(r.text),
                            ))
                            break  # 一条 OCR 结果只记一次（命中第一个关键词）
                if hits:
                    hits.sort(key=lambda e: e.score, reverse=True)
                    confidence = round(sum(e.score for e in hits) / len(hits), 4)
                    return rule.state, confidence, hits
            return None

        got = _match(normalized)
        if got:
            return got

        # 全屏 OCR 没命中：右侧键位提示那一列字太小（离开家园/动作表情/唤回奇波/家园中枢），
        # 把那一块裁出来放大 2 倍再读一次（同样按截图识别，不是新门槛）
        img = getattr(frame, "image", None)
        shape = getattr(img, "shape", None)
        if shape is not None and len(shape) >= 2 and int(shape[1]) >= 1600:
            h, w = int(shape[0]), int(shape[1])
            x0, y0 = int(w * 0.83), int(h * 0.55)
            crop = img[y0:int(h * 0.80), x0:w]
            if getattr(crop, "size", 0):
                try:
                    import cv2 as _cv2
                    from types import SimpleNamespace
                    from ..capture.frame import Frame as _Frame
                    big = _cv2.resize(crop, None, fx=2.0, fy=2.0, interpolation=_cv2.INTER_CUBIC)
                    more = ocr.read(_Frame(image=big), None, min_conf=min_conf) or []
                except Exception:  # noqa: BLE001
                    more = []
                norm2 = []
                for r in more:
                    text = str(getattr(r, "text", "")).replace(" ", "").lower()
                    if not text:
                        continue
                    b = getattr(r, "box", None)
                    try:
                        box = (int(b[0] / 2 + x0), int(b[1] / 2 + y0),
                               int(b[2] / 2), int(b[3] / 2))
                    except Exception:  # noqa: BLE001
                        box = (0, 0, 0, 0)
                    norm2.append((SimpleNamespace(text=r.text, confidence=r.confidence, box=box), text))
                got = _match(norm2)
                if got:
                    return got
        return None

    # ── 启发式（加载/启动画面）────────────────────────────────────────────
    def _detect_loading(self, frame: "Frame") -> Optional[Evidence]:
        """近全黑 + 亮部集中在画面中央 → 启动 logo / 加载画面。"""
        img = getattr(frame, "image", None)
        if img is None or getattr(img, "size", 0) == 0:
            return None
        h, w = img.shape[:2]
        if h < 16 or w < 16:
            return None
        try:
            import cv2
            import numpy as np
        except ImportError:  # pragma: no cover
            return None

        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
        mean = float(gray.mean())
        std = float(gray.std())
        if mean > LOADING_MAX_MEAN or std < LOADING_MIN_STD:
            return None
        bright = gray > LOADING_BRIGHT_LEVEL
        total = int(np.count_nonzero(bright))
        ratio = total / float(h * w)
        lo, hi = LOADING_BRIGHT_RATIO
        if total == 0 or not (lo <= ratio <= hi):
            return None
        center = bright[h // 4: h - h // 4, w // 4: w - w // 4]
        share = float(np.count_nonzero(center)) / float(total)
        if share < LOADING_CENTER_SHARE:
            return None

        dark = max(0.0, min(1.0, (LOADING_MAX_MEAN - mean) / LOADING_MAX_MEAN))
        conf = round(min(0.95, 0.55 + 0.25 * dark + 0.15 * share), 4)

        ys, xs = np.where(bright)
        ox, oy = getattr(frame, "offset", (0, 0))
        box = (
            int(xs.min()) + int(ox),
            int(ys.min()) + int(oy),
            int(xs.max() - xs.min() + 1),
            int(ys.max() - ys.min() + 1),
        )
        return Evidence(
            kind="heuristic",
            name="boot_splash",
            score=conf,
            threshold=0.0,
            box=box,
            text=f"mean={mean:.1f} std={std:.1f} bright={ratio:.3f} center={share:.2f}",
        )

    # ── 主流程 ────────────────────────────────────────────────────────────
    def detect(self, frame: "Frame") -> tuple[str, float, list[Evidence]]:
        """判断一帧属于哪个界面，返回 ``(state, confidence, evidence)``。"""
        self._ensure_fresh()

        for rule in self.rules:
            matched: list[Evidence] = []
            ok = True
            for name in rule.all_of:
                m, thr = self._match_template(frame, name)
                if m is None:
                    ok = False
                    break
                matched.append(_evidence_from_match(name, m, thr))
            if ok and rule.any_of:
                hit_any = False
                for name in rule.any_of:
                    m, thr = self._match_template(frame, name)
                    if m is not None:
                        matched.append(_evidence_from_match(name, m, thr))
                        hit_any = True
                        break  # 任意命中一个就够
                ok = hit_any
            if ok and matched:
                confidence = round(sum(e.score for e in matched) / len(matched), 4)
                return rule.state, confidence, matched

        if self.use_ocr:
            ocr_hit = self._detect_ocr_state(frame)
            if ocr_hit is not None:
                return ocr_hit

        loading_ev = self._detect_loading(frame)
        if loading_ev is not None:
            return "loading", loading_ev.score, [loading_ev]

        return "unknown", 0.0, []

    def __call__(self, frame: "Frame") -> tuple[str, float, list[Evidence]]:
        return self.detect(frame)


# ── 便捷入口 ──────────────────────────────────────────────────────────────
_DEFAULT_DETECTORS: dict[bool, ScreenStateDetector] = {}


def detect_state(
    frame: "Frame",
    *,
    template_dir: Optional[str] = None,
    anchors_path: Optional[str] = None,
    rules: Optional[Sequence[StateRule]] = None,
    ocr_rules: Optional[Sequence[OcrRule]] = None,
    use_ocr: bool = True,
    ocr: Any = None,
    detector: Optional[ScreenStateDetector] = None,
) -> tuple[str, float, list[Evidence]]:
    """判断一帧属于哪个界面，返回 ``(state, confidence, evidence)``。

    最常用的是 ``state, conf, ev = detect_state(frame)``；默认复用同一个
    :class:`ScreenStateDetector`（模板图只读一次、OCR 引擎只建一次）。
    传了 ``detector`` 就直接用它；传了 ``template_dir`` / ``anchors_path`` / ``ocr`` /
    ``rules`` / ``ocr_rules`` 之一则临时建一个识别器（不参与默认缓存）。

    模板 png 缺失、anchors.yaml 缺失、没装 pyyaml 都不会抛异常，
    结果会退化成 ``unknown``（或有 OCR 时退化成 title/loading 等）。
    """
    if detector is not None:
        return detector.detect(frame)
    if (template_dir is None and anchors_path is None and ocr is None and rules is None
            and ocr_rules is None):
        det = _DEFAULT_DETECTORS.get(bool(use_ocr))
        if det is None:
            det = ScreenStateDetector(use_ocr=use_ocr)
            _DEFAULT_DETECTORS[bool(use_ocr)] = det
        return det.detect(frame)
    det = ScreenStateDetector(
        template_dir=template_dir,
        anchors_path=anchors_path,
        rules=RULES if rules is None else rules,
        ocr_rules=OCR_RULES if ocr_rules is None else ocr_rules,
        use_ocr=use_ocr,
        ocr=ocr,
    )
    return det.detect(frame)


def reset_default_detector() -> None:
    """丢掉模块级缓存的默认识别器（换了模板目录 / 想强制重读时用）。"""
    _DEFAULT_DETECTORS.clear()


def describe(state: str, confidence: float, evidence: Iterable[Evidence]) -> str:
    """把一次识别结果排成一段可读文字（日志 / 排查用）。"""
    label = STATE_LABELS.get(state, state)
    lines = [f"{state}（{label}） 置信度 {confidence:.3f}"]
    for ev in evidence:
        lines.append("  - " + ev.describe())
    return "\n".join(lines)


# ── 命令行 ────────────────────────────────────────────────────────────────
def _main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse

    try:
        import cv2
    except ImportError:
        print("需要 opencv-python")
        return 2

    from ..capture.frame import Frame

    ap = argparse.ArgumentParser(
        prog="screen_state", description="判断截图属于哪个界面（模板 + OCR）"
    )
    ap.add_argument("images", nargs="+", help="截图路径（可多张）")
    ap.add_argument("--template-dir", help="模板目录（默认 templates/）")
    ap.add_argument("--no-ocr", action="store_true",
                    help="不用 OCR 判标题 / 家园界面（只认模板与启发式）")
    args = ap.parse_args(argv)

    detector = ScreenStateDetector(template_dir=args.template_dir, use_ocr=not args.no_ocr)
    rc = 0
    for path in args.images:
        img = cv2.imread(path)
        if img is None:
            print(f"读不了图: {path}")
            rc = 1
            continue
        state, conf, ev = detector.detect(Frame(image=img))
        print(f"{path}: {state} conf={conf:.3f}")
        for item in ev:
            print("    " + item.describe())
    return rc


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())
