"""深色主题：配色 + ttk 样式。

深色底 + 圆角卡片 + 左侧导航。
Tk 没有原生圆角，但用「深色底 + 卡片色块 + 无边框按钮 + 亮色强调」能做出接近的观感。

配色：
    背景   #1b1b1f   卡片 #25252b   导航 #1e1e23
    文字   #e8e8ec   次要 #9a9aa5   强调 #3fb950（绿）/ #4c8dff（蓝）
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

# ── 配色 ────────────────────────────────────────────────────────────────
BG = "#1b1b1f"          # 主背景
CARD = "#25252b"        # 卡片背景
CARD_HI = "#2d2d34"     # 卡片悬停
NAV = "#1e1e23"         # 左侧导航
NAV_ACTIVE = "#2a2a31"  # 导航选中
TEXT = "#e8e8ec"        # 主文字
TEXT_DIM = "#9a9aa5"    # 次要文字
TEXT_FAINT = "#6b6b75"  # 更淡
ACCENT = "#4c8dff"      # 强调蓝
ACCENT_HOVER = "#6aa1ff"
GREEN = "#3fb950"       # 成功绿
RED = "#e5534b"         # 停止红
BORDER = "#33333b"      # 边框


def apply(root: tk.Tk) -> ttk.Style:
    """把深色主题套到 root 上。返回 ttk.Style 供进一步微调。"""
    style = ttk.Style(root)

    # 全局默认：所有 tk.Text 都深色（option_add 只管创建时没显式给的选项）
    root.option_add("*Text.background", CARD)
    root.option_add("*Text.foreground", TEXT)
    root.option_add("*Text.insertBackground", TEXT)
    root.option_add("*Text.selectBackground", ACCENT)
    root.option_add("*Text.selectForeground", "#ffffff")
    root.option_add("*Text.highlightThickness", 0)
    root.option_add("*Text.relief", "flat")
    # Listbox（下拉列表/任务列表里可能用到）
    root.option_add("*Listbox.background", CARD)
    root.option_add("*Listbox.foreground", TEXT)
    root.option_add("*Listbox.selectBackground", ACCENT)
    root.option_add("*Listbox.selectForeground", "#ffffff")

    # 基础：clam 主题最容易改颜色（vista 主题颜色改不动）
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    root.configure(bg=BG)

    # 通用
    style.configure(".", background=BG, foreground=TEXT,
                    fieldbackground=CARD, borderwidth=0, focuscolor=BG)
    style.configure("TFrame", background=BG)
    style.configure("Card.TFrame", background=CARD)
    style.configure("Nav.TFrame", background=NAV)

    style.configure("TLabel", background=BG, foreground=TEXT)
    style.configure("Dim.TLabel", background=BG, foreground=TEXT_DIM)
    style.configure("Card.TLabel", background=CARD, foreground=TEXT)
    style.configure("CardDim.TLabel", background=CARD, foreground=TEXT_DIM)
    style.configure("Title.TLabel", background=BG, foreground=TEXT,
                    font=("Microsoft YaHei UI", 16, "bold"))
    style.configure("Section.TLabel", background=CARD, foreground=TEXT,
                    font=("Microsoft YaHei UI", 11, "bold"))

    # 按钮：扁平、圆角感（Tk 没有真圆角，用 padding + 无浮雕实现）
    style.configure("TButton", background=CARD, foreground=TEXT,
                    borderwidth=0, relief="flat", padding=(14, 8),
                    font=("Microsoft YaHei UI", 10))
    style.map("TButton",
              background=[("active", CARD_HI), ("pressed", BORDER)],
              foreground=[("disabled", TEXT_FAINT)])

    # 强调按钮（开始托管）
    style.configure("Accent.TButton", background=ACCENT, foreground="#ffffff",
                    borderwidth=0, relief="flat", padding=(16, 8),
                    font=("Microsoft YaHei UI", 10, "bold"))
    style.map("Accent.TButton",
              background=[("active", ACCENT_HOVER), ("disabled", "#33415c")],
              foreground=[("disabled", TEXT_FAINT)])

    # 危险按钮（停止）
    style.configure("Danger.TButton", background="#3a2528", foreground="#ff8a80",
                    borderwidth=0, relief="flat", padding=(16, 8),
                    font=("Microsoft YaHei UI", 10, "bold"))
    style.map("Danger.TButton",
              background=[("active", "#4a2e32"), ("disabled", "#2a2022")],
              foreground=[("disabled", TEXT_FAINT)])

    # 左侧导航按钮
    style.configure("Nav.TButton", background=NAV, foreground=TEXT_DIM,
                    borderwidth=0, relief="flat", padding=(18, 12),
                    anchor="w", font=("Microsoft YaHei UI", 11))
    style.map("Nav.TButton",
              background=[("active", NAV_ACTIVE)],
              foreground=[("active", TEXT)])
    style.configure("NavActive.TButton", background=NAV_ACTIVE, foreground=TEXT,
                    borderwidth=0, relief="flat", padding=(18, 12),
                    anchor="w", font=("Microsoft YaHei UI", 11, "bold"))
    style.map("NavActive.TButton",
              background=[("active", NAV_ACTIVE)],
              foreground=[("active", TEXT)])

    # 输入框
    style.configure("TEntry", fieldbackground=CARD, foreground=TEXT,
                    insertcolor=TEXT, borderwidth=0, padding=6)
    style.map("TEntry", fieldbackground=[("focus", CARD_HI)])

    style.configure("TCombobox", fieldbackground=CARD, foreground=TEXT,
                    background=CARD, arrowcolor=TEXT_DIM, borderwidth=0,
                    padding=4, selectbackground=CARD, selectforeground=TEXT)
    style.map("TCombobox",
              fieldbackground=[("readonly", CARD), ("active", CARD),
                               ("focus", CARD)],
              foreground=[("readonly", TEXT), ("active", TEXT)],
              background=[("readonly", CARD), ("active", CARD_HI)],
              selectbackground=[("readonly", CARD)],
              selectforeground=[("readonly", TEXT)])
    # clam 的 readonly Combobox 走的是 field 元素，只配 TCombobox 不够，
    # 还得把 Combobox.field / Combobox.textarea 也配了，否则还是白底
    style.configure("Combobox.field", background=CARD, fieldbackground=CARD,
                    foreground=TEXT, bordercolor=BORDER, lightcolor=BORDER,
                    darkcolor=BORDER)
    style.configure("Combobox.textarea", background=CARD, foreground=TEXT,
                    fieldbackground=CARD, bordercolor=BORDER)
    style.map("Combobox.field", background=[("readonly", CARD)],
              fieldbackground=[("readonly", CARD)],
              foreground=[("readonly", TEXT)])
    # 下拉列表（Combobox 的 popup）
    style.configure("TComboboxListbox", background=CARD, foreground=TEXT,
                    selectbackground=ACCENT, selectforeground="#ffffff",
                    borderwidth=0)
    root.option_add("*TCombobox*Listbox.background", CARD)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
    root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")

    # Treeview（任务列表）
    style.configure("Treeview", background=CARD, foreground=TEXT,
                    fieldbackground=CARD, borderwidth=0, rowheight=28,
                    font=("Microsoft YaHei UI", 10))
    style.configure("Treeview.Heading", background=NAV, foreground=TEXT_DIM,
                    borderwidth=0, relief="flat", font=("Microsoft YaHei UI", 10, "bold"))
    style.map("Treeview",
              background=[("selected", ACCENT)],
              foreground=[("selected", "#ffffff")])
    style.map("Treeview.Heading", background=[("active", NAV_ACTIVE)])

    # 滚动条
    style.configure("TScrollbar", background=CARD, troughcolor=BG,
                    borderwidth=0, arrowcolor=TEXT_FAINT)
    style.map("TScrollbar", background=[("active", CARD_HI)])

    # LabelFrame
    style.configure("TLabelframe", background=CARD, foreground=TEXT,
                    borderwidth=0, relief="flat")
    style.configure("TLabelframe.Label", background=CARD, foreground=TEXT_DIM,
                    font=("Microsoft YaHei UI", 10))

    return style


# ── 纯 tk 组件辅助（Text / Canvas 这些不受 ttk style 影响）─────────────
def text_widget(parent, **kw) -> tk.Text:
    """深色 Text：统一的配色和边框。"""
    opts = dict(bg=CARD, fg=TEXT, insertbackground=TEXT,
                relief="flat", borderwidth=0, highlightthickness=0,
                font=("Consolas", 10), wrap="word", padx=10, pady=8)
    opts.update(kw)
    return tk.Text(parent, **opts)


def card(parent, **kw) -> tk.Frame:
    """卡片：深色块 + 一圈细边。"""
    opts = dict(bg=CARD, highlightbackground=BORDER, highlightthickness=1, bd=0)
    opts.update(kw)
    return tk.Frame(parent, **opts)
