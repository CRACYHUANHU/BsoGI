"""BsoGI 宣传视频：米色背景 + 左图右文，图片只切换一次。

画布 1920x1080，米色底（#f6f1e7）。
  - 左半边：截图（等比完整显示，不放大裁切）
  - 右半边：标题 + 要点文字（随旁白分段更新，图片不换）

图片只用两张，各出现一次：
    0~35s   白色主题主页 gui_home.png
    35s~结尾 启动器界面 launcher_clean.png

音频：logs/_tts_1..9.mp3（edge-tts 神经网络语音），按段对齐。
"""
from __future__ import annotations

import os
import subprocess
import sys

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG = os.path.join(ROOT, "logs")
OUT = os.path.join(ROOT, "docs", "promo", "BsoGI-promo.mp4")
W, H, FPS = 1920, 1080, 30

FONT_B = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_R = r"C:\Windows\Fonts\msyh.ttc"

BG = (240, 245, 246)       # BGR 米色
CARD = (250, 250, 250)     # 图片卡片底
INK = (32, 28, 22)         # 主文字
INK_DIM = (110, 102, 90)   # 次要文字
ACCENT = (200, 130, 60)    # 强调（BGR 暖橙）


def _ffprobe_dur(path):
    r = subprocess.run([r"F:\comfyui\ffmpeg\bin\ffprobe.exe", "-v", "error",
                        "-show_entries", "format=duration", "-of", "csv=p=0", path],
                       capture_output=True, text=True)
    return float(r.stdout.strip())


def _font(path, size):
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        return ImageFont.load_default()


def _fit_inside(src, box_w, box_h):
    """把图等比缩进 box，返回 (bgr, w, h)。"""
    h, w = src.shape[:2]
    sc = min(box_w / w, box_h / h)
    nw, nh = max(1, int(w * sc)), max(1, int(h * sc))
    return cv2.resize(src, (nw, nh), interpolation=cv2.INTER_AREA), nw, nh


def _right_text(draw, x, y, w, lines):
    """在右侧写多行文字。lines: [(text, size, bold, color)]"""
    for text, size, bold, color in lines:
        f = _font(FONT_B if bold else FONT_R, size)
        draw.text((x, y), text, font=f, fill=color)
        y += size + 26
    return y


def _scene(img_path, title, bullets):
    """画一帧：米色背景 + 左图 + 右文。"""
    # 画一帧：先拼图片，再在上面画字
    canvas = np.full((H, W, 3), BG, np.uint8)

    # 左侧图片卡片
    src = cv2.imread(img_path)
    if src is None:
        src = np.full((900, 1200, 3), 200, np.uint8)
    img, nw, nh = _fit_inside(src, 1080, 760)
    x0 = 70
    y0 = (H - nh) // 2
    cv2.rectangle(canvas, (x0 - 6, y0 - 6), (x0 + nw + 6, y0 + nh + 6),
                  (255, 255, 255), -1)
    canvas[y0:y0 + nh, x0:x0 + nw] = img

    # 右侧文字（PIL 画在 canvas 上）
    pil = Image.fromarray(cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB))
    d = ImageDraw.Draw(pil)

    tx = 1210
    ty = 250
    d.text((tx, ty), title, font=_font(FONT_B, 62), fill=INK)
    ty += 110
    d.rectangle([tx, ty - 24, tx + 90, ty - 16], fill=ACCENT)
    ty += 30
    for b in bullets:
        d.ellipse([tx, ty + 12, tx + 10, ty + 22], fill=ACCENT)
        d.text((tx + 26, ty), b, font=_font(FONT_R, 34), fill=INK)
        ty += 64

    return cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)


# 段定义：
#   ("card", 主标题, 副标题, 语音文件或 None, 额外秒数)
#   ("shot", 图片名, 标题, 要点列表, 语音文件)
SEG = [
    ("card", "BsoGI", "蓝色星原：旅谣 · 自动化助手", "_tts_1.mp3", 0.8),
    ("shot", "gui_home.png", "一键启动游戏", [
        "白色主题主页，选好游戏路径",
        "点「启动」自动进入游戏",
    ], "_tts_2.mp3"),
    ("shot", "gui_home.png", "启动流程", [
        "拉起启动器 → 点「启动游戏」",
        "等窗口就绪 → 点「开始旅程」",
    ], "_tts_3.mp3"),
    ("shot", "gui_home.png", "实时任务", [
        "模板 / 颜色 / 蓝图 / OCR 识别",
        "按预设流程自动执行",
    ], "_tts_4.mp3"),
    ("shot", "gui_home.png", "独立任务", [
        "邮件 / 签到 / 活跃 / 免费礼包",
        "委托选关、开战、结算、连刷",
    ], "_tts_5.mp3"),
    ("shot", "gui_home.png", "操控辅助", [
        "透明叠加层 HUD（置顶、点击穿透）",
        "键鼠录制与回放",
    ], "_tts_6.mp3"),
    ("shot", "gui_home.png", "一条龙", [
        "预检 → 启动游戏 → 开始托管",
        "按顺序自动完成",
    ], "_tts_7.mp3"),
    ("shot", "gui_home.png", "环境检测", [
        "窗口 / 抓图后端 / 输入后端 / 配置",
        "模板采集、窗口标定、离线自测",
    ], "_tts_8.mp3"),
    ("shot", "launcher_clean.png", "启动器", [
        "拉起启动器 → 自动点「启动游戏」",
        "进入游戏后自动点「开始旅程」",
    ], None),
    ("card", "开发完善中 · 欢迎关注",
     "开源免费 · GPL-3.0 · 下周打包发布 · github.com/CRACYHUANHU/BsoGI",
     "_tts_9.mp3", 0.8),
]


def _card(title, subtitle):
    """米色底的标题/结尾卡：居中大字 + 下划线 + 副标题。"""
    canvas = np.full((H, W, 3), BG, np.uint8)
    pil = Image.fromarray(cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB))
    d = ImageDraw.Draw(pil)
    f1 = _font(FONT_B, 110)
    f2 = _font(FONT_R, 40)
    w1 = d.textlength(title, font=f1)
    d.text(((W - w1) / 2, 400), title, font=f1, fill=INK)
    d.rectangle([W // 2 - 90, 600, W // 2 + 90, 606], fill=ACCENT)
    w2 = d.textlength(subtitle, font=f2)
    d.text(((W - w2) / 2, 660), subtitle, font=f2, fill=INK_DIM)
    return cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)


def _silence(ff, dur, path):
    subprocess.run([ff, "-y", "-f", "lavfi", "-t", f"{dur:.3f}",
                    "-i", "anullsrc=r=24000:cl=mono",
                    "-c:a", "pcm_s16le", path],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    ff = r"F:\comfyui\ffmpeg\bin\ffmpeg.exe"
    parts_dir = os.path.join(LOG, "_promo_parts")
    os.makedirs(parts_dir, exist_ok=True)

    video_parts = []
    wavs = []
    total = 0
    for i, seg in enumerate(SEG):
        kind = seg[0]
        if kind == "card":
            _, title, subtitle, wav_name, extra = seg
            if wav_name:
                wav = os.path.join(LOG, wav_name)
                dur = _ffprobe_dur(wav) + 0.6 + extra
            else:
                dur = extra
            frame = _card(title, subtitle)
        else:
            _, img_name, title, bullets, wav_name = seg
            wav = os.path.join(LOG, wav_name) if wav_name else None
            dur = (_ffprobe_dur(wav) + 0.6) if wav else 3.0
            img_path = os.path.join(ROOT, "assets", img_name)
            frame = _scene(img_path, title, bullets)

        n = int(dur * FPS)
        total += n

        part = os.path.join(parts_dir, f"s{i:02d}.mp4")
        cmd = [ff, "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}",
               "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "medium",
               "-crf", "20", "-pix_fmt", "yuv420p", part]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                             stderr=subprocess.PIPE)
        for _ in range(n):
            p.stdin.write(frame.tobytes())
        p.stdin.close()
        err = p.stderr.read().decode("utf-8", "replace")
        if p.wait() != 0:
            print("video part fail", err[-400:])
            return 1
        video_parts.append(part)

        nwav = os.path.join(parts_dir, f"s{i:02d}.wav")
        if wav:
            subprocess.run([ff, "-y", "-f", "lavfi", "-t", f"{dur:.3f}",
                            "-i", "anullsrc=r=24000:cl=mono", "-i", wav,
                            "-filter_complex", "[1:a]apad[a]", "-map", "[a]",
                            "-t", f"{dur:.3f}", "-c:a", "pcm_s16le", nwav],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            _silence(ff, dur, nwav)
        wavs.append(nwav)

    list_v = os.path.join(parts_dir, "v.txt")
    list_a = os.path.join(parts_dir, "a.txt")
    with open(list_v, "w", encoding="utf-8") as f:
        for p in video_parts:
            f.write(f"file '{p.replace(chr(92), '/')}'\n")
    with open(list_a, "w", encoding="utf-8") as f:
        for p in wavs:
            f.write(f"file '{p.replace(chr(92), '/')}'\n")

    cmd = [ff, "-y", "-f", "concat", "-safe", "0", "-i", list_v,
           "-f", "concat", "-safe", "0", "-i", list_a,
           "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
           "-shortest", "-movflags", "+faststart", OUT]
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        print("concat fail", r.stderr.decode("utf-8", "replace")[-500:])
        return 1
    print(f"ok total={total/FPS:.1f}s frames={total} out={os.path.getsize(OUT)//1024}KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
