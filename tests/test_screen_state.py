"""测试：画面状态识别（真实 B 服截图）+ 模板采集工具（只在临时目录写）。

状态样例都在 logs/ 下（logs/ 不进仓库，缺图会自动 skip，不算失败）：

    main_hud  b_game_now5.png / b_ingame2.png / after_task2.png
    menu      b_esc_menu.png / b_after_close.png / step1.png / after_task.png
    mail      b_mail_1.png / b_mail_2.png
    activity  b_f5.png / b_act_after1.png / b_after_popup2.png
    title     b_title_ready.png（OCR 看到「开始旅程」）
    loading   b_title_now.png（启动 logo 画面）

    家园（lead 的实机截图，2026-12-15 加入）：
    home_inside    lead_home_4.png（3D 家园场景，HUD 还在；OCR「离开家园」）
    home_hub       lead_home_center_1.png / lead_home_center_2.png（家园中枢；OCR「建筑管理」等）
    home_farm      lead_farm_1.png / lead_farm_after_close.png（耕作小屋；home_collect_all / home_seed_manage 模板）
    home_feed      lead_feed_1.png / lead_feed_after_add.png（奇波餐桌；home_feed_add 模板）
    harvest_popup  lead_farm_after_collect.png（收获物品弹窗；OCR「收获物品」）

    注意：after_task.png 是 **菜单** 界面，不是主画面；after_task2.png 才是主画面。
    home_inside / home_hub / harvest_popup 靠 OCR 判定，没有真 OCR 引擎时会自动 skip。

模板采集工具那部分把 --template-dir / --anchors 指到临时目录，不碰真实的
templates/anchors.yaml；结束时核对测试专用的那几个名字没有出现在真实目录里
（templates/ 是共享目录，队友可能同时在加模板，所以不比对整文件哈希）。

用法::

    E:\\sd-stack\\venv310\\Scripts\\python.exe tests/test_screen_state.py
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (ROOT, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    import cv2
    import numpy as np
except ImportError as e:  # pragma: no cover
    print(f"跳过：没装 opencv/numpy（{e}）")
    sys.exit(0)

import yaml

from bso_gi.capture.frame import Frame
from bso_gi.vision.ocr import Ocr
from bso_gi.vision.screen_state import (
    OCR_RULES,
    RULES,
    STATE_LABELS,
    ScreenStateDetector,
    detect_state,
    load_anchors,
)

try:
    import tempdir as _td
except Exception:  # pragma: no cover
    _td = None

LOGS = os.path.join(ROOT, "logs")
TEMPLATES = os.path.join(ROOT, "templates")
REAL_ANCHORS = os.path.join(TEMPLATES, "anchors.yaml")


def _load_collect_module():
    path = os.path.join(ROOT, "devtools", "collect_templates.py")
    spec = importlib.util.spec_from_file_location("bso_collect_templates", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _tmpdir():
    if _td is not None:
        return _td.tempdir("bso_state_")
    return tempfile.mkdtemp(prefix="bso_state_")


def _run_collect(collect, argv):
    """跑 collect_templates.main(argv)，把它的打印攒起来，返回 (退出码, 输出)。"""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = collect.main(argv)
    return rc, buf.getvalue()


def main() -> int:
    fails = 0
    t_all = time.perf_counter()

    def check(name, cond, detail=""):
        nonlocal fails
        if cond:
            print(f"  ok    {name}")
        else:
            fails += 1
            print(f"  FAIL  {name}  {detail}")

    print("画面状态识别 + 模板采集工具")
    print("-" * 62)

    # 真实目录里本来就不该有下面这些「测试专用」名字；结束时据此核对没被写进去
    test_only_names = ("new_home_btn", "dry_run_only", "bad_box")

    # ── 0. 识别器 / 配置 ────────────────────────────────────────────────
    print("识别器与配置")
    ocr = Ocr(prefer="auto")
    detector = ScreenStateDetector(ocr=ocr)
    print(f"  OCR 引擎: {ocr.name}（真 OCR = {ocr.is_real}）")
    print(f"  模板规则顺序: {[r.state for r in RULES]}")
    print(f"  OCR 规则顺序: {[r.state for r in OCR_RULES]}")
    for st in ("main_hud", "menu", "mail", "activity", "title", "loading",
               "home_inside", "home_hub", "home_farm", "home_feed", "harvest_popup",
               "unknown"):
        check(f"STATE_LABELS 有 {st}", st in STATE_LABELS, str(STATE_LABELS.get(st)))

    if os.path.exists(REAL_ANCHORS):
        anchors = load_anchors(REAL_ANCHORS)
        registered = ("hud_minimap", "menu_btn_mail", "menu_btn_activity",
                      "mail_claim_all", "mail_delete_all", "home_collect_all",
                      "home_seed_manage", "home_feed", "home_feed_add")
        for name in registered:
            entry = anchors.get(name)
            if not isinstance(entry, dict):
                continue
            spec = detector.spec_for(name)
            exp_scales = tuple(sorted(float(s) for s in entry.get("scales", (0.9, 1.0, 1.1))))
            exp_thr = float(entry.get("threshold", 0.85))
            check(
                f"spec_for({name}) 读 anchors 的 scales/threshold",
                tuple(spec.scales) == exp_scales and abs(spec.threshold - exp_thr) < 1e-9,
                f"得到 {spec.scales} / {spec.threshold}，anchors {exp_scales} / {exp_thr}",
            )
        for name in ("activity_page", "home_feed_add"):
            if isinstance(anchors.get(name), dict):
                continue
            spec = detector.spec_for(name)
            check(f"{name} 不在 anchors 时用默认 scales/threshold",
                  tuple(spec.scales) == (0.9, 1.0, 1.1) and abs(spec.threshold - 0.85) < 1e-9,
                  f"{spec.scales} / {spec.threshold}")

    # ── 1. 各界面真实截图 ───────────────────────────────────────────────
    print("\n各界面样例")
    samples = [
        ("main_hud", ["b_game_now5.png", "b_ingame2.png", "after_task2.png"]),
        ("menu", ["b_esc_menu.png", "b_after_close.png", "step1.png", "after_task.png"]),
        ("mail", ["b_mail_1.png", "b_mail_2.png"]),
        ("activity", ["b_f5.png", "b_act_after1.png", "b_after_popup2.png"]),
        ("home_inside", ["lead_home_4.png"]),
        ("home_hub", ["lead_home_center_1.png", "lead_home_center_2.png"]),
        ("home_farm", ["lead_farm_1.png", "lead_farm_after_close.png"]),
        ("home_feed", ["lead_feed_1.png", "lead_feed_after_add.png"]),
        ("harvest_popup", ["lead_farm_after_collect.png"]),
    ]
    allowed_evidence = {
        "main_hud": {"hud_minimap"},
        "menu": {"menu_btn_mail", "menu_btn_activity"},
        "mail": {"mail_claim_all", "mail_delete_all"},
        "activity": {"activity_page"},
        "home_inside": {"离开家园", "唤回奇波", "动作表情"},
        "home_hub": {"建筑管理", "货品出售", "闪亮奇珍", "奇波管理", "奇波牧场"},
        "home_farm": {"home_collect_all", "home_seed_manage", "耕作小屋"},
        "home_feed": {"home_feed_add", "home_feed", "奇波餐桌"},
        "harvest_popup": {"收获物品"},
    }
    required_evidence = {
        "main_hud": {"hud_minimap"},
        "menu": {"menu_btn_mail", "menu_btn_activity"},
        "home_inside": {"离开家园"},
    }
    allowed_kinds = {
        "main_hud": {"template"}, "menu": {"template"},
        "mail": {"template"}, "activity": {"template"},
        "home_inside": {"ocr"}, "home_hub": {"ocr"}, "harvest_popup": {"ocr"},
        "home_farm": {"template", "ocr"}, "home_feed": {"template", "ocr"},
    }
    ocr_only_states = {"home_inside", "home_hub", "harvest_popup"}
    results = {}
    for expected, names in samples:
        for name in names:
            if expected in ocr_only_states and not ocr.is_real:
                print(f"  skip  {name}（没有真 OCR 引擎，{expected} 靠 OCR）")
                continue
            path = os.path.join(LOGS, name)
            if not os.path.exists(path):
                print(f"  skip  {name}（logs 里没有这张图）")
                continue
            img = cv2.imread(path)
            if img is None:
                check(f"{name} 读图", False, f"cv2 读不了 {path}")
                continue
            t0 = time.perf_counter()
            state, conf, ev = detector.detect(Frame(image=img))
            dt = time.perf_counter() - t0
            results[name] = (state, conf, ev)
            ev_names = {e.name for e in ev}
            ev_kinds = {e.kind for e in ev}
            check(
                f"{name} -> {expected} (conf={conf:.3f}, {dt:.2f}s)",
                state == expected,
                f"得到 {state}，证据 {[e.describe() for e in ev]}",
            )
            check(f"{name} 置信度在 0.8~1.0", 0.8 <= conf <= 1.0, f"{conf}")
            check(
                f"{name} 证据类型与归属正确",
                bool(ev) and ev_kinds <= allowed_kinds[expected]
                and ev_names <= allowed_evidence[expected],
                str([e.describe() for e in ev]),
            )
            if expected in required_evidence:
                check(
                    f"{name} 证据含关键项 {sorted(required_evidence[expected])}",
                    required_evidence[expected] <= ev_names,
                    str(sorted(ev_names)),
                )
            check(
                f"{name} 每个命中分数 >= 阈值",
                bool(ev) and all(e.score >= e.threshold - 1e-9 for e in ev),
                str([e.describe() for e in ev]),
            )
            mean = sum(e.score for e in ev) / len(ev) if ev else 0.0
            check(f"{name} 置信度 = 证据均值", abs(conf - mean) < 1e-3, f"{conf} vs {mean:.4f}")
            # 返回的 Evidence 字段要完整
            check(
                f"{name} evidence.box 是 4 个整数",
                all(len(e.box) == 4 and all(isinstance(v, int) for v in e.box) for e in ev),
                str([e.box for e in ev]),
            )

    print("\nafter_task.png 陷阱（菜单，不是主画面）")
    if "after_task.png" in results:
        state, _conf, ev = results["after_task.png"]
        check("after_task.png 是菜单", state == "menu", f"得到 {state}")
        check("after_task.png 没命中 hud_minimap",
              "hud_minimap" not in {e.name for e in ev}, str([e.describe() for e in ev]))
    else:
        print("  skip  after_task.png（logs 里没有这张图）")

    print("\n家园状态陷阱（文字重叠，顺序不能乱）")
    if "lead_farm_after_collect.png" in results:
        st, _conf, ev = results["lead_farm_after_collect.png"]
        check("收获弹窗（也含「耕作小屋」字样）判成 harvest_popup 而不是 home_farm",
              st == "harvest_popup", f"得到 {st}，证据 {[e.describe() for e in ev]}")
    if "lead_home_center_1.png" in results:
        st, _conf, ev = results["lead_home_center_1.png"]
        check("家园中枢（底部有「耕作小屋 / 奇波餐桌」）判成 home_hub",
              st == "home_hub", f"得到 {st}，证据 {[e.describe() for e in ev]}")
    if "lead_home_4.png" in results:
        st, _conf, ev = results["lead_home_4.png"]
        check("3D 家园场景（HUD 还在）判成 home_inside 而不是 main_hud",
              st == "home_inside" and "hud_minimap" not in {e.name for e in ev},
              f"得到 {st}，证据 {[e.describe() for e in ev]}")
    if not any(k.startswith("lead_home") for k in results):
        print("  skip  home 样例断言（logs 里没有 lead_home*.png，或没有真 OCR 引擎）")

    # ── 2. 标题 / 加载 / 未知 ───────────────────────────────────────────
    print("\n标题 / 加载 / 未知")
    title_ready = os.path.join(LOGS, "b_title_ready.png")
    if os.path.exists(title_ready):
        img = cv2.imread(title_ready)
        state, conf, ev = detector.detect(Frame(image=img))
        if ocr.is_real:
            check(f"b_title_ready.png -> title (conf={conf:.3f})", state == "title",
                  f"得到 {state}，证据 {[e.describe() for e in ev]}")
            check("title 证据来自 OCR 且命中「开始旅程」",
                  any(e.kind == "ocr" and e.name == "开始旅程" and "开始旅程" in e.text
                      for e in ev),
                  str([e.describe() for e in ev]))
            check("title 置信度 >= 0.6", 0.6 <= conf <= 1.0, f"{conf}")
        else:
            print("  skip  title 断言（本机没有真 OCR 引擎，只有 digits 兜底）")
            check("b_title_ready.png 没被模板误报", state in ("title", "loading", "unknown"),
                  f"得到 {state}")
    else:
        print("  skip  b_title_ready.png（logs 里没有这张图）")

    title_now = os.path.join(LOGS, "b_title_now.png")
    if os.path.exists(title_now):
        img = cv2.imread(title_now)
        state, conf, ev = detector.detect(Frame(image=img))
        check(f"b_title_now.png -> loading (conf={conf:.3f})", state == "loading",
              f"得到 {state}，证据 {[e.describe() for e in ev]}")
        check("loading 证据是启发式且置信度在 0~1",
              bool(ev) and ev[0].kind == "heuristic" and 0 < conf <= 1,
              str([e.describe() for e in ev]))
    else:
        print("  skip  b_title_now.png（logs 里没有这张图）")

    rng = np.random.RandomState(20261116)
    noise_img = rng.randint(0, 255, (480, 640, 3), dtype=np.uint8)
    state, conf, ev = detector.detect(Frame(image=noise_img))
    check("随机噪声 -> unknown", state == "unknown" and conf == 0.0 and ev == [],
          f"{state} {conf} {[e.describe() for e in ev]}")

    state, conf, ev = detect_state(Frame(image=noise_img), use_ocr=False)
    check("detect_state() 便捷入口：噪声 -> unknown",
          state == "unknown" and isinstance(conf, float) and 0.0 <= conf <= 1.0,
          f"{state} {conf}")

    black = Frame(image=np.zeros((240, 320, 3), np.uint8))
    state, conf, ev = detector.detect(black)
    check("纯黑画面 -> unknown（不误报 loading）", state == "unknown", f"得到 {state}")

    tmp = _tmpdir()
    empty_dir = os.path.join(tmp, "empty_templates")
    os.makedirs(empty_dir)
    det_empty = ScreenStateDetector(template_dir=empty_dir, use_ocr=False)
    state, conf, ev = det_empty.detect(Frame(image=noise_img))
    check("模板 / anchors 全缺时返回 unknown 不抛异常",
          state == "unknown" and ev == [], f"得到 {state}")

    # ── 3. 模板采集工具（临时目录）──────────────────────────────────────
    print("\n模板采集工具（临时目录）")
    collect = _load_collect_module()
    tpl_dir = os.path.join(tmp, "templates")
    os.makedirs(tpl_dir)
    tmp_anchors = os.path.join(tpl_dir, "anchors.yaml")
    seed = {
        "menu_btn_mail": {"have": False, "desc": "旧描述", "threshold": 0.85},
        "menu_btn_activity": {"have": True, "desc": "旧活动", "scales": [1.0],
                              "threshold": 0.8},
    }
    with open(tmp_anchors, "w", encoding="utf-8") as f:
        yaml.safe_dump(seed, f, allow_unicode=True, sort_keys=False)

    shot = os.path.join(LOGS, "b_esc_menu.png")
    if os.path.exists(shot):
        rc, out = _run_collect(collect, [
            "--src", shot, "--name", "menu_btn_mail", "--box", "250,82,72,68",
            "--desc", "菜单顶部信封（采集测试）", "--scales", "0.9,1.0,1.1",
            "--template-dir", tpl_dir,
        ])
        check("单张采集退出码 0", rc == 0, f"rc={rc} 输出={out!r}")
        out_png = os.path.join(tpl_dir, "menu_btn_mail.png")
        check("模板图已保存", os.path.exists(out_png), out_png)
        src_img = cv2.imread(shot)
        got = cv2.imread(out_png) if os.path.exists(out_png) else None
        check("模板图尺寸 = 72x68",
              got is not None and got.shape[1] == 72 and got.shape[0] == 68,
              str(getattr(got, "shape", None)))
        check("模板图像素 = 原截图对应框",
              got is not None and np.array_equal(got, src_img[82:82 + 68, 250:250 + 72]), "")
        a = collect.load_anchors(tmp_anchors)
        entry = a.get("menu_btn_mail", {})
        check("anchors: have -> true", entry.get("have") is True, str(entry))
        check("anchors: desc 已更新", entry.get("desc") == "菜单顶部信封（采集测试）", str(entry))
        check("anchors: scales 已更新", entry.get("scales") == [0.9, 1.0, 1.1], str(entry))
        check("anchors: 未传的 threshold 保留原值", entry.get("threshold") == 0.85, str(entry))

        manifest = {
            "src": "logs/b_esc_menu.png",
            "items": [
                {"name": "menu_btn_activity", "box": [1430, 15, 95, 95],
                 "desc": "菜单顶部活动", "scales": "0.9,1.0,1.1"},
                {"name": "new_home_btn", "box": [700, 950, 100, 80],
                 "desc": "新模板（默认 scales）"},
                {"name": "bad_box", "box": [1900, 1000, 100, 100]},
            ],
        }
        manifest_path = os.path.join(tmp, "manifest.json")
        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
        rc, out = _run_collect(collect, ["--manifest", manifest_path, "--template-dir", tpl_dir])
        check("批量清单有失败条目 -> 退出码 1", rc == 1, f"rc={rc}")
        check("批量: 失败原因有打印出来", "bad_box" in out and "框超出图像范围" in out, out[:400])
        a = collect.load_anchors(tmp_anchors)
        act = a.get("menu_btn_activity", {})
        check("批量: 相对 src 按项目根解析 + 已有项更新 desc/scales",
              os.path.exists(os.path.join(tpl_dir, "menu_btn_activity.png"))
              and act.get("have") is True and act.get("desc") == "菜单顶部活动"
              and act.get("scales") == [0.9, 1.0, 1.1], str(act))
        check("批量: 未传的 threshold 保留原值 0.8", act.get("threshold") == 0.8, str(act))
        new = a.get("new_home_btn", {})
        check("批量: 新项自动登记 have/desc/scales/threshold",
              new.get("have") is True and new.get("desc") == "新模板（默认 scales）"
              and new.get("scales") == [0.9, 1.0, 1.1]
              and new.get("threshold") == 0.85, str(new))
        check("批量: 失败条目不进 anchors、不写 png",
              "bad_box" not in a and not os.path.exists(os.path.join(tpl_dir, "bad_box.png")),
              str(sorted(a)))

        det_tmp = ScreenStateDetector(template_dir=tpl_dir, use_ocr=False)
        state, conf, ev = det_tmp.detect(Frame(image=cv2.imread(shot)))
        check("临时目录采集的两个菜单模板 -> menu",
              state == "menu" and conf > 0.9,
              f"得到 {state} conf={conf} {[e.describe() for e in ev]}")

        before = _sha256(tmp_anchors)
        dry, _out = _run_collect(collect, [
            "--src", shot, "--name", "dry_run_only", "--box", "250,82,72,68",
            "--template-dir", tpl_dir, "--dry-run",
        ])
        check("dry-run: 退出码 0 且不写文件",
              dry == 0 and not os.path.exists(os.path.join(tpl_dir, "dry_run_only.png"))
              and "dry_run_only" not in collect.load_anchors(tmp_anchors),
              f"rc={dry}")
        bad, _out = _run_collect(collect, [
            "--src", shot, "--name", "../evil", "--box", "0,0,10,10",
            "--template-dir", tpl_dir,
        ])
        check("非法模板名被拒绝且不动 anchors",
              bad == 1 and _sha256(tmp_anchors) == before, f"rc={bad}")
    else:
        print("  skip  模板采集工具断言（logs 里没有 b_esc_menu.png）")

    # ── 4. 只读保护 ─────────────────────────────────────────────────────
    print("\n只读保护（采集工具只写了临时目录，没碰真实的 templates/）")
    # 说明：logs/ 和 templates/ 是共享工作目录，队友可能同时在加模板，
    # 所以这里不比对整文件哈希，只核对「测试专用名字」没有出现在真实目录里。
    real_after = load_anchors(REAL_ANCHORS) if os.path.exists(REAL_ANCHORS) else {}
    leaked = [n for n in test_only_names if n in real_after]
    check("真实 anchors.yaml 没有被写入测试条目", not leaked, str(leaked))
    check("真实 menu_btn_mail 的 desc 没被测试改掉",
          (real_after.get("menu_btn_mail") or {}).get("desc") != "菜单顶部信封（采集测试）",
          str((real_after.get("menu_btn_mail") or {}).get("desc")))
    leaked_png = [n for n in test_only_names
                  if os.path.exists(os.path.join(TEMPLATES, f"{n}.png"))]
    check("真实 templates/ 里没有测试生成的 png", not leaked_png, str(leaked_png))

    print("-" * 62)
    print(f"总耗时 {time.perf_counter() - t_all:.1f}s")
    print("全部通过" if fails == 0 else f"{fails} 个失败")
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
