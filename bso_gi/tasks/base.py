"""任务基类与运行结果。

一个任务 = 一个 ``Task.run(ctx)``。约定：

- 返回 :class:`TaskResult`，其中 ``verb`` 说明这次跑完该怎么安排下一次：
  - ``done``   正常完成，按 ``interval`` 排下一次
  - ``defer``  条件不满足（体力没了/次数用完），按 ``defer_seconds`` 推迟
  - ``retry``  出错，短时间重试
  - ``skip``   今天不跑了
- 抛异常等同于 ``retry``，由调度器兜住，不会影响其它任务。
- ``reason`` / ``partial`` / ``carry`` / ``run_id`` 是运行合同字段（旧任务不填照样跑）：
  ``reason`` 是机器可读原因码（``timeout`` / ``cancelled`` / ``exception:XXX``），
  ``partial`` 表示只完成了一部分（不影响排期），``carry`` 是随结果带出的数据
  （给调用方 / 一条龙下一步用，不参与排期），``run_id`` 由调度器 / 协调器填。

**取消 / 暂停 / 超时**：
- 每次执行由调度器 / 协调器给 ``TaskContext`` 绑定一对事件：``cancel_event``
  （取消；``ctx.should_stop()`` 就是读它——同一个来源）与 ``pause_event``（暂停）。
- ``ctx.sleep()`` / ``ctx.wait()`` 会被取消打断；暂停期间不往前走、也不消耗超时。
- 单次执行超过 ``run_timeout``（默认 300 秒，见 :data:`DEFAULT_RUN_TIMEOUT`，
  0 = 不限）时由执行器取消任务并按 ``retry``（``reason="timeout"``）处理。
- 任务仍按旧方式调用：``ctx.should_stop()``、``ctx.sleep()`` 不变。

``TaskContext`` 是任务能用到的一切：抓图、输入、识别、配置、日志、人性化延时。
视觉相关的东西（cv2、模板匹配）都在方法里延迟导入，
这样没装 opencv 的机器上任务框架、配置、排期逻辑照样能跑。
"""
from __future__ import annotations

import abc
import os
import random
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Optional


#: 单次任务执行的默认最大超时（秒）；``0`` 表示不限
DEFAULT_RUN_TIMEOUT = 300.0


def new_run_id() -> str:
    """生成一次执行的 RunId：时间戳 + 短 uuid（如 ``20261215-161530-a1b2c3d4``）。"""
    return f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"


class Verb(str, Enum):
    DONE = "done"
    DEFER = "defer"
    RETRY = "retry"
    SKIP = "skip"


@dataclass
class TaskResult:
    """一次任务执行的结果。

    - ``verb`` / ``defer_seconds``：**排期语义**（决定下一次什么时候跑），沿用旧语义；
    - ``stats``：任务自己的统计数字（旧任务照旧用 ``**stats`` 传给工厂方法）；
    - ``reason``：机器可读原因码（``timeout`` / ``cancelled`` / ``exception:RuntimeError`` / 空）；
    - ``partial``：这次是否只完成了一部分（语义提示，不影响排期）；
    - ``carry``：随结果带出的数据（给调用方 / 一条龙下一步用，不参与排期、不进 ``stats``）；
    - ``run_id``：本次执行的 RunId（执行器填）。
    """

    verb: Verb = Verb.DONE
    message: str = ""
    defer_seconds: float = 3600.0
    stats: dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    partial: bool = False
    carry: dict[str, Any] = field(default_factory=dict)
    run_id: str = ""

    @classmethod
    def done(cls, message: str = "", *, reason: str = "", partial: bool = False,
             carry: Optional[dict] = None, run_id: str = "", **stats) -> "TaskResult":
        return cls(Verb.DONE, message, stats=stats, reason=reason, partial=partial,
                   carry=dict(carry or {}), run_id=run_id)

    @classmethod
    def defer(cls, seconds: float, message: str = "", *, reason: str = "",
              partial: bool = False, carry: Optional[dict] = None,
              run_id: str = "", **stats) -> "TaskResult":
        return cls(Verb.DEFER, message, defer_seconds=seconds, stats=stats,
                   reason=reason, partial=partial, carry=dict(carry or {}),
                   run_id=run_id)

    @classmethod
    def retry(cls, seconds: float = 600.0, message: str = "", *, reason: str = "",
              partial: bool = False, carry: Optional[dict] = None,
              run_id: str = "", **stats) -> "TaskResult":
        return cls(Verb.RETRY, message, defer_seconds=seconds, stats=stats,
                   reason=reason, partial=partial, carry=dict(carry or {}),
                   run_id=run_id)

    @classmethod
    def skip(cls, message: str = "", *, reason: str = "", partial: bool = False,
             carry: Optional[dict] = None, run_id: str = "", **stats) -> "TaskResult":
        return cls(Verb.SKIP, message, defer_seconds=86400.0, stats=stats,
                   reason=reason, partial=partial, carry=dict(carry or {}),
                   run_id=run_id)

    def to_dict(self) -> dict[str, Any]:
        """可 JSON 序列化的字典（协调器 / 日志 / session 用）。"""
        return {
            "verb": self.verb.value,
            "message": self.message,
            "defer_seconds": self.defer_seconds,
            "stats": dict(self.stats or {}),
            "reason": self.reason,
            "partial": bool(self.partial),
            "carry": dict(self.carry or {}),
            "run_id": self.run_id,
        }


class TaskContext:
    """任务运行环境。

    **同一帧内复用结果**：一次 `grab()` 拿到的帧会被缓存，紧接着的
    `find` / `read_number` / `has_text` 都在这张帧上做，不会各自重新抓图。
    这对"先看 A 再点 B"的流程很重要——不然两次抓之间画面可能已经变了。

    **运行控制**（由调度器 / 协调器每次执行前 :meth:`attach_run` 绑定）：
    - ``cancel_event``：取消事件（``should_stop()`` 直接读它，同一来源）；
    - ``pause_event``：暂停事件（暂停时 ``sleep()`` / ``wait()`` 不前进、不消耗超时）；
    - ``run_timeout``：本次最大超时（秒）；
    - ``run_id``：本次执行的 RunId。
    """

    def __init__(
        self,
        capture,
        input_,
        config: Any,
        logger,
        template_dir: str,
        stop_check: Optional[Callable[[], bool]] = None,
        ocr=None,
        frame_source=None,
        cancel_event=None,
        pause_event=None,
        run_timeout: Optional[float] = None,
        run_id: str = "",
    ):
        self.capture = capture
        self.input = input_
        self.config = config
        self.log = logger
        self.template_dir = template_dir
        self._stop_check = stop_check or (lambda: False)
        self._actions = 0
        self.behavior = getattr(config, "behavior", None)
        self._ocr = ocr  # 惰性创建，见 ocr()
        self._region_ocr = None
        # 后台抓帧缓冲（有就用，没有就直连 capture）
        self.frame_source = frame_source
        # 本步复用的帧
        self._step: dict = {}
        self._step_t = 0.0
        self.step_frame_ttl = 0.4  # 一次"步骤"内复用帧的有效期
        # 运行合同：取消 / 暂停 / 超时 / RunId
        self.cancel_event = cancel_event
        self.pause_event = pause_event
        self.cancel_reason = ""
        self.run_timeout = float(DEFAULT_RUN_TIMEOUT if run_timeout is None else run_timeout)
        self.run_id = str(run_id or "")

    # ── 运行控制（调度器 / 协调器用）──────────────────────────────────────
    def attach_run(self, cancel_event=None, pause_event=None, run_timeout=None,
                   run_id: Optional[str] = None, cancel_reason: str = "") -> "TaskContext":
        """绑定本次执行的取消 / 暂停事件、超时与 RunId（每次执行前由执行器调用）。"""
        self.cancel_event = cancel_event
        self.pause_event = pause_event
        if run_timeout is not None:
            self.run_timeout = float(run_timeout)
        if run_id is not None:
            self.run_id = str(run_id)
        self.cancel_reason = str(cancel_reason or "")
        return self

    # ── OCR ─────────────────────────────────────────────────────────────
    @property
    def ocr(self):
        """OCR 门面。第一次用到才创建（加载模型的代价不该在启动时付）。"""
        if self._ocr is None:
            from ..vision.ocr import Ocr

            prefer = "auto"
            try:
                prefer = getattr(self.config, "ocr", None).engine or "auto"
            except Exception:  # noqa: BLE001
                pass
            self._ocr = Ocr(prefer=prefer)
        return self._ocr

    def read_number(self, region, default: float = 0.0) -> float:
        """读客户区某块里的数字。没 OCR 能力时返回 default。"""
        if not self.ocr.available:
            return default
        return self.ocr.read_number(self.frame(), region, default=default)

    def read_text(self, region, min_conf: float = 0.4):
        if not self.ocr.available:
            return []
        return self.ocr.read(self.frame(), region, min_conf=min_conf)

    def has_text(self, region, keywords, min_conf: float = 0.4) -> Optional[str]:
        if not self.ocr.available:
            return None
        return self.ocr.contains(self.frame(), region, keywords, min_conf=min_conf)

    # ── 区域 OCR（带缓存/限速，读体力这类高频需求用它） ────────────────
    @property
    def region_ocr(self):
        if self._region_ocr is None:
            from ..vision.ocr_region import RegionOcr

            self._region_ocr = RegionOcr(self.ocr)
        return self._region_ocr

    def ocr_regions(self, name: str, box: tuple[int, int, int, int], **kw) -> None:
        """登记一个命名 OCR 区域，之后可以用 ctx.read_region(name) 读。"""
        self.region_ocr.add(name, box, **kw)

    def read_region(self, name: str):
        if not self.ocr.available:
            return None
        return self.region_ocr.read(self.grab(), name)

    # ── 停不停 / 暂停 ───────────────────────────────────────────────────
    def should_stop(self) -> bool:
        """是否该停：有 ``cancel_event`` 时**只读它**（与执行器同一来源）；否则退回旧的 stop_check。"""
        if self.cancel_event is not None:
            return bool(self.cancel_event.is_set())
        return bool(self._stop_check())

    def is_paused(self) -> bool:
        ev = self.pause_event
        return bool(ev is not None and ev.is_set())

    paused = property(is_paused)

    def _wait_if_paused(self) -> None:
        """暂停时阻塞在这里（直到恢复或取消）；不消耗超时（执行器按 pause_event 扣时）。"""
        while self.is_paused():
            if self.should_stop():
                return
            time.sleep(0.05)

    # ── 人性化延时 ──────────────────────────────────────────────────────
    def _sleep_active(self, seconds: float) -> float:
        """睡满 ``seconds`` 的**活跃时间**（暂停不计时）；被取消打断时提前返回。

        返回实际消耗的活跃秒数（不含暂停时间）。
        """
        remaining = max(0.0, float(seconds))
        spent = 0.0
        while remaining > 0:
            if self.should_stop():
                return spent
            if self.is_paused():
                self._wait_if_paused()
                continue
            t0 = time.monotonic()
            step = min(0.05, remaining)
            time.sleep(step)
            dt = time.monotonic() - t0
            spent += dt
            remaining -= dt
        return spent

    def sleep(self, seconds: float) -> None:
        """可被中断的 sleep：取消立即返回；暂停期间等待恢复，恢复后继续睡剩下的时间。"""
        self._sleep_active(seconds)

    def think(self) -> None:
        """每次操作前的"思考"停顿。"""
        if not self.behavior:
            return
        self.sleep(random.uniform(self.behavior.thinking_delay_min, self.behavior.thinking_delay_max))

    def click(self, x: int, y: int, button: str = "left", jitter: bool = True) -> None:
        """带抖动的人性化点击。点完会让帧缓存失效。"""
        if jitter and self.behavior:
            r = max(0, int(self.behavior.jitter))
            x += random.randint(-r, r)
            y += random.randint(-r, r)
        self.input.click(x, y, button)
        try:
            from .. import feedback as _fb
            _fb.click_feedback(x, y)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.log.info("点击 (%d,%d) %s", x, y, "左键" if button == "left" else button)
        except Exception:  # noqa: BLE001
            pass
        self.invalidate()
        self._actions += 1
        self._maybe_long_pause()

    def click_match(self, m, button: str = "left") -> None:
        cx, cy = m.center
        try:
            nm = getattr(getattr(m, "spec", None), "name", None) or getattr(m, "name", "") or ""
        except Exception:  # noqa: BLE001
            nm = ""
        self.input.click(cx, cy, button)
        try:
            from .. import feedback as _fb
            _fb.click_feedback(cx, cy)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.log.info("点击模板 %s (%d,%d) %s", nm or "?", cx, cy,
                          "左键" if button == "left" else button)
        except Exception:  # noqa: BLE001
            pass
        self.invalidate()
        self._actions += 1
        self._maybe_long_pause()

    def key(self, vk: int) -> None:
        self.input.key_press(vk)
        try:
            self.log.info("按键 vk=0x%02X (%d)", vk, vk)
        except Exception:  # noqa: BLE001
            pass
        self.invalidate()
        self._actions += 1

    def _maybe_long_pause(self) -> None:
        if not self.behavior or self.behavior.long_pause_every <= 0:
            return
        if self._actions % self.behavior.long_pause_every == 0:
            self.sleep(random.uniform(self.behavior.long_pause_min, self.behavior.long_pause_max))

    # ── 抓图 ────────────────────────────────────────────────────────────
    def grab(self):
        """抓一帧。有后台缓冲就用缓冲（更快、抗瞬时失败）。"""
        if self.frame_source is not None:
            f = self.frame_source.get()
            if f is not None:
                return f
        from ..capture.buffer import grab_with_retry

        f = grab_with_retry(self.capture)
        if f is None:
            raise RuntimeError("抓帧失败（后端连续报错）")
        return f

    def grab_or_none(self):
        try:
            return self.grab()
        except Exception:  # noqa: BLE001
            return None

    def frame(self, force: bool = False):
        """当前步骤的帧：同一个"步骤窗口"内返回同一张，避免重复抓图/重复识别。

        点完东西之后应当 `invalidate()`，否则会拿到操作之前的画面。
        """
        now = time.time()
        if not force and self._step and (now - self._step_t) <= self.step_frame_ttl:
            return self._step["frame"]
        f = self.grab()
        self._step = {"frame": f}
        self._step_t = now
        return f

    def invalidate(self) -> None:
        """丢弃当前帧缓存。点击/按键之后应当调用。"""
        self._step.clear()

    # ── 模板（延迟导入视觉层） ──────────────────────────────────────────
    def template(self, name: str, *, scales=(1.0,), threshold=0.85,
                 region=None, ext: str = ".png"):
        from ..vision.match import TemplateSpec

        path = os.path.join(self.template_dir, f"{name}{ext}")
        return TemplateSpec(name=name, path=path, scales=tuple(scales),
                            threshold=threshold, region=region)

    def find(self, name: str, **kwargs):
        from ..vision.match import find_one

        return find_one(self.frame(), self.template(name, **kwargs))

    def find_on(self, frame, name: str, **kwargs):
        from ..vision.match import find_one

        return find_one(frame, self.template(name, **kwargs))

    def wait(self, name: str, timeout: float = 10.0, interval: float = 0.2, **kwargs):
        """轮询直到出现。每次轮询都重新抓帧（不能复fed，否则永远看到同一张）。

        模板不存在时直接返回 None —— 这不是错误，是"还没采集"，
        任务里据此走 defer 分支即可，不该抛异常打断整个任务。
        """
        from ..vision.match import find_one

        spec = self.template(name, **kwargs)
        try:
            spec.image()
        except FileNotFoundError:
            self.log.debug("模板 %s 未采集，wait 直接返回", name)
            return None
        remaining = max(0.0, float(timeout))
        while remaining > 0:
            if self.should_stop():
                return None
            f = self.grab_or_none()
            if f is not None:
                m = find_one(f, spec)
                if m is not None:
                    return m
            if self.is_paused():
                self._wait_if_paused()
                continue
            used = self._sleep_active(min(interval, remaining))
            remaining -= used
        return None

    def has(self, name: str, **kwargs) -> bool:
        return self.find(name, **kwargs) is not None

    # ── 截图存档 ────────────────────────────────────────────────────────
    def snapshot(self, tag: str = "snap") -> str:
        name = f"{getattr(self.log, 'name', 'task')}-{tag}-{time.strftime('%H%M%S')}.png"
        return self.capture.save_debug(name)


@dataclass(frozen=True)
class ParamSpec:
    """任务参数控件描述（任务类上的 ``param_schema`` 用；GUI 自动生成参数行）。

    ``kind``：bool（开关）/ int / float（数字）/ choice（下拉）/ text（文本框）/
    csv（逗号分隔列表）/ point（两个小数 x,y）。
    """

    key: str
    label: str = ""
    kind: str = "text"
    choices: tuple = ()
    hint: str = ""
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    default: Any = None


class Task(abc.ABC):
    """任务基类。

    子类只需实现 :meth:`run`；元信息用类属性声明，调度器读它来排期。
    """

    name: str = "task"
    label: str = "任务"
    description: str = ""
    default_interval: float = 6 * 3600
    default_enabled: bool = True
    requires: tuple[str, ...] = ()
    #: True = 只做内部/子流程使用，不在「独立任务」卡片与列表里显示
    hide_in_task_list: bool = False
    #: 参数 schema（ParamSpec 元组）：GUI 配置卡片 / 参数弹窗自动生成参数行并读写 configs/tasks/<name>.yaml
    param_schema: tuple[ParamSpec, ...] = ()
    #: 单次执行最大超时（秒）；None = 用默认 300s；0 = 不限。配置里也可写 ``run_timeout`` 覆盖。
    run_timeout: Optional[float] = None

    def __init__(self, config: dict[str, Any] | None = None):
        self.config: dict[str, Any] = config or {}
        self.enabled: bool = bool(self.config.get("enabled", self.default_enabled))
        self.interval: float = float(self.config.get("interval", self.default_interval))
        self.next_run: float = 0.0
        self.last_result: Optional[TaskResult] = None
        self.run_count: int = 0

    @abc.abstractmethod
    def run(self, ctx: TaskContext) -> TaskResult:
        """执行一次。长流程请每步都查 ``ctx.should_stop()``。"""

    # ── 排期 ────────────────────────────────────────────────────────────
    def schedule(self, result: TaskResult) -> None:
        now = time.time()
        self.last_result = result
        self.run_count += 1
        if result.verb == Verb.SKIP:
            self.next_run = now + max(result.defer_seconds, 3600)
        elif result.verb in (Verb.DEFER, Verb.RETRY):
            self.next_run = now + max(1.0, result.defer_seconds)
        else:
            self.next_run = now + max(60.0, self.interval)

    def is_ready(self) -> tuple[bool, list[str]]:
        """这个任务现在能不能跑：它引用的模板图是否都在。

        返回 (就绪?, 缺的模板名列表)。
        """
        names: set[str] = set()

        def walk(obj) -> None:
            if isinstance(obj, dict):
                for v in obj.values():
                    walk(v)
            elif isinstance(obj, list):
                for v in obj:
                    walk(v)
            elif isinstance(obj, tuple):
                for v in obj:
                    walk(v)
            elif isinstance(obj, str):
                # 约定：任务配置里的模板名都长这样（小写+下划线），
                # 且对应的 png 应该在 templates/ 下
                if obj and "/" not in obj and "\\" not in obj and " " not in obj:
                    if obj not in {"left", "right", "middle", "auto", "true", "false"}:
                        names.add(obj)

        walk(self.config)
        for attr in ("entry", "hud", "menu"):
            v = getattr(self, attr, None)
            if isinstance(v, str):
                names.add(v)

        missing = [
            n for n in sorted(names)
            if not os.path.exists(os.path.join(self.template_dir_hint(), f"{n}.png"))
        ]
        return (not missing), missing

    @staticmethod
    def template_dir_hint() -> str:
        from ..config import TEMPLATE_DIR

        return TEMPLATE_DIR

    @property
    def due(self) -> bool:
        return self.enabled and time.time() >= self.next_run

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "enabled": self.enabled,
            "interval": self.interval,
            "next_run": self.next_run,
            "run_count": self.run_count,
            "last": self.last_result.message if self.last_result else "",
            "verb": self.last_result.verb.value if self.last_result else "",
        }
