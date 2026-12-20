"""大世界 YOLO 样本采集 / 预标注工具（不启动游戏）。

用法：
    # 1) 从已有整屏截图/目录收集样本（生成空预标注列表）
    python devtools/collect_yolo_samples.py --source logs/real --out logs/yolo_dataset

    # 2) 当前游戏窗口截 N 张（游戏需已在运行；本工具不会启动游戏）
    python devtools/collect_yolo_samples.py --window --count 20 --interval 1.0

    # 3) 用已注册的 YOLO 模型做预标注（模型权重放到 models/yolo/*.onnx）
    python devtools/collect_yolo_samples.py --source logs/real --out logs/yolo_dataset \
        --model overworld_v1

输出：
    <out>/images/*.png              样本整屏图（保留原图，不裁剪 UID）
    <out>/prelabels.jsonl           每行 {image,width,height,detections:[{cls,conf,box,center}]}
    <out>/labels/*.txt              可选 YOLO 标注文件（归一化 cx cy w h class_id；空文件=负样本）
    <out>/dataset.yaml              Ultralytics 数据集描述（names 来自模型注册表/默认类别）
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

IMG_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")


def _rel(p: str) -> str:
    try:
        return os.path.relpath(p, ROOT)
    except ValueError:
        return p
DEFAULT_CLASSES = [
    "ore", "tree", "chest", "egg", "shiny", "enemy", "mechanism", "teleport", "interact",
]


def collect_source_images(sources: list[str]) -> list[str]:
    out: list[str] = []
    for src in sources:
        if os.path.isfile(src):
            if src.lower().endswith(IMG_EXTS):
                out.append(os.path.abspath(src))
        elif os.path.isdir(src):
            for fn in sorted(os.listdir(src)):
                p = os.path.join(src, fn)
                if os.path.isfile(p) and fn.lower().endswith(IMG_EXTS):
                    out.append(os.path.abspath(p))
    seen: set[str] = set()
    uniq: list[str] = []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def _unique_path(directory: str, filename: str) -> str:
    stem, ext = os.path.splitext(filename)
    dst = os.path.join(directory, filename)
    n = 1
    while os.path.exists(dst):
        dst = os.path.join(directory, f"{stem}_{n}{ext}")
        n += 1
    return dst


def _capture_window(count: int, interval: float, images_dir: str) -> list[tuple[str, str]]:
    """当前游戏窗口截 count 张（只抓图，不启动/不操作游戏）。返回 [(image_path, filename)]。"""
    import cv2
    from bso_gi.capture import ScreenCapture
    from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

    w = find_game_window(AZUR_PROMILIA)
    if not w:
        raise RuntimeError("没有找到运行中的游戏窗口（本工具不会启动游戏）")
    saved: list[tuple[str, str]] = []
    with ScreenCapture(w.hwnd) as cap:
        for i in range(max(1, int(count))):
            frame = cap.grab()
            name = f"capture_{time.strftime('%Y%m%d_%H%M%S')}_{i:03d}.png"
            dst = _unique_path(images_dir, name)
            cv2.imwrite(dst, frame.image)
            saved.append((dst, os.path.basename(dst)))
            print(f"  captured {_rel(dst)} ({frame.image.shape[1]}x{frame.image.shape[0]})")
            if i + 1 < count and interval > 0:
                time.sleep(interval)
    return saved


def write_dataset_yaml(out_dir: str, class_names: list[str]) -> str:
    import yaml

    path = os.path.join(out_dir, "dataset.yaml")
    data = {
        "path": out_dir.replace("\\", "/"),
        "train": "images",
        "val": "images",
        "names": {i: n for i, n in enumerate(class_names)},
    }
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
    return path


def _normalized_yolo_lines(dets: list[dict], width: int, height: int) -> list[str]:
    lines: list[str] = []
    for d in dets:
        b = d.get("box") or [0, 0, 0, 0]
        x, y, w, h = [float(v) for v in b[:4]]
        if w <= 0 or h <= 0 or width <= 0 or height <= 0:
            continue
        cx, cy = (x + w / 2.0) / width, (y + h / 2.0) / height
        lines.append(f"{int(d.get('cls_id', 0))} {cx:.6f} {cy:.6f} {w / width:.6f} {h / height:.6f}")
    return lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser("collect-yolo-samples")
    ap.add_argument("--source", action="append", default=[], help="已有整屏截图文件或目录（可多次）")
    ap.add_argument("--out", default=os.path.join(ROOT, "logs", "yolo_dataset"))
    ap.add_argument("--window", action="store_true", help="从当前运行中的游戏窗口抓图（不启动游戏）")
    ap.add_argument("--count", type=int, default=10, help="--window 抓图张数")
    ap.add_argument("--interval", type=float, default=1.0, help="--window 抓图间隔秒")
    ap.add_argument("--model", default="", help="用已注册 YOLO 模型预标注（如 overworld_v1）")
    ap.add_argument("--no-labels-dir", action="store_true", help="不生成 labels/*.txt")
    ap.add_argument("--class-names", default="", help="逗号分隔类别名（覆盖 dataset.yaml）")
    args = ap.parse_args(argv)

    out_dir = os.path.abspath(args.out)
    images_dir = os.path.join(out_dir, "images")
    labels_dir = os.path.join(out_dir, "labels")
    os.makedirs(images_dir, exist_ok=True)
    if not args.no_labels_dir:
        os.makedirs(labels_dir, exist_ok=True)

    rows: list[tuple[str, str]] = []  # (image_path, filename)
    if args.window:
        rows += _capture_window(args.count, args.interval, images_dir)
    for src in collect_source_images(args.source):
        dst = _unique_path(images_dir, os.path.basename(src))
        shutil.copy2(src, dst)
        rows.append((dst, os.path.basename(dst)))

    # 类别名：CLI > 模型注册表 > 默认
    class_names = [x.strip() for x in args.class_names.split(",") if x.strip()] or list(DEFAULT_CLASSES)
    detector = None
    detector_err = ""
    if args.model:
        try:
            from bso_gi.vision.yolo import get_registry
            reg = get_registry()
            detector = reg.detector(args.model)
            spec = detector.spec
            if spec.class_names and not args.class_names:
                class_names = list(spec.class_names)
        except Exception as e:  # noqa: BLE001
            detector_err = str(e)
            print(f"[warn] 预标注模型不可用，改用空预标注: {detector_err}")

    import cv2

    prelabels_path = os.path.join(out_dir, "prelabels.jsonl")
    n_det = 0
    with open(prelabels_path, "w", encoding="utf-8") as pf:
        for img_path, fname in rows:
            im = cv2.imread(img_path)
            if im is None:
                print(f"[warn] 读不到图片，跳过: {img_path}")
                continue
            h, w = im.shape[:2]
            dets: list[dict] = []
            if detector is not None:
                try:
                    dets = [d.to_dict() for d in detector.detect(im)]
                except Exception as e:  # noqa: BLE001
                    print(f"[warn] 预标注失败（{fname}）: {e}")
            n_det += len(dets)
            rec = {"image": f"images/{fname}", "width": int(w), "height": int(h),
                   "detections": dets}
            pf.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if not args.no_labels_dir:
                stem = os.path.splitext(fname)[0]
                with open(os.path.join(labels_dir, stem + ".txt"), "w", encoding="utf-8") as lf:
                    lines = _normalized_yolo_lines(dets, w, h)
                    if lines:
                        lf.write("\n".join(lines) + "\n")

    yaml_path = write_dataset_yaml(out_dir, class_names)
    print(f"样本图: {len(rows)} 张 → {_rel(images_dir)}")
    print(f"预标注: {n_det} 个框 → {_rel(prelabels_path)}"
          + (f"（模型 {args.model}）" if detector is not None else "（空列表，待人工/模型预标注）"))
    print(f"数据集配置: {_rel(yaml_path)}（{len(class_names)} 类: {', '.join(class_names)}）")
    if args.model and detector is None:
        print(f"[warn] {detector_err}")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
