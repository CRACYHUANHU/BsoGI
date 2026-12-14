"""离线自测：不依赖 pytest，直接跑一批断言。

用法::

    python tools/selftest.py            # 跑全部能跑的
    python tools/selftest.py --quick    # 跳过需要开窗口的部分

设计原则：**缺依赖就跳过并明确说明**，不要因为没装 opencv 就整个红掉。
"""
from __future__ import annotations

import importlib
import os
import sys
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

PASS, FAIL, SKIP = [], [], []


class SkipTest(Exception):
    """环境不满足时用这个跳过，而不是 fail。"""


def check(name, fn, *, needs=None):
    if needs:
        for mod in needs:
            try:
                importlib.import_module(mod)
            except ImportError:
                SKIP.append((name, f"缺 {mod}"))
                print(f"  SKIP  {name}（缺 {mod}）")
                return
    t0 = time.perf_counter()
    try:
        fn()
    except SkipTest as e:
        SKIP.append((name, str(e)))
        print(f"  SKIP  {name}（{e}）")
        return
    except Exception as e:  # noqa: BLE001
        FAIL.append((name, f"{type(e).__name__}: {e}"))
        print(f"  FAIL  {name}  {type(e).__name__}: {e}")
        traceback.print_exc(limit=2)
    else:
        ms = (time.perf_counter() - t0) * 1000
        PASS.append(name)
        print(f"  ok    {name}  ({ms:.0f}ms)")


# ── 1. 导入链 ───────────────────────────────────────────────────────────
def t_imports():
    import bso_gi
    import bso_gi.config
    import bso_gi.logger
    import bso_gi.win32.api
    import bso_gi.win32.window

    assert bso_gi.__version__


def t_config():
    from bso_gi.config import AppConfig, DeviceProfile, DeviceStore

    cfg = AppConfig()
    assert cfg.input.backend
    store = DeviceStore(path=os.path.join(ROOT, "logs", "_selftest_devices.json"))
    p = DeviceProfile(exe_name="x.exe", client_size=(1280, 720))
    store.put(p)
    assert store.get(p) is not None
    os.remove(store.path)


def t_tasks_logic():
    from bso_gi.tasks.base import Task, TaskResult, Verb

    class T(Task):
        name = "t"
        label = "t"

        def run(self, ctx):
            return TaskResult.done()

    t = T()
    before = time.time()
    t.schedule(TaskResult.defer(60, "x"))
    assert t.next_run - before >= 59
    assert TaskResult.done().verb is Verb.DONE


def t_registry():
    import importlib.util

    if importlib.util.find_spec("bso_gi.tasks.registry") is None:
        raise AssertionError("registry 不存在")
    from bso_gi.tasks.registry import all_tasks

    reg = all_tasks()
    assert "open_game" in reg and "self_check" in reg


# ── 2. 窗口层（不需要游戏） ─────────────────────────────────────────────
def t_window_enum():
    from bso_gi.win32 import api

    api.set_process_dpi_aware()
    wins = api.enum_windows()
    assert wins, "没枚举到任何窗口"


def t_foreground_rect():
    """前台窗口几何。

    注意：在后台进程 / 窗口切换瞬间，前台窗口可能是空的或客户区为 0。
    这时**跳过**而不是失败——这不是代码问题，环境如此。
    """
    from bso_gi.win32 import api

    hwnd = api.user32.GetForegroundWindow()
    if not hwnd or not api.user32.IsWindow(hwnd):
        raise SkipTest("没有有效的前台窗口")
    r = api.get_client_rect(hwnd)
    if r.width <= 0 or r.height <= 0:
        raise SkipTest(f"前台窗口客户区为空（{r.width}x{r.height}）")
    assert r.width > 0 and r.height > 0
    sx, sy = api.client_to_screen(hwnd, 5, 5)
    bx, by = api.screen_to_client(hwnd, sx, sy)
    assert (bx, by) == (5, 5)


def t_elevation_detect():
    from bso_gi.win32 import api

    v = api.is_process_elevated()
    assert isinstance(v, bool)


# ── 3. 视觉层（需要 opencv） ────────────────────────────────────────────
def t_vision_match():
    import cv2
    import numpy as np

    from bso_gi.capture.frame import Frame
    from bso_gi.vision.match import match_template

    tpl = np.full((40, 100, 3), 200, np.uint8)
    cv2.rectangle(tpl, (2, 2), (97, 37), (0, 0, 0), 2)
    img = np.full((400, 600, 3), 40, np.uint8)
    img[150:190, 250:350] = tpl
    res = match_template(Frame(image=img), tpl, threshold=0.9)
    assert res, "合成图上没匹配到"
    assert abs(res[0].x - 250) <= 2


def t_vision_scaled():
    import cv2
    import numpy as np

    from bso_gi.capture.frame import Frame
    from bso_gi.vision.match import make_scale_range, match_template

    tpl = np.full((30, 80, 3), 180, np.uint8)
    cv2.putText(tpl, "OK", (10, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 2)
    big = cv2.resize(tpl, None, fx=1.2, fy=1.2)
    img = np.full((400, 600, 3), 30, np.uint8)
    img[200:200 + big.shape[0], 300:300 + big.shape[1]] = big
    res = match_template(Frame(image=img), tpl,
                         scales=make_scale_range(0.8, 1.3, 6), threshold=0.75)
    assert res, "缩放匹配失败"


def t_vision_colors():
    import cv2
    import numpy as np

    from bso_gi.capture.frame import Frame
    from bso_gi.vision.colors import bar_fill_ratio, find_color_blobs

    img = np.zeros((100, 300, 3), np.uint8)
    cv2.rectangle(img, (50, 40), (150, 80), (0, 0, 255), -1)
    blobs = find_color_blobs(Frame(image=img), (0, 200, 200), (10, 255, 255), min_area=100)
    assert blobs, "没找到红色块"
    # contour 包边会让 boundingRect 比绘制范围宽 1px，留 ±4 余量
    assert abs(blobs[0][0] - 50) <= 4, f"x={blobs[0][0]}"
    assert abs(blobs[0][2] - 100) <= 4, f"w={blobs[0][2]}"

    bar = np.zeros((20, 200, 3), np.uint8)
    cv2.rectangle(bar, (0, 4), (100, 15), (0, 255, 0), -1)
    r = bar_fill_ratio(Frame(image=bar), (0, 0, 200, 20), (40, 90, 80), (85, 255, 255))
    assert 0.45 <= r <= 0.65, f"填充比例异常 {r}"


def t_frame_blank():
    import numpy as np

    from bso_gi.capture.frame import Frame

    assert Frame(image=np.zeros((50, 50, 3), np.uint8)).is_blank()
    noise = np.random.randint(0, 255, (50, 50, 3), dtype=np.uint8)
    assert not Frame(image=noise).is_blank()


# ── 4. 输入层（不会真的点，只验证构造与能力表） ─────────────────────────
def t_input_backends():
    from bso_gi.input import available_backends

    names = available_backends()
    assert "sendinput" in names
    assert "postmessage" in names


def t_input_caps():
    from bso_gi.input.base import Capabilities
    from bso_gi.input.postmessage import PostMessageBackend
    from bso_gi.input.sendinput import SendInputBackend

    assert PostMessageBackend.capabilities.background
    assert not SendInputBackend.capabilities.background
    assert SendInputBackend.capabilities.wheel
    assert "click" in Capabilities().describe()


# ── 5. 蓝图与模板清单一致性 ─────────────────────────────────────────────
def t_anchors_yaml():
    import yaml

    path = os.path.join(ROOT, "templates", "anchors.yaml")
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    assert isinstance(data, dict) and len(data) > 10
    for k, v in data.items():
        assert "have" in v, f"{k} 缺 have 字段"


def t_blueprints():
    from bso_gi.vision.blueprint import load_blueprints

    bps = load_blueprints(os.path.join(ROOT, "templates", "blueprints.yaml"))
    assert "main_hud" in bps
    assert bps["main_hud"].anchors


def t_task_configs():
    """每个内置任务都要有对应的配置文件。"""
    import bso_gi.tasks.registry as reg

    task_dir = os.path.join(ROOT, "configs", "tasks")
    have = {f.rsplit(".", 1)[0] for f in os.listdir(task_dir)}
    missing = [n for n in reg.all_tasks() if n not in have]
    assert not missing, f"缺配置文件: {missing}"


def t_ocr_digits():
    import cv2
    import numpy as np

    from bso_gi.capture.frame import Frame
    from bso_gi.vision.ocr import DigitMatcher, Ocr, _build_digit_templates

    _build_digit_templates()
    m = DigitMatcher()

    img = np.full((60, 300), 0, np.uint8)
    cv2.putText(img, "480", (8, 46), cv2.FONT_HERSHEY_SIMPLEX, 1.2, 255, 3, cv2.LINE_AA)
    text, conf = m.read(cv2.cvtColor(img, cv2.COLOR_GRAY2BGR))
    assert text.replace("?", "") == "480", f"读到 {text!r}"

    o = Ocr()
    assert o.available, "没有任何 OCR 引擎"
    frame = Frame(image=np.zeros((100, 200, 3), np.uint8))
    assert isinstance(o.read(frame), list)


def t_ocr_engine():
    """有 onnxruntime + PP-OCRv5 模型时，验证真实识别能出字。"""
    import cv2
    import numpy as np

    from bso_gi.capture.frame import Frame
    from bso_gi.vision.ocr import Ocr

    o = Ocr()
    if not o.is_real:
        raise RuntimeError("没有真实 OCR 引擎（只能跑数字兜底）")
    canvas = np.full((120, 500, 3), 240, np.uint8)
    cv2.putText(canvas, "ABCD 5678", (12, 80), cv2.FONT_HERSHEY_SIMPLEX, 1.5,
                (20, 20, 20), 3, cv2.LINE_AA)
    res = o.read(Frame(image=canvas), min_conf=0.3)
    assert res, "识别不到任何文本"
    assert any("5678" in r.text or "ABCD" in r.text for r in res), [r.text for r in res]


def t_ocr_region():
    from bso_gi.vision.ocr_region import RegionOcr

    r = RegionOcr.__new__(RegionOcr)  # 只验证结构，不跑推理
    assert hasattr(r, "read") and hasattr(r, "read_all")


def t_frame_reuse():
    """帧复用语义：同一窗口内复用同一帧，点击后必须失效。"""
    import numpy as np

    from bso_gi.capture.frame import Frame
    from bso_gi.tasks.base import TaskContext

    class Cap:
        calls = 0

        def grab(self):
            Cap.calls += 1
            return Frame(image=np.zeros((20, 20, 3), np.uint8))

        def grab_or_none(self):
            return self.grab()

    class Inp:
        def click(self, *a, **k):
            pass

        def key_press(self, *a, **k):
            pass

    class Log:
        name = "t"

        def debug(self, *a, **k):
            pass

    ctx = TaskContext(capture=Cap(), input_=Inp(),
                      config=type("C", (), {"behavior": None})(),
                      logger=Log(), template_dir=os.path.join(ROOT, "templates"),
                      stop_check=lambda: False)
    a = ctx.frame()
    b = ctx.frame()
    assert a is b, "同窗口应复用同一帧"
    assert Cap.calls == 1, f"应只抓一次，实际 {Cap.calls}"
    ctx.click(5, 5)
    ctx.frame()
    assert Cap.calls == 2, f"点击后应重抓，实际 {Cap.calls}"


# ── 6. 全局配置可读 ─────────────────────────────────────────────────────
def t_hotkey_parse():
    from bso_gi.hotkey import MOD_ALT, MOD_CONTROL, parse_hotkey

    assert parse_hotkey("ctrl+alt+f9") == (MOD_CONTROL | MOD_ALT, 0x78)
    try:
        parse_hotkey("ctrl+nosuch")
    except ValueError:
        pass
    else:
        raise AssertionError("非法热键没有抛错")


def t_combat_config():
    from bso_gi.tasks.combat import CombatConfig

    cfg = CombatConfig()
    assert len(cfg.skill_slots) == 3
    x, y = cfg.px((1920, 1080), (0.5, 0.5))
    assert (x, y) == (960, 540), f"相对坐标换算错: {(x, y)}"
    r = cfg.rect((1920, 1080), (0.1, 0.2, 0.3, 0.4))
    assert r == (192, 216, 576, 432), f"区域换算错: {r}"


# ── 6. 全局配置可读 ─────────────────────────────────────────────────────
def t_app_yaml():
    import yaml

    with open(os.path.join(ROOT, "configs", "app.yaml"), encoding="utf-8") as f:
        data = yaml.safe_load(f)
    assert "capture" in data and "input" in data
    assert "ocr" in data and "hotkey" in data


def main(argv=None) -> int:
    argv = argv or sys.argv[1:]
    print("=" * 70)
    print(f"BsoGI 自测    Python {sys.version.split()[0]}    {ROOT}")
    print("=" * 70)

    print("\n[1] 导入与配置")
    check("导入链", t_imports)
    check("配置读写", t_config, needs=["yaml"])
    check("任务排期逻辑", t_tasks_logic)
    check("任务注册表", t_registry, needs=["yaml"])
    check("app.yaml 可读", t_app_yaml, needs=["yaml"])

    print("\n[2] 窗口层")
    check("窗口枚举", t_window_enum)
    check("前台窗口几何", t_foreground_rect)
    check("提权检测", t_elevation_detect)

    print("\n[3] 视觉层")
    check("模板匹配", t_vision_match, needs=["cv2"])
    check("多倍率匹配", t_vision_scaled, needs=["cv2"])
    check("颜色识别", t_vision_colors, needs=["cv2"])
    check("空白帧判定", t_frame_blank, needs=["cv2"])

    print("\n[4] 输入层")
    check("后端可用性", t_input_backends)
    check("能力表", t_input_caps)
    check("热键解析", t_hotkey_parse)
    check("战斗参数换算", t_combat_config)

    print("\n[4b] OCR")
    check("数字兜底识别", t_ocr_digits, needs=["cv2"])
    check("真实 OCR 引擎", t_ocr_engine, needs=["cv2", "onnxruntime"])
    check("区域 OCR 结构", t_ocr_region, needs=["cv2"])
    check("帧复用语义", t_frame_reuse, needs=["cv2"])

    print("\n[5] 配置一致性")
    check("锚点清单", t_anchors_yaml, needs=["yaml"])
    check("界面蓝图", t_blueprints, needs=["yaml"])
    check("任务配置齐全", t_task_configs, needs=["yaml"])

    print("\n" + "=" * 70)
    total = len(PASS) + len(FAIL) + len(SKIP)
    print(f"通过 {len(PASS)} / {total}    跳过 {len(SKIP)}    失败 {len(FAIL)}")
    if SKIP:
        print("跳过:", "; ".join(f"{n}({r})" for n, r in SKIP))
    if FAIL:
        print("失败:")
        for n, r in FAIL:
            print(f"  - {n}: {r}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
