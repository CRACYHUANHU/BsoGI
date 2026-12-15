"""启动首页：全白色界面（浅色导航、白色内容区、白色卡片）。"""
from __future__ import annotations
import os, queue, subprocess, sys, threading, time, tkinter as tk
from tkinter import messagebox, ttk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TOOLS = os.path.join(ROOT, "tools")
try:
    from gui_widgets import RoundButton
except Exception:
    RoundButton = None

BG = '#ffffff'; NAV = '#f6f7fa'; CARD = '#ffffff'; CARD2 = '#f2f4f8'
TEXT = '#181a20'; DIM = '#7a8190'; BLUE = '#4f8cff'; GREEN = '#43c58a'; BORDER = '#e3e7ef'
FONT = 'Microsoft YaHei UI'


class AppFrame(ttk.Frame):
    def __init__(self, master: tk.Tk):
        super().__init__(master, padding=0)
        self.pack(fill='both', expand=True)
        self.master.title('BsoGI · 蓝色星原：旅谣 助手')
        self.master.geometry('1120x760'); self.master.minsize(1000, 680)
        self.master.configure(bg=BG)
        try:
            self.master.iconbitmap(os.path.join(ROOT, 'assets', 'bso.ico'))
        except Exception:
            pass
        self.log_q: queue.Queue[str] = queue.Queue()
        self.worker = None; self.core = None; self.stop_flag = threading.Event()
        self._stats = {'runs': 0, 'ok': 0, 'last': '尚未运行'}
        self._build_nav(); self._build_content(); self._build_pages()
        self._show_page('home')
        self.after(250, self._scan_servers)   # 自动扫描磁盘上的官服 / B服
        self.after(150, self._drain_log)
        self.after(300, self._refresh_status)
        self.after(800, self._refresh_history)
        self.after(500, self._poll_cmd)

    # 固定视觉样式，不依赖之前的 theme 文件
    def _poll_cmd(self) -> None:
        try:
            import json

            cmd_path = os.path.join(ROOT, "logs", "gui_cmd.json")
            res_path = os.path.join(ROOT, "logs", "gui_result.json")
            if os.path.exists(cmd_path):
                with open(cmd_path, "r", encoding="utf-8") as f:
                    cmd = json.load(f)
                cid = str(cmd.get("id", ""))
                if cid and cid != getattr(self, "_last_cmd_id", ""):
                    self._last_cmd_id = cid
                    action = cmd.get("action", "")
                    args = cmd.get("args", {}) or {}
                    self._handle_cmd(cid, action, args, res_path)
        except Exception as e:  # noqa: BLE001
            self._log(f"cmd 轮询异常: {e}")
        self.after(500, self._poll_cmd)

    def _handle_cmd(self, cid: str, action: str, args: dict, res_path: str) -> None:
        import json

        result = {"id": cid, "ok": False}
        try:
            if action == "run_task":
                name = args.get("name", "")
                if self.core and getattr(self.core, "scheduler", None):
                    self.core.scheduler.run_task_now(name)
                    result = {"id": cid, "ok": True, "action": "run_task", "name": name}
                else:
                    # 还没开始托管：先起 core，再跑
                    self._log("cmd: 先启动托管再跑任务")
                    self._start_manage(run_task=name)
                    result = {"id": cid, "ok": True, "action": "run_task", "queued": name}
            elif action == "start":
                self._start_manage()
                result = {"id": cid, "ok": True, "action": "start"}
            elif action == "stop":
                self._stop_manage()
                result = {"id": cid, "ok": True, "action": "stop"}
            elif action == "run_tool":
                self._run_tool(args.get("script", ""), *args.get("args", []))
                result = {"id": cid, "ok": True, "action": "run_tool"}
            elif action == "screenshot":
                self._screenshot()
                result = {"id": cid, "ok": True, "action": "screenshot"}
            elif action == "status":
                result = {"id": cid, "ok": True, "status": self.txt_status.get("1.0", "end")[-2000:]}
            elif action == "launch_game":
                # 直接拉起启动器并点击「启动游戏」——不走 App.start()，
                # 因为 App.start() 第一件事是 locate()，没窗口会抛 AppError。
                # 管理员权限 + 这边的进程就是管理员，所以能点。
                result = self._cmd_launch_game(args)
            elif action == "shot":
                # 抓一张图写到指定路径（管理员进程能抓）
                out = args.get("out", os.path.join(ROOT, "logs", "cmd_shot.png"))
                r = self._cmd_shot(args.get("hwnd"), out)
                result = {"id": cid, "ok": bool(r), "path": out}
            else:
                result = {"id": cid, "ok": False, "error": f"未知动作 {action}"}
        except Exception as e:  # noqa: BLE001
            result = {"id": cid, "ok": False, "error": str(e)[:200]}
        try:
            with open(res_path, "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    # ── 命令通道动作实现 ────────────────────────────────────────────
    def _cmd_launch_game(self, args: dict) -> dict:
        """拉起启动器 → 点「启动游戏」→ 等游戏窗口。"""
        import subprocess
        import time as _t

        from bso_gi.win32 import api
        from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

        api.set_process_dpi_aware()
        # 启动器路径解析：GUI 传入的 path（根目录或 launcher.exe）/ server（官服 / B服）
        from bso_gi.servers import (default_launcher, get_server,
                                    resolve_launcher, server_for_path,
                                    server_launcher)
        raw = args.get("path") or args.get("launcher")
        launcher = None
        if raw:
            launcher = resolve_launcher(raw)
        if not launcher:
            srv = get_server(args.get("server")) or server_for_path(raw) or None
            launcher = server_launcher(srv) if srv else None
        if not launcher:
            launcher = default_launcher()
        if not launcher:
            # 最后兜底：老配置 configs/tasks/open_game.yaml
            try:
                import yaml

                p = os.path.join(ROOT, "configs", "tasks", "open_game.yaml")
                if os.path.exists(p):
                    with open(p, encoding="utf-8") as f:
                        c = yaml.safe_load(f) or {}
                    launcher = resolve_launcher(c.get("root")) or c.get("launcher")
            except Exception:  # noqa: BLE001
                pass

        out: dict = {"steps": []}

        w = find_game_window(AZUR_PROMILIA)
        if w:
            out["steps"].append("游戏窗口已存在")
            return {"ok": True, **out}

        if not os.path.exists(launcher):
            return {"ok": False, "error": f"启动器不存在: {launcher}"}

        out["steps"].append(f"启动 {launcher}")
        # CREATE_NO_WINDOW：别弹黑色控制台框（启动器是 GUI 程序，本身不依赖控制台）
        _flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen([launcher], cwd=os.path.dirname(launcher),
                         creationflags=_flags)
        _t.sleep(12)

        # 找启动器窗口
        # 启动器 Electron 的主窗口可能处于隐藏状态（只露一个 160x28 的小窗），
        # 所以这里要枚举**所有**窗口（含隐藏），把宽度 > 500 的主窗口找出来并显示出来
        hwnd = 0
        for _ in range(20):
            for h in api.enum_windows(visible_only=False):
                t = api.get_window_text(h)
                if "蓝色星原" in t or "AzurPromilia" in t:
                    r = api.get_client_rect(h)
                    if r.width > 500:
                        hwnd = int(h)
                        break
            if hwnd:
                break
            _t.sleep(1.0)
        if not hwnd:
            return {"ok": False, "error": "等不到启动器窗口", **out}
        # 如果主窗口隐藏着，先把它显示出来（否则截图/点击都落空）
        try:
            if not api.user32.IsWindowVisible(hwnd):
                api.user32.ShowWindow(hwnd, 5)   # SW_SHOW
                _t.sleep(0.6)
                out["steps"].append("启动器主窗口原本隐藏，已显示")
        except Exception:  # noqa: BLE001
            pass
        out["steps"].append(f"启动器窗口 0x{hwnd:X}")
        _t.sleep(4)

        # 用蓝色块找「启动游戏」按钮
        import cv2

        from bso_gi.capture import ScreenCapture

        with ScreenCapture(hwnd) as cap:
            f = cap.grab()
            img = f.image
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, (95, 120, 150), (115, 255, 255))
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL,
                                       cv2.CHAIN_APPROX_SIMPLE)
        H, W = img.shape[:2]
        best, best_area = None, 0
        for c in contours:
            x, y, w_, h_ = cv2.boundingRect(c)
            if w_ > W * 0.08 and w_ > h_ * 1.5 and y > H * 0.6 and w_ * h_ > best_area:
                best, best_area = (x, y, w_, h_), w_ * h_
        if best:
            x, y, w_, h_ = best
            cx, cy = x + w_ // 2, y + h_ // 2
            out["steps"].append(f"按钮 ({cx},{cy})")
        else:
            cx, cy = 1285, 864
            out["steps"].append("按钮用经验坐标 (1285,864)")

        from bso_gi.input import InputController

        api.try_set_foreground(hwnd)
        _t.sleep(0.5)
        with InputController(hwnd, backend="sendinput") as ctrl:
            ctrl.move_to(cx, cy)
            _t.sleep(0.3)
            ctrl.click(cx, cy)
        out["steps"].append(f"点了 ({cx},{cy})")

        # 等游戏窗口
        for _ in range(60):
            _t.sleep(2.0)
            w = find_game_window(AZUR_PROMILIA)
            if w:
                out["steps"].append(f"游戏窗口就绪 0x{w.hwnd:X} {w.client_size}")
                # 游戏会停在标题画面「开始旅程」——点它，直接进游戏
                try:
                    r2 = subprocess.run(
                        [sys.executable, os.path.join(ROOT, "tools", "click_start_journey.py")],
                        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                        errors="replace", timeout=120,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    if r2.returncode == 0:
                        out["steps"].append("已点「开始旅程」")
                    else:
                        out["steps"].append(f"点「开始旅程」失败 code={r2.returncode}")
                except Exception as e:  # noqa: BLE001
                    out["steps"].append(f"点「开始旅程」异常: {e}")
                return {"ok": True, **out}
        return {"ok": False, "error": "等不到游戏窗口", **out}

    def _cmd_shot(self, hwnd, out_path: str) -> bool:
        from bso_gi.capture import ScreenCapture

        with ScreenCapture(int(hwnd)) as cap:
            f = cap.grab()
            import cv2

            cv2.imwrite(out_path, f.image)
        return os.path.exists(out_path)

    def _start_manage(self, run_task: str = ""):
        if self.core:
            if run_task:
                self.core.scheduler.run_task_now(run_task)
            return
        from bso_gi.app import App

        self.core = App()

        def work():
            try:
                self.core.start(run_once=False)
            except Exception as e:  # noqa: BLE001
                self._log(f"托管失败: {e}")

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()
        self._log("托管已启动")

    def _stop_manage(self):
        try:
            if self.core:
                self.core.stop()
        except Exception:  # noqa: BLE001
            pass
        self.core = None
        self._log("托管已停止")


    # ── 圆角按钮工厂 ────────────────────────────────────────────────────

    def _label(self, parent, text, size=10, color=TEXT, bold=False, **kw):
        return tk.Label(parent, text=text, bg=parent.cget('bg'), fg=color,
                        font=(FONT, size, 'bold' if bold else 'normal'), **kw)

    def _btn(self, parent, text='', command=None, **kw):
        if RoundButton is None:
            return ttk.Button(parent, text=text, command=command)
        return RoundButton(parent, text=text, command=command,
                           bg=kw.pop('bg', CARD2), fg=kw.pop('fg', TEXT),
                           hover=kw.pop('hover', '#e6e9f0'), active=kw.pop('active', BLUE),
                           radius=kw.pop('radius', 12), padx=kw.pop('padx', 14), pady=kw.pop('pady', 9),
                           font=kw.pop('font', (FONT, 10)), **kw)

    def _build_nav(self):
        nav = tk.Frame(self, bg=NAV, width=178); nav.pack(side='left', fill='y'); nav.pack_propagate(False)
        brand = tk.Frame(nav, bg=NAV); brand.pack(fill='x', padx=18, pady=(22, 25))
        try:
            icon = tk.PhotoImage(file=os.path.join(ROOT, 'assets', 'bso_icon_32.png'))
            self._brand_icon = icon
            tk.Label(brand, image=icon, bg=NAV).pack(side='left', padx=(0, 10))
        except Exception:
            pass
        self._label(brand, 'BsoGI', 15, bold=True).pack(side='left')
        self._nav_buttons = {}
        for key, text, glyph in [
            ('home', '启动', '▷'), ('trigger', '实时触发', '◷'),
            ('tasks', '独立任务', '▤'), ('pipeline', '一条龙', '⛓'),
            ('tools', '辅助操控', '✦'), ('log', '运行日志', '≡'),
            ('status', '环境检测', '◉'), ('settings', '设置', '⚙')]:
            row = tk.Frame(nav, bg=NAV); row.pack(fill='x', padx=10, pady=2)
            b = self._btn(row, text=f'{glyph}   {text}', command=lambda k=key: self._show_page(k),
                          bg=NAV, fg=DIM, hover='#e6e9f0', active='#e6e9f0', radius=10,
                          padx=12, pady=9, font=(FONT, 10), width=158, height=40)
            b.pack(fill='x'); self._nav_buttons[key] = b
        self._label(nav, 'v1.0  ·  Beta', 8, '#9aa3b2').pack(side='bottom', pady=16)

    def _show_page(self, key):
        for k, b in self._nav_buttons.items():
            b.configure(bg='#dce6fa' if k == key else NAV, fg=TEXT if k == key else DIM)
        # 首页用白色底，其它页面保持深色（左侧导航始终黑色）
        # 注意：_pages 里还有 task/tool 两个别名指向同一 Frame；这里只遍历正经 8 个 key，
        # 否则别名会把刚 pack 出来的页面又 pack_forget 掉（表现为整页空白）。
        for k in ('home', 'trigger', 'tasks', 'pipeline', 'tools', 'log', 'status', 'settings'):
            f = self._pages[k]
            f.configure(bg='#ffffff' if k == 'home' else BG)
            f.pack(fill='both', expand=True) if k == key else f.pack_forget()

    def _build_content(self):
        self._content = tk.Frame(self, bg=BG); self._content.pack(side='left', fill='both', expand=True)
        self._header = tk.Frame(self._content, bg=BG); self._header.pack(fill='x', padx=22, pady=(18, 10))
        self.lbl_window = self._label(self._header, '窗口：检测中……', 10, DIM, anchor='w')
        self.lbl_window.pack(side='left', fill='x', expand=True)
        self.btn_stop = self._btn(self._header, text='■ 停止', command=self._stop,
                                  bg='#ffecec', fg='#c62828', hover='#ffdada',
                                  radius=12, padx=14, pady=7)
        self.btn_stop.pack(side='right', padx=(8, 0)); self.btn_stop.set_enabled(False)
        self.btn_start = self._btn(self._header, text='▶ 开始托管', command=self._start,
                                   bg=BLUE, fg='white', hover='#669dff',
                                   radius=12, padx=16, pady=7)
        self.btn_start.pack(side='right')

    def _build_pages(self):
        self._pages = {}
        for key in ('home', 'trigger', 'tasks', 'pipeline', 'tools', 'log', 'status', 'settings'):
            self._pages[key] = tk.Frame(self._content, bg=BG)
        self._build_home(self._pages['home'])
        self._build_trigger(self._pages['trigger'])
        self._build_tasks(self._pages['tasks'])
        self._build_pipeline(self._pages['pipeline'])
        self._build_tools(self._pages['tools'])
        self._build_log(self._pages['log'])
        self._build_status(self._pages['status'])
        self._build_settings(self._pages['settings'])
        # 兼容旧测试/旧代码的页签别名（4 个旧页面映射到新页面）
        self.tab_status = self._pages['status']; self.tab_task = self._pages['tasks']
        self.tab_log = self._pages['log']; self.tab_tool = self._pages['tools']
        self._pages['task'] = self._pages['tasks']
        self._pages['tool'] = self._pages['tools']

    def _build_home(self, p):
        # 浅色（白底）首页：白色主体 + 黑色导航
        light = '#ffffff'
        dark = '#111318'
        hero = tk.Frame(p, bg='#e7eaf0', highlightbackground='#e7eaf0', highlightthickness=1)
        hero.pack(fill='x', padx=22, pady=(4, 14))
        banner = tk.Canvas(hero, bg=light, highlightthickness=0, height=212)
        banner.pack(fill='x')
        # 横幅使用源图（照片上移：负 y 偏移，让脸和耳朵落在横幅上半部）
        try:
            pic = tk.PhotoImage(file=os.path.join(ROOT, 'assets', 'home_banner.png'))
            self._banner_pic = pic
            banner.create_image(-220, -55, image=pic, anchor='nw')
        except Exception:
            self._label(banner, 'BsoGI  ·  更好的蓝色星原体验', 24, dark, bold=True).place(x=36, y=40)
        banner.create_text(42, 52, text='BsoGI', fill=dark, font=(FONT, 27, 'bold'), anchor='w')
        banner.create_text(42, 96, text='蓝色星原：旅谣  ·  自动化助手', fill='#5a6070', font=(FONT, 13), anchor='w')
        banner.create_text(42, 126, text='免费、开源、专注游戏自动化', fill='#7a8190', font=(FONT, 10), anchor='w')
        self._label(p, '启动', 14, dark, bold=True).pack(anchor='w', padx=24, pady=(0, 8))
        self._start_card(p)
        self._quick_cards(p)
        self._hotkey_strip(p)

    # ── 浅色卡片（首页用）────────────────────────────────────────────
    def _light_card(self, parent):
        return tk.Frame(parent, bg='#ffffff', highlightbackground='#e3e7ef', highlightthickness=1)

    def _light_label(self, parent, text, size=10, color='#111318', bold=False, **kw):
        return tk.Label(parent, text=text, bg=parent.cget('bg'), fg=color,
                        font=(FONT, size, 'bold' if bold else 'normal'), **kw)

    def _start_card(self, p):
        c = self._light_card(p)
        c.pack(fill='x', padx=22, pady=(0, 10))
        left = tk.Frame(c, bg='#ffffff')
        left.pack(side='left', fill='both', expand=True, padx=18, pady=14)
        self._light_label(left, '▷  启动游戏', 13, '#111318', bold=True).pack(anchor='w')
        self._light_label(left, '粘贴你的游戏路径，启动器会打开游戏', 9, '#7a8190').pack(anchor='w', pady=(1, 8))

        # 服务器选择（官服 / B服），启动时自动扫描磁盘填充
        srow = tk.Frame(left, bg='#ffffff')
        srow.pack(fill='x', pady=(0, 6))
        self._light_label(srow, '服务器', 9, '#7a8190').pack(side='left')
        self.var_server = tk.StringVar(value='')
        self.cb_server = ttk.Combobox(srow, textvariable=self.var_server, width=10,
                                      state='readonly', values=[])
        self.cb_server.pack(side='left', padx=6)
        self.cb_server.bind('<<ComboboxSelected>>', self._on_server_change)
        self._light_label(srow, '（自动读取磁盘上的安装路径）', 8, '#a0a6b2').pack(side='left')

        row = tk.Frame(left, bg='#ffffff')
        row.pack(fill='x')
        e = ttk.Entry(row, width=44)
        e.pack(side='left')
        self.ent_game = e
        self._btn(row, text='选择', command=self._choose_game, bg='#f2f4f8', fg='#3b4252',
                  hover='#e6e9f0', active='#e6e9f0', radius=12, padx=14, pady=8).pack(side='left', padx=7)
        self._btn(row, text='启动', command=self._launch_game, bg=BLUE, fg='white',
                  hover='#669dff', active=BLUE, radius=12, padx=22, pady=8).pack(side='right')

    def _scan_servers(self):
        """后台扫描磁盘上的官服 / B服 安装，填充服务器下拉框与路径。"""
        def work():
            try:
                from bso_gi.servers import discover_servers
                servers = discover_servers()
            except Exception:  # noqa: BLE001
                servers = []
            self.master.after(0, lambda: self._apply_servers(servers))

        threading.Thread(target=work, daemon=True).start()

    def _apply_servers(self, servers):
        self._servers = {s["name"]: s for s in servers}
        names = [s["name"] for s in servers]
        try:
            self.cb_server.configure(values=names)
        except Exception:  # noqa: BLE001
            pass
        if names and not self.var_server.get():
            # 默认选 servers.yaml 的 default（B服），否则第一个
            try:
                from bso_gi.servers import default_server
                d = default_server()
                name = d["name"] if d and d["name"] in names else names[0]
            except Exception:  # noqa: BLE001
                name = names[0]
            self.var_server.set(name)
            self._fill_server_path(name)

    def _fill_server_path(self, name):
        srv = getattr(self, '_servers', {}).get(name)
        if not srv:
            return
        try:
            self.ent_game.delete(0, 'end')
            self.ent_game.insert(0, srv.get('root') or srv.get('launcher') or '')
        except Exception:  # noqa: BLE001
            pass

    def _on_server_change(self, _event=None):
        self._fill_server_path(self.var_server.get())

    def _quick_cards(self, p):
        row = tk.Frame(p, bg='#ffffff')
        row.pack(fill='x', padx=22, pady=(0, 10))
        row.columnconfigure(1, weight=1)
        cards = [('窗口状态', '检测游戏窗口与抓图输入后端', '查看状态', self._open_status),
                 ('资源采集', '采集底图、模板、窗口标定', '打开工具', self._open_tools),
                 ('独立任务', '任务列表与即时运行', '查看任务', self._open_tasks)]
        for i, (title, desc, action, fn) in enumerate(cards):
            c = self._light_card(row)
            c.grid(row=0, column=i, sticky='nsew', padx=(0 if i == 0 else 10, 0))
            b = tk.Frame(c, bg='#ffffff')
            b.pack(fill='x', padx=18, pady=15)
            self._light_label(b, title, 12, '#111318', bold=True).pack(anchor='w')
            self._light_label(b, desc, 9, '#7a8190').pack(anchor='w', pady=(2, 10))
            self._btn(b, text=action, command=fn, bg='#f2f4f8', fg='#3b4252',
                      hover='#e6e9f0', active='#e6e9f0', radius=12, padx=12, pady=6).pack(anchor='e')

    def _hotkey_strip(self, p):
        c = self._light_card(p)
        c.pack(fill='x', padx=22, pady=(0, 16))
        self._light_label(c, '全局热键  开始 Ctrl+Alt+F9   ·   停止 Ctrl+Alt+F10   ·   暂停 Ctrl+Alt+F11   ·   截图 Ctrl+Alt+F12',
                          9, '#7a8190').pack(side='left', padx=18, pady=12)

    def _build_trigger(self, p):
        self._simple_page(p, '实时触发', '窗口监听、快捷键和后台触发条件', [
            ('开始监听', self._start), ('停止托管', self._stop), ('刷新状态', self._refresh_status)])

    def _build_pipeline(self, p):
        """一条龙：左「任务列表」右「配置」（照 BetterGI 的布局：任务链 + 配置）。"""
        head = self._section(p, '一条龙', '按顺序运行打开游戏、检测和日常任务', top=18)
        row = tk.Frame(head, bg=CARD); row.pack(fill='x', padx=18, pady=12)
        for text, fn in [('运行预检', self._run_doctor), ('启动游戏', self._launch_game), ('开始托管', self._start)]:
            self._btn(row, text=text, command=fn, padx=10, pady=6).pack(side='left', padx=(0, 6))

        body = tk.Frame(p, bg=BG); body.pack(fill='both', expand=True, padx=24, pady=(0, 10))
        left = tk.Frame(body, bg=CARD); left.pack(side='left', fill='both', expand=True, padx=(0, 8))
        right = tk.Frame(body, bg=CARD); right.pack(side='left', fill='both', expand=True, padx=(8, 0))

        tk.Label(left, text='任务列表', bg=CARD, fg=TEXT, font=(FONT, 11, 'bold')).pack(anchor='w', padx=12, pady=(10, 4))
        self.txt_pipeline = tk.Text(left, height=14, bg=CARD, fg=TEXT, relief='flat',
                                    font=('Consolas', 10), wrap='word', padx=10, pady=6)
        self.txt_pipeline.pack(fill='both', expand=True, padx=8, pady=(0, 10))
        try:
            from bso_gi.tasks.registry import all_tasks
            tasks = all_tasks()
            order = [n for n in ('open_game', 'claim_rewards', 'home_base', 'order_board', 'daily_commission', 'combat')
                     if n in tasks]
            lines = []
            for i, name in enumerate(order, 1):
                cls = tasks[name]
                lines.append(f'{i}. {cls.label}    {"启用" if cls.default_enabled else "停用"}')
            self.txt_pipeline.insert('end', '\n'.join(lines))
        except Exception as e:  # noqa: BLE001
            self.txt_pipeline.insert('end', f'加载失败: {e}')

        tk.Label(right, text='配置', bg=CARD, fg=TEXT, font=(FONT, 11, 'bold')).pack(anchor='w', padx=12, pady=(10, 4))
        tk.Label(right, text='默认配置（按上面任务列表顺序执行）', bg=CARD, fg=DIM,
                 font=(FONT, 10)).pack(anchor='w', padx=12)
        self.txt_pipeline_cfg = tk.Text(right, height=14, bg=CARD, fg=TEXT, relief='flat',
                                        font=('Consolas', 10), wrap='word', padx=10, pady=6)
        self.txt_pipeline_cfg.pack(fill='both', expand=True, padx=8, pady=(4, 10))
        self.txt_pipeline_cfg.insert('end',
            '一条龙 = 按顺序执行已启用的任务：\n'
            '  1. 启动游戏\n  2. 领取邮件活跃\n  3. 家园收取\n  4. 订单看板\n\n'
            '要改顺序/开关：到「独立任务」页启用/禁用对应任务。\n'
            '  （点「开始托管」开始跑，点顶部「■ 停止」停）')

    def _build_settings(self, p):
        head = self._section(p, '界面', '白色主题')
        row = tk.Frame(head, bg=CARD); row.pack(anchor='w', pady=8)
        self._label(row, '窗口样式', 10, DIM).pack(side='left')
        self._label(row, '  极简风格  ', 10, TEXT).pack(side='left', padx=8)

        # 透明叠加层开关（游戏里的状态 HUD）
        self.var_overlay = tk.BooleanVar(value=True)
        row2 = tk.Frame(head, bg=CARD); row2.pack(anchor='w', pady=(0, 8))
        self._label(row2, '游戏内叠加层（透明 HUD）', 10, TEXT).pack(side='left')
        tk.Checkbutton(row2, text='开启', variable=self.var_overlay,
                       command=self._toggle_overlay,
                       bg=CARD, fg=TEXT, activebackground=CARD,
                       selectcolor=CARD, font=(FONT, 9)).pack(side='left', padx=12)

        head2 = self._section(p, '路径', '配置文件位置', top=14)
        self._label(head2, '配置目录：configs', 10, DIM).pack(anchor='w', pady=(2, 4))
        self._label(head2, '日志目录：logs', 10, DIM).pack(anchor='w', pady=(0, 8))
        self._btn(head2, text='打开配置目录', command=lambda: _open(os.path.join(ROOT, 'configs'))).pack(anchor='w')

    def _toggle_overlay(self):
        ov = getattr(self, '_overlay', None)
        if ov is None:
            self._log('叠加层还没挂上（启动游戏后自动挂）')
            return
        on = bool(self.var_overlay.get())
        ov.set_visible(on)
        self._log(f'游戏内叠加层：{"开启" if on else "关闭"}')

    def _simple_page(self, p, title, subtitle, actions):
        head = tk.Frame(p, bg=BG); head.pack(fill='x', padx=24, pady=(20, 12))
        self._label(head, title, 16, TEXT, bold=True).pack(anchor='w')
        self._label(head, subtitle, 10, DIM).pack(anchor='w', pady=(3, 0))
        body = tk.Frame(p, bg=CARD); body.pack(fill='x', padx=24, pady=(0, 12))
        row = tk.Frame(body, bg=CARD); row.pack(fill='x', padx=18, pady=18)
        for text, fn in actions:
            self._btn(row, text=text, command=fn).pack(side='left', padx=(0, 9))

    def _section(self, p, title, subtitle='', top=0):
        head = tk.Frame(p, bg=BG); head.pack(fill='x', padx=24, pady=(20 if not top else top, 0))
        self._label(head, title, 16, TEXT, bold=True).pack(anchor='w')
        if subtitle:
            self._label(head, subtitle, 10, DIM).pack(anchor='w', pady=(3, 0))
        body = tk.Frame(p, bg=CARD); body.pack(fill='x', padx=24, pady=(8, 10))
        return body

    def _open_status(self): self._show_page('status')
    def _open_tools(self): self._show_page('tools')
    def _open_tasks(self): self._show_page('tasks')

    def _choose_game(self):
        from tkinter import filedialog
        try:
            init = os.path.dirname(self.ent_game.get().strip()) or 'E:\\'
        except Exception:  # noqa: BLE001
            init = 'E:\\'
        d = filedialog.askdirectory(title='选择游戏目录', parent=self.master,
                                    initialdir=init if os.path.isdir(init) else 'E:\\')
        if d:
            self.ent_game.delete(0, 'end')
            self.ent_game.insert(0, d)
            # 选完路径后自动反选服务器下拉框
            try:
                from bso_gi.servers import server_for_path
                srv = server_for_path(d)
                if srv:
                    self.var_server.set(srv.get('name', ''))
            except Exception:  # noqa: BLE001
                pass

    def _launch_game(self):
        """点一下「启动」直接进游戏：后台线程跑，别卡 GUI。"""
        path = self.ent_game.get().strip()
        self._log(f'请求启动游戏：{path}')
        if getattr(self, '_launching', False):
            self._log('正在启动中，请稍候……')
            return
        self._launching = True

        def work():
            try:
                res = self._cmd_launch_game({'path': path,
                                              'server': self.var_server.get()})
                ok = res.get('ok')
                steps = res.get('steps') or []
                for s in steps:
                    self.master.after(0, lambda s=s: self._log(f'  · {s}'))
                if ok:
                    self.master.after(0, lambda: self._log('游戏已启动'))
                    self.master.after(0, self._attach_overlay)
                else:
                    errmsg = str(res.get("error"))
                    self.master.after(0, lambda errmsg=errmsg: self._log(f'启动未完成: {errmsg}'))
            except OSError as e:
                if getattr(e, 'winerror', None) == 740:
                    self.master.after(0, lambda: self._elevate_and_launch(path))
                else:
                    err = str(e)
                    self.master.after(0, lambda err=err: self._log(f'启动失败: {err}'))
            except Exception as e:  # noqa: BLE001
                err = str(e)
                self.master.after(0, lambda err=err: self._log(f'启动失败: {err}'))
            finally:
                self._launching = False

        threading.Thread(target=work, daemon=True).start()

    def _attach_overlay(self):
        """游戏窗口出现后挂上透明 HUD。"""
        try:
            from bso_gi.win32.window import AZUR_PROMILIA, find_game_window
            w = find_game_window(AZUR_PROMILIA)
            if not w:
                self._log('还没找到游戏窗口，叠加层稍后再挂')
                self.master.after(2000, self._attach_overlay)
                return
            if getattr(self, '_overlay', None) is not None:
                return
            from gui_overlay import Overlay
            lines = [
                'BsoGI · 就绪',
                '热键  开始 Ctrl+Alt+F9  /  停止 Ctrl+Alt+F10',
                f'窗口 {w.client_size[0]}x{w.client_size[1]}  ·  素材缩放1.00',
            ]
            self._overlay = Overlay(self.master, w.hwnd, lines)
            self._log(f'叠加层已挂到游戏窗口 0x{w.hwnd:X}')
        except Exception as e:  # noqa: BLE001
            self._log(f'叠加层挂载失败: {e}')

    def _elevate_and_launch(self, path: str):
        """非管理员起不了启动器 → 走 start.bat 自动提权（弹一次 UAC，不弹黑框）。"""
        bat = os.path.join(ROOT, 'start.bat')
        self._log(f'需要管理员权限启动启动器，正在提权：{bat}')
        try:
            # /b = 后台启动；CREATE_NO_WINDOW = 不显示控制台窗口
            subprocess.Popen(
                ['cmd', '/c', 'start', '/b', '', bat], cwd=ROOT,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except Exception as e2:  # noqa: BLE001
            self._log(f'提权启动失败: {e2}')

    # Text/日志/任务/状态沿用原逻辑，只换容器和样式
    def _build_status(self, parent):
        head = self._section(parent, '环境检测', '窗口、抓图后端和输入后端', top=18)
        row = tk.Frame(head, bg=CARD); row.pack(fill='x', padx=18, pady=(0, 12))
        self._label(row, '抓图:', 10, DIM).pack(side='left')
        self.var_capture = tk.StringVar(value='auto')
        cb = ttk.Combobox(row, textvariable=self.var_capture, width=15, state='readonly',
                          values=['auto', 'bitblt', 'printwindow', 'dxgi', 'mss'])
        cb.pack(side='left', padx=6)
        self._label(row, '输入:', 10, DIM).pack(side='left', padx=(18, 0))
        self.var_input = tk.StringVar(value='auto')
        ttk.Combobox(row, textvariable=self.var_input, width=15, state='readonly',
                     values=['auto', 'postmessage', 'sendinput', 'gamepad']).pack(side='left', padx=6)
        self._btn(row, text='重新检测窗口', command=self._refresh_status, padx=12, pady=6).pack(side='left', padx=(16, 0))
        self.txt_status = self._text(parent, height=18, state='disabled'); self.txt_status.pack(fill='both', expand=True, padx=24)
        row2 = tk.Frame(parent, bg=BG); row2.pack(fill='x', padx=24, pady=10)
        self._btn(row2, text='① 体检', command=self._run_doctor).pack(side='left')
        self._btn(row2, text='② 验证输入', command=self._run_probe).pack(side='left', padx=6)
        self._btn(row2, text='③ 抓图', command=self._screenshot).pack(side='left')

    def _text(self, parent, height=10, **kw):
        t = tk.Text(parent, height=height, wrap='word', font=('Consolas', 10), relief='flat',
                    bg=CARD, fg=TEXT, insertbackground=TEXT, padx=12, pady=10, **kw)
        t.tag_configure('ok', foreground=GREEN); t.tag_configure('err', foreground='#ff8a80')
        return t

    def _build_tasks(self, parent):
        head = self._section(parent, '独立任务', '任务列表与运行记录', top=18)
        cols = ('label', 'enabled', 'state', 'next', 'count', 'last')
        self.tree = ttk.Treeview(head, columns=cols, show='headings', height=8)
        for c, t, w in (('label', '任务', 180), ('enabled', '启用', 60), ('state', '状态', 70),
                        ('next', '下次', 80), ('count', '已跑', 50), ('last', '上次结果', 360)):
            self.tree.heading(c, text=t); self.tree.column(c, width=w, anchor='w')
        self.tree.pack(fill='x', padx=18, pady=12)
        pane = ttk.PanedWindow(parent, orient='vertical'); pane.pack(fill='both', expand=True, padx=24)
        hist = tk.LabelFrame(pane, text='运行记录', bg=CARD, fg=DIM, bd=0)
        pane.add(hist, weight=2)
        self.txt_hist = self._text(hist, height=8); hs = ttk.Scrollbar(hist, orient='vertical', command=self.txt_hist.yview)
        self.txt_hist.configure(yscrollcommand=hs.set); self.txt_hist.pack(side='left', fill='both', expand=True); hs.pack(side='right', fill='y')
        row = tk.Frame(parent, bg=BG); row.pack(fill='x', padx=24, pady=10)
        for text, fn in [('启用/禁用', self._toggle_task), ('立即跑一次', self._run_task_now), ('刷新', self._reload_tasks),
                         ('刷新记录', self._refresh_history), ('生成桌面快捷方式', self._make_shortcut)]:
            self._btn(row, text=text, command=fn, padx=11, pady=6).pack(side='left', padx=(0, 6))
        # 启动时就把任务列表填上（之前只有点「刷新」才填，所以页面是空的）
        try:
            self._reload_tasks()
        except Exception:  # noqa: BLE001
            pass

    def _build_log(self, parent):
        head = self._section(parent, '运行日志', '实时输出', top=18)
        self.txt_log = self._text(head, height=20); self.txt_log.pack(fill='both', expand=True, padx=18, pady=(0, 12))
        row = tk.Frame(parent, bg=BG); row.pack(fill='x', padx=24, pady=10)
        self._btn(row, text='清空', command=lambda: self.txt_log.delete('1.0', 'end')).pack(side='left')
        self._btn(row, text='打开日志目录', command=lambda: _open(os.path.join(ROOT, 'logs'))).pack(side='left', padx=6)

    def _build_tools(self, parent):
        sections = [
            ('资源采集', [('抓底图', self._collect), ('量坐标', self._measure), ('找候选', self._suggest),
                       ('打开 _raw', lambda: _open(os.path.join(ROOT, 'templates', '_raw')))]),
            ('模板与配置', [('采集进度', self._tpl_list), ('任务就绪度', self._readiness), ('核对配置', self._check_config),
                        ('运行记录', self._show_session), ('打开模板目录', lambda: _open(os.path.join(ROOT, 'templates'))),
                        ('打开配置目录', lambda: _open(os.path.join(ROOT, 'configs')))]),
            ('标定与自测', [('窗口标定', lambda: self._run_tool('calibrate.py')), ('战斗标定', lambda: self._run_tool('combat_calib.py')),
                        ('战斗自动分析', lambda: self._run_tool('analyze_combat.py')), ('离线自测', self._selftest),
                        ('靶机试跑', lambda: self._run_tool('dry_run.py')), ('扫 Python', self._find_python)]),
            ('录制与回放', [('开始录制', self._record), ('回放最近一次', self._replay_latest)]),
        ]
        for i, (title, actions) in enumerate(sections):
            head = self._section(parent, title, top=14 if i == 0 else 6)
            row = tk.Frame(head, bg=CARD); row.pack(fill='x', padx=18, pady=12)
            for text, fn in actions:
                self._btn(row, text=text, command=fn, padx=10, pady=6).pack(side='left', padx=(0, 6))
        out = tk.LabelFrame(parent, text='输出', bg=CARD, fg=DIM, bd=0); out.pack(fill='both', expand=True, padx=24, pady=(6, 10))
        self.txt_tool = self._text(out, height=8); self.txt_tool.pack(fill='both', expand=True, padx=10, pady=8)

    # 其余动作复制原有实现，保留命令通道
    # @@ORIGINAL_METHODS@@
    def _poll_cmd_placeholder(self):
        try:
            import json
            cmd_path = os.path.join(ROOT, 'logs', 'gui_cmd.json'); res_path = os.path.join(ROOT, 'logs', 'gui_result.json')
            if os.path.exists(cmd_path):
                cmd = json.load(open(cmd_path, encoding='utf-8'))
                cid = str(cmd.get('id', ''))
                if cid and cid != getattr(self, '_last_cmd_id', ''):
                    self._last_cmd_id = cid
                    self._handle_cmd(cid, cmd.get('action', ''), cmd.get('args', {}) or {}, res_path)
        except Exception as e:
            self._log(f'cmd 轮询异常: {e}')
        self.after(500, self._poll_cmd)

        # 原实现从备份模块挂载（见下方 monkey patch），这里只保留入口
        return {'id': args.get('id', ''), 'ok': False, 'error': 'launcher module missing'}

    def _log(self, msg): self.log_q.put(f'{time.strftime("%H:%M:%S")}  {msg}')

    def _drain_log(self):
        while True:
            try: msg = self.log_q.get_nowait()
            except queue.Empty: break
            self.txt_log.insert('end', msg + '\n'); self.txt_log.see('end')
        self.after(150, self._drain_log)

    def _refresh_status(self):
        def work():
            from bso_gi.win32.window import AZUR_PROMILIA, find_game_window, list_candidate_windows
            wins = list_candidate_windows(AZUR_PROMILIA); game = find_game_window(AZUR_PROMILIA)
            lines = [f'已锁定: {game.exe_name}  {game.client_size[0]}x{game.client_size[1]}  pid={game.pid}  得分={game.score:.0f}' if game else f'未找到游戏窗口（候选 {len(wins)} 个）', '', '候选窗口:']
            for w in wins[:6]: lines.append(f'  [{w.score:5.1f}] {w.exe_name:<22} {w.client_size[0]}x{w.client_size[1]:<5} {w.title[:44]}')
            head = lines[0]
            self.lbl_window.configure(text=head); self._set_status('\n'.join(lines))
        threading.Thread(target=work, daemon=True).start(); self._reload_tasks()

    def _set_status(self, text):
        self.txt_status.configure(state='normal'); self.txt_status.delete('1.0', 'end'); self.txt_status.insert('1.0', text); self.txt_status.configure(state='disabled')

    def _reload_tasks(self):
        for iid in self.tree.get_children(): self.tree.delete(iid)
        try:
            from bso_gi.tasks.registry import all_tasks
            for name, cls in all_tasks().items():
                self.tree.insert('', 'end', iid=name, values=(cls.label, '是' if cls.default_enabled else '否', '就绪', '-', 0, cls.description[:90]))
        except Exception as e: self._log(f'任务加载失败: {e}')

    def _refresh_history(self):
        try:
            from bso_gi.session import SessionStore
            s = SessionStore(); s.load_today(); self.txt_hist.delete('1.0', 'end'); self.txt_hist.insert('end', s.render_summary() + '\n\n最近：\n' + s.render(8))
        except Exception as e:
            if hasattr(self, 'txt_hist'): self.txt_hist.delete('1.0', 'end'); self.txt_hist.insert('end', f'读取运行记录失败: {e}')

    def _run_tool(self, script, *args):
        def work():
            path = os.path.join(TOOLS, script); cmd = [sys.executable, path, *args]
            self._log('$ ' + ' '.join(cmd))
            try:
                p = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True,
                                     encoding='utf-8', errors='replace',
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                for line in p.stdout: self.master.after(0, lambda line=line: (self.txt_tool.insert('end', line), self.txt_tool.see('end')))
                p.wait(); self._log(f'{script} 结束 code={p.returncode}')
            except Exception as e: self._log(f'{script} 失败: {e}')
        threading.Thread(target=work, daemon=True).start()

    def _run_doctor(self): self._run_tool('doctor.py')
    def _run_probe(self): self._run_tool('probe.py')
    def _screenshot(self): self._run_tool('screenshot.py')
    def _collect(self): self._run_tool('collect.py', self.ent_set.get().strip() if hasattr(self, 'ent_set') else 'main_hud')
    def _measure(self): self._run_tool('measure.py')
    def _suggest(self): self._run_tool('suggest.py')
    def _tpl_list(self): self._run_tool('tpl_list.py')
    def _readiness(self): self._run_tool('readiness.py')
    def _check_config(self): self._run_tool('check_config.py')
    def _selftest(self): self._run_tool('selftest.py')
    def _find_python(self): self._run_tool('find_python.py')
    def _show_session(self): self._run_tool('session.py')
    def _record(self): self._log('录制请运行 tools/record.py')
    def _replay_latest(self): self._run_tool('replay.py', os.path.join(ROOT, 'logs', 'flow.json'), '--yes')
    def _make_shortcut(self): self._run_tool('make_shortcut.py')
    def _toggle_task(self):
        sel = self.tree.selection()
        if not sel: return
        iid = sel[0]; cur = list(self.tree.item(iid, 'values')); cur[1] = '否' if cur[1] == '是' else '是'; self.tree.item(iid, values=cur)
        try:
            import yaml
            p = os.path.join(ROOT, 'configs', 'tasks', str(iid) + '.yaml')
            d = yaml.safe_load(open(p, encoding='utf-8')) or {}
            d['enabled'] = (cur[1] == '是')
            yaml.safe_dump(d, open(p, 'w', encoding='utf-8'), allow_unicode=True, sort_keys=False)
            self._log(f'{cur[0]} → {"启用" if cur[1] == "是" else "停用"}')
        except Exception as e:
            self._log(f'写配置失败: {e}')
    def _run_task_now(self):
        sel = self.tree.selection()
        if not sel: return
        name = sel[0]
        cur = list(self.tree.item(name, 'values'))
        label = cur[0] if cur else name
        self._log(f'立即运行：{label}')
        if self.core and getattr(self.core, 'scheduler', None):
            self.core.scheduler.run_task_now(name)
        else:
            self._start_manage(run_task=name)
    def _start(self):
        if self.worker and self.worker.is_alive(): return
        self._start_manage(); self.btn_start.set_enabled(False); self.btn_stop.set_enabled(True)
    def _stop(self):
        self._stop_manage(); self.btn_start.set_enabled(True); self.btn_stop.set_enabled(False)


def _open(path):
    try: os.startfile(path)
    except Exception: pass


def launch() -> int:
    try:
        import ctypes
        try: ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception: ctypes.windll.user32.SetProcessDPIAware()
    except Exception: pass
    root = tk.Tk(); AppFrame(root); root.mainloop(); return 0

if __name__ == '__main__': sys.exit(launch())
