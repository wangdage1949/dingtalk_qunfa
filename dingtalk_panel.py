#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
钉钉机器人群发 · 可视化面板（Tkinter，零第三方依赖）

功能：
  * 勾选要发的群（读取同目录 robots.json）
  * 输入框手填内容，支持 文本 / Markdown
  * 立即发送，或指定时间定时开始
  * 定时/立即开始后，按"间隔 + 次数"循环发送（如：每 30 分钟发 1 次，共 6 次）
  * 实时日志、进度条、随时停止
  * 自动保存草稿（关掉重开内容还在）

启动方式：
  双击  启动面板.bat      ← 推荐（自动找带 tkinter 的 Python）
  或    python dingtalk_panel.py

依赖：需要带 tkinter 的 Python（官方安装包默认自带）。
"""

from __future__ import annotations

import datetime as dt
import json
import os
import queue
import sys
import threading
import tkinter as tk
from dataclasses import dataclass, field
from tkinter import messagebox, ttk

# 打包成 --windowed exe 时 stdout/stderr 是 None，先兜底，否则任何 print 都会报错
for _stream_name in ("stdout", "stderr"):
    if getattr(sys, _stream_name) is None:
        setattr(sys, _stream_name, open(os.devnull, "w", encoding="utf-8"))

def app_dir() -> str:
    """源码运行时用脚本目录；打包成 exe 后用 exe 所在目录（保证 robots.json 在 exe 旁边）。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


SCRIPT_DIR = app_dir()
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

try:
    import dingtalk_bot as core
except Exception as exc:  # noqa: BLE001
    print(f"无法导入 dingtalk_bot.py（需与本文件同目录）：{exc}")
    raise

CONFIG_PATH = os.path.join(SCRIPT_DIR, "robots.json")
STATE_PATH = os.path.join(SCRIPT_DIR, "panel_state.json")

# ---------------- 配色 ----------------
C_BG = "#eef1f6"
C_CARD = "#ffffff"
C_BORDER = "#dfe3e8"
C_TEXT = "#1f2329"
C_SUB = "#6b7280"
C_HINT = "#a8adb5"
C_PRIMARY = "#0089ff"
C_PRIMARY_D = "#0070d1"
C_DANGER = "#e34d59"
C_OK = "#00a870"
C_WARN = "#d97706"

FONT = ("Microsoft YaHei UI", 10)
FONT_B = ("Microsoft YaHei UI", 10, "bold")
FONT_T = ("Microsoft YaHei UI", 15, "bold")
FONT_S = ("Microsoft YaHei UI", 9)
FONT_XS = ("Microsoft YaHei UI", 8)
FONT_MONO = ("Consolas", 9)

UNIT_SECONDS = {"秒": 1, "分钟": 60, "小时": 3600}
PLACEHOLDER = "在此输入要发送的消息内容…\n\n（Ctrl + Enter 可直接开始发送）"


@dataclass
class Plan:
    robots: list[dict] = field(default_factory=list)
    msgtype: str = "text"
    content: str = ""
    title: str = "通知"
    at_mobiles: list[str] = field(default_factory=list)
    at_all: bool = False
    start: dt.datetime = field(default_factory=dt.datetime.now)
    interval_sec: float = 60.0
    count: int = 1


def fmt_dt(x: dt.datetime) -> str:
    return x.strftime("%Y-%m-%d %H:%M:%S")


def parse_start_time(text: str) -> dt.datetime | None:
    """支持 '2026-10-31 01:00:00' / '2026-10-31 01:00' / '01:00' / '10-31 01:00'。"""
    s = text.strip().replace("/", "-").replace("：", ":")
    if not s:
        return None
    now = dt.datetime.now()
    for f in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%m-%d %H:%M:%S", "%m-%d %H:%M",
              "%H:%M:%S", "%H:%M"):
        try:
            parsed = dt.datetime.strptime(s, f)
        except ValueError:
            continue
        if f.startswith("%H"):
            parsed = now.replace(hour=parsed.hour, minute=parsed.minute,
                                 second=parsed.second, microsecond=0)
            if parsed <= now:
                parsed += dt.timedelta(days=1)
        elif f.startswith("%m"):
            parsed = parsed.replace(year=now.year)
            if parsed <= now:
                parsed = parsed.replace(year=now.year + 1)
        return parsed
    return None


def fmt_duration(sec: float) -> str:
    sec = int(max(0, sec))
    if sec < 60:
        return f"{sec} 秒"
    if sec < 3600:
        m, s = divmod(sec, 60)
        return f"{m} 分 {s} 秒" if s else f"{m} 分钟"
    h, rem = divmod(sec, 3600)
    m = rem // 60
    return f"{h} 小时 {m} 分" if m else f"{h} 小时"


class Panel:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.robots: list[dict] = []
        self.settings: dict = dict(core.DEFAULT_SETTINGS)
        self.robot_vars: dict[str, tk.BooleanVar] = {}
        self.q: queue.Queue = queue.Queue()
        self.stop_event = threading.Event()
        self.worker: threading.Thread | None = None
        self.running = False
        self._placeholder_on = False

        self._setup_window()
        self._build_ui()
        self._load_config(quiet=True)
        self._load_draft()
        self._on_mode_change()
        self._update_preview()
        if self.robots:
            enabled = sum(1 for r in self.robots if r["enabled"])
            self._log(f"面板已就绪 · 读取到 {len(self.robots)} 个机器人（{enabled} 个启用）", "ok")
            self._log("提示：填好内容后点「开始发送」；定时发送请选「定时开始」并设好次数/间隔", "dim")
        else:
            self._log("x 没有读到任何机器人，请检查 robots.json", "err")
        self.root.after(100, self._poll)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ============================ 窗口样式 ============================
    def _setup_window(self) -> None:
        self.root.title("钉钉机器人群发面板")
        self.root.geometry("1020x800")
        self.root.minsize(940, 700)
        self.root.configure(bg=C_BG)

        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(".", font=FONT, background=C_BG, foreground=C_TEXT)
        style.configure("TFrame", background=C_BG)
        style.configure("Card.TFrame", background=C_CARD)
        style.configure("TLabel", background=C_BG, foreground=C_TEXT)
        style.configure("Sub.TLabel", background=C_CARD, foreground=C_SUB, font=FONT_S)
        style.configure("TCheckbutton", background=C_CARD, foreground=C_TEXT, font=FONT)
        style.configure("TRadiobutton", background=C_CARD, foreground=C_TEXT, font=FONT)
        style.map("TCheckbutton", background=[("active", C_CARD)])
        style.map("TRadiobutton", background=[("active", C_CARD)])
        style.configure("TEntry", fieldbackground="#f2f4f7", borderwidth=0)
        style.configure("TCombobox", fieldbackground="#f2f4f7")
        style.configure("Horizontal.TProgressbar", background=C_PRIMARY,
                        troughcolor="#dde3ec", borderwidth=0, thickness=6)

    def _card(self, parent, title: str = "") -> tuple[tk.Frame, tk.Frame]:
        box = tk.Frame(parent, bg=C_CARD, highlightbackground=C_BORDER,
                       highlightthickness=1, bd=0)
        if title:
            tk.Label(box, text=title, bg=C_CARD, fg=C_SUB, font=FONT_S
                     ).pack(anchor="w", padx=14, pady=(10, 6))
        body = tk.Frame(box, bg=C_CARD)
        body.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        return box, body

    def _flat_entry(self, parent, font=FONT, bg="#f2f4f7") -> tk.Entry:
        return tk.Entry(parent, bg=bg, fg=C_TEXT, relief="flat", bd=0, font=font,
                        insertbackground=C_TEXT, disabledbackground="#f7f8fa",
                        disabledforeground=C_HINT, highlightthickness=0)

    # ============================ 界面 ============================
    def _build_ui(self) -> None:
        # ---------- 顶部 ----------
        head = tk.Frame(self.root, bg=C_BG)
        head.pack(fill="x", padx=18, pady=(14, 8))

        tk.Label(head, text="钉钉机器人群发面板", bg=C_BG, fg=C_TEXT, font=FONT_T).pack(side="left")
        self.lbl_config = tk.Label(head, text="", bg=C_BG, fg=C_SUB, font=FONT_S)
        self.lbl_config.pack(side="left", padx=(14, 0), pady=(6, 0))

        tk.Button(head, text="重新加载配置", command=self._reload_config,
                  bg=C_CARD, fg=C_TEXT, relief="solid", bd=1, font=FONT_S,
                  activebackground="#e8edf5", cursor="hand2", padx=12, pady=3
                  ).pack(side="right", pady=(2, 0))

        tk.Button(head, text="管理机器人（改 API / 描述）", command=self._open_editor,
                  bg="#e8f4ff", fg=C_PRIMARY_D, relief="solid", bd=1, font=FONT_S,
                  activebackground="#d6e9ff", cursor="hand2", padx=12, pady=3
                  ).pack(side="right", padx=(0, 8), pady=(2, 0))

        # ---------- 底部（先 pack，保证不被挤出）----------
        logbox, logbody = self._card(self.root, "运行日志")
        logbox.pack(side="bottom", fill="x", padx=18, pady=(0, 14))

        self.log = tk.Text(logbody, height=6, bg="#0f1420", fg="#c9d1d9",
                           insertbackground="#c9d1d9", font=FONT_MONO, relief="flat",
                           bd=0, wrap="word", padx=10, pady=8, highlightthickness=0)
        sb = tk.Scrollbar(logbody, command=self.log.yview, relief="flat", bd=0, width=10)
        self.log.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log.pack(fill="both", expand=True)
        for tag, color in (("ok", "#4ade80"), ("err", "#f87171"), ("warn", "#fbbf24"),
                           ("info", "#7dd3fc"), ("dim", "#6b7280")):
            self.log.tag_config(tag, foreground=color)
        self.log.configure(state="disabled")

        self.progress = ttk.Progressbar(self.root, mode="determinate", maximum=1, value=0,
                                        style="Horizontal.TProgressbar")
        self.progress.pack(side="bottom", fill="x", padx=18, pady=(0, 8))

        bar = tk.Frame(self.root, bg=C_BG)
        bar.pack(side="bottom", fill="x", padx=18, pady=(0, 4))

        self.btn_start = tk.Button(bar, text="▶  开始发送", command=self._on_start,
                                   bg=C_PRIMARY, fg="white", font=("Microsoft YaHei UI", 11, "bold"),
                                   relief="flat", bd=0, cursor="hand2", padx=28, pady=8,
                                   activebackground=C_PRIMARY_D, activeforeground="white",
                                   disabledforeground="#eaf4ff")
        self.btn_start.pack(side="left")

        self.btn_stop = tk.Button(bar, text="■  停止", command=self._on_stop,
                                  bg=C_CARD, fg=C_DANGER, font=FONT_B, relief="solid", bd=1,
                                  cursor="hand2", padx=20, pady=6, state="disabled",
                                  disabledforeground=C_HINT, activebackground="#fdecee")
        self.btn_stop.pack(side="left", padx=(10, 0))

        tk.Button(bar, text="清空日志", command=self._clear_log, bg=C_CARD, fg=C_SUB,
                  font=FONT_S, relief="solid", bd=1, cursor="hand2", padx=12, pady=6,
                  activebackground="#e8edf5").pack(side="left", padx=(10, 0))

        tk.Button(bar, text="预览发送内容", command=self._preview_payload, bg=C_CARD, fg=C_SUB,
                  font=FONT_S, relief="solid", bd=1, cursor="hand2", padx=12, pady=6,
                  activebackground="#e8edf5").pack(side="left", padx=(10, 0))

        self.lbl_status = tk.Label(bar, text="就绪", bg=C_BG, fg=C_SUB, font=FONT_S)
        self.lbl_status.pack(side="right")

        # ---------- 主体 ----------
        body = tk.Frame(self.root, bg=C_BG)
        body.pack(fill="both", expand=True, padx=18, pady=(0, 6))
        body.columnconfigure(0, weight=0, minsize=330)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        # 左栏整体可滚动：机器人多 / 屏幕矮时不会被裁掉
        left_wrap = tk.Frame(body, bg=C_BG)
        left_wrap.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        left_wrap.columnconfigure(0, weight=1)
        left_wrap.rowconfigure(0, weight=1)

        self.left_canvas = tk.Canvas(left_wrap, bg=C_BG, highlightthickness=0, width=330)
        l_sb = tk.Scrollbar(left_wrap, orient="vertical", command=self.left_canvas.yview,
                            relief="flat", bd=0, width=10)
        self.left_canvas.configure(yscrollcommand=l_sb.set)
        l_sb.grid(row=0, column=1, sticky="ns")
        self.left_canvas.grid(row=0, column=0, sticky="nsew")

        left = tk.Frame(self.left_canvas, bg=C_BG)
        self._left_id = self.left_canvas.create_window((0, 0), window=left, anchor="nw")
        self.left_canvas.bind(
            "<Configure>",
            lambda e: self.left_canvas.itemconfigure(self._left_id, width=e.width))
        left.bind(
            "<Configure>",
            lambda e: self.left_canvas.configure(scrollregion=self.left_canvas.bbox("all")))

        right = tk.Frame(body, bg=C_BG)
        right.grid(row=0, column=1, sticky="nsew")

        self._build_targets(left)
        self._build_schedule(left)
        self._build_message(right)
        self.root.after(200, lambda: self._bind_wheel(left))

    def _build_targets(self, parent) -> None:
        box, body = self._card(parent, "① 发送目标")
        box.pack(fill="x", anchor="n")

        self.robot_frame = tk.Frame(body, bg=C_CARD)
        self.robot_frame.pack(fill="x")

        btnrow = tk.Frame(body, bg=C_CARD)
        btnrow.pack(fill="x", pady=(8, 0))
        for txt, fn in (("全选", lambda: self._check_all(True)),
                        ("全不选", lambda: self._check_all(False))):
            tk.Button(btnrow, text=txt, command=fn, bg="#f2f4f7", fg=C_SUB, font=FONT_XS,
                      relief="flat", bd=0, cursor="hand2", padx=10, pady=2,
                      activebackground="#e6eaf0").pack(side="left", padx=(0, 6))

    def _build_schedule(self, parent) -> None:
        box, body = self._card(parent, "② 发送计划")
        box.pack(fill="x", anchor="n", pady=(12, 0))

        row = tk.Frame(body, bg=C_CARD)
        row.pack(fill="x")
        self.mode = tk.StringVar(value="now")
        ttk.Radiobutton(row, text="立即开始", value="now", variable=self.mode,
                        command=self._on_mode_change).pack(side="left")
        ttk.Radiobutton(row, text="定时开始", value="at", variable=self.mode,
                        command=self._on_mode_change).pack(side="left", padx=(18, 0))

        trow = tk.Frame(body, bg=C_CARD)
        trow.pack(fill="x", pady=(10, 0))
        tk.Label(trow, text="开始时间", bg=C_CARD, fg=C_SUB, font=FONT_S).pack(side="left")
        self.ent_time = self._flat_entry(trow, font=("Consolas", 10))
        self.ent_time.pack(side="left", fill="x", expand=True, padx=(10, 0), ipady=5)
        self.ent_time.insert(0, fmt_dt(dt.datetime.now() + dt.timedelta(minutes=5)))

        quick = tk.Frame(body, bg=C_CARD)
        quick.pack(fill="x", pady=(8, 0))
        for label, mins in (("+1 分", 1), ("+5 分", 5), ("+30 分", 30), ("+1 小时", 60)):
            tk.Button(quick, text=label, command=lambda m=mins: self._quick_time(m),
                      bg="#f2f4f7", fg=C_TEXT, font=FONT_XS, relief="flat", bd=0,
                      cursor="hand2", padx=9, pady=3,
                      activebackground="#e6eaf0").pack(side="left", padx=(0, 6))

        crow = tk.Frame(body, bg=C_CARD)
        crow.pack(fill="x", pady=(12, 0))
        tk.Label(crow, text="共发送", bg=C_CARD, fg=C_SUB, font=FONT_S).pack(side="left")
        self.var_count = tk.IntVar(value=1)
        tk.Spinbox(crow, from_=1, to=999, textvariable=self.var_count, width=4,
                   font=("Consolas", 10), relief="flat", bg="#f2f4f7", bd=0,
                   buttonbackground="#e6eaf0", justify="center", highlightthickness=0
                   ).pack(side="left", padx=(10, 5), ipady=4)
        tk.Label(crow, text="次", bg=C_CARD, fg=C_SUB, font=FONT_S).pack(side="left")

        irow = tk.Frame(body, bg=C_CARD)
        irow.pack(fill="x", pady=(10, 0))
        tk.Label(irow, text="间隔", bg=C_CARD, fg=C_SUB, font=FONT_S).pack(side="left")
        self.var_interval = tk.IntVar(value=30)
        tk.Spinbox(irow, from_=1, to=9999, textvariable=self.var_interval, width=4,
                   font=("Consolas", 10), relief="flat", bg="#f2f4f7", bd=0,
                   buttonbackground="#e6eaf0", justify="center", highlightthickness=0
                   ).pack(side="left", padx=(22, 5), ipady=4)
        self.var_unit = tk.StringVar(value="分钟")
        cb = ttk.Combobox(irow, textvariable=self.var_unit, values=list(UNIT_SECONDS),
                          width=5, state="readonly", font=FONT_S)
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda e: self._update_preview())

        tk.Frame(body, bg=C_BORDER, height=1).pack(fill="x", pady=(12, 0))

        self.lbl_plan = tk.Label(body, text="", bg=C_CARD, fg=C_SUB, justify="left",
                                 anchor="w", wraplength=290, font=FONT_S)
        self.lbl_plan.pack(fill="x", pady=(10, 0))

        for var in (self.var_count, self.var_interval, self.var_unit):
            var.trace_add("write", lambda *a: self._update_preview())

    def _build_message(self, parent) -> None:
        box, body = self._card(parent, "③ 消息内容")
        box.pack(fill="both", expand=True)

        top = tk.Frame(body, bg=C_CARD)
        top.pack(fill="x")

        self.var_type = tk.StringVar(value="text")
        for label, val in (("文本", "text"), ("Markdown", "markdown")):
            ttk.Radiobutton(top, text=label, value=val, variable=self.var_type,
                            command=self._on_type_change).pack(side="left", padx=(0, 16))

        self.lbl_title = tk.Label(top, text="标题", bg=C_CARD, fg=C_SUB, font=FONT_S)
        self.ent_title = self._flat_entry(top)
        self.ent_title.insert(0, "通知")

        holder = tk.Frame(body, bg=C_CARD)
        holder.pack(fill="both", expand=True, pady=(10, 0))

        self.txt = tk.Text(holder, bg="#fbfcfd", fg=C_TEXT, insertbackground=C_TEXT,
                           font=("Microsoft YaHei UI", 11), relief="flat", bd=0,
                           wrap="word", padx=14, pady=12, undo=True,
                           highlightbackground=C_BORDER, highlightthickness=1)
        tsb = tk.Scrollbar(holder, command=self.txt.yview, relief="flat", bd=0, width=10)
        self.txt.configure(yscrollcommand=tsb.set)
        tsb.pack(side="right", fill="y")
        self.txt.pack(side="left", fill="both", expand=True)
        self.txt.bind("<<Modified>>", self._on_text_change)
        self.txt.bind("<FocusIn>", self._hide_placeholder)
        self.txt.bind("<FocusOut>", lambda e: self._show_placeholder())
        self.txt.bind("<Control-Return>", lambda e: (self._on_start(), "break")[1])

        foot = tk.Frame(body, bg=C_CARD)
        foot.pack(fill="x", pady=(8, 0))
        self.var_at_all = tk.BooleanVar(value=False)
        ttk.Checkbutton(foot, text="@所有人", variable=self.var_at_all).pack(side="left")
        tk.Label(foot, text="@手机号", bg=C_CARD, fg=C_SUB, font=FONT_S
                 ).pack(side="left", padx=(18, 8))
        self.ent_at = self._flat_entry(foot, font=("Consolas", 10))
        self.ent_at.pack(side="left", fill="x", expand=True, ipady=4)
        tk.Label(foot, text="多个用逗号分隔", bg=C_CARD, fg=C_HINT, font=FONT_XS
                 ).pack(side="left", padx=(8, 0))

        self.lbl_count = tk.Label(foot, text="0 字", bg=C_CARD, fg=C_HINT, font=FONT_XS)
        self.lbl_count.pack(side="right", padx=(10, 0))

    # ============================ 占位提示 ============================
    def _show_placeholder(self) -> None:
        if self.txt.get("1.0", "end-1c").strip():
            return
        if self._placeholder_on:
            return
        self._placeholder_on = True
        self.txt.configure(fg=C_HINT)
        self.txt.insert("1.0", PLACEHOLDER)

    def _hide_placeholder(self, _event=None) -> None:
        if self._placeholder_on:
            self._placeholder_on = False
            self.txt.delete("1.0", "end")
            self.txt.configure(fg=C_TEXT)

    def _content(self) -> str:
        if self._placeholder_on:
            return ""
        return self.txt.get("1.0", "end-1c").strip()

    # ============================ 配置 ============================
    def _load_config(self, quiet: bool = False) -> None:
        # 首次运行（或 robots.json 被删）时自动生成一份模板，避免直接报错
        if not os.path.isfile(CONFIG_PATH):
            core.write_template(CONFIG_PATH)
            self._log(f"i 未找到 robots.json，已在 {SCRIPT_DIR} 生成模板，请填写 access_token", "warn")

        try:
            settings, robots = core.load_config(CONFIG_PATH)
        except Exception as exc:  # noqa: BLE001
            if not quiet:
                messagebox.showerror("配置读取失败", str(exc))
            self.lbl_config.configure(text="配置读取失败，检查 robots.json", fg=C_DANGER)
            self._log(f"x 配置读取失败：{exc}", "err")
            self.robots = []
            self._render_robots()
            return

        self.settings = settings
        self.robots = robots
        self.lbl_config.configure(text=f"{len(robots)} 个机器人 · robots.json", fg=C_SUB)
        self._render_robots()
        if not quiet:
            self._log(f"✓ 已重新加载配置：{len(robots)} 个机器人", "ok")
            self._update_preview()

    def _render_robots(self) -> None:
        for w in self.robot_frame.winfo_children():
            w.destroy()
        self.robot_vars.clear()

        if not self.robots:
            tk.Label(self.robot_frame, text="配置里没有可用机器人", bg=C_CARD,
                     fg=C_SUB, font=FONT_S).pack(anchor="w", pady=8)
            return

        for r in self.robots:
            var = tk.BooleanVar(value=r["enabled"])
            self.robot_vars[r["name"]] = var
            line = tk.Frame(self.robot_frame, bg=C_CARD)
            line.pack(fill="x", anchor="w", pady=(3, 0))
            ttk.Checkbutton(line, text=r["name"], variable=var,
                            command=self._update_preview).pack(side="left", anchor="w")

            tags = []
            if not r["enabled"]:
                tags.append("已停用")
            if not r["secret"]:
                tags.append("未加签")
            if r["at_all"]:
                tags.append("@所有人")
            elif r["at_mobiles"]:
                tags.append(f"@{len(r['at_mobiles'])}人")

            desc = r.get("desc", "")
            if len(desc) > 18:
                desc = desc[:18] + "…"
            sub = " · ".join(([desc] if desc else []) + tags)
            if sub:
                tk.Label(self.robot_frame, text="       " + sub, bg=C_CARD,
                         fg=C_DANGER if not r["enabled"] else C_HINT,
                         font=FONT_XS, anchor="w").pack(fill="x", anchor="w")

        self.robot_frame.update_idletasks()
        self.left_canvas.configure(scrollregion=self.left_canvas.bbox("all"))
        self._bind_wheel(self.robot_frame)

    def _reload_config(self) -> None:
        if self.running:
            messagebox.showwarning("提示", "正在发送中，请先停止再重新加载配置")
            return
        self._load_config(quiet=False)

    def _open_editor(self) -> None:
        if self.running:
            messagebox.showwarning("提示", "正在发送中，请先停止再修改配置")
            return
        RobotEditor(self.root, on_saved=self._on_robots_saved)

    def _on_robots_saved(self) -> None:
        self._load_config(quiet=True)
        self._update_preview()
        self._log("✓ 机器人配置已保存并重新加载", "ok")

    def _preview_payload(self) -> None:
        robots = self._selected_robots()
        if not robots:
            messagebox.showwarning("提示", "请先勾选一个发送目标")
            return
        content = self._content()
        if not content:
            messagebox.showwarning("提示", "消息内容为空")
            return
        at_mobiles = [m.strip() for m in self.ent_at.get().replace("，", ",").split(",") if m.strip()]
        payload = core.make_payload(self.var_type.get(),
                                    {"content": content,
                                     "title": self.ent_title.get().strip() or "通知"},
                                    at_mobiles, bool(self.var_at_all.get()))

        win = tk.Toplevel(self.root)
        win.title("实际发送内容预览")
        win.geometry("640x420")
        win.configure(bg=C_BG)
        win.transient(self.root)

        tk.Label(win, text="下面是真正发出去的 JSON —— 内容就是你输入的原文，脚本不会加任何前缀或轮次",
                 bg=C_BG, fg=C_SUB, font=FONT_S, wraplength=600, justify="left"
                 ).pack(anchor="w", padx=14, pady=(12, 6))

        holder = tk.Frame(win, bg=C_CARD, highlightbackground=C_BORDER, highlightthickness=1)
        holder.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        txt = tk.Text(holder, bg="#0f1420", fg="#c9d1d9", font=FONT_MONO, relief="flat",
                      bd=0, wrap="word", padx=10, pady=8)
        txt.pack(fill="both", expand=True)
        txt.insert("1.0", json.dumps(payload, ensure_ascii=False, indent=2))
        txt.configure(state="disabled")

    def _check_all(self, flag: bool) -> None:
        for var in self.robot_vars.values():
            var.set(flag)
        self._update_preview()

    def _on_left_wheel(self, event) -> str:
        if self.left_canvas.yview() != (0.0, 1.0):
            self.left_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        return "break"

    def _bind_wheel(self, widget) -> None:
        try:
            widget.bind("<MouseWheel>", self._on_left_wheel)
        except Exception:
            pass
        for child in widget.winfo_children():
            self._bind_wheel(child)

    # ============================ 交互 ============================
    def _on_mode_change(self) -> None:
        if self.mode.get() == "at":
            self.ent_time.configure(state="normal", bg="#f2f4f7")
        else:
            self.ent_time.configure(state="disabled", bg="#f7f8fa")
        self._update_preview()

    def _on_type_change(self) -> None:
        if self.var_type.get() == "markdown":
            self.lbl_title.pack(side="left")
            self.ent_title.pack(side="left", fill="x", expand=True, padx=(8, 0), ipady=4)
        else:
            self.lbl_title.pack_forget()
            self.ent_title.pack_forget()
        self._update_preview()

    def _on_text_change(self, _event=None) -> None:
        if self.txt.edit_modified():
            n = 0 if self._placeholder_on else len(self.txt.get("1.0", "end-1c"))
            self.lbl_count.configure(text=f"{n} 字")
            self.txt.edit_modified(False)

    def _quick_time(self, minutes: int) -> None:
        self.mode.set("at")
        self.ent_time.configure(state="normal", bg="#f2f4f7")
        self.ent_time.delete(0, "end")
        self.ent_time.insert(0, fmt_dt(dt.datetime.now() + dt.timedelta(minutes=minutes)))
        self._update_preview()

    def _safe_int(self, var, default: int) -> int:
        try:
            return int(var.get())
        except Exception:
            return default

    def _selected_robots(self) -> list[dict]:
        return [r for r in self.robots if self.robot_vars.get(r["name"]) is not None
                and self.robot_vars[r["name"]].get()]

    def _interval_seconds(self) -> float:
        val = self._safe_int(self.var_interval, 30)
        return max(0.0, val * UNIT_SECONDS.get(self.var_unit.get(), 60))

    def _update_preview(self) -> None:
        robots = self._selected_robots()
        count = max(1, self._safe_int(self.var_count, 1))
        interval = self._interval_seconds()

        if self.mode.get() == "at":
            start = parse_start_time(self.ent_time.get())
            if start is None:
                self.lbl_plan.configure(text="⚠ 时间格式不对\n示例：2026-10-31 01:00:00 或 01:00",
                                        fg=C_DANGER)
                return
        else:
            start = dt.datetime.now()

        total_msgs = count * max(1, len(robots))
        end = start + dt.timedelta(seconds=interval * (count - 1)) if count > 1 else start

        lines = [f"开始：{fmt_dt(start)}" if self.mode.get() == "at" else "开始：立即"]
        if count > 1:
            lines.append(f"共 {count} 次 · 间隔 {fmt_duration(interval)}")
            lines.append(f"预计结束 {end:%m-%d %H:%M:%S}")
        else:
            lines.append("只发 1 次")
        lines.append(f"目标 {len(robots)} 个群 · 合计 {total_msgs} 条")

        color = C_SUB
        if count > 1 and interval < 3:
            lines.append("⚠ 间隔 <3 秒，可能触发钉钉限流")
            color = C_WARN
        elif len(robots) > 1 and total_msgs > 20 and count == 1:
            lines.append("⚠ 单轮消息较多，注意限流")
            color = C_WARN

        self.lbl_plan.configure(text="\n".join(lines), fg=color)

    # ============================ 日志 ============================
    def _log(self, text: str, tag: str = "") -> None:
        self.log.configure(state="normal")
        self.log.insert("end", f"[{dt.datetime.now():%H:%M:%S}] ", "dim")
        self.log.insert("end", text + "\n", tag)
        self.log.see("end")
        self.log.configure(state="disabled")

    def _clear_log(self) -> None:
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def _poll(self) -> None:
        try:
            while True:
                item = self.q.get_nowait()
                kind = item[0]
                if kind == "log":
                    self._log(item[1], item[2] if len(item) > 2 else "")
                elif kind == "status":
                    self.lbl_status.configure(text=item[1])
                elif kind == "progress":
                    self.progress.configure(value=item[1])
                elif kind == "done":
                    self._finish(item[1])
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    # ============================ 发送 ============================
    def _on_start(self) -> None:
        if self.running:
            return

        robots = self._selected_robots()
        if not robots:
            messagebox.showwarning("提示", "请至少勾选一个发送目标")
            return

        content = self._content()
        if not content:
            messagebox.showwarning("提示", "消息内容不能为空")
            self.txt.focus_set()
            return

        count = self._safe_int(self.var_count, 0)
        if count < 1 or count > 999:
            messagebox.showwarning("提示", "发送次数需在 1 ~ 999 之间")
            return

        interval = self._interval_seconds()
        if count > 1 and interval < 1:
            messagebox.showwarning("提示", "间隔至少 1 秒")
            return

        if self.mode.get() == "at":
            start = parse_start_time(self.ent_time.get())
            if start is None:
                messagebox.showwarning("提示", "时间格式不对\n示例：2026-10-31 01:00:00 或 01:00")
                return
            if start <= dt.datetime.now():
                if not messagebox.askyesno("时间已过", f"开始时间 {fmt_dt(start)} 已经过去了。\n是否改为立即开始？"):
                    return
                start = dt.datetime.now()
        else:
            start = dt.datetime.now()

        at_mobiles = [m.strip() for m in self.ent_at.get().replace("，", ",").split(",") if m.strip()]

        plan = Plan(robots=robots, msgtype=self.var_type.get(), content=content,
                    title=self.ent_title.get().strip() or "通知",
                    at_mobiles=at_mobiles, at_all=bool(self.var_at_all.get()),
                    start=start, interval_sec=interval, count=count)

        self._save_draft()
        self.stop_event.clear()
        self.running = True
        self.btn_start.configure(state="disabled", bg="#8ec5f2")
        self.btn_stop.configure(state="normal")
        self.progress.configure(maximum=count, value=0)

        self._log("─" * 46, "dim")
        self._log(f"任务启动 · {plan.msgtype} · {count} 次 · 间隔 {fmt_duration(interval)}", "info")
        self._log(f"目标：{'、'.join(r['name'] for r in robots)}", "info")
        self._log(f"首次发送：{fmt_dt(start)}", "info")

        self.worker = threading.Thread(target=self._run, args=(plan,), daemon=True)
        self.worker.start()

    def _run(self, plan: Plan) -> None:
        total = plan.count
        done_rounds = 0
        fail_rounds = 0

        for i in range(total):
            if self.stop_event.is_set():
                break

            target = plan.start + dt.timedelta(seconds=plan.interval_sec * i)
            if not self._wait_until(target, i + 1, total):
                break

            self.q.put(("log", f"—— 第 {i + 1}/{total} 轮 · {dt.datetime.now():%H:%M:%S} ——", "info"))
            round_ok = 0
            for robot in plan.robots:
                if self.stop_event.is_set():
                    break
                payload = core.make_payload(plan.msgtype, {"content": plan.content,
                                                          "title": plan.title},
                                            plan.at_mobiles, plan.at_all)
                ok, err = self._send_one(payload, robot)
                if ok:
                    round_ok += 1
                    self.q.put(("log", f"  ✓ {robot['name']} 发送成功", "ok"))
                else:
                    self.q.put(("log", f"  x {robot['name']} 失败：{err}", "err"))

            done_rounds += 1
            if round_ok < len(plan.robots):
                fail_rounds += 1
            self.q.put(("progress", done_rounds))

            if i < total - 1 and not self.stop_event.is_set():
                nxt = target + dt.timedelta(seconds=plan.interval_sec)
                self.q.put(("log", f"  下次：{fmt_dt(nxt)}（{fmt_duration(plan.interval_sec)}后）", "dim"))

        stopped = self.stop_event.is_set()
        summary = (f"已停止 · 完成 {done_rounds}/{total} 轮" if stopped
                   else f"全部完成 · {done_rounds}/{total} 轮")
        if fail_rounds:
            summary += f"（{fail_rounds} 轮有失败）"
        self.q.put(("done", summary))

    def _wait_until(self, target: dt.datetime, idx: int, total: int) -> bool:
        while True:
            if self.stop_event.is_set():
                return False
            remain = (target - dt.datetime.now()).total_seconds()
            if remain <= 0:
                return True
            self.q.put(("status", f"等待第 {idx}/{total} 轮 · 剩余 {fmt_duration(remain)}"))
            if self.stop_event.wait(min(remain, 0.5)):
                return False

    def _send_one(self, payload: dict, robot: dict) -> tuple[bool, str]:
        retries = int(self.settings.get("max_retry", 3))
        last = ""
        for attempt in range(1, retries + 1):
            if self.stop_event.is_set():
                return False, "已停止"
            try:
                url = core.build_url(robot["access_token"], robot["secret"])
                res = core._post_json(url, payload, float(self.settings.get("timeout", 10)))
                code = res.get("errcode", -1)
                if code == 0:
                    return True, ""
                hint = core.ERR_HINTS.get(code, "")
                last = f"errcode={code} {res.get('errmsg')}" + (f"（{hint}）" if hint else "")
                if code not in (130101, -1):
                    return False, last
            except Exception as exc:  # noqa: BLE001
                last = f"{type(exc).__name__}: {exc}"
            if attempt < retries:
                self.q.put(("log", f"    重试中（{last}）", "warn"))
                self.stop_event.wait(float(self.settings.get("retry_delay", 2)))
        return False, last

    def _on_stop(self) -> None:
        if not self.running:
            return
        self.stop_event.set()
        self.lbl_status.configure(text="正在停止…")
        self._log("正在停止，等待当前请求结束…", "warn")

    def _finish(self, summary: str) -> None:
        self.running = False
        self.btn_start.configure(state="normal", bg=C_PRIMARY)
        self.btn_stop.configure(state="disabled")
        self.lbl_status.configure(text=summary)
        self._log(summary, "ok" if "全部完成" in summary else "warn")

    # ============================ 草稿 ============================
    def _save_draft(self) -> None:
        data = {
            "content": self._content(),
            "type": self.var_type.get(),
            "title": self.ent_title.get(),
            "at_mobiles": self.ent_at.get(),
            "at_all": bool(self.var_at_all.get()),
            "count": self._safe_int(self.var_count, 1),
            "interval": self._safe_int(self.var_interval, 30),
            "unit": self.var_unit.get(),
        }
        try:
            with open(STATE_PATH, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _load_draft(self) -> None:
        if not os.path.isfile(STATE_PATH):
            self._show_placeholder()
            return
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            self._show_placeholder()
            return

        if d.get("content"):
            self.txt.configure(fg=C_TEXT)
            self.txt.insert("1.0", d["content"])
        else:
            self._show_placeholder()
        if d.get("type") in ("text", "markdown"):
            self.var_type.set(d["type"])
            self._on_type_change()
        if d.get("title"):
            self.ent_title.delete(0, "end")
            self.ent_title.insert(0, d["title"])
        if d.get("at_mobiles"):
            self.ent_at.insert(0, d["at_mobiles"])
        self.var_at_all.set(bool(d.get("at_all", False)))
        try:
            self.var_count.set(int(d.get("count", 1)))
            self.var_interval.set(int(d.get("interval", 30)))
        except Exception:
            pass
        if d.get("unit") in UNIT_SECONDS:
            self.var_unit.set(d["unit"])

    def _on_close(self) -> None:
        if self.running:
            if not messagebox.askyesno("确认退出", "正在发送中，确定要停止并退出吗？"):
                return
            self.stop_event.set()
        self._save_draft()
        self.root.destroy()


class RobotEditor(tk.Toplevel):
    """机器人配置编辑窗口：改 access_token / secret / 描述，直接写回 robots.json。"""

    FIELDS = ("name", "desc", "access_token", "secret")

    def __init__(self, master, on_saved=None):
        super().__init__(master)
        self.on_saved = on_saved
        self.raw: dict = {}
        self.robots: list[dict] = []
        self.idx = -1

        self.title("管理机器人 · 修改钉钉 API 与描述")
        self.geometry("780x560")
        self.minsize(720, 520)
        self.configure(bg=C_BG)
        self.transient(master.winfo_toplevel() if hasattr(master, "winfo_toplevel") else master)

        self._load()
        self._build()
        self._refresh_list(0)
        try:
            self.grab_set()
        except Exception:
            pass

    # ---------- 读写 ----------
    def _load(self) -> None:
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:
                raw = json.load(f)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("读取失败", f"无法读取 robots.json：\n{exc}", parent=self)
            raw = {"robots": []}
        if isinstance(raw, list):
            raw = {"robots": raw}
        self.raw = raw
        self.robots = []
        for r in raw.get("robots", []) or []:
            if not isinstance(r, dict):
                continue
            self.robots.append({
                "name": str(r.get("name") or "").strip(),
                "desc": str(r.get("desc") or "").strip(),
                "enabled": bool(r.get("enabled", True)),
                "access_token": str(r.get("access_token") or "").strip(),
                "secret": str(r.get("secret") or "").strip(),
                "at_all": bool(r.get("at_all", False)),
                "at_mobiles": list(r.get("at_mobiles") or []),
            })

    def _write_file(self) -> bool:
        self.raw["robots"] = self.robots
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(self.raw, f, ensure_ascii=False, indent=2)
            return True
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("保存失败", f"写入 robots.json 失败：\n{exc}", parent=self)
            return False

    # ---------- 界面 ----------
    def _build(self) -> None:
        wrap = tk.Frame(self, bg=C_BG)
        wrap.pack(fill="both", expand=True, padx=14, pady=12)
        wrap.columnconfigure(0, weight=0, minsize=230)
        wrap.columnconfigure(1, weight=1)
        wrap.rowconfigure(0, weight=1)

        # 左：列表
        lbox = tk.Frame(wrap, bg=C_CARD, highlightbackground=C_BORDER, highlightthickness=1)
        lbox.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        tk.Label(lbox, text="机器人列表", bg=C_CARD, fg=C_SUB, font=FONT_S
                 ).pack(anchor="w", padx=12, pady=(10, 6))

        listwrap = tk.Frame(lbox, bg=C_CARD)
        listwrap.pack(fill="both", expand=True, padx=12)
        self.lb = tk.Listbox(listwrap, bg="#fbfcfd", fg=C_TEXT, font=FONT, relief="flat",
                             bd=0, highlightthickness=1, highlightbackground=C_BORDER,
                             activestyle="none", selectbackground=C_PRIMARY,
                             selectforeground="white", exportselection=False)
        lsb = tk.Scrollbar(listwrap, command=self.lb.yview, relief="flat", bd=0, width=10)
        self.lb.configure(yscrollcommand=lsb.set)
        lsb.pack(side="right", fill="y")
        self.lb.pack(side="left", fill="both", expand=True)
        self.lb.bind("<<ListboxSelect>>", self._on_select)

        lbrow = tk.Frame(lbox, bg=C_CARD)
        lbrow.pack(fill="x", padx=12, pady=10)
        for txt, fn in (("新增", self._add), ("删除", self._delete)):
            tk.Button(lbrow, text=txt, command=fn, bg="#f2f4f7", fg=C_TEXT, font=FONT_S,
                      relief="flat", bd=0, cursor="hand2", padx=12, pady=3,
                      activebackground="#e6eaf0").pack(side="left", padx=(0, 8))

        # 右：表单
        rbox = tk.Frame(wrap, bg=C_CARD, highlightbackground=C_BORDER, highlightthickness=1)
        rbox.grid(row=0, column=1, sticky="nsew")
        tk.Label(rbox, text="编辑选中机器人", bg=C_CARD, fg=C_SUB, font=FONT_S
                 ).pack(anchor="w", padx=16, pady=(10, 8))

        form = tk.Frame(rbox, bg=C_CARD)
        form.pack(fill="both", expand=True, padx=16)
        form.columnconfigure(1, weight=1)

        self.vars = {k: tk.StringVar() for k in self.FIELDS}
        self.var_enabled = tk.BooleanVar(value=True)

        rows = (
            ("name", "名称（唯一标识）", "用于面板显示和 --robot 定位，不能重名"),
            ("desc", "描述 / 备注", "随便写，只影响面板显示，不会发到群里"),
            ("access_token", "access_token", "Webhook 里 access_token= 后面那串"),
            ("secret", "加签密钥 secret", "SEC 开头；不用加签就留空"),
        )
        for i, (key, label, hint) in enumerate(rows):
            tk.Label(form, text=label, bg=C_CARD, fg=C_SUB, font=FONT_S
                     ).grid(row=i * 2, column=0, sticky="w", pady=(10, 2))
            ent = tk.Entry(form, textvariable=self.vars[key], bg="#f2f4f7", fg=C_TEXT,
                           relief="flat", bd=0, font=("Consolas", 10) if key in
                           ("access_token", "secret") else FONT, insertbackground=C_TEXT)
            ent.grid(row=i * 2, column=1, sticky="ew", padx=(12, 0), pady=(10, 2), ipady=5)
            tk.Label(form, text=hint, bg=C_CARD, fg=C_HINT, font=FONT_XS
                     ).grid(row=i * 2 + 1, column=1, sticky="w", padx=(12, 0))

        ttk.Checkbutton(form, text="启用这个群（不勾选 = 暂停发送）",
                        variable=self.var_enabled).grid(row=8, column=0, columnspan=2,
                                                        sticky="w", pady=(14, 0))

        self.lbl_msg = tk.Label(form, text="", bg=C_CARD, fg=C_SUB, font=FONT_S,
                                wraplength=420, justify="left")
        self.lbl_msg.grid(row=9, column=0, columnspan=2, sticky="w", pady=(10, 0))

        act = tk.Frame(rbox, bg=C_CARD)
        act.pack(fill="x", padx=16, pady=(8, 14))
        tk.Button(act, text="保存并应用", command=self._save, bg=C_PRIMARY, fg="white",
                  font=FONT_B, relief="flat", bd=0, cursor="hand2", padx=22, pady=6,
                  activebackground=C_PRIMARY_D, activeforeground="white").pack(side="left")
        tk.Button(act, text="测试这条配置", command=self._test, bg=C_CARD, fg=C_TEXT,
                  font=FONT_S, relief="solid", bd=1, cursor="hand2", padx=14, pady=5,
                  activebackground="#e8edf5").pack(side="left", padx=(10, 0))
        tk.Button(act, text="关闭", command=self._close, bg=C_CARD, fg=C_SUB,
                  font=FONT_S, relief="solid", bd=1, cursor="hand2", padx=14, pady=5,
                  activebackground="#e8edf5").pack(side="right")

    # ---------- 逻辑 ----------
    def _refresh_list(self, select: int | None = None) -> None:
        self.lb.delete(0, "end")
        for r in self.robots:
            mark = "" if r["enabled"] else "（停用）"
            desc = f"  · {r['desc']}" if r["desc"] else ""
            self.lb.insert("end", f"{r['name']}{mark}{desc}")
        if select is not None and 0 <= select < len(self.robots):
            self.lb.selection_set(select)
            self.lb.see(select)
            self.idx = select
            self._fill_form()

    def _fill_form(self) -> None:
        if not (0 <= self.idx < len(self.robots)):
            for v in self.vars.values():
                v.set("")
            self.var_enabled.set(True)
            return
        r = self.robots[self.idx]
        for k in self.FIELDS:
            self.vars[k].set(r.get(k, ""))
        self.var_enabled.set(bool(r["enabled"]))

    def _commit_form(self) -> None:
        if not (0 <= self.idx < len(self.robots)):
            return
        r = self.robots[self.idx]
        for k in self.FIELDS:
            r[k] = self.vars[k].get().strip()
        r["enabled"] = bool(self.var_enabled.get())

    def _on_select(self, _event=None) -> None:
        sel = self.lb.curselection()
        if not sel:
            return
        new_idx = int(sel[0])
        if new_idx == self.idx:
            return
        self._commit_form()
        self.idx = new_idx
        self._fill_form()

    def _add(self) -> None:
        self._commit_form()
        used = {r["name"] for r in self.robots}
        n = len(self.robots) + 1
        while f"新群{n}" in used:
            n += 1
        self.robots.append({"name": f"新群{n}", "desc": "", "enabled": False,
                            "access_token": "", "secret": "",
                            "at_all": False, "at_mobiles": []})
        self.idx = len(self.robots) - 1
        self._refresh_list(self.idx)
        self._msg("已新增，填好 access_token / secret 后点「保存并应用」", C_WARN)

    def _delete(self) -> None:
        if not (0 <= self.idx < len(self.robots)):
            return
        name = self.robots[self.idx]["name"]
        if not messagebox.askyesno("确认删除", f"确定删除机器人「{name}」？\n（会直接写入 robots.json）",
                                   parent=self):
            return
        self.robots.pop(self.idx)
        self.idx = min(self.idx, len(self.robots) - 1)
        if self._write_file():
            self._refresh_list(self.idx if self.robots else None)
            self._fill_form()
            self._notify_saved()
            self._msg(f"已删除「{name}」", C_OK)

    def _validate(self) -> str:
        """返回错误信息，空字符串表示通过。"""
        for i, r in enumerate(self.robots):
            if not r["name"]:
                return f"第 {i + 1} 个机器人的「名称」不能为空"
            if r["enabled"]:      # 停用的群允许留占位符，不强制校验
                if not r["access_token"]:
                    return f"「{r['name']}」缺少 access_token"
                if " " in r["access_token"]:
                    return f"「{r['name']}」的 access_token 里有空格，请检查是否复制多了"
        names = [r["name"] for r in self.robots]
        dup = {n for n in names if names.count(n) > 1}
        if dup:
            return f"名称重复：{'、'.join(dup)}（名称必须唯一）"
        return ""

    def _save(self) -> None:
        self._commit_form()
        err = self._validate()
        if err:
            self._msg(f"x {err}", C_DANGER)
            return
        if not self._write_file():
            return
        self._refresh_list(self.idx)
        self._notify_saved()
        self._msg("✓ 已保存到 robots.json 并立即生效", C_OK)

    def _test(self) -> None:
        self._commit_form()
        if not (0 <= self.idx < len(self.robots)):
            self._msg("x 请先选中一个机器人", C_DANGER)
            return
        r = self.robots[self.idx]
        if not r["access_token"]:
            self._msg("x access_token 为空，无法测试", C_DANGER)
            return

        self._msg("正在发送测试消息…", C_SUB)
        self.update_idletasks()
        payload = core.make_payload("text", {
            "content": f"【测试】机器人「{r['name']}」配置连通性测试，收到请忽略。"}, [], False)
        try:
            url = core.build_url(r["access_token"], r["secret"] or None)
            res = core._post_json(url, payload, 10)
            code = res.get("errcode", -1)
            if code == 0:
                self._msg("✓ 测试成功，群里应该已经收到消息了", C_OK)
            else:
                hint = core.ERR_HINTS.get(code, "")
                self._msg(f"x 测试失败：errcode={code} {res.get('errmsg')}"
                          + (f"（{hint}）" if hint else ""), C_DANGER)
        except Exception as exc:  # noqa: BLE001
            self._msg(f"x 测试失败：{type(exc).__name__}: {exc}", C_DANGER)

    def _notify_saved(self) -> None:
        if self.on_saved:
            try:
                self.on_saved()
            except Exception:
                pass

    def _msg(self, text: str, color: str) -> None:
        self.lbl_msg.configure(text=text, fg=color)

    def _close(self) -> None:
        self._commit_form()
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()


def main() -> None:
    root = tk.Tk()
    Panel(root)
    if "--check" in sys.argv:
        root.update()
        root.destroy()
        print("UI 自检通过")
        return
    root.mainloop()


if __name__ == "__main__":
    main()
