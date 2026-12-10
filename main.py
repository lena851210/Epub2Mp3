# -*- coding: utf-8 -*-
"""
模块4：主应用程序 - GUI 界面和核心业务逻辑
"""

import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import subprocess
import tempfile
import platform
import shutil
import time
import threading
from typing import Optional
from pathlib import Path

from pydub import AudioSegment

from models import (
    ConfigManager,
    DurationEstimator,
    EdgeTTSWrapper,
    TTSRequestStopped,
    VOICE_MAPPING,
    BASE_WORDS_PER_MINUTE,
    DEFAULT_PITCH,
    DEFAULT_SPEED,
    DEFAULT_VOICE_NAME,
    DEFAULT_VOLUME,
    DEFAULT_WORDS_PER_MINUTE,
)
from pronunciation_store import PronunciationStore, resolve_rules, book_key
from correction_updates import CorrectionUpdateStore
from audio_processor import prepare_reading_text
from qwen_engine import (
    QwenEngine, QWEN_VOICE, QWEN_VOICES, QWEN_AUDIO_DEFAULTS, QWEN_AUDIO_LIMITS,
    load_voice_references,
    save_voice_reference, read_voice_description, update_voice_reference, archive_voice_reference,
)
from qwen_segments import qwen_chapter_excerpt
from qwen_resume_cache import CACHE_NAME, asset_hash, cache_lock, scan_cache
from qwen_voice_picker import QwenVoicePicker

from epub_processor import convert_epub_to_txt
from generation_manager import GenerationMixin
from file_manager import (
    CHAPTER_COLUMNS, FileManagerMixin, chapter_status_group, display_task_progress, display_task_status,
)

CREATE_QWEN_VOICE = '＋ 创建音色…'

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
except ImportError:
    DND_FILES = None
    TkinterDnD = None


class AudiobookGenerator(FileManagerMixin, GenerationMixin):
    """有声书生成工具 - 主应用类"""

    @staticmethod
    def _create_root_window():
        """创建主窗口；拖放扩展异常时保证 App 仍能启动。"""
        if TkinterDnD is not None:
            try:
                return TkinterDnD.Tk(), True
            except Exception as e:
                print(f"文件拖放暂不可用，已回退到普通窗口: {e}")
        return tk.Tk(), False

    def __init__(self):
        self.config_mgr = ConfigManager(self._get_config_path())
        self.pronunciation_store = PronunciationStore(os.path.join(os.path.dirname(self._get_config_path()), "pronunciation_rules.json"))
        self.audio_update_store = CorrectionUpdateStore(self.pronunciation_store.path.with_name('pronunciation_audio_updates.json'))
        self.edge = EdgeTTSWrapper()
        self.qwen_voice_dir = Path(self._get_config_path()).parent / 'outputs' / 'qwen-voices'
        self._qwen_presets = dict(self.config_mgr.get('qwen', {}).get('preset_names', {}))
        self._qwen_voices = load_voice_references(self.qwen_voice_dir, self._qwen_presets)
        self.qwen = QwenEngine(voices=self._qwen_voices)
        self.voice_design_dialog = None
        self.duration_estimator = DurationEstimator(BASE_WORDS_PER_MINUTE)

        self.root, self.drag_and_drop_available = self._create_root_window()
        self.root.title("EPUB to MP3 - V2.3.0")
        self.root.geometry("960x680")
        self.root.minsize(720, 560)
        self.stop_flag = False
        self.tts_cancel_event = threading.Event()
        self.is_generating = False
        self.generation_thread = None
        self.exit_after_stop = False
        self.is_previewing = False
        self.preview_cancel_event = threading.Event()
        self.is_importing_epub = False
        self.task_files = []
        self.task_statuses = {}
        self.task_progress = {}
        self.task_started_at = None
        self.elapsed_timer_job = None
        self.last_elapsed_seconds = 0

        # UI 状态管理
        self.selection_states = {}
        self.file_chars = {}
        self.error_detail = {}

        # 动画效果
        self.spinner_frames = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
        self.spinner_active = {}
        self.spinner_job = None

        # 目录监测
        self.dir_watch_job = None
        self.last_dir_snapshot = None

        self.create_ui()
        self._setup_epub_drop()
        self._start_dir_watch()

    def _get_config_path(self) -> str:
        """获取配置文件路径"""
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")

    def create_ui(self):
        """创建 UI 界面"""
        style = ttk.Style(self.root)
        sysname = platform.system()
        try:
            if sysname == "Windows":
                style.theme_use("vista")
            elif sysname == "Darwin":
                style.theme_use("aqua")
            else:
                style.theme_use("clam")
        except Exception:
            pass

        base_font = ("Helvetica" if sysname == "Darwin" else "Segoe UI", 11)
        style.configure(".", font=base_font)
        style.configure("Treeview.Heading", font=(base_font[0], base_font[1], "bold"))
        style.configure("Treeview", rowheight=28, indent=0)
        button_padding = (10, 7, 10, 5) if sysname == "Darwin" else (10, 6)
        primary_padding = (12, 8, 12, 6) if sysname == "Darwin" else (12, 7)
        style.configure("App.TButton", font=base_font, padding=button_padding, anchor="center")
        style.configure(
            "Primary.TButton",
            font=(base_font[0], base_font[1], "bold"),
            padding=primary_padding,
            anchor="center",
        )
        style.configure(
            "ImportPrimary.TButton",
            font=(base_font[0], base_font[1], "bold"),
            padding=primary_padding,
            anchor="center",
            foreground="white",
            background="#1677FF",
        )
        style.map(
            "ImportPrimary.TButton",
            foreground=[("disabled", "#E6E6E6"), ("!disabled", "white")],
            background=[("pressed", "#0958D9"), ("active", "#4096FF"), ("!disabled", "#1677FF")],
        )
        style.configure(
            "Accent.TButton",
            font=(base_font[0], base_font[1], "bold"),
            padding=primary_padding,
            anchor="center",
        )
        # 去掉原生 Toolbutton 的白色方框，只保留克制的重置图标。
        style.layout(
            "ResetIcon.TButton",
            [("Button.padding", {"sticky": "nswe", "children": [("Button.label", {"sticky": "nswe"})]})],
        )
        style.configure(
            "ResetIcon.TButton",
            font=(base_font[0], 13, "normal"),
            foreground="#6E6E73",
            padding=(4, 1),
            anchor="center",
        )
        style.map(
            "ResetIcon.TButton",
            foreground=[("disabled", "#B8B8B8"), ("pressed", "#0958D9"), ("active", "#1677FF")],
        )

        main = ttk.Frame(self.root, padding=(12, 10, 12, 10))
        main.grid(row=0, column=0, sticky="nsew")
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)

        main.columnconfigure(0, weight=1)
        main.rowconfigure(0, weight=3)
        main.rowconfigure(1, weight=0)
        main.rowconfigure(2, weight=0)
        main.rowconfigure(3, weight=0)
        main.rowconfigure(4, weight=0)

        # =========================
        # Step 1：文本准备
        # =========================
        files_lf = ttk.LabelFrame(main, text="Step 1：文本准备（导入 EPUB / 查看 TXT）", padding=(10, 8))
        files_lf.grid(row=0, column=0, sticky="nsew", pady=(0, 8))
        files_lf.columnconfigure(0, weight=1)
        files_lf.rowconfigure(2, weight=1)

        topbar = ttk.Frame(files_lf)
        topbar.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        topbar.columnconfigure(0, weight=0)
        topbar.columnconfigure(1, weight=1)
        topbar.columnconfigure(2, weight=0)

        left_info = ttk.Frame(topbar)
        left_info.grid(row=0, column=0, sticky="w")
        ttk.Label(left_info, text="TXT列表（双击名称可预览）").pack(side="left", padx=(0, 12))

        mid_actions = ttk.Frame(topbar)
        mid_actions.grid(row=0, column=1, sticky="w")

        self.chapter_selection_buttons = []
        for label, command, padding in (
            ("【全选】", self.select_all_files, 6),
            ("【全不选】", self.unselect_all_files, 6),
            ("【反选】", self.invert_selection, 10),
        ):
            button = ttk.Button(mid_actions, text=label, command=command, style="Toolbutton", width=8)
            button.pack(side="left", padx=(0, padding))
            self.chapter_selection_buttons.append(button)

        self.files_info_var = tk.StringVar(value="当前目录未加载")
        ttk.Label(mid_actions, textvariable=self.files_info_var, foreground="#666").pack(side="left")

        right_main_action = ttk.Frame(topbar)
        right_main_action.grid(row=0, column=2, sticky="e")

        self.import_epub_btn = ttk.Button(
            right_main_action,
            text="📘 导入 EPUB",
            command=self.import_epub,
            width=20,
            style=("Accent.TButton" if sysname == "Darwin" else "ImportPrimary.TButton")
        )
        self.import_epub_btn.pack(side="right")

        self.files_tree = ttk.Treeview(files_lf, columns=tuple(CHAPTER_COLUMNS), show="tree headings")
        self.checkbox_unchecked_image = tk.PhotoImage(
            master=self.root,
            file=os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "checkbox_unchecked.png"),
        )
        self.checkbox_checked_image = tk.PhotoImage(
            master=self.root,
            file=os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "checkbox_checked.png"),
        )
        self.files_tree.heading("#0", text="选择", anchor="center")
        self.setup_chapter_view()

        self.files_tree.column("#0", width=52, minwidth=44, anchor="center", stretch=False)
        self.files_tree.column("name", width=330, minwidth=250, anchor="w", stretch=True)
        self.files_tree.column("est", width=90, minwidth=82, anchor="center", stretch=False)
        self.files_tree.column("size", width=80, minwidth=78, anchor="center", stretch=False)
        self.files_tree.column("chars", width=80, minwidth=78, anchor="center", stretch=False)
        self.files_tree.column("status", width=145, minwidth=140, anchor="center", stretch=False)
        self.files_tree.column("progress", width=95, minwidth=90, anchor="center", stretch=False)

        vsb = ttk.Scrollbar(files_lf, orient="vertical", command=self.files_tree.yview)
        hsb = ttk.Scrollbar(files_lf, orient="horizontal", command=self.files_tree.xview)

        def update_horizontal_scrollbar(first, last):
            """内容完整可见时隐藏横向滚动条，窗口过窄时再自动出现。"""
            hsb.set(first, last)
            if float(first) <= 0.0 and float(last) >= 1.0:
                hsb.grid_remove()
            else:
                hsb.grid()

        self.files_tree.configure(
            yscrollcommand=vsb.set,
            xscrollcommand=update_horizontal_scrollbar,
        )
        self.files_tree.grid(row=2, column=0, sticky="nsew")
        vsb.grid(row=2, column=1, sticky="ns")
        hsb.grid(row=3, column=0, sticky="ew")
        self.root.after_idle(
            lambda: update_horizontal_scrollbar(*self.files_tree.xview())
        )

        self.files_tree.bind("<Double-1>", self.on_tree_double_click)
        self.files_tree.bind("<Button-1>", self._on_tree_click)
        self.files_tree.bind("<Button-3>", self.show_chapter_audio_menu)
        if platform.system() == 'Darwin':
            self.files_tree.bind("<Button-2>", self.show_chapter_audio_menu)
            self.files_tree.bind("<Control-Button-1>", self.show_chapter_audio_menu)
        self.chapter_audio_menu = tk.Menu(self.files_tree, tearoff=False)

        # =========================
        # Step 2：语音设置
        # =========================
        voice_lf = ttk.LabelFrame(main, text="Step 2：语音设置", padding=(10, 8))
        voice_lf.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        voice_lf.columnconfigure(1, weight=1)

        ttk.Label(voice_lf, text="音色:").grid(row=1, column=0, padx=(0, 8), pady=(0, 6), sticky="w")

        configured_voice = self.config_mgr.get("edge", {}).get("voice_name", DEFAULT_VOICE_NAME)
        default_voice_label = next(
            (label for label, code in VOICE_MAPPING.items() if code == DEFAULT_VOICE_NAME),
            "云健(男)",
        )
        current_voice = next(
            (label for label, code in VOICE_MAPPING.items() if code == configured_voice),
            default_voice_label,
        )
        if self.edge.voices and current_voice not in self.edge.voices:
            current_voice = self.edge.voices[0]

        self.voice_var = tk.StringVar(value=current_voice)
        self.voice_combo = ttk.Combobox(
            voice_lf,
            textvariable=self.voice_var,
            values=self.edge.voices,
            state="readonly"
        )
        self.voice_combo.grid(row=1, column=1, sticky="ew", padx=(0, 8), pady=(0, 6))
        saved_voice = self.config_mgr.get('qwen', {}).get('base_voice', QWEN_VOICE)
        self._qwen_voice = saved_voice if saved_voice in self._qwen_voices else next(iter(self._qwen_voices))
        self.qwen_picker = QwenVoicePicker(voice_lf, self.voice_var, lambda: self._qwen_voices,
                                          CREATE_QWEN_VOICE, self._choose_qwen_voice, self._edit_designed_voice)

        self.refresh_voice_btn = ttk.Button(
            voice_lf,
            text="刷新列表",
            command=self.refresh_voices,
            width=10,
            style="App.TButton",
        )
        self.refresh_voice_btn.grid(row=1, column=2, padx=(0, 6), pady=(0, 6), sticky="e")
        self.preview_btn = ttk.Button(
            voice_lf,
            text="▶︎ 开始试听",
            command=self.preview_audio,
            width=12,
            style="App.TButton",
        )
        self.preview_btn.grid(row=1, column=3, padx=(0, 6), pady=(0, 6), sticky="e")
        self.pronunciation_btn = ttk.Button(
            voice_lf, text="读音纠正…", command=self.open_pronunciation_manager, style="App.TButton",
        )
        self.pronunciation_btn.grid(row=1, column=4, pady=(0, 6), sticky="e")

        engine_row = ttk.Frame(voice_lf)
        engine_row.grid(row=0, column=0, columnspan=5, sticky='ew', pady=(0, 8))
        engine_picker = ttk.Frame(engine_row)
        engine_picker.grid(row=0, column=0, padx=(0, 14), sticky='w')
        ttk.Label(engine_picker, text='朗读引擎：').pack(side='left')
        self.engine_var = tk.StringVar(value='Edge（需联网）')
        self.engine_combo = ttk.Combobox(engine_picker, textvariable=self.engine_var,
            values=('Edge（需联网）', 'Qwen（本地）'), state='readonly', width=14)
        self.engine_combo.pack(side='left')
        self.engine_combo.bind('<<ComboboxSelected>>', self._engine_changed)

        slots = [ttk.Frame(engine_row) for _ in range(3)]
        for column, slot in enumerate(slots, 1):
            engine_row.columnconfigure(column, weight=1, uniform="voice_slider")
            slot.grid(row=0, column=column, sticky='ew', padx=(6, 6))
            slot.columnconfigure(0, weight=1)

        def make_slider(
            parent,
            label_text,
            var,
            from_,
            to,
            value_text_func,
            reset_value,
        ):
            frame = ttk.Frame(parent)

            def build_label():
                return value_text_func(var.get())

            label_var = tk.StringVar(value=build_label())
            label_row = ttk.Frame(frame)
            label_row.pack(fill="x", pady=(0, 2))
            ttk.Label(label_row, text=f"{label_text}:").pack(side="left")
            ttk.Label(label_row, textvariable=label_var, anchor="w").pack(side="left", padx=(6, 0))
            ttk.Button(
                label_row,
                text="↺",
                command=lambda: var.set(reset_value() if callable(reset_value) else reset_value),
                width=1,
                cursor="pointinghand",
                style="ResetIcon.TButton",
            ).pack(side="left", padx=(5, 0))
            scale = ttk.Scale(frame, from_=from_, to=to, variable=var, orient="horizontal")
            scale.pack(fill="x")

            def refresh_label(*args):
                label_var.set(build_label())

            var.trace_add("write", refresh_label)
            return frame

        def speed_text(value):
            estimated_wpm = max(1, int(BASE_WORDS_PER_MINUTE * value))
            return f"{value:.1f}×（约 {estimated_wpm} 字/分）"

        self.speed_var = tk.DoubleVar(value=self.config_mgr.get("edge", {}).get("speed", DEFAULT_SPEED))
        self.pitch_var = tk.DoubleVar(value=self.config_mgr.get("edge", {}).get("pitch", DEFAULT_PITCH))
        self.volume_var = tk.DoubleVar(value=self.config_mgr.get("edge", {}).get("volume", DEFAULT_VOLUME))
        edge_controls = (
            ('语速', self.speed_var, .5, 2.0, speed_text, DEFAULT_SPEED),
            ('音高', self.pitch_var, -50, 50, lambda value: f'{value:+.0f} Hz', DEFAULT_PITCH),
            ('音量', self.volume_var, -100, 100, lambda value: f'{value:+.0f}%', DEFAULT_VOLUME),
        )
        self._qwen_audio_vars = tuple(tk.DoubleVar() for _ in range(3))
        self._load_qwen_audio_settings()
        qwen_labels = (
            ('语速', lambda value: f'{value:.2f}×'),
            ('音高', lambda value: f'{value:+.1f} 半音'),
            ('明亮度', lambda value: f'{value:+.1f} dB'),
        )
        self.edge_sliders = []
        self.qwen_sliders = []
        for index, (slot, edge_control, (label, formatter), (low, high)) in enumerate(
                zip(slots, edge_controls, qwen_labels, QWEN_AUDIO_LIMITS)):
            edge = make_slider(slot, *edge_control)
            qwen = make_slider(slot, label, self._qwen_audio_vars[index], low, high, formatter,
                               lambda index=index: self._qwen_defaults()[index])
            edge.grid(row=0, column=0, sticky='ew')
            qwen.grid(row=0, column=0, sticky='ew')
            self.edge_sliders.append(edge)
            self.qwen_sliders.append(qwen)
        engine_row.update_idletasks()
        voice_lf.columnconfigure(2, minsize=self.refresh_voice_btn.winfo_reqwidth() + 6)
        for slot, edge, qwen in zip(slots, self.edge_sliders, self.qwen_sliders):
            slot.configure(width=max(edge.winfo_reqwidth(), qwen.winfo_reqwidth()),
                           height=max(edge.winfo_reqheight(), qwen.winfo_reqheight()))
            slot.grid_propagate(False)
            qwen.grid_remove()
        from pronunciation_preflight import PronunciationPreflight
        self.pronunciation_preflight = PronunciationPreflight(self)

        def update_wpm(*args):
            estimated_wpm = max(1, int(BASE_WORDS_PER_MINUTE * self.speed_var.get()))
            self.wpm_var.set(estimated_wpm)
            self.update_all_estimates()

        self.wpm_var = tk.IntVar(value=self.config_mgr.get("words_per_minute", DEFAULT_WORDS_PER_MINUTE))
        self.speed_var.trace_add("write", update_wpm)

        # =========================
        # Step 3：输出设置
        # =========================
        out_lf = ttk.LabelFrame(main, text="Step 3：输出设置", padding=(10, 8))
        out_lf.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        out_lf.columnconfigure(1, weight=1)

        self.merge_var = tk.BooleanVar(value=self.config_mgr.get("merge_audio", False))

        merge_row = ttk.Frame(out_lf)
        merge_row.grid(row=0, column=0, columnspan=4, sticky="ew", pady=(0, 6))

        self.merge_check = ttk.Checkbutton(
            merge_row,
            text="按目标时长组织 MP3",
            variable=self.merge_var,
            command=self.toggle_merge_options
        )
        self.merge_check.pack(side="left")
        ttk.Label(
            merge_row,
            text="（短章节合并，超长章节拆分）",
            foreground="#666"
        ).pack(side="left", padx=(6, 0))

        self.target_row = ttk.Frame(merge_row)
        ttk.Label(self.target_row, text="目标时长(分钟):").pack(side="left", padx=(12, 6))

        self.target_duration_var = tk.IntVar(value=self.config_mgr.get("target_duration", 30))
        self.target_duration_spin = ttk.Spinbox(
            self.target_row,
            from_=10,
            to=120,
            width=6,
            textvariable=self.target_duration_var
        )
        self.target_duration_spin.pack(side="left")

        dir_row = ttk.Frame(out_lf)
        dir_row.grid(row=1, column=0, columnspan=4, sticky="ew")
        dir_row.columnconfigure(1, weight=1)

        ttk.Label(dir_row, text="TXT目录:").grid(row=0, column=0, padx=(0, 8), sticky="w")
        self.txt_dir = tk.StringVar(value=self.config_mgr.get("last_txt_dir", ""))
        ttk.Entry(dir_row, textvariable=self.txt_dir).grid(row=0, column=1, sticky="ew", padx=(0, 8))
        ttk.Button(
            dir_row,
            text="浏览...",
            command=self.select_input_dir,
            width=8,
            style="App.TButton",
        ).grid(row=0, column=2, sticky="e")

        # 初始化 Step 3 显示
        self.toggle_merge_options(initial=True)

        # =========================
        # 底部操作栏
        # =========================
        action_bar = ttk.Frame(main)
        action_bar.grid(row=3, column=0, sticky="ew", pady=(4, 8))
        action_bar.columnconfigure(0, weight=1)
        action_bar.columnconfigure(1, weight=1)

        left_btns = ttk.Frame(action_bar)
        left_btns.grid(row=0, column=0, sticky="w")
        ttk.Button(
            left_btns,
            text="📁 打开音频目录",
            command=self.open_output_dir,
            width=16,
            style="App.TButton",
        ).pack(side="left")
        self.resume_cache_btn = ttk.Button(left_btns, text='续跑缓存…', command=self.manage_resume_cache,
                                           style='App.TButton')
        self.resume_cache_btn.pack(side='left', padx=(8, 0))

        right_btns = ttk.Frame(action_bar)
        right_btns.grid(row=0, column=1, sticky="e")
        self.stop_btn = ttk.Button(
            right_btns,
            text="停止",
            command=self.stop_generation,
            width=10,
            state="disabled",
            style="App.TButton",
        )
        self.stop_btn.pack(side="left", padx=(0, 10))

        self.start_btn = ttk.Button(
            right_btns,
            text="🚀 开始转换",
            command=self.start_generation,
            width=18,
            style="Primary.TButton"
        )
        self.start_btn.pack(side="left")

        self.root.bind("<Return>", lambda e: self.start_generation() if str(self.start_btn.cget("state")) != "disabled" else None)

        status_bar = ttk.Frame(main)
        status_bar.grid(row=4, column=0, sticky="ew")
        status_bar.columnconfigure(0, weight=1)

        status_text_row = ttk.Frame(status_bar)
        status_text_row.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        status_text_row.columnconfigure(0, weight=1)

        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(
            status_text_row,
            textvariable=self.status_var,
            anchor="w"
        ).grid(row=0, column=0, sticky="ew")

        self.overall_progress_text_var = tk.StringVar(value="整体进度：未开始")
        ttk.Label(
            status_text_row,
            textvariable=self.overall_progress_text_var,
            anchor="e"
        ).grid(row=0, column=1, sticky="e", padx=(12, 0))

        self.elapsed_time_var = tk.StringVar(value="总耗时：00:00:00")
        ttk.Label(
            status_text_row,
            textvariable=self.elapsed_time_var,
            anchor="e",
            foreground="#666",
        ).grid(row=0, column=2, sticky="e", padx=(12, 0))

        self.overall_progress_var = tk.DoubleVar(value=0.0)
        self.overall_progress_bar = ttk.Progressbar(
            status_bar,
            orient="horizontal",
            mode="determinate",
            maximum=100.0,
            variable=self.overall_progress_var
        )
        self.overall_progress_bar.grid(row=1, column=0, sticky="ew")

        self.root.protocol("WM_DELETE_WINDOW", self.on_closing)

        if self.config_mgr.get('last_engine') == 'Qwen（本地）':
            self.engine_var.set('Qwen（本地）')
            self._engine_changed(refresh_files=False)
        if self.txt_dir.get() and os.path.isdir(self.txt_dir.get()):
            self.load_file_list(self.txt_dir.get())

        self._warn_if_no_ffmpeg()
        self.update_all_estimates()
        self.update_action_buttons_state()

    # ====== 工具方法 ======

    def _has_ffmpeg(self) -> bool:
        """检查是否安装了 ffmpeg"""
        return shutil.which("ffmpeg") is not None

    def _warn_if_no_ffmpeg(self):
        """如果没有 ffmpeg 则警告"""
        if not self._has_ffmpeg():
            self.set_status("未检测到 ffmpeg，合并/导出可能失败。macOS 可执行: brew install ffmpeg")

    def _set_primary_button_state(self, btn, enabled: bool):
        """设置主按钮启用/禁用状态"""
        try:
            btn.configure(state=("normal" if enabled else "disabled"))
        except Exception:
            pass

    def set_status(self, text: str):
        """设置状态栏文本"""
        self.root.after(0, lambda: self.status_var.set(text))

    def estimate_duration_str(self, chars: int) -> str:
        """估算时长字符串"""
        wpm = max(1, self.wpm_var.get())
        seconds = self.duration_estimator.estimate_seconds(chars, wpm)
        return self.seconds_to_str(seconds)

    def seconds_to_str(self, total_seconds: int) -> str:
        """秒数转字符串"""
        if total_seconds < 3600:
            m = total_seconds // 60
            s = total_seconds % 60
            return f"{m}:{s:02d}"
        h = total_seconds // 3600
        m = (total_seconds % 3600) // 60
        s = total_seconds % 60
        return f"{h}:{m:02d}:{s:02d}"

    def update_all_estimates(self):
        """更新所有文件的预估时长"""
        try:
            for iid in self.selection_states:
                chars = self.file_chars.get(iid, None)
                if chars is None:
                    try:
                        chars = int(self.files_tree.set(iid, "chars"))
                        self.file_chars[iid] = chars
                    except Exception:
                        continue
                self.files_tree.set(iid, "est", self.estimate_duration_str(chars))
            self.queue_chapter_view_refresh("est")
        except Exception:
            pass

    def get_mp3_duration_str(self, path: str) -> Optional[str]:
        """获取 MP3 文件时长"""
        try:
            audio = AudioSegment.from_file(path, format="mp3")
            ms = len(audio)
            return self.seconds_to_str(int(round(ms / 1000)))
        except Exception:
            return None

    def get_audio_output_dir(self) -> str:
        """
        根据当前 TXT 目录，计算音频输出目录。
        规则：
        - 如果 TXT 目录名以 _txt 结尾，则同级生成 _Audio 目录
        - 否则退化为在 TXT 目录同级生成 “原目录名_Audio”
        """
        txt_dir = self.txt_dir.get().strip()
        if not txt_dir:
            return ""

        txt_dir = os.path.abspath(txt_dir)
        parent_dir = os.path.dirname(txt_dir)
        txt_basename = os.path.basename(txt_dir)

        if txt_basename.endswith("_txt"):
            audio_basename = txt_basename[:-4] + "_Audio"
        else:
            audio_basename = txt_basename + "_Audio"

        return os.path.join(parent_dir, audio_basename)

    def _engine_changed(self, event=None, *, refresh_files=True):
        if self.engine_var.get() == getattr(self, '_last_engine', 'Edge（需联网）'):
            return
        if self.is_generating or self.is_previewing or getattr(self, 'pronunciation_dialog', None) and self.pronunciation_dialog.window.winfo_exists():
            self.engine_var.set(getattr(self, '_last_engine', 'Edge（需联网）'))
            self.set_status('请先结束转换或试听，并关闭纠音窗口，再切换引擎。')
            return
        local = self.engine_var.get() == 'Qwen（本地）'
        if local:
            self._edge_voice = self.voice_var.get()
            self.voice_var.set(self._qwen_voice)
            self.refresh_voice_btn.grid_remove()
            self.voice_combo.grid_remove()
            self.qwen_picker.grid(row=1, column=1, sticky='ew', padx=(0, 8), pady=(0, 6))
            self.set_status('Qwen 本地朗读。')
        else:
            self.voice_combo.configure(values=self.edge.voices)
            self.voice_var.set(getattr(self, '_edge_voice', self.edge.voices[0]))
            self.qwen_picker.grid_remove()
            self.voice_combo.grid()
            self.refresh_voice_btn.grid()
            self.set_status('Edge 朗读需要联网。')
        active, hidden = (self.qwen_sliders, self.edge_sliders) if local else (self.edge_sliders, self.qwen_sliders)
        for show, hide in zip(active, hidden):
            hide.grid_remove()
            show.grid()
        self._last_engine = self.engine_var.get()
        if refresh_files:
            self.save_voice_settings()
        if refresh_files and self.txt_dir.get().strip():
            self.load_file_list(self.txt_dir.get().strip(), preserve_selection=True)

    def _choose_qwen_voice(self, name):
        self.voice_var.set(name)
        self._qwen_voice_changed()

    def _qwen_voice_changed(self):
        if self.engine_var.get() != 'Qwen（本地）' or self.voice_var.get() == self._qwen_voice:
            return
        if not self._can_manage_qwen_voice():
            self.voice_var.set(self._qwen_voice)
            return
        if self.voice_var.get() == CREATE_QWEN_VOICE:
            self.voice_var.set(self._qwen_voice)
            self._open_voice_design()
            return
        self._save_qwen_audio_settings()
        self._qwen_voice = self.voice_var.get()
        self._load_qwen_audio_settings()
        config = dict(self.config_mgr.get('qwen', {}))
        config['base_voice'] = self._qwen_voice
        self.config_mgr.set('qwen', config)
        if self.txt_dir.get().strip():
            self.load_file_list(self.txt_dir.get().strip(), preserve_selection=True)

    def _can_manage_qwen_voice(self):
        editor = getattr(self, 'pronunciation_dialog', None)
        if self.is_generating or self.is_previewing or (editor is not None and editor.window.winfo_exists()):
            self.set_status('请先结束转换或试听，并关闭纠音窗口，再操作音色。')
            return False
        return True

    def _qwen_preset_id(self, reference):
        return next((name for name, preset in QWEN_VOICES.items() if preset == reference), None)

    def _qwen_defaults(self):
        preset = self._qwen_preset_id(self._qwen_voices[self._qwen_voice])
        return self._preset_audio_defaults(preset)

    @staticmethod
    def _preset_audio_defaults(preset):
        return QWEN_AUDIO_DEFAULTS.get(preset, (1.0, 0.0, 0.0))

    def _open_voice_design(self):
        try:
            self.qwen.check_design()
        except RuntimeError as error:
            messagebox.showerror('无法创建自定义旁白', str(error), parent=self.root)
            return
        from voice_design_dialog import VoiceDesignDialog
        self.voice_design_dialog = VoiceDesignDialog(self.root, self.qwen, self._save_designed_voice)

    def _save_designed_voice(self, name, description, sample, transcript):
        reference = save_voice_reference(self.qwen_voice_dir, name, description, sample,
                                         (*self._qwen_voices, CREATE_QWEN_VOICE), transcript=transcript)
        self._qwen_voices[name] = reference
        self.voice_var.set(name)
        self._qwen_voice_changed()
        self.set_status(f'已保存并选用「{name}」。')

    def _edit_designed_voice(self, old_name):
        if not self._can_manage_qwen_voice():
            return
        reference = self._qwen_voices[old_name]
        preset = self._qwen_preset_id(reference)
        try:
            if preset:
                reference = reference._replace(filename=str(self.qwen.reference_path(old_name).resolve()))
                description = '使用清晰自然的普通话，以平稳语气朗读有声书旁白。'
            else:
                description = read_voice_description(reference)
        except (OSError, ValueError, KeyError) as error:
            messagebox.showerror('无法读取音色', str(error), parent=self.root)
            return
        from voice_design_dialog import VoiceDesignDialog
        self.voice_design_dialog = VoiceDesignDialog(
            self.root, self.qwen, lambda name, prompt, sample, transcript: self._update_designed_voice(old_name, name, prompt, sample, transcript),
            name=old_name, description=description, reference=reference,
            on_delete=lambda: self._delete_designed_voice(old_name),
            can_delete=len(self._qwen_voices) > 1)

    def _update_designed_voice(self, old_name, name, description, sample, transcript):
        existing = set(self._qwen_voices) - {old_name}
        reference = self._qwen_voices[old_name]
        preset = self._qwen_preset_id(reference)
        reserved = (*existing, CREATE_QWEN_VOICE)
        if preset:
            if not name or len(name) > 32 or not name.isprintable():
                raise ValueError('请输入 1 到 32 个字符的音色名称。')
            if name in reserved:
                raise ValueError('这个音色名称已经存在，请换一个名称。')
            if Path(sample) == self.qwen.reference_path(old_name).resolve():
                self._qwen_presets[preset] = name
            else:
                reference = save_voice_reference(self.qwen_voice_dir, name, description, sample, reserved, transcript=transcript)
                self._qwen_presets[preset] = None
        else:
            reference = update_voice_reference(reference, name, description, sample, reserved, transcript=transcript)
        self._save_qwen_audio_settings()
        config = dict(self.config_mgr.get('qwen', {}))
        audio_settings = dict(config.get('audio_settings', {}))
        old_settings = audio_settings.pop(old_name, self._preset_audio_defaults(preset))
        audio_settings[name] = old_settings
        config.update(base_voice=name, audio_settings=audio_settings, preset_names=dict(self._qwen_presets))
        self.config_mgr.set('qwen', config)
        del self._qwen_voices[old_name]
        self._qwen_voices[name] = reference
        self._qwen_voice = name
        self.voice_var.set(name)
        self._load_qwen_audio_settings()
        if self.txt_dir.get().strip():
            self.load_file_list(self.txt_dir.get().strip(), preserve_selection=True)
        self.set_status(f'已更新「{name}」。')

    def _delete_designed_voice(self, name):
        if len(self._qwen_voices) <= 1 or not self._can_manage_qwen_voice():
            return False
        parent = self.voice_design_dialog.window
        if not messagebox.askyesno('删除音色', f'从音色列表删除「{name}」？已导出的 MP3 会保留。',
                                   default='no', parent=parent):
            return False
        reference = self._qwen_voices[name]
        preset = self._qwen_preset_id(reference)
        try:
            if preset:
                self._qwen_presets[preset] = None
            else:
                archive_voice_reference(reference)
        except OSError as error:
            messagebox.showerror('无法删除音色', str(error), parent=parent)
            return False
        self._save_qwen_audio_settings()
        del self._qwen_voices[name]
        config = dict(self.config_mgr.get('qwen', {}))
        audio_settings = dict(config.get('audio_settings', {}))
        audio_settings.pop(name, None)
        if name == self._qwen_voice:
            self._qwen_voice = next(iter(self._qwen_voices))
            self.voice_var.set(self._qwen_voice)
            self._load_qwen_audio_settings()
        config.update(base_voice=self._qwen_voice, audio_settings=audio_settings, preset_names=dict(self._qwen_presets))
        self.config_mgr.set('qwen', config)
        if self.txt_dir.get().strip():
            self.load_file_list(self.txt_dir.get().strip(), preserve_selection=True)
        self.set_status(f'已删除「{name}」。')
        return True

    def _load_qwen_audio_settings(self):
        defaults = self._qwen_defaults()
        saved = self.config_mgr.get('qwen', {}).get('audio_settings', {}).get(self._qwen_voice, defaults)
        if not isinstance(saved, (list, tuple)) or len(saved) != 3:
            saved = defaults
        for var, value, default, bounds in zip(self._qwen_audio_vars, saved, defaults,
                                               QWEN_AUDIO_LIMITS):
            var.set(value if isinstance(value, (int, float)) and bounds[0] <= value <= bounds[1] else default)

    def _save_qwen_audio_settings(self):
        config = dict(self.config_mgr.get('qwen', {}))
        audio_settings = dict(config.get('audio_settings', {}))
        audio_settings[self._qwen_voice] = [round(var.get(), 2) for var in self._qwen_audio_vars]
        config['audio_settings'] = audio_settings
        self.config_mgr.set('qwen', config)

    def save_voice_settings(self):
        engine = self.engine_var.get()
        edge_voice = getattr(self, '_edge_voice', '') if engine == 'Qwen（本地）' else self.voice_var.get()
        self.config_mgr.set('last_engine', engine)
        self.config_mgr.set('edge', {
            'voice_name': VOICE_MAPPING.get(edge_voice, DEFAULT_VOICE_NAME),
            'speed': self.speed_var.get(), 'pitch': self.pitch_var.get(), 'volume': self.volume_var.get(),
        })
        self._save_qwen_audio_settings()
        self.config_mgr.flush()

    def apply_book_voice_profile(self, profile):
        engine, _, identity, speed, pitch, tone = profile
        if engine == 'Qwen':
            voice = next((name for name, reference in self._qwen_voices.items()
                          if reference.output_suffix == identity), None)
        else:
            voice = next((name for name in self.edge.voices
                          if VOICE_MAPPING.get(name, name) == identity), None)
        if voice is None or not self._can_manage_qwen_voice():
            return False
        if engine == 'Qwen':
            self._save_qwen_audio_settings()
            self._qwen_voice = voice
            self.engine_var.set('Qwen（本地）')
            self._engine_changed(refresh_files=False)
            self.voice_var.set(voice)
            for var, value in zip(self._qwen_audio_vars, (speed, pitch, tone)):
                var.set(value)
            config = dict(self.config_mgr.get('qwen', {}))
            config['base_voice'] = voice
            self.config_mgr.set('qwen', config)
        else:
            self.engine_var.set('Edge（需联网）')
            self._engine_changed(refresh_files=False)
            self.voice_var.set(voice)
            self.speed_var.set(speed)
            self.pitch_var.set(pitch)
            self.volume_var.set(tone)
        return True

    def current_qwen_options(self):
        if self.engine_var.get() != 'Qwen（本地）':
            return None
        speed, pitch, brightness = (round(var.get(), 2) for var in self._qwen_audio_vars)
        return (self._qwen_voice, speed, pitch, brightness)

    def synthesize_selected(self, text, voice, speed, pitch, volume, output_file, total_timeout=75, cancel_event=None, qwen_options=None):
        if qwen_options is not None:
            speaker, speed, pitch, brightness = qwen_options
            return self.qwen.synthesize(text, output_file, cancel_event=cancel_event, voice=speaker,
                                        speed=speed, pitch=pitch, brightness=brightness)
        return self.edge.text_to_speech(text, voice, speed, pitch, volume, output_file,
                                       total_timeout=total_timeout, cancel_event=cancel_event)

    @staticmethod
    def resolve_source_epub_dir(txt_dir: str, last_epub_path: str) -> str:
        """在 TXT 目录失效时，定位当前转换对象 EPUB 所在目录。

        优先使用与当前 ``*_txt`` 目录对应的最后一本 EPUB；
        旧版配置没有 EPUB 路径时，回退到 TXT 目录的上级目录。
        """
        normalized_txt_dir = os.path.abspath(txt_dir) if txt_dir else ""
        normalized_epub = os.path.abspath(last_epub_path) if last_epub_path else ""

        if normalized_epub and os.path.isfile(normalized_epub):
            expected_txt_dir = os.path.splitext(normalized_epub)[0] + "_txt"
            if not normalized_txt_dir or normalized_txt_dir == expected_txt_dir:
                return os.path.dirname(normalized_epub)

        if normalized_txt_dir:
            parent_dir = os.path.dirname(normalized_txt_dir)
            if os.path.isdir(parent_dir):
                return parent_dir

        return ""

    @staticmethod
    def _open_directory_path(directory: str):
        """使用当前系统打开目录。"""
        if platform.system() == "Darwin":
            subprocess.run(["open", directory], check=False)
        elif platform.system() == "Windows":
            os.startfile(directory)
        else:
            subprocess.run(["xdg-open", directory], check=False)

    def refresh_voices(self):
        """刷新语音列表"""
        if self.engine_var.get() == 'Qwen（本地）':
            self.set_status('本地音色已就绪，无需联网刷新。')
            return
        def task():
            self.set_status("正在刷新音色列表...")
            voices = self.edge.refresh_voices()

            def apply():
                if self.engine_var.get() == 'Qwen（本地）':
                    return
                self.voice_combo.configure(values=voices)
                if voices:
                    current = self.voice_var.get()
                    if current not in voices:
                        self.voice_var.set(voices[0])
                self.set_status(f"音色列表已刷新，共 {len(voices)} 个")

            self.root.after(0, apply)

        import threading
        threading.Thread(target=task, daemon=True).start()

    def toggle_merge_options(self, initial: bool = False):
        """控制目标时长设置的显示/隐藏"""
        if self.merge_var.get():
            if not self.target_row.winfo_ismapped():
                self.target_row.pack(side="left")
        else:
            if self.target_row.winfo_ismapped():
                self.target_row.pack_forget()

        if not initial:
            self.update_idletasks()
            if self.merge_var.get() and not getattr(self, '_organized_audio_notice_shown', False):
                from chapter_rebuild import ORGANIZED_AUDIO_NOTICE
                messagebox.showinfo('纠音更新范围', ORGANIZED_AUDIO_NOTICE, parent=self.root)
                self._organized_audio_notice_shown = True

    def update_idletasks(self):
        try:
            self.root.update_idletasks()
        except Exception:
            pass

    def select_input_dir(self):
        """选择输入目录"""
        last_dir = self.txt_dir.get()
        initial_dir = last_dir if last_dir and os.path.isdir(last_dir) else os.path.expanduser("~")
        p = filedialog.askdirectory(initialdir=initial_dir)
        if p:
            self.txt_dir.set(p)
            self.config_mgr.set("last_txt_dir", p)
            self.set_status("已选择目录")
            self.load_file_list(p)
            self.update_action_buttons_state()
            self._refresh_dir_snapshot()

    def read_text_file(self, path: str) -> Optional[str]:
        """读取文本文件"""
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                return f.read()
        except Exception:
            return None

    def set_file_status(self, iid: str, status_text: str, spinning: bool = False):
        """保留内部状态供统计使用，列表只显示面向用户的状态。"""
        def _apply():
            display_status = display_task_status(status_text)
            step_progress = display_task_progress(status_text)
            if self.files_tree.exists(iid):
                previous_status = self.files_tree.set(iid, "status")
                if spinning:
                    self.spinner_active[iid] = {"base": display_status, "idx": 0}
                    if self.spinner_job is None:
                        self.spinner_job = self.root.after(120, self._spinner_tick)
                else:
                    self.spinner_active.pop(iid, None)
                label = "已生成" if display_status == "✅ 已完成" else display_status
                if chapter_status_group(label) != chapter_status_group(previous_status):
                    self.queue_chapter_view_refresh("status")
                self.files_tree.set(iid, "status", label)

                if display_status in {"✅ 已完成", "↪ 已跳过"}:
                    step_progress = "100%"
                elif display_status in {"等待处理", "❌ 生成失败", "■ 已停止"}:
                    step_progress = "—"
                if step_progress and self.files_tree.set(iid, "progress") != step_progress:
                    self.files_tree.set(iid, "progress", step_progress)
                    self.queue_chapter_view_refresh("progress")

            if iid in getattr(self, "task_files", []):
                self.task_statuses[iid] = status_text
                self.update_overall_progress()

        self.root.after(0, _apply)

    def _spinner_tick(self):
        """状态动画刻度"""
        to_remove = []
        for iid, info in list(self.spinner_active.items()):
            base = info.get("base", "")
            idx = info.get("idx", 0)
            frame = self.spinner_frames[idx % len(self.spinner_frames)]
            try:
                self.files_tree.set(iid, "status", f"{base} {frame}")
            except Exception:
                to_remove.append(iid)
                continue
            info["idx"] = (idx + 1) % len(self.spinner_frames)

        for iid in to_remove:
            self.spinner_active.pop(iid, None)

        if self.spinner_active:
            self.spinner_job = self.root.after(120, self._spinner_tick)
        else:
            self.spinner_job = None

    def show_error_detail(self, iid: str):
        """显示错误详情"""
        msg = self.error_detail.get(iid, "")
        if not msg:
            messagebox.showinfo("详情", "无错误详情。")
        else:
            messagebox.showerror("失败原因", msg)

    def open_pronunciation_manager(self):
        if self.is_generating:
            messagebox.showinfo("正在转换", "请等本轮转换完成后管理词库。")
            return
        existing = getattr(self, "pronunciation_dialog", None)
        if existing is not None and existing.window.winfo_exists():
            if book_key(existing.directory) == book_key(self.txt_dir.get()):
                preflight = getattr(self, 'pronunciation_preflight', None)
                if preflight is not None:
                    preflight.update_editor(existing)
                existing.window.lift()
                return existing
            existing.close()
            if existing.window.winfo_exists():
                return  # 保留尚在试听或用户选择继续编辑的旧书内容。
        try:
            from pronunciation_dialog import PronunciationDialog
            self.pronunciation_dialog = PronunciationDialog(self, self.pronunciation_store)
            return self.pronunciation_dialog
        except (OSError, ValueError) as error:
            messagebox.showerror("无法打开朗读纠音", str(error))

    def review_pending_audio(self, source=None, editor=None):
        """首页和纠音窗口共用同一份章节更新清单。"""
        if self.is_generating or self.is_importing_epub:
            return
        directory, out_dir = self.txt_dir.get().strip(), self.get_audio_output_dir()
        if not directory or not out_dir:
            return
        if editor is None:
            existing = getattr(self, 'pronunciation_dialog', None)
            if (existing is not None and existing.window.winfo_exists()
                    and book_key(existing.directory) == book_key(directory)):
                existing.open_pending_audio(source=source)
                return

        from chapter_rebuild import build_rebuild_plan, RebuildChaptersDialog
        from pronunciation_workflow import pending_audio_targets
        status = editor.status.set if editor is not None else self.set_status
        parent = editor.window if editor is not None else self.root
        try:
            rules = resolve_rules(self.pronunciation_store.load(), '', directory)
            pending = self.audio_update_store.refresh_targets(directory, out_dir, rules)
            self.refresh_home_audio_updates()
            if editor is not None:
                editor.pending_chapters = pending
                editor.update_audio_summary()
            if not pending:
                status('当前没有待更新的纠音变动。')
                return
            settings = (self.voice_var.get(), self.speed_var.get(), self.pitch_var.get(), self.volume_var.get())
            plan = build_rebuild_plan(directory, out_dir, pending_audio_targets(pending), rules, settings,
                                      from_changes=True, qwen_options=self.current_qwen_options())
            dialog = RebuildChaptersDialog(parent, plan, self, focus_source=source)
            if dialog.location_result:
                target_editor = editor if editor is not None else self.open_pronunciation_manager()
                if target_editor is not None:
                    target_editor.locate_audio_change(dialog.location_result)
            elif dialog.result and self.start_generation(rebuild_plan=dialog.result) and editor is not None:
                editor.close()
        except (OSError, ValueError) as error:
            status('无法准备音频更新：' + str(error))

    def preview_audio(self):
        """试听音频"""
        if self.is_previewing:
            self.preview_cancel_event.set()
            self.set_status("正在停止试听…")
            return

        voice_name = self.voice_var.get()
        speed = self.speed_var.get()
        pitch = self.pitch_var.get()
        volume = self.volume_var.get()
        try:
            qwen_options = self.current_qwen_options()
        except ValueError as error:
            messagebox.showerror('语气设置', str(error))
            return
        text = ("她在窗边坐了一会儿，听着雨点落在屋檐上。" if qwen_options is not None else
                f"你好，我是你的有声书助手，现在是{voice_name}为您朗读。")

        try:
            directory = self.txt_dir.get()
            voice_code = VOICE_MAPPING.get(voice_name, voice_name)
            rules = resolve_rules(self.pronunciation_store.load(), voice_code, directory)
            selected = self.get_selected_files() if qwen_options is not None else []
            if selected:
                source = selected[0]
                raw = (Path(directory) / source).read_text(encoding='utf-8-sig')
                text = qwen_chapter_excerpt(prepare_reading_text(raw, voice_code, True, rules, source=source))
                if not text:
                    raise ValueError('第一章勾选的文本没有可试听的正文。')
            else:
                text = prepare_reading_text(text, voice_code, True, rules)
        except (OSError, ValueError) as error:
            messagebox.showerror("无法准备试听", str(error))
            return
        self.is_previewing = True
        cancel = self.preview_cancel_event
        cancel.clear()
        self.preview_btn.configure(text="◼︎ 停止试听")
        self.set_status(f'正在试听《{Path(source).stem}》开头…' if selected else '正在生成试听音频...')

        def worker():
            tmp_file = None
            try:
                with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as tmp:
                    tmp_file = tmp.name

                last_error = None
                max_attempts = 3

                for attempt in range(1, max_attempts + 1):
                    if cancel.is_set():
                        raise TTSRequestStopped()
                    try:
                        if os.path.exists(tmp_file):
                            os.remove(tmp_file)

                        self.synthesize_selected(
                            text=text,
                            voice=voice_name,
                            speed=speed,
                            pitch=pitch,
                            volume=volume,
                            output_file=tmp_file,
                            qwen_options=qwen_options,
                            cancel_event=cancel,
                        )

                        if os.path.exists(tmp_file) and os.path.getsize(tmp_file) > 0:
                            last_error = None
                            break
                        raise RuntimeError("语音服务未生成有效音频文件")
                    except TTSRequestStopped:
                        raise
                    except Exception as e:
                        if cancel.is_set():
                            raise TTSRequestStopped() from e
                        last_error = e
                        if attempt < max_attempts:
                            self.set_status(
                                f"试听暂时失败，正在自动重试（{attempt + 1}/{max_attempts}）..."
                            )
                            if cancel.wait(0.6 * attempt):
                                raise TTSRequestStopped() from e

                if last_error is not None:
                    raise last_error

                if cancel.is_set():
                    raise TTSRequestStopped()
                self.set_status("试听文件生成成功，开始播放...")
                command = (["afplay", tmp_file] if platform.system() == "Darwin" else
                           ["ffplay", "-nodisp", "-autoexit", "-loglevel", "error", tmp_file])
                proc = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    while proc.poll() is None:
                        if cancel.wait(0.05):
                            raise TTSRequestStopped()
                    if cancel.is_set():
                        raise TTSRequestStopped()
                    if proc.returncode:
                        raise subprocess.CalledProcessError(proc.returncode, command)
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=1)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()

                self.set_status("试听播放完成。")

            except TTSRequestStopped:
                self.set_status("已停止试听。")
            except FileNotFoundError:
                self.set_status("播放失败：未找到播放器（macOS 使用 afplay，其他系统使用 ffplay）。")
            except subprocess.CalledProcessError as e:
                self.set_status(f"播放命令失败: {e}")
            except Exception as e:
                friendly_message = self.format_tts_error(e)
                self.set_status("试听失败，请按提示重试。")
                self.root.after(
                    0,
                    lambda msg=friendly_message: messagebox.showerror(
                        "试听失败",
                        msg
                    )
                )
            finally:
                if tmp_file and os.path.exists(tmp_file):
                    try:
                        os.remove(tmp_file)
                    except Exception:
                        pass

                def finish_preview():
                    self.is_previewing = False
                    self.preview_btn.configure(text="▶︎ 开始试听")

                try:
                    self.root.after(0, finish_preview)
                except Exception:
                    pass

        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def format_tts_error(error: Exception) -> str:
        """把 Edge TTS 的技术错误转换成普通用户能执行的提示。"""
        technical_message = str(error).strip() or error.__class__.__name__
        lower_message = technical_message.lower()

        if "no audio was received" in lower_message:
            return (
                "语音服务本次没有返回音频，程序已自动重试 3 次。\n\n"
                "你可以这样处理：\n"
                "1. 点击「刷新列表」后重新选择音色；\n"
                "2. 保持语速、音高和音量为默认值再试听；\n"
                "3. 如果仍然失败，等待几分钟后再试。\n\n"
                f"技术信息：{technical_message}"
            )

        return (
            "试听音频生成失败，程序已自动重试 3 次。\n\n"
            "请检查网络，或点击「刷新列表」后换一个音色再试。\n\n"
            f"技术信息：{technical_message}"
        )

    def show_chapter_audio_menu(self, event):
        filename = self.files_tree.identify_row(event.y)
        if self.files_tree.identify_region(event.x, event.y) not in ('tree', 'cell') or not filename:
            return
        self.files_tree.selection_set(filename)
        directory = self.txt_dir.get().strip()
        out_dir = self.get_audio_output_dir()
        menu = self.chapter_audio_menu
        menu.delete(0, 'end')
        menu.add_command(label='播放最新纠音版', command=lambda: self.open_chapter_correction(filename, directory, out_dir))
        menu.add_command(label='在文件夹中显示最新纠音版',
                         command=lambda: self.open_chapter_correction(filename, directory, out_dir, reveal=True))
        folder = Path(out_dir) / '纠音备份'
        if out_dir and folder.is_dir() and not folder.is_symlink():
            menu.add_separator()
            menu.add_command(label='打开纠音备份目录', command=lambda: self._open_directory_path(str(folder)))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return 'break'

    def open_chapter_correction(self, filename, directory, out_dir, *, reveal=False):
        try:
            audio = self.audio_update_store.latest_correction_audio(directory, out_dir, filename)
            if audio is None:
                messagebox.showinfo('最新纠音版', '这章暂时没有可核实的纠音版音频。', parent=self.root)
                return
            system = platform.system()
            if system == 'Darwin':
                command = ['open', '-R', str(audio)] if reveal else ['open', str(audio)]
                subprocess.run(command, check=True)
            elif system == 'Windows':
                if reveal:
                    subprocess.Popen(['explorer', '/select,' + str(audio)])
                else:
                    os.startfile(str(audio))
            else:
                subprocess.run(['xdg-open', str(audio.parent if reveal else audio)], check=True)
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            messagebox.showwarning('无法打开纠音版', str(error), parent=self.root)

    def manage_resume_cache(self):
        """Show the current book's cached audio and offer to remove obsolete batches."""
        if self.is_generating or self.is_importing_epub:
            return
        selected_dir = self.txt_dir.get().strip()
        source_dir = Path(selected_dir)
        if not selected_dir or not source_dir.is_dir():
            return
        cache_root = Path(self.get_audio_output_dir()) / CACHE_NAME
        title = '本书的续跑缓存'
        if not os.path.lexists(cache_root):
            messagebox.showinfo(title, '这本书没有续跑缓存。', parent=self.root)
            return

        from pronunciation_store import text_hash

        reading_hashes = {}
        assets_by_voice = {}
        voice_names = {reference.output_suffix: name for name, reference in self._qwen_voices.items()}
        try:
            rules = resolve_rules(self.pronunciation_store.load(), '', source_dir)
        except (OSError, ValueError):
            rules = None

        def is_obsolete(details):
            filename = details.get('source')
            reading_hash = details.get('reading_hash')
            identity = details.get('voice')
            saved_assets = details.get('assets_hash')
            if (not isinstance(filename, str) or Path(filename).name != filename
                    or not filename.lower().endswith('.txt')
                    or not isinstance(reading_hash, str) or len(reading_hash) != 64
                    or not isinstance(identity, str) or not isinstance(saved_assets, str)
                    or len(saved_assets) != 64):
                return None
            path = source_dir / filename
            try:
                path.lstat()
            except FileNotFoundError:
                return True
            except OSError:
                return None
            if identity not in voice_names:
                return True
            if identity not in assets_by_voice:
                try:
                    assets_by_voice[identity] = asset_hash(self._qwen_cache_assets(voice_names[identity]))
                except OSError:
                    assets_by_voice[identity] = None
            assets = assets_by_voice[identity]
            if assets is not None and assets != saved_assets:
                return True
            if rules is None or path.is_symlink():
                return None
            if filename not in reading_hashes:
                try:
                    raw = path.read_text(encoding='utf-8', errors='ignore').removeprefix('\ufeff')
                    reading = prepare_reading_text(raw, '', True, rules, source=filename)
                    reading_hashes[filename] = text_hash(reading.strip())
                except (OSError, ValueError):
                    reading_hashes[filename] = None
            current = reading_hashes[filename]
            if current is None or assets is None:
                return None
            return current != reading_hash

        def size_text(count):
            return f'{count / 1024**2:.1f} MB' if count >= 1024**2 else f'{count / 1024:.1f} KB'

        try:
            with cache_lock(cache_root):
                disposable, total, unknown = scan_cache(cache_root, is_obsolete)
                obsolete = sum(size for _, size in disposable.values())
                message = f'缓存音频占用 {size_text(total)}。'
                if unknown:
                    message += f'\n其中 {size_text(unknown)} 缺少可核实的续跑记录，将保留。'
                if not disposable:
                    messagebox.showinfo(title, message + '\n当前没有可确认失效的缓存。', parent=self.root)
                    return
                message += f'\n\n清理 {len(disposable)} 组失效缓存，可释放 {size_text(obsolete)}。'
                if not messagebox.askokcancel(title, message, default='cancel', parent=self.root):
                    return
                for folder, (files, _) in disposable.items():
                    for path in files:
                        path.unlink()
                    folder.rmdir()
                self.set_status(f'已清理本书的失效续跑缓存，释放 {size_text(obsolete)}。')
        except OSError as error:
            messagebox.showwarning('续跑缓存', str(error), parent=self.root)

    def open_output_dir(self):
        """打开输出音频目录"""
        txt_dir = self.txt_dir.get().strip()
        if not txt_dir or not os.path.isdir(txt_dir):
            source_dir = self.resolve_source_epub_dir(
                txt_dir,
                self.config_mgr.get("last_epub_path", ""),
            )
            if source_dir:
                self._open_directory_path(source_dir)
                self.set_status("TXT目录已不存在，已打开原 EPUB 所在目录")
                return

            messagebox.showerror("错误", "未找到有效的 TXT 目录或原 EPUB 所在目录")
            return

        out_dir = self.get_audio_output_dir()
        if not out_dir:
            messagebox.showerror("错误", "无法确定音频输出目录")
            return

        os.makedirs(out_dir, exist_ok=True)

        self._open_directory_path(out_dir)

    @staticmethod
    def parse_drop_paths(root, raw_data: str):
        """解析 Finder / Explorer 拖放数据，兼容中文、空格和多文件。"""
        if not raw_data:
            return []
        try:
            return [str(path) for path in root.tk.splitlist(raw_data) if str(path).strip()]
        except Exception:
            return [str(raw_data).strip()] if str(raw_data).strip() else []

    def _setup_epub_drop(self):
        """让整个主窗口接收 EPUB 文件拖放。"""
        if (
            not self.drag_and_drop_available
            or DND_FILES is None
            or not hasattr(self.root, "drop_target_register")
        ):
            return
        try:
            self.root.drop_target_register(DND_FILES)
            self.root.dnd_bind("<<DragEnter>>", self._on_epub_drag_enter)
            self.root.dnd_bind("<<DragLeave>>", self._on_epub_drag_leave)
            self.root.dnd_bind("<<Drop>>", self._on_epub_drop)
        except Exception as e:
            print(f"文件拖放初始化失败: {e}")

    def _on_epub_drag_enter(self, _event):
        if self.is_generating or self.is_importing_epub:
            self.set_status("当前任务进行中，暂时不能导入新的 EPUB")
        else:
            self.set_status("松开以导入 EPUB")
        return "copy"

    def _on_epub_drag_leave(self, _event):
        if not self.is_generating and not self.is_importing_epub:
            self.set_status("就绪")

    def _on_epub_drop(self, event):
        paths = self.parse_drop_paths(self.root, getattr(event, "data", ""))
        if self.is_generating or self.is_importing_epub:
            messagebox.showwarning("暂时无法导入", "当前任务进行中，请等待完成或停止后再拖入 EPUB。")
            return "break"
        if len(paths) != 1:
            messagebox.showwarning("无法导入", "一次请只拖入一本 EPUB。")
            self.set_status("一次请只拖入一本 EPUB")
            return "break"
        self._import_epub_path(paths[0])
        return "break"

    def import_epub(self):
        """通过文件选择器导入 EPUB。"""
        if self.is_generating or self.is_importing_epub:
            messagebox.showwarning("暂时无法导入", "当前任务进行中，请等待完成或停止后再导入 EPUB。")
            return
        path = filedialog.askopenfilename(
            title="选择 EPUB",
            filetypes=[("EPUB 文件", "*.epub"), ("所有文件", "*.*")]
        )
        if not path:
            return
        self._import_epub_path(path)

    def _import_epub_path(self, path: str):
        """处理已选定的 EPUB 路径；按钮与拖放共用同一转换入口。"""
        path = os.path.abspath(os.path.expanduser(str(path or "").strip()))
        if not path.lower().endswith(".epub"):
            messagebox.showerror("格式错误", "只支持导入 .epub 文件。")
            self.set_status("导入失败：不是 EPUB 文件")
            return
        if not os.path.isfile(path):
            messagebox.showerror("文件不存在", "未找到拖入的 EPUB 文件。")
            self.set_status("导入失败：文件不存在")
            return

        self.is_importing_epub = True
        self.update_action_buttons_state()
        try:
            self.set_status("正在从EPUB提取章节文本…")
            max_chars_per_file = 200000

            out_dir, converted_count, total_files = convert_epub_to_txt(
                path,
                progress_callback=lambda s: self.set_status(f"EPUB：{s}"),
                max_chars_per_file=max_chars_per_file
            )

            self.txt_dir.set(out_dir)
            self.config_mgr.set("last_txt_dir", out_dir)
            self.config_mgr.set("last_epub_path", path)
            self.load_file_list(out_dir)
            self.update_action_buttons_state()
            self._refresh_dir_snapshot()
            self.set_status(f"EPUB转换完成：生成 {converted_count} 个TXT / {total_files} 个章节")

        except Exception as e:
            messagebox.showerror("EPUB转换失败", str(e))
            self.set_status("EPUB转换失败")
        finally:
            self.is_importing_epub = False
            self.update_action_buttons_state()

    def on_closing(self):
        """运行中关闭先确认，并等待当前任务安全停止。"""
        if self.is_generating:
            if self.exit_after_stop:
                self.set_status("正在安全停止当前任务，请稍候...")
                return

            should_exit = messagebox.askyesno(
                "停止任务并退出？",
                "转换仍在进行，确定要停止任务并退出吗？\n\n"
                "已经成功生成的 MP3 会保留，当前未完成的片段将被清理。",
                icon="warning",
            )
            if not should_exit:
                return

            self.exit_after_stop = True
            self.stop_generation()
            self.set_status("正在安全停止当前任务，完成后将自动退出...")
            return

        self._close_app()

    def _close_app(self):
        """保存配置并关闭窗口；只在后台任务已退出后调用。"""
        if self.voice_design_dialog is not None and self.voice_design_dialog.window.winfo_exists():
            self.voice_design_dialog.close()
            self.root.after(100, self._close_app)
            return
        if self.is_previewing:
            self.preview_cancel_event.set()
            self.root.after(50, self._close_app)
            return
        self.stop_flag = True
        self.tts_cancel_event.set()
        self.pronunciation_preflight.clear()

        if self.elapsed_timer_job is not None:
            try:
                self.root.after_cancel(self.elapsed_timer_job)
            except Exception:
                pass
            self.elapsed_timer_job = None

        if self.dir_watch_job is not None:
            try:
                self.root.after_cancel(self.dir_watch_job)
            except Exception:
                pass
            self.dir_watch_job = None

        self.save_voice_settings()
        self.config_mgr.set("last_txt_dir", self.txt_dir.get())
        self.config_mgr.set("merge_audio", self.merge_var.get())
        self.config_mgr.set("target_duration", self.target_duration_var.get())
        self.config_mgr.set("words_per_minute", self.wpm_var.get())
        self.config_mgr.flush()
        self.root.destroy()

    def run(self):
        """运行应用"""
        self.root.mainloop()
