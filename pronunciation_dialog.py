"""个人纠音词库：规则编辑与音色试听分开，所有替换均为完整字面词组。"""
import platform
import queue
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from copy import deepcopy
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox

from models import VOICE_MAPPING, TTSRequestStopped
from audio_processor import build_output_path
from pronunciation_store import book_key, book_rules, count_rule_matches, resolve_rules, rule_key, is_single_hanzi, rule_matches, text_hash
from pronunciation_check import scan_text
from pronunciation_readings import display_pinyin
from pronunciation_review_store import ReviewStore
from pronunciation_keywords import KeywordStore
from pronunciation_merge import apply_merge, merge_candidate, preview_merge
from pronunciation_guide import GUIDE_READINGS, MARK, display_reading, suggested_reading, split_readings
from pronunciation_usage import USAGES, USAGE_LABELS, confirmable_usage, split_usage, usage_at
from pronunciation_locations import find_rule_locations
from pronunciation_context import make_occurrence, qwen_production_preview, sentence_preview, validate_reading_target
from pronunciation_choices import crosses_selection, location_states, matches_at, original_choice_rule, validate_finding
from pronunciation_memory import shared_phrase_error, review_history, review_settings, learned_reading
from pronunciation_excerpt import audition_excerpt, excerpt_finding, excerpt_span, source_span
from pronunciation_workflow import origin_for, origin_label, iter_location_details, location_details, chapter_review, audio_targets, covering_record
from ui_dialogs import (ask_unsaved_changes, ask_discard_correction, ask_delete_rule,
                        ask_replace_reading, ConfirmUsageDialog, MergeReadingDialog)


def preview_input_error(term, replacement, sample, candidate):
    """原文试听独立于纠音设置；只有纠音版需要完整词条。"""
    if not sample.strip():
        return '请先填写要试听的原句。'
    if len(sample) > 500:
        return '试听原句最多 500 字，请缩短后重试。'
    if candidate:
        if not term or not replacement:
            return '请填写原文与替换文字，再试听纠音；原文可直接试听。'
        if term not in sample:
            return '原句中没有找到这个原词，请检查完整词组。'
        if term == replacement:
            return '原词与替代文字相同，请填写不同的朗读替代文字。'
    return ''


def correction_input_error(term, replacement):
    if not term:
        return '请填写要纠正的字或词组。'
    if not replacement:
        return '请在“替换为”填写同音汉字。'
    if term == replacement:
        return '两栏文字相同，无需纠音。可放弃修改，或删除不需要的词条。'
    if len(term) > 80 or len(replacement) > 160:
        return '原词最多 80 字，替代文字最多 160 字。'
    return ''


def has_chapter_audio(directory):
    """按输出目录判断后续应首次生成还是更新，不读取音频内容。"""
    return bool(directory) and any(path.is_file() and path.suffix.lower() == '.mp3'
                                   for path in Path(directory).glob('*'))


def correction_library_rules(rules, directory):
    """统一展示本书与通用记录，包括明确保留原音的决定。"""
    return book_rules(rules, directory)


def correction_scope_label(rule):
    position = rule.get('occurrence')
    if position:
        location = f"第 {position['line']} 行" if position.get('line') else f"第 {position['raw_offset'] + 1} 字"
        return f"仅此处 · {location} · {Path(position['source']).stem}"
    scope = '本书相同搭配' if rule['book'] else '所有书籍的相同搭配'
    usage = USAGE_LABELS.get(rule.get('match_usage'))
    return f'{scope} · {usage}' if usage else scope


class ResultStack(ttk.Frame):
    """建议与逐字查找共用搜索框，保留各自的筛选和选中位置。"""
    def __init__(self, parent):
        super().__init__(parent)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.current = None

    def select(self, page=None):
        if page is not None and page != self.current:
            if self.current is not None:
                self.current.grid_remove()
            self.current = page
            page.grid(row=0, column=0, sticky='nsew')
            self.event_generate('<<NotebookTabChanged>>', when='tail')
        return str(self.current)


class PronunciationDialog:
    def __init__(self, app, store):
        self.app, self.store = app, store
        self.directory = app.txt_dir.get().strip()
        self.output_directory = app.get_audio_output_dir() if hasattr(app, 'get_audio_output_dir') else ''
        self.has_existing_audio = has_chapter_audio(self.output_directory)
        self.update_store = app.audio_update_store if self.output_directory else None
        self.pending_chapters, self.updates_error, self._update_jobs = {}, '', 0
        self._update_stamp = None
        if self.update_store:
            try:
                self.pending_chapters = self.update_store.pending(self.directory, self.output_directory)
            except (OSError, ValueError) as error:
                self.updates_error = str(error)
            if not hasattr(app, 'correction_update_executor'):
                app.correction_update_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='correction-updates')
        self.book_label = f'本书相同词组 · {Path(self.directory).name}' if self.directory else '本书相同词组（未选择 TXT 目录）'
        self.rules = store.load()
        self.review_store = ReviewStore(store.path.with_name('pronunciation_reviews.json'))
        self.confirmed = self.review_store.confirmed(self.directory)
        self.keywords = KeywordStore(store.path.with_name('pronunciation_keywords.json'), self.directory, store.engine)
        self.reset_reading_method()
        self._keyword_job = None
        self._keyword_input = False
        self._count_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='reading-count')
        self._count_future = None
        self._counted_term = None
        self._uncertain_matches = frozenset()
        self._deleted_rules = []
        self._library_rule_id = None
        self._location_revision = 0
        self._selected_target = None
        self._sentence_job = None
        self._preferred_location = None
        self.here_label = '仅此处'
        self.current_id = None
        self.validated_signature = None
        self.heard = set()
        self.busy = False
        self.active_preview = None
        self._loading = True
        self._sync_sample = False
        self._baseline = None
        self._selection_guard = False
        self._cancel = threading.Event()
        self._events = queue.Queue()
        self._review_executor = None
        self._review_future = None
        self._review_job = None
        self._chapter_review_cache = None
        self._count_revision = 0
        self._count_job = None
        self._last_match_key = None
        self.current_items = []
        self.occurrence_position = 0
        self.current_group = None
        self._source_panel = None
        self._explicit_choice = False
        self._needs_approval = False
        self._return_location = None
        self._after_updates = None
        self._autosaving = False
        self._panel_drafts = {}
        self._tab_guard = False
        self._reading_menu_key = None
        self.window = tk.Toplevel(app.root)
        self.window.title('读音纠正' + (f' · {Path(self.directory).name}' if self.directory else ''))
        self.window.geometry('1020x650')
        self.window.minsize(980, 620)
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(1, weight=1)
        self.window.protocol('WM_DELETE_WINDOW', self.close)
        ttk.Label(self.window, text='读音纠正', font=('TkDefaultFont', 16, 'bold')).grid(row=0, column=0, sticky='w', padx=20, pady=(10, 8))
        self.panes = panes = ttk.Panedwindow(self.window, orient='horizontal')
        panes.grid(row=1, column=0, sticky='nsew', padx=20)
        left = ttk.Frame(panes, padding=(0, 0, 5, 0))
        right_container = ttk.Frame(panes, padding=(5, 0, 0, 0))
        panes.add(left, weight=2)
        panes.add(right_container, weight=3)
        right_container.columnconfigure(0, weight=1)
        right_container.rowconfigure(2, weight=1)
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)
        self.search_bar = ttk.Frame(left)
        self.search_bar.grid(row=0, column=0, sticky='ew', pady=(8, 0))
        self.search_bar.columnconfigure(0, weight=1)
        self.bottom_bar = ttk.Frame(self.window)
        self.bottom_bar.grid(row=2, column=0, sticky='ew', padx=20, pady=(8, 0))
        self.bottom_bar.columnconfigure(1, weight=1)
        toolbar = ttk.Frame(self.bottom_bar)
        toolbar.grid(row=0, column=0, sticky='nw')
        ttk.Button(toolbar, text='使用帮助', command=self.show_help).pack(side='left')
        ttk.Button(toolbar, text='纠音记录…', command=self.show_library).pack(side='left', padx=(8, 0))
        self.notebook = ResultStack(left)
        self.notebook.grid(row=1, column=0, sticky='nsew')
        self.check_tab = ttk.Frame(self.notebook)
        self.manual_tab = ttk.Frame(self.notebook)
        self.library_window = tk.Toplevel(self.window)
        self.library_window.title('纠音记录')
        self.library_window.geometry('850x470')
        self.library_window.minsize(520, 360)
        self.library_window.withdraw()
        self.library_window.transient(self.window)
        self.library_window.protocol('WM_DELETE_WINDOW', self.library_window.withdraw)
        self.library_window.columnconfigure(0, weight=1)
        self.library_window.rowconfigure(0, weight=1)
        library = ttk.Frame(self.library_window, padding=12)
        library.grid(row=0, column=0, sticky='nsew')
        library.columnconfigure(0, weight=1)
        library.rowconfigure(0, weight=1)
        self.notebook.select(self.check_tab)
        table = ttk.Frame(library)
        table.grid(row=0, column=0, sticky='nsew')
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(table, columns=('term', 'replacement', 'scope', 'origin'), show='tree headings', selectmode='browse', height=10)
        self.tree.heading('#0', text='启用')
        self.tree.column('#0', width=48, minwidth=42, stretch=False)
        for col, title, width in [('term', '词语', 100), ('replacement', '读法', 200), ('scope', '适用范围', 160), ('origin', '原始出处', 290)]:
            self.tree.heading(col, text=title)
            self.tree.column(col, width=width, minwidth=55)
        self.tree.grid(row=0, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(table, orient='vertical', command=self.tree.yview)
        scrollbar.grid(row=0, column=1, sticky='ns')
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.bind('<<TreeviewSelect>>', lambda _event: self.delete_btn.configure(
            state='normal' if self.tree.selection() else 'disabled'))
        self.tree.bind('<Double-Button-1>', self.open_library_row)
        self.tree.bind('<Return>', self.select)
        self.tree.bind('<Button-1>', self.library_click)
        self.tree.bind('<space>', self.library_space)
        library_actions = ttk.Frame(library)
        library_actions.grid(row=1, column=0, sticky='ew', pady=(8, 0))
        ttk.Button(library_actions, text='新增记录', command=self.new_from_library).pack(side='left', padx=(0, 8))
        self.delete_btn = ttk.Button(library_actions, text='删除词条', command=self.delete_rule, state='disabled')
        self.delete_btn.pack(side='left')
        self.undo_delete_btn = ttk.Button(library_actions, text='撤销删除', command=self.undo_delete, state='disabled')
        self.undo_delete_btn.pack(side='right')
        ttk.Label(library, text='双击记录可定位或编辑。拼音供参考。', foreground='#555555').grid(row=2, column=0, sticky='w', pady=(5, 6))
        self.fields = {key: tk.StringVar() for key in ('term', 'replacement', 'reading', 'sample')}
        self.scope = tk.StringVar(value=self.book_label)
        self.voice = app.voice_var
        self.enabled = tk.BooleanVar(value=True)
        self.version = tk.StringVar(value='original')
        self.version_tabs = ttk.Notebook(right_container, width=1, height=1, takefocus=True)
        self.version_tabs.grid(row=2, column=0, sticky='nsew', pady=(8, 0))
        self.version_pages = []
        for title in ('保留原音', '使用纠音'):
            page = ttk.Frame(self.version_tabs)
            page.columnconfigure(0, weight=1)
            page.rowconfigure(0, weight=1)
            self.version_tabs.add(page, text=title)
            self.version_pages.append(page)
        # 两页共用同一组控件，切换时只改变布局容器，保留输入、选区和事件绑定。
        self.version_content = ttk.Frame(self.version_tabs)
        self.version_content.columnconfigure(0, weight=1)
        self.version_content.rowconfigure(0, weight=1)
        self.version_content.grid(in_=self.version_pages[0], row=0, column=0, sticky='nsew')
        # 仅中间的编辑内容可滚动。原句和底部翻页不随编辑内容的高度移动。
        self.editor_canvas = tk.Canvas(self.version_content, highlightthickness=0, borderwidth=0,
                                       width=1, height=1)
        self.editor_canvas.grid(row=0, column=0, sticky='nsew')
        self.editor_scrollbar = ttk.Scrollbar(self.version_content, orient='vertical', command=self.editor_canvas.yview)
        self.editor_scrollbar.grid(row=0, column=1, sticky='ns')
        self.editor_canvas.configure(yscrollcommand=self.update_editor_scrollbar)
        self.editor_body = content = ttk.Frame(self.editor_canvas)
        content.columnconfigure(0, weight=1)
        body_window = self.editor_canvas.create_window(0, 0, anchor='nw', window=content)
        self.editor_canvas.bind('<Configure>', lambda event: self.editor_canvas.itemconfigure(body_window, width=event.width))
        content.bind('<Configure>', self.layout_version_content)
        def scroll_editor(event):
            if str(event.widget).startswith(str(self.editor_canvas)) and not isinstance(event.widget, ttk.Combobox):
                if self.editor_canvas.yview() != (0.0, 1.0) and event.delta:
                    self.editor_canvas.yview_scroll(-1 if event.delta > 0 else 1, 'units')
        self.window.bind('<MouseWheel>', scroll_editor)
        self.version_tabs.bind('<Button-1>', self.version_tab_click)
        self.version_tabs.bind('<<NotebookTabChanged>>', self.version_tab_changed)
        for key in ('<space>', '<Return>'):
            self.version_tabs.bind(key, self.activate_selected_version_tab)
        self.setup_frame = setup = ttk.Frame(content)
        setup.grid(row=1, column=0, sticky='ew', pady=(0, 8))
        setup.columnconfigure(1, weight=1)
        self.replacement_pinyin = tk.StringVar()
        ttk.Label(setup, text='替换为').grid(row=1, column=0, sticky='w', padx=(0, 12))
        # 输入框显示可见分隔符，试听和保存共用 fields 中的真实朗读文字。
        self.replacement_display = tk.StringVar()
        self.replacement_display.trace_add('write', self.edit_replacement)
        self.replacement_entry = ttk.Entry(setup, textvariable=self.replacement_display, width=12)
        self.replacement_entry.grid(row=1, column=1, sticky='ew')
        self.reading_picker = ttk.Menubutton(setup, text='选择读法')
        self.reading_menu = tk.Menu(self.reading_picker, tearoff=False)
        self.reading_picker.configure(menu=self.reading_menu)
        self.reading_picker.grid(row=1, column=2, sticky='e', padx=(6, 0))
        self.pinyin_label = ttk.Label(setup, textvariable=self.replacement_pinyin, wraplength=260)
        self.pinyin_label.grid(row=2, column=1, columnspan=2, sticky='w')
        self.scope_frame = ttk.Frame(content)
        self.scope_frame.grid(row=2, column=0, sticky='ew')
        self.applied_scope_label = ttk.Label(self.scope_frame, foreground='#555555')
        self.applied_scope_label.grid(row=0, column=0, columnspan=4, sticky='w', pady=(0, 4))
        self.applied_scope_label.grid_remove()
        self.scope_title = ttk.Label(self.scope_frame, text='本次修改')
        self.scope_title.grid(row=1, column=0, sticky='nw', padx=(0, 12))
        self.scope_radios = []
        # 单选按钮会先改变量再执行命令。先接住点击，等原句选区确定后再更新编辑范围。
        self.scope_choice = tk.StringVar(value=self.scope.get())
        self.scope.trace_add('write', lambda *_: self.scope_choice.set(self.scope.get()))
        for value, label in [(self.here_label, '仅此处'), (self.book_label, '本书相同词组'), ('所有书籍', '所有书籍')]:
            button = ttk.Radiobutton(self.scope_frame, text=label, variable=self.scope_choice, value=value,
                                     command=lambda selected=value: self.scope_selected(selected))
            button.grid(row=1, column=len(self.scope_radios)+1, sticky='w', padx=(0, 8))
            self.scope_radios.append(button)
        self.count_link = ttk.Label(self.scope_frame, text='', foreground='#1769b0', cursor='hand2', takefocus=True)
        self.count_link.bind('<Button-1>', self.show_book_matches)
        self.count_link.bind('<Return>', self.show_book_matches)
        self.count_link.bind('<space>', self.show_book_matches)
        self.count_link.grid(row=1, column=3, sticky='w', padx=(0, 8))
        self.scope_combo = ttk.Combobox(setup, textvariable=self.scope, values=[self.here_label, self.book_label, '所有书籍'], state='readonly', width=28)
        self.scope_combo.grid(row=3, column=1, columnspan=2, sticky='ew')
        self.local_scope_frame = ttk.Frame(setup)
        self.local_scope_frame.grid(row=3, column=1, columnspan=2, sticky='ew')
        ttk.Label(self.local_scope_frame, text='仅此处').pack(side='left')
        self.remember_btn = ttk.Button(self.local_scope_frame, text='复用这个搭配…', command=self.remember_phrase)
        self.remember_btn.pack(side='right')
        self.review_text = tk.StringVar()
        self.listen_frame = listen = ttk.Frame(right_container, padding=(12, 0))
        listen.grid(row=1, column=0, sticky='ew', pady=(12, 0))
        listen.columnconfigure(0, weight=1)
        self.sample_label = tk.StringVar(value='试听例句（可编辑，最多 500 字）')
        self.source_text = tk.StringVar(value='查找后选择一处原文，或手动填写例句。')
        self.target_caption = tk.StringVar()
        keyword = ttk.Frame(listen)
        keyword.grid(row=0, column=0, sticky='ew', pady=(0, 5))
        keyword.columnconfigure(1, weight=1)
        ttk.Label(keyword, text='关键词').grid(row=0, column=0, padx=(0, 12))
        self.keyword_entry = ttk.Entry(keyword, textvariable=self.fields['term'], width=14)
        self.keyword_entry.grid(row=0, column=1, sticky='ew')
        self.keyword_entry.bind('<Return>', self.commit_keyword)
        self.keyword_entry.bind('<FocusOut>', self.commit_keyword)
        self.keyword_entry.bind('<Escape>', self.reset_keyword)
        self.merge_btn = ttk.Button(keyword, text='合并同类项…', command=self.merge_keywords)
        self.merge_btn.grid(row=0, column=2, padx=(6, 0))
        self.merge_btn.grid_remove()
        self.source_label = ttk.Label(listen, textvariable=self.source_text, foreground='#555555', width=1)
        self.source_label.grid(row=1, column=0, columnspan=2, sticky='ew')
        sample_frame = ttk.Frame(listen)
        sample_frame.grid(row=2, column=0, columnspan=2, sticky='ew', pady=(5, 0))
        sample_frame.columnconfigure(0, weight=1)
        self.sample_text = tk.Text(sample_frame, height=3, width=38, wrap='word', undo=True, font=('TkDefaultFont', 14), padx=10, pady=8, spacing3=5)
        self.sample_text.grid(row=0, column=0, sticky='ew')
        sample_bar = ttk.Scrollbar(sample_frame, orient='vertical', command=self.sample_text.yview)
        sample_bar.grid(row=0, column=1, sticky='ns')
        self.sample_text.configure(yscrollcommand=sample_bar.set)
        self.sample_text.configure(exportselection=False)
        self.sample_text.bind('<ButtonRelease-1>', self.keyword_selected)
        ttk.Label(listen, text='可拖选关键词，也可删减试听前后文', foreground='#686868').grid(
            row=3, column=0, columnspan=2, sticky='w', pady=(3, 0))
        self.sample_text.tag_configure('term', background='#fff0bd')
        self.sample_text.bind('<<Modified>>', self.sample_modified)
        self.restore_sample_btn = ttk.Button(listen, text='恢复原句', command=self.restore_sample)
        self.restore_sample_btn.grid(row=0, column=1, sticky='e', padx=(6, 0))
        self.restore_sample_btn.grid_remove()
        self.preview_bar = preview_actions = ttk.Frame(content)
        preview_actions.grid(row=3, column=0, sticky='ew', pady=(8, 0))
        self.original_btn = ttk.Button(preview_actions, text='试听原文', width=10, command=lambda: self.preview(False))
        self.original_btn.pack(side='left')
        self.candidate_btn = ttk.Button(preview_actions, text='试听纠音', width=10, command=lambda: self.preview(True))
        self.production_preview = tk.BooleanVar(value=False)
        self.production_preview_btn = ttk.Checkbutton(
            preview_actions, text='按成品试听', variable=self.production_preview, command=self.preview_mode_changed)
        self.state = tk.StringVar()
        self.sentence_effect_text = tk.StringVar(value='整句纠音会同时应用本句所有启用词条。')
        self.listen_controls = listen_controls = ttk.Frame(self.version_content)
        listen_controls.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(8, 0))
        listen_controls.columnconfigure(0, weight=1)
        navigation = ttk.Frame(listen_controls)
        navigation.grid(row=0, column=0, sticky='ew')
        self.previous_btn = ttk.Button(navigation, text='上一处', width=7, command=lambda: self.move_occurrence(-1), state='disabled')
        self.previous_btn.pack(side='left')
        self.next_btn = ttk.Button(navigation, text='下一处', width=7, command=lambda: self.move_occurrence(1), state='disabled')
        self.next_btn.pack(side='left', padx=(6, 8))
        self.occurrence_counter = tk.StringVar()
        ttk.Label(navigation, textvariable=self.occurrence_counter, wraplength=140).pack(side='left')
        self.select_phrase_btn = ttk.Button(navigation, text='选中文字纠音', command=self.use_selected_phrase)
        # 选择文字后点击‘使用纠音’即可，不再单独显示选字按钮。
        self.next_word_btn = ttk.Button(navigation, text='下一个词', command=self.next_word)
        self.action_footer = footer = ttk.Frame(listen_controls)
        footer.grid(row=1, column=0, sticky='ew')
        self.save_btn = ttk.Button(footer, text='保存纠音', command=self.confirm_choice)
        # 录入时只调整草稿，切换词条前统一提交。
        self.discard_btn = ttk.Button(footer, text='放弃修改', command=self.discard_edits)
        self.save_hint = tk.StringVar()
        self.save_hint_label = ttk.Label(content, textvariable=self.save_hint, foreground='#555555', wraplength=420)
        self.save_hint_label.grid(row=4, column=0, sticky='w', pady=(4, 0))
        self.save_hint_label.grid_remove()
        self.match_text = tk.StringVar()
        self.scope_impact_label = ttk.Label(self.scope_frame, textvariable=self.match_text, foreground='#555555', wraplength=420)
        self.scope_impact_label.grid(row=4, column=0, columnspan=4, sticky='w', pady=(4, 0))
        self.rebuild_btn = ttk.Button(footer, text='查看并重做章节…', command=self.open_chapter_rebuild, state='disabled')
        self.audio_update_bar = ttk.Frame(self.bottom_bar)
        self.audio_update_bar.grid(row=0, column=1, sticky='e', padx=(12, 0))
        self.audio_update_bar.columnconfigure(0, weight=1)
        self.audio_update_text = tk.StringVar()
        self.audio_update_label = ttk.Label(self.audio_update_bar, textvariable=self.audio_update_text, wraplength=260)
        self.audio_update_label.grid(row=1, column=0, columnspan=2, sticky='w', pady=(4, 0))
        self.chapter_review_text = tk.StringVar()
        ttk.Label(self.audio_update_bar, textvariable=self.chapter_review_text, wraplength=330).grid(row=0, column=0, sticky='w')
        self.audio_update_btn = ttk.Button(self.audio_update_bar, text='更新音频…', command=self.finish_audio)
        self.audio_update_btn.grid(row=0, column=1, padx=(8, 0))
        self.audio_update_bar.grid_remove()
        self.status = tk.StringVar()
        status_bar = ttk.Frame(self.window)
        status_bar.grid(row=3, column=0, sticky='ew', padx=20, pady=(8, 10))
        ttk.Label(status_bar, textvariable=self.status, wraplength=760).grid(row=0, column=0, sticky='w')
        for key, variable in self.fields.items():
            variable.trace_add('write', self.keyword_changed if key == 'term' else self.changed)
        for variable in (self.scope, self.enabled):
            variable.trace_add('write', self.changed)
        self.version.trace_add('write', self.version_changed)
        from pronunciation_scan_dialog import BookCheckPanel
        from pronunciation_manual import ManualCorrectionPanel
        self.check_panel = BookCheckPanel(self, self.check_tab)
        self.manual_panel = ManualCorrectionPanel(self, self.manual_tab)
        self.refresh(update_readings=False)
        self._loading = False
        self._last_audio_signature = self.signature()
        self._baseline = self.form_state()
        self.update_state()
        self._poll_job = self.window.after(100, self.poll_events)
        self.window.after_idle(lambda: self.panes.sashpos(0, int(self.panes.winfo_width() * .46)))
        self._active_tab = self.notebook.select()
        self.notebook.bind('<<NotebookTabChanged>>', self.tab_changed)
        self._auto_job = None  # 自动预检由主窗口在 TXT 就绪后运行。
        preflight = getattr(app, 'pronunciation_preflight', None)
        if preflight is not None and preflight.directory == book_key(self.directory):
            if preflight.error:
                self.check_panel.failed = True
                self.check_panel.status.set('检查未完成：'+preflight.error)
                self.check_panel.refresh_empty()
            elif not preflight.running:
                self.check_panel.preflight_signature = preflight.signature
                self.check_panel.set_groups(preflight.groups)
            else:
                self.check_panel.status.set('正在检查整本书的读音…')

    def show_library(self):
        self.library_window.deiconify()
        self.library_window.lift()

    def begin_correction(self):
        self.choose_version('corrected')
        self.replacement_entry.focus_set()
        self.window.after_idle(self.reveal_replacement)
        self.status.set('')

    def reveal_replacement(self):
        if not self.window.winfo_exists() or self.version.get() != 'corrected':
            return
        self.window.update_idletasks()
        bottom = self.replacement_entry.winfo_rooty()+self.replacement_entry.winfo_height()
        if bottom > self.editor_canvas.winfo_rooty()+self.editor_canvas.winfo_height():
            self.editor_canvas.yview_moveto(1.0)

    def keep_original(self):
        return self.choose_version('original')

    def new_from_library(self):
        self.library_window.withdraw()
        self.new()

    def commit_current(self):
        """在离开位置、关闭或生成前统一提交，试听和本行内的操作只改变草稿。"""
        if self._loading or self._autosaving or self.busy:
            return False
        if self._keyword_input and not self.commit_keyword():
            return False
        if not self.dirty():
            return True
        self._autosaving = True
        reading_saved = False
        try:
            if self.keywords.pending:
                validate_finding(self.directory, self.current_items[self.occurrence_position])
                self.keywords.validate()
            if self.reading_dirty():
                error = self.input_error()
                if error:
                    self.status.set('尚未保存：' + error)
                    return False
                if not self.confirm_choice():
                    return False
                reading_saved = True
            if self.keywords.pending:
                self.keywords.commit()
                if self._selected_target:
                    self._selected_target.pop('previous', None)
                self.refresh_reading_results()
            self.update_state()
            return True
        except (OSError, ValueError) as error:
            self.status.set(('读音已保存，关键词位置未保存：' if reading_saved else '未保存：') + str(error))
            return False
        finally:
            self._autosaving = False

    def draft_changed(self, *, explicit=False):
        if explicit:
            self._explicit_choice = self._needs_approval
        if self.scope.get() != self.here_label:
            self.schedule_matches()
        self.update_state()
        self.schedule_sentence_preview()
        self.status.set('')

    def input_error(self):
        term, replacement = self.fields['term'].get().strip(), self.fields['replacement'].get().strip()
        if self.version.get() == 'corrected':
            if MARK in replacement and (self.store.engine != 'Edge' or replacement not in split_readings(term)):
                return '请重新选择分词位置，或删去「｜」后输入替代文字。'
            error = correction_input_error(term, replacement)
            if error:
                return error
        elif not term:
            return '请先选择原文字词。'
        if self.scope.get() != self.here_label:
            error = self.scope_error(term)
            if error:
                return error
        elif not self.current_items:
            old = next((rule for rule in self.rules if rule['id'] == self._library_rule_id), None)
            if not (old and not old['enabled'] and old.get('occurrence') and old['term'] == term):
                return '请先定位原文。'
        try:
            if self.current_items:
                self.target_offset()
                self.preview_finding()
        except (ValueError, OSError) as error:
            return str(error)
        return ''

    def version_tab_click(self, event):
        try:
            index = self.version_tabs.index(f'@{event.x},{event.y}')
        except tk.TclError:
            return
        self.version_tabs.focus_set()
        return self.activate_version_tab(index)

    def activate_selected_version_tab(self, _event):
        tab = self.version_tabs.select()
        return self.activate_version_tab(self.version_tabs.index(tab)) if tab else 'break'

    def activate_version_tab(self, index):
        if self.version_tabs.tab(index, 'state') == 'normal':
            self.choose_version(('original', 'corrected')[index])
        return 'break'

    def version_tab_changed(self, _event):
        tab = self.version_tabs.select()
        if not tab:
            return
        index = self.version_tabs.index(tab)
        if ('original', 'corrected')[index] != self.version.get():
            self.activate_version_tab(index)

    def manual_usage(self, term, item, offset):
        """只认本书、原章、原文及位置完全相同的判断。"""
        book = book_key(self.directory)
        def here(p):
            return (p['book'] == book and p['source'] == item['source']
                    and p['raw_hash'] == item.get('source_hash') and p['raw_offset'] == offset)
        pending = getattr(self, '_pending_usage', None)
        if pending and pending[0] == term and here(pending[2]):
            return pending[1:]
        for rule in self.rules:
            if rule['term'] == term and rule['enabled']:
                for pos in rule.get('confirmed_positions', ()):
                    if here(pos):
                        return rule['match_usage'], pos
        return '', None

    def current_usage(self, term, *, split=False):
        if (not split and term not in USAGES) or self.store.engine != 'Edge':
            return ''
        if self.current_items:
            item = self.current_items[self.occurrence_position]
            try:
                pos = self.target_offset() - item['offset'] + item['context_offset']
            except ValueError:
                return ''
            usage = (split_usage if split else usage_at)(term, item['context'], pos)
            if not usage and confirmable_usage(term, item['context'], pos):
                usage, _ = self.manual_usage(term, item, item['offset'] + pos - item['context_offset'])
            return usage
        return next((r.get('match_usage', '') for r in self.rules
                     if r['id'] == self._library_rule_id and r['term'] == term), '')

    def using_split(self):
        return bool(getattr(self, '_split_choice', '') and self.version.get() == 'corrected'
                    and self.fields['replacement'].get().strip() == self._split_choice)

    def scope_error(self, term):
        if self.current_items and self.using_split():
            if self.current_usage(term, split=True):
                return ''
            return '请框选用法明确的完整搭配，或只在此处分词。'
        if self._library_rule_id and any(r['id'] == self._library_rule_id and r['term'] == term
                                         and not r.get('occurrence') for r in self.rules):
            return ''
        if self.store.engine == 'Edge' and term in USAGES and self.current_items:
            if self.current_usage(term):
                return ''
            return '这处用法还不能确定，请选「仅此处」或框选更完整的词组。'
        return shared_phrase_error(term)

    def guide_text(self):
        return self.guide_offer()[0]

    def guide_offer(self):
        """同时返回试听文字和来源，避免把学到的切分当作内置或普通替换。"""
        if not self.current_items or self.store.engine != 'Edge':
            return '', ''
        item = self.current_items[self.occurrence_position]
        term = self.fields['term'].get().strip()
        try:
            start = self.target_offset() - item['offset'] + item['context_offset']
        except ValueError:
            return '', ''
        guide = suggested_reading(term, item['context'], start, self.store.engine)
        if guide and self.fields['replacement'].get() == guide:
            return guide, 'guide'
        usage = self.current_usage(term, split=True)
        history = learned_reading(self.rules, self.directory, term, usage, item['source'],
                                  item['offset'] - item['context_offset'] + start)
        if MARK in history:
            return history, 'history_split'
        if guide:
            return guide, 'guide'
        return history or ('昊色' if usage == 'lust' else ''), 'custom'

    def alternative_text(self, rule):
        value = rule.get('alternative', '')
        # 共享原音可能带有另一句的分词试读。仅在当前语境也支持时才带入。
        return '' if MARK in value and value != self.guide_text() else value

    def reset_reading_method(self):
        """仅在加载另一条记录或重置表单时清空，不在切换读法时清空。"""
        self._custom_draft = ''
        self._homophone_choice = ''
        self._split_choice = ''
        self._scope_chosen = False
        self._pending_usage = None

    def is_guide_value(self, value):
        # 同音推荐只在明确采用后标记，旧的同字自定义输入仍走原来的保存和匹配流程。
        return MARK in value or bool(value and value == getattr(self, '_homophone_choice', ''))

    def load_guide_choice(self, rule):
        self._split_choice = rule['replacement'] if rule and rule.get('edge_split') else ''
        self._homophone_choice = (rule['replacement'] if rule and rule.get('edge_guide')
                                  and MARK not in rule['replacement'] else '')

    def edit_replacement(self, *_args):
        # changed() 反向同步已保存的读法时，不改变原规则的类型。
        visible = self.replacement_display.get()
        if visible == self.fields['replacement'].get().replace(MARK, '｜'):
            return
        value = visible.replace('｜', MARK) if self.store.engine == 'Edge' else visible
        self._homophone_choice = ''
        self._split_choice = value.strip() if MARK in value else ''
        self.fields['replacement'].set(value)

    def choose_reading(self, text, kind):
        if self.busy or self.version.get() != 'corrected':
            return
        previous = self.fields['replacement'].get().strip()
        if previous and not self.is_guide_value(previous) and previous != text:
            self._custom_draft = previous
        # 只切换当前草稿。选择后可以继续编辑，也可以从菜单取回刚才的输入。
        self._split_choice = text if kind in ('manual', 'history_split') else ''
        self._homophone_choice = text if kind == 'guide' and MARK not in text else ''
        self._loading = True
        try:
            self.fields['replacement'].set(text)
            if self.using_split() and ((self._library_rule_id and not self._scope_chosen)
                                       or self.scope_error(self.fields['term'].get().strip())):
                self.scope.set(self.here_label)
        finally:
            self._loading = False
        self._explicit_choice = self._needs_approval
        self.changed()
        self.replacement_entry.selection_range(0, 'end')
        self.replacement_entry.icursor('end')

    def choose_version(self, mode):
        if self._loading or (self._keyword_input and not self.commit_keyword()):
            return False
        if self.current_items and self.sample_text.tag_ranges('sel'):
            if not self.use_selected_phrase(keyword_only=True):
                return False
        self._loading = True
        self.version.set(mode)
        self._loading = False
        if mode == 'corrected':
            if self._split_choice and self.scope_error(self.fields['term'].get().strip()):
                self.scope.set(self.here_label)
            value = self.fields['replacement'].get()
            self.draft_changed(explicit=bool(value.strip()))
            self.replacement_entry.focus_set()
            self.replacement_entry.selection_range(0, 'end')
        else:
            self.draft_changed(explicit=True)
        return True

    def confirm_unknown_usage(self, term, selected, error):
        if self.store.engine != 'Edge' or term not in USAGES:
            return error
        item = self.current_items[self.occurrence_position]
        try:
            offset = self.target_offset()
            raw = validate_finding(self.directory, item)
            if not confirmable_usage(term, raw, offset):
                return '这里可能跨越了两个词，请选「仅此处」或框选完整搭配。'
            options = {k: v for k, v in USAGE_LABELS.items() if k in USAGES[term]}
            usage = ConfirmUsageDialog(self.window, term, selected, options).result
            if usage not in options:
                return '已取消，修改范围不变。'
            if (not self.current_items or item != self.current_items[self.occurrence_position]
                    or term != self.fields['term'].get().strip() or offset != self.target_offset()):
                return '选词已变化，请重新确认。'
            position = make_occurrence(self.directory, item['source'], offset, term)
            if position['raw_hash'] != item['source_hash']:
                return '原文已变化，请重新查找。'
            self._pending_usage = (term, usage, dict(position, book=book_key(self.directory)))
            return ''
        except (OSError, ValueError) as exc:
            return str(exc)

    def scope_selected(self, selected=None):
        selected = selected or self.scope.get()
        if self._keyword_input and not self.commit_keyword():
            self.scope_choice.set(self.scope.get())
            return False
        if self.current_items and self.sample_text.tag_ranges('sel'):
            if not self.use_selected_phrase(keyword_only=True):
                self.scope_choice.set(self.scope.get())
                return False
        if self.current_items and selected != self.here_label:
            term = self.fields['term'].get().strip()
            error = self.scope_error(term)
            if error:
                error = self.confirm_unknown_usage(term, selected, error)
            if error:
                self.scope_choice.set(self.scope.get())
                self.status.set(error)
                return False
        if selected == self.here_label:
            self._pending_usage = None
        self._scope_chosen = True
        self.scope.set(selected)
        self.schedule_matches()
        self.draft_changed()
        return True

    def tab_changed(self, _event=None):
        target = self.notebook.select()
        if self._loading or self._tab_guard or target == self._active_tab:
            return
        if self.busy:
            self.stop_preview()
        if not self.discard_or_save():
            self.notebook.select(self._active_tab)
            return
        self._panel_drafts[self._active_tab] = self.capture_editor() if not self.dirty() else None
        self._active_tab = target
        snapshot = self._panel_drafts.get(target)
        if snapshot:
            self.restore_editor(snapshot)
        else:
            self.reset_form()
            panel = self.manual_panel if target == str(self.manual_tab) else self.check_panel
            if panel.listing.get_children():
                panel.listing.selection_set(panel.listing.get_children()[0])
                if panel is self.check_panel:
                    panel.chosen = None
                panel.select()
        if target == str(self.check_tab):
            self.manual_panel.cancel_query()
            self.manual_panel.query.set('')
            self.check_panel.sync_navigation()
        self.sync_visible_selection()

    def return_from_matches(self):
        """只收起全书位置列表，保留同一处未提交的编辑。"""
        if not self._return_location or not self.current_items:
            return False
        original, anchor = self._return_location
        current = self.current_items[self.occurrence_position]
        if current['review_id'] != anchor or not self.check_panel.has_location(original):
            return False
        self._return_location = None
        self._active_tab = str(self.check_tab)
        self._source_panel = self.check_panel
        item = dict(current, review_id=original['review_id'])
        self.current_items[self.occurrence_position] = item
        self.current_group = item['term']
        self.check_panel.reflect(item)
        self.check_panel.sync_navigation()
        return True

    def capture_editor(self):
        return dict(fields={key: value.get() for key, value in self.fields.items()},
                    scope=self.scope.get(), version=self.version.get(), enabled=self.enabled.get(),
                    scope_chosen=self._scope_chosen,
                    attrs={key: deepcopy(getattr(self, key)) for key in (
                        'current_items', 'occurrence_position', 'current_group', 'current_id',
                        '_library_rule_id', '_selected_target', '_baseline')}, panel=self._source_panel)

    def restore_editor(self, snapshot):
        self._loading = True
        self.reset_reading_method()
        for key, value in snapshot['attrs'].items():
            setattr(self, key, deepcopy(value))
        self._source_panel = snapshot['panel']
        self.scope.set(snapshot['scope'])
        self.version.set(snapshot['version'])
        self.enabled.set(snapshot['enabled'])
        for key, value in snapshot['fields'].items():
            self.fields[key].set(value)
        self._loading = False
        if self.current_items:
            item = self.current_items[self.occurrence_position]
            self.source_text.set(f"{item['source']} · 第 {item['line']} 行")
            if self._source_panel:
                self._source_panel.reflect(item)
        if self.current_items and self._source_panel:
            self._loading = True
            # 在同词列表里可能重新选过关键词或保存了新的读法，返回时以最新记录为准。
            item = self.keywords.restore(self.current_items[self.occurrence_position])
            self.current_items[self.occurrence_position] = item
            self.set_finding_rule(item)
            if (snapshot['version'] == 'corrected' and not snapshot['fields']['replacement']
                    and self.current_id == snapshot['attrs']['current_id']
                    and self.fields['term'].get() == snapshot['fields']['term']
                    and not self.fields['replacement'].get()):
                self.scope.set(snapshot['scope'])
                self._scope_chosen = snapshot['scope_chosen']
                self.version.set('corrected')
            self._loading = False
            self._baseline = self.form_state()
        self.changed()
        self.update_occurrence_controls()
        self.update_state()

    def sync_visible_selection(self):
        if self._loading or self._autosaving:
            return
        panel = self.manual_panel if self.notebook.select() == str(self.manual_tab) else self.check_panel
        if self._source_panel is not panel:
            return
        if not self.current_items:
            # 词库位置尚未返回就开始查找时，空结果也要清除旧编辑区。
            if panel is self.manual_panel and not panel.results and self._library_rule_id and not self.dirty():
                self.reset_form()
            return
        current = self.current_items[self.occurrence_position]
        visible = panel.has_location(current) if hasattr(panel, 'has_location') else any(
            item['review_id'] == current['review_id'] for item in panel.results)
        if not visible:
            if not self.discard_or_save():
                # 筛选不丢掉尚未完成的修改；当前行保留至用户完成。
                if panel is self.check_panel:
                    panel.chosen = current['review_id']
                    panel.filter()
                return
            self.reset_form()

    def next_word(self):
        if getattr(self._source_panel, 'sample_mode', False):
            self.check_panel.next_group()

    def restore_sample(self):
        if self.current_items:
            self.fields['sample'].set(self.current_items[self.occurrence_position]['context'])
            self.status.set('已恢复原句；试听删减不会修改正文。')

    def preview_finding(self):
        if not self.current_items:
            return None
        item = self.current_items[self.occurrence_position]
        return excerpt_finding(item, self.fields['sample'].get(), self.fields['term'].get().strip(), self.target_offset())

    def show_help(self):
        messagebox.showinfo('如何纠音',
            '搜索框留空时显示读音建议，输入字词可查找原文。点“位置”可筛选章节。每种用法抽取一句，核准后只更新原行，不再补入其他例句。\n\n'
            '在原句里拖选，或在“关键词”里输入原句中的文字。调整选词只记录位置，不会自动核准或改写原文。\n\n'
            '缩短关键词后，如果本书已有相同读法，可点“合并同类项”核对影响范围。确认后仍可在“纠音记录”中勾选原长词恢复。\n\n'
            '点“本书相同词组”旁的数字可查看全部位置。点单选项才改变范围。部分词会按用法筛选，已有局部例外优先。\n\n'
            '选“使用纠音”，在“替换为”里直接输入或点“选择读法”。菜单依次列出推荐、已有读法和其他切分位置。“｜”表示分词，不会读出。\n\n'
            '点“试听纠音”听框内的读法，离开时只保存最终有效选择。仅查看菜单不会核准读法。选“保留原音”可核准原音。\n\n'
            '“遵循记录”的位置默认只改这一处。要调整共享读法，请主动选择“本书相同词组”或“所有书籍”。重新框选不同的词会放下上一个词的临时修改。\n\n'
            '新记录只在当前引擎生效。旧记录保持原有读法，修改后按引擎分别保存。蓝色音频按钮表示当前章已列出的核对项全部确认或遵循记录，普通按钮仍可生成。\n'
            '原文和纠音试听使用主界面的语音设置。试听稿可以删去前后文，并恢复原句；原始 TXT 不变。\n\n'
            '选择 Qwen 并定位正文后，勾选“按成品试听”可播放目标词所在的整章合成片段。替换文字旁的拼音仅供参考。\n\n'
            '建议无需逐项清零，也不代表已经发现误读。Edge 需要联网；选择 Qwen 时在本机离线生成。', parent=self.window)

    def signature(self):
        settings = ()
        get_qwen_options = getattr(getattr(self, 'app', None), 'current_qwen_options', None)
        if get_qwen_options is not None:
            try:
                settings = (get_qwen_options(),)
            except ValueError:
                settings = (None,)
        values = [self.fields[key].get().strip() for key in ('term', 'replacement', 'sample')]
        return tuple(values) + (self.voice.get(), self.scope.get()) + settings

    def form_state(self):
        # 翻阅原句是查看上下文，不是修改规则；手动添加模式仍保存例句修改。
        keys = ('term', 'replacement', 'reading') if self.current_items or getattr(self, '_library_rule_id', None) else tuple(self.fields)
        values = tuple(self.fields[key].get() for key in keys) + (self.scope.get(), self.enabled.get())
        # 展开空白修改区只是查看；填入替代文字后才形成版本草稿。
        if not hasattr(self, 'version'):
            return values
        mode = self.version.get() if self.fields['replacement'].get().strip() else 'original'
        return values + (mode,)

    def reading_dirty(self):
        if self._baseline is None:
            return False
        current = self.form_state()
        if self.current_items and hasattr(self, 'version') and self._baseline:
            # 旧整词记录的出处可能已选中同一范围，单独确认用法仍是新的决定。
            if (getattr(self, '_pending_usage', None) and current[-3] != self.here_label
                    and (self.version.get() == 'original' or current[1].strip())):
                return True
            # 沿用共享记录时，本次范围默认“仅此处”。改选回来源范围且读法没变，
            # 不重写共享记录的原始出处、例句和核准信息。
            if self._baseline[-3] == self.here_label and current[-3] != self.here_label:
                source = next((r for r in self.rules if r['id'] == self.current_id), None)
                if source and self.rule_scope(source) == current[-3]:
                    current = current[:-3] + (self.here_label,) + current[-2:]
            # 原音只比较最终选择和范围，忽略来回切换时留在隐藏输入框中的替换文字。
            if self.version.get() == 'original':
                return (getattr(self, '_explicit_choice', False) or self._baseline[-1] != 'original'
                        or current[0] != self._baseline[0] or current[-3:-1] != self._baseline[-3:-1])
            if not current[1].strip() and (not self._baseline[1].strip() or MARK in self._baseline[1]
                    or any(r['id'] == self.current_id and r.get('edge_guide') for r in self.rules)):
                return False
        return getattr(self, '_explicit_choice', False) or current != self._baseline

    def dirty(self):
        keywords = getattr(self, 'keywords', None)
        return bool(keywords and keywords.pending) or self.reading_dirty()

    def discard_or_save(self):
        if getattr(self, '_autosaving', False):
            return False
        if getattr(self, '_keyword_input', False) and not self.commit_keyword():
            return False
        if self.busy:
            self.status.set('请先停止试听，再切换词条。')
            return False
        if not self.dirty():
            return True
        if hasattr(self, '_autosaving'):
            if self.commit_current():
                return True
            if self._autosaving or not self.dirty():
                return False
            error = self.input_error() or self.status.get()
        else:
            original = hasattr(self, 'version') and self.version.get() == 'original'
            error = ('' if self.current_items else '请先选择一处原文。') if original else correction_input_error(
                self.fields['term'].get().strip(), self.fields['replacement'].get().strip())
        answer = ask_unsaved_changes(self.window, can_save=not error, reason=error)
        if answer is False and hasattr(self, 'keywords'):
            self.restore_saved_choice()
        return (self.confirm_choice() if hasattr(self, 'version') else self.save()) if answer is True else answer is False

    def version_changed(self, *_args):
        if self._loading:
            return
        self.update_state()

    def refresh_reading_picker(self):
        term = self.fields['term'].get().strip()
        offer, kind = self.guide_offer()
        saved = []
        for rule in book_rules(self.rules, self.directory):
            if rule['term'] != term or not rule['enabled']:
                continue
            if not rule.get('use_original') and not rule.get('edge_guide'):
                saved.append(rule['replacement'])
            if rule.get('alternative'):
                saved.append(rule['alternative'])
        splits = split_readings(term) if self.current_items and self.store.engine == 'Edge' else ()
        # 分隔线只区分来源。遇到相同的文字只保留第一项，不显示标签或拼音。
        groups, seen = [], set()
        for options in ([(offer, kind)], [(v, 'custom') for v in [*saved, self._custom_draft] if MARK not in v],
                        [(v, 'manual') for v in splits]):
            group = []
            for text, source in options:
                if text and text not in seen:
                    group.append((text, source))
                    seen.add(text)
            if group:
                groups.append(group)
        if groups != self._reading_menu_key:
            self._reading_menu_key = groups
            self.reading_menu.delete(0, 'end')
            for index, group in enumerate(groups):
                if index:
                    self.reading_menu.add_separator()
                for text, source in group:
                    self.reading_menu.add_command(label=text.replace(MARK, '｜'),
                        command=lambda value=text, kind=source: self.choose_reading(value, kind))
        self.reading_picker.configure(state='normal' if groups and not self.busy else 'disabled')

    def close(self):
        if self.busy:
            self.stop_preview()
            self.status.set('正在停止试听，结束后可关闭。')
            return
        if self.discard_or_save():
            if self._auto_job is not None:
                self.window.after_cancel(self._auto_job)
            self.cancel_keyword_job()
            self._count_executor.shutdown(wait=False, cancel_futures=True)
            self.check_panel.close()
            self.manual_panel.close()
            self.window.after_cancel(self._poll_job)
            if self._count_job is not None:
                self.window.after_cancel(self._count_job)
            if self._sentence_job is not None:
                self.window.after_cancel(self._sentence_job)
            if self._review_executor is not None:
                # 允许最后一轮统计在窗口关闭后把新数量回写到首页。
                self._review_executor.shutdown(wait=False)
            self.window.destroy()
            return True
        return False

    def sample_modified(self, _event=None):
        if self.sample_text.edit_modified():
            if not self._sync_sample:
                self.fields['sample'].set(self.sample_text.get('1.0', 'end-1c'))
            self.sample_text.edit_modified(False)

    def changed(self, *_args):
        value = self.fields['sample'].get()
        if self.sample_text.get('1.0', 'end-1c') != value:
            self._sync_sample = True
            state = self.sample_text.cget('state')
            self.sample_text.configure(state='normal')
            self.sample_text.delete('1.0', 'end')
            self.sample_text.insert('1.0', value)
            self.sample_text.edit_modified(False)
            self.sample_text.configure(state=state)
            self._sync_sample = False
        term = self.fields['term'].get().strip()
        self.sample_text.tag_remove('term', '1.0', 'end')
        if term:
            start = '1.0'
            while True:
                start = self.sample_text.search(term, start, stopindex='end', exact=True)
                if not start:
                    break
                end = f'{start}+{len(term)}c'
                self.sample_text.tag_add('term', start, end)
                start = end
        if self.current_items:
            try:
                item = self.current_items[self.occurrence_position]
                local = excerpt_span(item['context'], value, self.target_offset() - (item['offset']-item['context_offset']), len(term))
                self.sample_text.tag_remove('term', '1.0', 'end')
                self.sample_text.tag_add('term', f'1.0+{local}c', f'1.0+{local+len(term)}c')
            except ValueError:
                pass
        value_for_reading = self.fields['replacement'].get()
        visible = value_for_reading.replace(MARK, '｜')
        if visible != self.replacement_display.get():
            self.replacement_display.set(visible)
        self.replacement_pinyin.set('' if MARK in value_for_reading else display_pinyin(value_for_reading))
        self.target_caption.set(term)
        trimmed = bool(self.current_items and value != self.current_items[self.occurrence_position]['context'])
        self.restore_sample_btn.grid() if trimmed else self.restore_sample_btn.grid_remove()
        replacement = self.fields['replacement'].get().strip()
        if self._loading:
            return
        signature = self.signature()
        if signature != self._last_audio_signature:
            # 仅更改替代词时，原句声音没有变化，不要求重复听原文。
            if signature[2:] != self._last_audio_signature[2:]:
                self.heard.discard(False)
            self.heard.discard(True)
        self._last_audio_signature = signature
        match_key = (term, self.scope.get(), self.version.get(), signature[1])
        if match_key != self._last_match_key:
            self._last_match_key = match_key
            self.schedule_matches()
        self.update_state()
        self.schedule_sentence_preview()
        if not self.busy:
            self.status.set('')

    def cancel_keyword_job(self):
        if self._keyword_job is not None:
            self.window.after_cancel(self._keyword_job)
            self._keyword_job = None

    def keyword_changed(self, *_args):
        if self._loading or not self.current_items:
            self.changed()
            return
        self.cancel_keyword_job()
        if not self._keyword_input:
            self._prior_term = self.target_caption.get()
        self._keyword_input = True
        self.merge_btn.grid_remove()
        self._counted_term = None
        self.count_link.configure(text='')
        self._count_revision += 1
        self._keyword_job = self.window.after(400, self.commit_keyword)

    def reset_keyword(self, _event=None):
        if self._keyword_input:
            self.cancel_keyword_job()
            self._keyword_input = False
            self._loading = True
            self.fields['term'].set(self._prior_term)
            self._loading = False
            self.update_state()
            self.schedule_matches()
            self.status.set('')
        return 'break'

    def commit_keyword(self, event=None):
        self.cancel_keyword_job()
        if not self._keyword_input:
            return True
        term = self.fields['term'].get().strip()
        item = self.current_items[self.occurrence_position]
        try:
            if not term or len(term) > 80 or '\n' in term:
                raise ValueError('请输入原句中连续的 1～80 个字。')
            if term == self._prior_term:
                self.reset_keyword()
                return True
            offset = self.target_offset()
            start = offset - item['offset'] + item['context_offset']
            excerpt_span(item['context'], self.fields['sample'].get(), start, len(term))
        except ValueError as error:
            if event is not None and event.type == tk.EventType.FocusOut:
                self.reset_keyword()
            self.status.set(str(error))
            return False
        self.reset_keyword()
        return self.select_keyword(term, start)

    def keyword_selected(self, _event=None):
        if self.current_items and self.sample_text.tag_ranges('sel'):
            self.use_selected_phrase(mode=self.version.get(), keyword_only=True)

    def select_keyword(self, phrase, start):
        """选词只更新当前候选和坐标，不写入原音保护或替换规则。"""
        item = self.current_items[self.occurrence_position]
        offset = item['offset'] - item['context_offset'] + start
        if phrase == self.fields['term'].get() and offset == self.target_offset():
            self.sample_text.tag_remove('sel', '1.0', 'end')
            return True
        if self.busy:
            self.stop_preview()
        try:
            validate_finding(self.directory, item)
            original = (self._selected_target or {}).get('previous', item)
            # 搜索命中的短词可能被共享长词接管。手动选回搜索词仍是一次明确的选词。
            restoring = (offset, phrase) == (original['offset'], original['term'])
            covering = (covering_record(original, resolve_rules(self.rules, '', self.directory))
                        if restoring and not original.get('selected_keyword') else None)
            if restoring and (not covering or covering['term'] == phrase):
                self.keywords.pending = None
            else:
                self.keywords.stage(item, offset, phrase)
        except (OSError, ValueError) as error:
            self.status.set(f'关键词未保存，{error}')
            return False
        selected = self.keywords.restore(item) if self.keywords.pending else original
        self.current_items[self.occurrence_position] = selected
        self._chapter_review_cache = None
        self._library_rule_id = None
        self._location_revision += 1
        self._loading = True
        try:
            previous_mode = self.version.get()
            rule = self.set_finding_rule(selected)
            if previous_mode == 'corrected' and not rule and not self.fields['replacement'].get():
                self.version.set('corrected')
            self._selected_target = dict(source=item['source'], offset=offset, term=phrase, previous=original)
            self._baseline = self.form_state()
        finally:
            self._loading = False
        self.sample_text.tag_remove('sel', '1.0', 'end')
        panel = self._source_panel
        if panel:
            panel.replace_keyword(selected)
        self.changed()
        self.schedule_matches()
        self.refresh_reading_results()
        self.status.set('')
        return True

    def merge_keywords(self):
        """合并是单独的显式操作。普通选词、试听和离开词条都不触发。"""
        if self.busy or self._keyword_input or not self.current_items or self.reading_dirty():
            return
        item = self.current_items[self.occurrence_position]
        rules = self.rules
        cancelled = threading.Event()
        future = self._count_executor.submit(preview_merge, self.directory, rules, item, cancelled)
        dialog = MergeReadingDialog(self.window, future, cancelled)
        if not dialog.result:
            return
        plan = dialog.result
        if (not self.current_items or self.current_items[self.occurrence_position] != item
                or self._keyword_input or self.reading_dirty()):
            self.status.set('选词或读法已变化，请重新检查。')
            return
        try:
            self.keywords.validate()
            apply_merge(self.store, self.directory, plan)
        except (OSError, ValueError) as error:
            self.status.set('未合并：' + str(error))
            return
        self.refresh(update_readings=False)
        self._loading = True
        try:
            self.set_finding_rule(item)
            self._baseline = self.form_state()
        finally:
            self._loading = False
        self._chapter_review_cache = None
        self.changed()
        self.schedule_matches()
        self.refresh_reading_results()
        self.status.set(f"已将「{plan.long['term']}」并入「{plan.short['term']}」。可在纠音记录中重新启用原词。")

    def update_editor_scrollbar(self, first, last):
        self.editor_scrollbar.set(first, last)
        if float(first) <= 0 and float(last) >= 1:
            self.editor_scrollbar.grid_remove()
        else:
            self.editor_scrollbar.grid()

    def layout_version_content(self, _event=None):
        self.editor_canvas.configure(scrollregion=self.editor_canvas.bbox('all'))
        width = max(120, self.editor_body.winfo_width())
        self.scope_impact_label.configure(wraplength=width)
        self.save_hint_label.configure(wraplength=width)
        columns = [self.scope_radios[0], self.scope_radios[1], self.count_link, self.scope_radios[2]]
        required = self.scope_title.winfo_reqwidth() + 12 + sum(widget.winfo_reqwidth() for widget in columns) + 14
        for index, widget in enumerate(columns):
            row, col = (1, index+1) if width >= required else ((1,1), (2,1), (2,2), (3,1))[index]
            widget.grid_configure(row=row, column=col, padx=(0, 7 if index in (0, 2) else 0),
                                  pady=0 if width >= required else 2)

    def update_state(self):
        original = self.version.get() == 'original'
        dirty = self.dirty()
        item = self.current_items[self.occurrence_position] if self.current_items else None
        error = self.input_error()
        active = bool(item or self._library_rule_id or self.fields['term'].get() or not original)
        self.version_tabs.grid() if active else self.version_tabs.grid_remove()
        self.listen_frame.grid() if active else self.listen_frame.grid_remove()
        self.scope_frame.grid() if active else self.scope_frame.grid_remove()
        self.preview_bar.grid() if active else self.preview_bar.grid_remove()
        self.listen_controls.grid() if active else self.listen_controls.grid_remove()
        self.setup_frame.grid() if active and not original else self.setup_frame.grid_remove()
        self.replacement_entry.configure(state='disabled' if original else 'normal')
        for index in range(2):
            state = 'normal' if active else 'disabled'
            if self.version_tabs.tab(index, 'state') != state:
                self.version_tabs.tab(index, state=state)
        if active:
            page = self.version_pages[0 if original else 1]
            if self.version_content.grid_info().get('in') != page:
                self.version_content.grid_configure(in_=page)
            self.version_tabs.select(page)
        if active and not original:
            self.refresh_reading_picker()
        self.scope_combo.grid_remove()
        self.local_scope_frame.grid_remove()
        if self.scope.get() != self.here_label and self.fields['term'].get().strip() and (not self._library_rule_id or self.using_split()):
            self.scope_impact_label.grid()
        else:
            self.scope_impact_label.grid_remove()
        self.select_phrase_btn.pack_forget()
        self.next_word_btn.pack_forget()
        self.save_btn.pack_forget()
        self.discard_btn.pack_forget()
        self.rebuild_btn.pack_forget()
        self.candidate_btn.pack(side='left', padx=(6, 0)) if not original else self.candidate_btn.pack_forget()
        production_available = item and self.app.current_qwen_options() is not None
        if production_available:
            self.production_preview_btn.pack(side='right', padx=(6, 0))
            self.production_preview_btn.configure(state='disabled' if self.busy else 'normal')
        else:
            self.production_preview_btn.pack_forget()
        if not self.busy:
            has_preview = self.fields['sample'].get().strip() or (production_available and self.production_preview.get())
            self.original_btn.configure(state='normal' if has_preview else 'disabled')
            self.candidate_btn.configure(text='试听纠音',
                                         state='normal' if not error else 'disabled')
        _, saved, record = next(iter_location_details([item], self.rules, self.directory, self.confirmed)) if item else (None, ('原音', ''), None)
        self.state.set(' · '.join(saved))
        applied_scope = ''
        if record and not record.get('occurrence'):
            applied_scope = '当前沿用：' + ('本书相同词组' if record['book'] else '所有书籍')
        if self.applied_scope_label.cget('text') != applied_scope:
            self.applied_scope_label.configure(text=applied_scope)
            self.applied_scope_label.grid() if applied_scope else self.applied_scope_label.grid_remove()
        hint = ''
        if dirty:
            if self.reading_dirty():
                scope = '本书相同词组' if self.scope.get() == self.book_label else self.scope.get()
                hint = ('尚未保存：' + error) if error else f'离开时自动保存 · {scope}'
                if not error and self._pending_usage and self.scope.get() != self.here_label:
                    hint += ' · ' + USAGE_LABELS[self._pending_usage[1]]
            else:
                hint = '离开时保存关键词，读音不变'
        can_check = (item and item.get('selected_keyword') and not self._keyword_input
                     and not self.reading_dirty() and not self._library_rule_id)
        pair, reason = merge_candidate(item, self.rules, self.directory) if can_check else (None, '')
        if pair:
            self.merge_btn.configure(state='disabled' if self.busy else 'normal')
            self.merge_btn.grid()
            hint = f"当前仍沿用「{pair[0]['term']}」，仅选词不会合并。"
        else:
            self.merge_btn.grid_remove()
        if reason:
            hint = reason
        self.save_hint.set(hint)
        self.save_hint_label.configure(foreground='#8a3c10' if error and self.reading_dirty() else '#555555')
        self.save_hint_label.grid() if self.save_hint.get() else self.save_hint_label.grid_remove()
        self.delete_btn.configure(state='normal' if self.tree.selection() else 'disabled')
        self.undo_delete_btn.configure(state='normal' if self._deleted_rules else 'disabled')
        self.update_audio_summary()

    def update_audio_summary(self):
        self._converting = getattr(self.app, 'is_generating', False)
        current = self.current_items[self.occurrence_position] if self.current_items else None
        ready = False
        if current:
            source = current['source']
            review = self.current_chapter_review(source)
            ready = review['ready'] and not self.dirty()
            self.chapter_review_text.set(f"本章 {review['pending']} 处未审核" if review['pending'] else
                ('本章核对项已就绪' if ready else '本章检查中或有未保存修改'))
        else:
            self.chapter_review_text.set('')
        if self._update_jobs:
            text = '正在汇总音频更新…'
        elif self.updates_error:
            text = '更新清单读取失败：' + self.updates_error
        elif self.pending_chapters:
            text = f'{len(self.pending_chapters)} 章音频待更新'
        else:
            text = '当前没有待更新的纠音修改' if self.has_existing_audio else ''
        if self._converting and not self.updates_error:
            text = '当前章读法已固定，排队章节会用最新保存的纠音。'
            if self.app.merge_var.get() and not getattr(self.app, 'task_rebuild_plan', None):
                text = '本轮读法已固定，合并或拆分的音频暂不支持按章更新。'
        self.audio_update_text.set(text)
        existing = bool(current and Path(build_output_path(self.output_directory, [current['source']], 1)).is_file())
        action = '更新音频…' if existing or self.pending_chapters else '生成音频…'
        self.audio_update_btn.configure(text='转换中…' if self._converting else action,
            default='active' if ready else 'normal', state='normal' if (current or self.pending_chapters)
            and not self._converting and not self._update_jobs and not self.updates_error and not self.busy else 'disabled')
        self.audio_update_btn.grid()
        self.audio_update_bar.grid()

    def current_chapter_review(self, source):
        path = Path(self.directory) / source
        try:
            stat = path.stat()
            stamp = stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size
        except OSError:
            stamp = None
        panel = self.check_panel
        scanned = panel.scanned and not panel.running and not panel.failed
        inputs = (panel.groups, self.rules, self.confirmed, self.current_items, self.manual_panel.results)
        key = (source, stamp, scanned)
        cache = self._chapter_review_cache
        if cache and cache[0] == key and all(a is b for a, b in zip(cache[1], inputs)):
            return cache[2]
        try:
            raw_hash = text_hash(path.read_text(encoding='utf-8-sig')) if stamp is not None else None
        except (OSError, UnicodeError):
            raw_hash = None
        review = chapter_review(panel.groups, source, self.rules, self.directory, self.confirmed,
            extra=self.current_items + self.manual_panel.results, scanned=scanned, source_hash=raw_hash)
        self._chapter_review_cache = key, inputs, review
        return review

    def finish_audio(self):
        if getattr(self.app, 'is_generating', False):
            self.status.set('本轮转换完成或停止后即可更新音频。')
            return
        if not self.discard_or_save():
            return
        if self._update_jobs:
            self._after_updates = self.finish_audio
            self.status.set('正在汇总本次修改，完成后打开音频清单。')
            return
        if book_key(self.app.txt_dir.get()) != book_key(self.directory) or book_key(self.app.get_audio_output_dir()) != book_key(self.output_directory):
            self.status.set('主界面已切换书籍或音频目录，请重新打开纠音窗口。')
            return
        from chapter_rebuild import build_rebuild_plan, RebuildChaptersDialog
        self.explain_organized_audio()
        try:
            rules = resolve_rules(self.store.load(), '', self.directory)
            pending = self.update_store.refresh_targets(self.directory, self.output_directory, rules, discover=False) if self.update_store else {}
            self.pending_chapters = pending
            self.update_audio_summary()
            source = self.current_items[self.occurrence_position]['source'] if self.current_items else None
            targets = audio_targets(self.directory, self.output_directory, pending, rules, source)
            if not targets:
                return
            settings = (self.app.voice_var.get(), self.app.speed_var.get(), self.app.pitch_var.get(), self.app.volume_var.get())
            plan = build_rebuild_plan(self.directory, self.output_directory, targets, rules, settings, from_changes=True,
                                      qwen_options=self.app.current_qwen_options())
            dialog = RebuildChaptersDialog(self.window, plan, self.app)
            if getattr(dialog, 'location_result', None):
                self.locate_audio_change(dialog.location_result)
            elif dialog.result and self.app.start_generation(rebuild_plan=dialog.result):
                self.close()
        except (OSError, ValueError) as error:
            self.status.set('无法准备音频：' + str(error))

    def track_rule_change(self, before):
        if not self.update_store:
            return
        if not self.has_existing_audio:
            self.has_existing_audio = has_chapter_audio(self.output_directory)
            if not self.has_existing_audio:
                return
        after = self.store.load()
        self._update_jobs += 1
        self.update_audio_summary()
        future = self.app.correction_update_executor.submit(self.update_store.record_change,
            self.directory, self.output_directory, before, after)
        def completed(result):
            try:
                payload = result.result(), None
            except Exception as error:
                payload = {}, str(error)
            self._events.put(('audio_updates', payload))
        future.add_done_callback(completed)

    def open_pending_audio(self, source=None):
        if self.busy or self._update_jobs or self.updates_error:
            self.status.set('请等待试听和章节统计完成后，再检查更新清单。')
            return
        if not self.discard_or_save():
            return
        if self._update_jobs:
            self._after_updates = lambda: self.open_pending_audio(source)
            return
        if book_key(self.app.txt_dir.get()) != book_key(self.directory) or book_key(self.app.get_audio_output_dir()) != book_key(self.output_directory):
            self.status.set('主界面已切换书籍或音频目录，请重新打开当前书的纠音窗口。')
            return
        if getattr(self.app, 'is_generating', False):
            self.status.set('已有转换正在进行，请等待完成或停止后更新。')
            return
        self.explain_organized_audio()
        self.app.review_pending_audio(source=source, editor=self)

    def explain_organized_audio(self):
        option = getattr(self.app, 'merge_var', None)
        if option is not None and option.get() and not getattr(self, '_organized_notice_shown', False):
            from chapter_rebuild import ORGANIZED_AUDIO_NOTICE
            messagebox.showinfo('纠音更新范围', ORGANIZED_AUDIO_NOTICE, parent=self.window)
            self._organized_notice_shown = True

    def locate_audio_change(self, change):
        from pronunciation_check import literal_findings
        try:
            path = Path(self.directory) / change['source']
            if path.is_symlink():
                raise ValueError('章节已变为链接文件，请重新查找原文。')
            raw = path.read_text(encoding='utf-8-sig')
            if text_hash(raw) != change['raw_hash']:
                raise ValueError('原文已变化，请重新查找；旧修改位置不会自动套用。')
            matches = literal_findings(raw, change['term'], change['source'])
            position = next((index for index, item in enumerate(matches) if item['offset'] == change['offset']), None)
            if position is None:
                raise ValueError('未找到原来的位置，请重新查找原文。')
            if not self.discard_or_save():
                return
            if self._active_tab != str(self.manual_tab):
                self._panel_drafts[self._active_tab] = self.capture_editor() if not self.dirty() else None
            self._active_tab = str(self.manual_tab)
            self.notebook.select(self.manual_tab)
            self.manual_panel.show_chapter_matches(change['source'], change['term'], matches)
            self.load_manual_locations(matches, position, panel=self.manual_panel)
        except (OSError, ValueError) as error:
            self.status.set('无法定位修改：' + str(error))

    def schedule_matches(self):
        self._last_match_key = (self.fields['term'].get().strip(), self.scope.get(), self.version.get(),
                                self.fields['replacement'].get().strip())
        self._count_revision += 1
        self._counted_term = None
        self.count_link.configure(text='')
        self.match_text.set('')
        if self._count_job is not None:
            self.window.after_cancel(self._count_job)
        self._count_job = self.window.after(200, self.preview_matches)

    def library_click(self, event):
        row = self.tree.identify_row(event.y)
        if row and self.tree.identify_column(event.x) == '#0':
            self.tree.selection_set(row)
            self.toggle_rule(row)
            return 'break'

    def library_space(self, _event=None):
        selected = self.tree.selection()
        if selected:
            self.toggle_rule(selected[0])
        return 'break'

    def toggle_rule(self, rule_id=None):
        target = rule_id or self.current_id
        if not target:
            return
        try:
            before = self.store.load()
            rule = dict(next(item for item in before if item['id'] == target))
            rule['enabled'] = not rule['enabled']
            rule.pop('merged_into', None)
            if rule['enabled'] and not rule.get('occurrence') and not rule.get('match_usage') and shared_phrase_error(rule['term']):
                raise ValueError(shared_phrase_error(rule['term']))
            self.store.upsert(rule)
            if getattr(self, 'update_store', None):
                self.track_rule_change(before)
            if target == self.current_id:
                self._loading = True
                self.enabled.set(rule['enabled'])
                self._loading = False
                # 只更新启用基线，保留其他未保存编辑。
                if self._baseline is not None:
                    baseline = list(self._baseline)
                    baseline[-2 if hasattr(self, 'version') else -1] = rule['enabled']
                    self._baseline = tuple(baseline)
            self.refresh()
            self.update_state()
            action = '已启用' if rule['enabled'] else '已停用'
            pending = '右侧修改尚未保存，可继续编辑或放弃修改。' if self.dirty() else '无需再点击保存。'
            self.status.set(f"“{rule['term']}”{action}，已自动保存。{pending}")
            self.schedule_sentence_preview()
        except (OSError, ValueError, StopIteration) as error:
            messagebox.showerror('无法修改词条', str(error), parent=self.window)

    def delete_rule(self):
        selected = self.tree.selection()
        if not selected:
            return
        if self.busy:
            self.stop_preview()
            self.status.set('请等待试听停止后删除词条。')
            return
        identity = selected[0]
        try:
            before = self.store.load()
            rule = next(item for item in before if item['id'] == identity)
            deleting_current = identity == self.current_id
            parent = getattr(self, 'library_window', self.window)
            if not ask_delete_rule(parent, rule['term'], discard_edits=deleting_current and self.dirty(),
                                   replacement=rule['replacement'], scope=correction_scope_label(rule)):
                return
            removed = self.store.delete(identity)
            if getattr(self, 'update_store', None):
                self.track_rule_change(before)
            self._deleted_rules.append(removed)
            if deleting_current:
                self.reset_form()
            self.refresh()
            self.update_state()
            self.schedule_sentence_preview()
            self.status.set(f"已删除“{removed['term']}”。可在本窗口点击“撤销删除”；已有音频保持原样。")
        except (OSError, ValueError, StopIteration) as error:
            self.status.set('无法删除词条：' + str(error))

    def undo_delete(self):
        if not self._deleted_rules:
            return
        rule = self._deleted_rules[-1]
        try:
            before = self.store.load()
            self.store.restore(rule)
            if getattr(self, 'update_store', None):
                self.track_rule_change(before)
            self._deleted_rules.pop()
            self.refresh()
            if not self.dirty() and not self.busy and not self.current_id:
                self.load_rule(rule)
                self.tree.selection_set(rule['id'])
            self.update_state()
            self.schedule_sentence_preview()
            self.status.set(f"已恢复“{rule['term']}”，保留删除前的启用状态和范围。")
        except (OSError, ValueError) as error:
            self.status.set('无法撤销删除：' + str(error))

    def discard_edits(self):
        if self.busy:
            self.stop_preview()
            self.status.set('请等待试听停止后放弃修改。')
            return
        identity = self.current_id
        try:
            rule = next((item for item in self.store.load() if item['id'] == identity), None)
            current = self.current_items[self.occurrence_position] if self.current_items else None
            prefer = (current['source'], current['offset']) if current else None
            if rule:
                self.load_rule(rule, prefer)
            else:
                self.reset_form()
            self.status.set('已放弃未保存的修改；词条的启用／停用状态保持不变。')
        except (OSError, ValueError) as error:
            self.status.set('无法恢复词条：' + str(error))

    def refresh(self, update_readings=True):
        previous = {rule['id']: rule for rule in self.rules}
        self.rules = self.store.load()
        selected = self.tree.selection()
        self._selection_guard = True
        visible = correction_library_rules(self.rules, self.directory)
        identities = [rule['id'] for rule in visible]
        existing = set(self.tree.get_children())
        removed = existing.difference(identities)
        if removed:
            self.tree.delete(*removed)
        for rule in visible:
            identity = rule['id']
            if identity in existing and previous.get(identity) == rule:
                continue
            if rule.get('use_original'):
                pronunciation = '原音'
            elif rule.get('edge_split'):
                pronunciation = '手动分词 · ' + rule['replacement'].replace(MARK, '｜')
            elif MARK in rule['replacement']:
                pronunciation = '推荐读法（分词引导）'
            elif rule.get('edge_guide'):
                pronunciation = '同音推荐 · ' + rule['replacement']
            else:
                reading = display_pinyin(rule['replacement'])
                pronunciation = f"{rule['replacement']} · {reading}" if reading else rule['replacement']
            image = self.app.checkbox_checked_image if rule['enabled'] else self.app.checkbox_unchecked_image
            scope = '仅此处' if rule.get('occurrence') else correction_scope_label(rule)
            if rule.get('merged_into'):
                scope = f"已并入「{rule['merged_into']['term']}」"
            values = (rule['term'], pronunciation, scope, origin_label(rule))
            if identity in existing:
                self.tree.item(identity, image=image, values=values)
            else:
                self.tree.insert('', 'end', iid=identity, image=image, values=values)
        if tuple(identities) != self.tree.get_children():
            self.tree.set_children('', *identities)
        restore = selected[0] if selected else self._library_rule_id
        if restore and self.tree.exists(restore):
            self.tree.selection_set(restore)
        self._selection_guard = False
        if update_readings:
            self.refresh_reading_results()
        if self._library_rule_id and not self.dirty():
            rule = next((rule for rule in self.rules if rule['id'] == self._library_rule_id), None)
            if rule:
                current = self.current_items[self.occurrence_position] if self.current_items else None
                prefer = (current['source'], self.target_offset()) if current else None
                self.request_library_locations(rule, prefer)

    def refresh_reading_results(self):
        """保存已完成。计算列表的新状态，Tk 控件只在界面线程更新。"""
        from pronunciation_scan_dialog import prepare_book_review
        from pronunciation_preflight import pending_auditions, pending_samples

        groups, results = self.check_panel.groups, self.manual_panel.results
        settings = review_settings(self.app)
        rules, directory, confirmed = self.rules, self.directory, self.confirmed
        preflight = getattr(self.app, 'pronunciation_preflight', None)
        home = None
        if preflight is not None and preflight.directory == book_key(directory) and not preflight.running and not preflight.error:
            home = preflight.revision, preflight.groups
        size = sum(map(len, groups)) + len(results) + (sum(map(len, home[1])) if home else 0)

        keywords = self.keywords
        def compute():
            history = review_history(rules, *settings, directory=directory)
            book_review = prepare_book_review(groups, rules, directory, confirmed, history, keywords=keywords)
            readings = location_details(results, rules, directory, confirmed)
            count = None
            if home:
                count = len(pending_samples(book_review[1].samples) if home[1] is groups else
                            pending_auditions(home[1], rules, directory, confirmed, history, keywords=keywords))
            return book_review, readings, count

        def apply(prepared):
            book_review, readings, count = prepared
            if self.window.winfo_exists():
                if groups is self.check_panel.groups:
                    self.check_panel.refresh_review(sync_editor=False, prepared=book_review)
                if results is self.manual_panel.results:
                    self.manual_panel.refresh_status(readings)
            if (home and home[0] == preflight.revision and getattr(self.app, 'pronunciation_dialog', self) is self):
                preflight.update_button(count=count)

        # 小列表直接更新。长书只提交最新一轮后台计算。
        if size <= 100 and self._review_future is None:
            apply(compute())
            return

        if self.current_items and results:
            item = self.current_items[self.occurrence_position]
            index = next((i for i, result in enumerate(results) if result['review_id'] == item['review_id']), None)
            if index is not None:
                self.manual_panel.refresh_status(location_details([results[index]], rules, directory, confirmed), [index])
        if self._review_executor is None:
            self._review_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='reading-results')
        if self._review_future is not None:
            self._review_future.cancel()
        self._review_future = self._review_executor.submit(compute)
        self._apply_reading_results = apply
        if self._review_job is None:
            self._review_job = self.app.root.after(40, self.poll_reading_results)

    def poll_reading_results(self):
        self._review_job = None
        future = self._review_future
        if not future.done():
            self._review_job = self.app.root.after(40, self.poll_reading_results)
            return
        self._review_future = None
        apply = self._apply_reading_results
        self._apply_reading_results = None
        try:
            apply(future.result())
        except Exception as error:
            if self.window.winfo_exists():
                self.status.set('纠音已保存，核对列表刷新失败：' + str(error))

    def new(self):
        if not self.discard_or_save():
            return False
        self.notebook.select(self.manual_tab)
        self._active_tab = str(self.manual_tab)
        self.reset_form()
        self.version.set('corrected')
        self._baseline = self.form_state()
        self.update_state()
        self.notebook.select(self.manual_tab)
        self.keyword_entry.focus_set()
        return True

    def reset_form(self):
        self._return_location = None
        self.keywords.pending = None
        self.reset_reading_method()
        self._needs_approval = self._explicit_choice = False
        self.cancel_keyword_job()
        self._keyword_input = False
        self._loading = True
        self._source_panel = None
        self.clear_library_selection()
        self.current_id = None
        self._library_rule_id = None
        self._selected_target = None
        self._location_revision += 1
        self.review_text.set('')
        self.current_items = []
        self.current_group = None
        self.clear_check_selection()
        self.source_text.set('查找后选择一处原文，或手动填写例句。')
        self.update_occurrence_controls()
        self.validated_signature = None
        for variable in self.fields.values():
            variable.set('')
        self.scope.set(self.book_label)
        self.enabled.set(True)
        self.version.set('original')
        self.heard.clear()
        self._loading = False
        self._last_audio_signature = self.signature()
        self._baseline = self.form_state()
        self.update_state()
        self.schedule_matches()

    def open_library_row(self, event):
        identity = self.tree.identify_row(event.y)
        if identity and self.tree.identify_column(event.x) != '#0':
            self.tree.selection_set(identity)
            self.select()

    def select(self, _event=None):
        if self._selection_guard:
            return
        ids = self.tree.selection()
        if not ids:
            return
        target = ids[0]
        if target == self.current_id and target == self._library_rule_id:
            self.library_window.withdraw()
            self.window.lift()
            return
        if not self.discard_or_save():
            if self.current_id and self.tree.exists(self.current_id):
                self.tree.selection_set(self.current_id)
            return
        rule = next((rule for rule in self.rules if rule['id'] == target), None)
        if rule is None:
            return
        self.load_rule(rule)
        self.library_window.withdraw()
        self.window.lift()

    def load_rule(self, rule, prefer=None):
        if rule.get('merged_into'):
            self.status.set('此词已合并。要单独编辑，请在纠音记录中先重新启用。')
            return
        self._needs_approval = self._explicit_choice = False
        self.reset_reading_method()
        self.load_guide_choice(rule)
        self.notebook.select(self.manual_tab)
        self._active_tab = str(self.manual_tab)
        self._loading = True
        self._source_panel = self.manual_panel
        self.manual_panel.close()
        self.manual_panel.revision += 1
        self.manual_panel.query.set(rule['term'])
        self.manual_panel.set_chapters(())
        self.manual_panel.approval.set('核准：全部')
        self.manual_panel._applied_approval = self.manual_panel.approval.get()
        self.manual_panel.show_results([])
        self.manual_panel.clear_selection()
        self._library_rule_id = rule['id']
        self._selected_target = None
        self.current_items = []
        self.review_text.set('')
        self.current_group = None
        self.clear_check_selection()
        self.source_text.set('词库例句 · 保存规则可在之后的转换中复用。')
        self.update_occurrence_controls()
        self.current_id = rule['id']
        for key, value in self.fields.items():
            value.set(rule[key])
        if rule.get('use_original'):
            self.fields['replacement'].set(self.alternative_text(rule))
        self.scope.set(self.rule_scope(rule))
        # 词条中的旧音色仅作记录，试听始终读取主界面设置。
        self.enabled.set(rule['enabled'])
        self.version.set('corrected' if not rule.get('use_original') else 'original')
        self.validated_signature = self.signature()
        self.heard.clear()
        self._loading = False
        self._last_audio_signature = self.signature()
        self._baseline = self.form_state()
        self.status.set('')
        self.update_state()
        self.schedule_matches()
        self.request_library_locations(rule, prefer)

    def target_offset(self):
        if not self.current_items:
            raise ValueError('请先从本书原句中选中要纠正的位置。')
        item = self.current_items[self.occurrence_position]
        sample = item['context']
        term = self.fields['term'].get().strip()
        if self._selected_target and self._selected_target['source'] == item['source'] and self._selected_target['term'] == term:
            return self._selected_target['offset']
        base = item['offset'] - item['context_offset']
        hits, start = [], 0
        while term and (start := sample.find(term, start)) >= 0:
            if start < item['context_offset'] + len(item['term']) and start + len(term) > item['context_offset']:
                hits.append(base+start)
            start += 1
        if not hits and term and sample.count(term) == 1:
            return base + sample.index(term)
        if len(hits) != 1:
            raise ValueError('原句中找不到唯一位置，请直接拖选关键词。')
        return hits[0]

    def rule_scope(self, rule):
        if not rule or rule.get('occurrence'):
            return self.here_label
        return self.book_label if rule['book'] else '所有书籍'

    def editing_rule_id(self):
        # 在原句中收窄范围或改选词语时，保留原共享词条。
        if (getattr(self, '_library_rule_id', None) and self.scope.get() == self.here_label
                and any(r['id'] == self._library_rule_id and not r.get('occurrence') for r in self.rules)):
            # 从「纠音记录」收窄到仅此处也要保留共享记录。
            return None
        if getattr(self, '_source_panel', None) and (not self._library_rule_id or self.using_split()):
            current = next((rule for rule in self.rules if rule['id'] == self.current_id), None)
            if current and self.fields['term'].get().strip() != current['term']:
                return None
            if current and not current.get('occurrence'):
                scope = self.scope.get()
                if scope == self.here_label or (scope == self.book_label and not current['book']):
                    return None
                if (not current.get('match_usage') and self.current_usage(current['term'])
                        and not current.get('edge_guide')):
                    # 旧的通用决定仍供其他语境回退使用。
                    return None
        return self.current_id

    def bind_usage(self, rule):
        """只给新建或主动修改的共享决定添加语境，读取旧词库时不迁移。"""
        if (rule.get('occurrence') or rule['term'] not in USAGES
                or self.store.engine != 'Edge'):
            return
        if self._library_rule_id and not rule.get('edge_split'):
            old = next((r for r in self.rules if r['id'] == self._library_rule_id), None)
            if old and not old.get('occurrence') and old['term'] == rule['term']:
                if old.get('match_usage'):
                    rule.update(match_usage=old['match_usage'], engine='Edge')
                return
        usage = self.current_usage(rule['term'])
        if not usage:
            raise ValueError('这处用法还不能确定，请选「仅此处」或框选更完整的词组。')
        rule.update(match_usage=usage, engine='Edge')
        if self.current_items:
            item = self.current_items[self.occurrence_position]
            manual, position = self.manual_usage(rule['term'], item, self.target_offset())
            if manual == usage:
                rule['confirmed_positions'] = [position]

    def draft_rule(self):
        rule = {key: value.get().strip() for key, value in self.fields.items()}
        if self.is_guide_value(rule['replacement']):
            if self.store.engine != 'Edge':
                raise ValueError('分词和推荐读法仅适用于 Edge。')
            if self.using_split():
                if rule['replacement'] not in split_readings(rule['term']):
                    raise ValueError('请重新选择分词位置，或删去「｜」后输入替代文字。')
                if self.scope.get() != self.here_label and (error := self.scope_error(rule['term'])):
                    raise ValueError(error)
                rule.update(edge_split=True, engine='Edge')
            elif rule['replacement'] != self.guide_text():
                raise ValueError('请为当前原句重新选择适用的推荐读法。')
            elif GUIDE_READINGS.get(rule['term']) == rule['replacement']:
                rule.update(edge_guide=True, engine='Edge')
        identity = self.editing_rule_id()
        rule.update(id=identity or 'draft', voice=VOICE_MAPPING.get(self.voice.get(), self.voice.get()),
                    book=book_key(self.directory) if self.scope.get() != '所有书籍' else '',
                    enabled=self.enabled.get(), reading='' if rule.get('edge_guide') or rule.get('edge_split') else display_pinyin(rule['replacement']),
                    validation=f'手动保存，{date.today().isoformat()}；不代表发音已验证')
        old = next((item for item in self.rules if item['id'] == identity), None)
        if old and old.get('origin'):
            rule['origin'] = deepcopy(old['origin'])
        if self.current_items:
            item = self.current_items[self.occurrence_position]
            rule['sample'] = item['context']
            if 'source_hash' in item:
                rule.setdefault('origin', origin_for(item, self.directory, self.target_offset()))
        if self.scope.get() == self.here_label:
            if not rule['enabled'] and old and old['term'] == rule['term'] and old.get('occurrence'):
                # 停用词条只编辑读法时保留原有绑定，不要求先启用或重新读取正文。
                rule['occurrence'] = dict(old['occurrence'])
                return rule
            item = self.current_items[self.occurrence_position] if self.current_items else None
            if not item:
                raise ValueError('“仅此处”需要先定位本书原句。')
            rule['occurrence'] = make_occurrence(self.directory, item['source'], self.target_offset(), rule['term'])
            if item.get('source_hash') and rule['occurrence']['raw_hash'] != item['source_hash']:
                raise ValueError('原文已变化，请重新查找这一处。')
        self.bind_usage(rule)
        return rule

    def replaced_rules(self, draft, rules):
        """试听和保存使用同一组冲突项，其他位置的局部例外原样保留。"""
        book = book_key(self.directory)
        positioned = self.current_items and (not self._library_rule_id or draft.get('edge_split')) and draft['enabled']
        shared = not draft.get('occurrence')
        if positioned:
            item = self.current_items[self.occurrence_position]
            start = self.target_offset()
            end = start + len(draft['term'])
        for old in rules:
            if old['id'] == draft['id'] or rule_key(old) == rule_key(draft):
                yield old
                continue
            if not positioned or old['book'] != book:
                continue
            pos = old.get('occurrence')
            if not pos:
                if (shared and not draft['book'] and old['term'] == draft['term']
                        and old.get('match_usage') == draft.get('match_usage')):
                    yield old
                continue
            if (pos['source'] != item['source'] or pos['raw_hash'] != item['source_hash']
                    or (old.get('use_original') and not old['enabled'])):
                continue
            left = pos['raw_offset']
            right = left + len(old['term'])
            if (shared and draft.get('confirmed_positions') and left <= start and end <= right
                    and old['term'] != draft['term']):
                # 明确把短词加入共享时，先在草稿中移开本处长词例外。保存前须确认冲突。
                yield old
            elif crosses_selection(start, end, left, right):
                yield old
            elif (shared and start <= left and right <= end
                  and not (old.get('use_original') and draft.get('use_original'))):
                yield old

    def reading_plan(self, rule, stored):
        replaced = list(self.replaced_rules(rule, stored))
        if rule.get('match_usage'):
            # 修改同一用法的读法、扩大范围或再确认一处时，先前加入的位置继续跟随。
            positions = list(rule.get('confirmed_positions', ()))
            for old in replaced:
                if old['term'] == rule['term'] and old.get('match_usage') == rule['match_usage']:
                    for pos in old.get('confirmed_positions', ()):
                        if pos not in positions and (not rule['book'] or rule['book'] == pos['book']):
                            positions.append(pos)
            if positions:
                rule['confirmed_positions'] = positions
        if (rule.get('edge_split') or rule.get('confirmed_positions')) and rule.get('match_usage') and not rule['book']:
            # 保留旧整词记录，不让这次选中的语境连带改变其他用法。
            book = book_key(self.directory)
            fallbacks = set()
            for old in stored:
                if rule_key(old) == rule_key(rule):
                    fallbacks.update(old.get('split_fallback_ids', ()))
                if (book and old['book'] == book and old['term'] == rule['term'] and old['enabled']
                        and not old.get('occurrence') and not old.get('match_usage')):
                    fallbacks.add(old['id'])
            if fallbacks:
                rule['split_fallback_ids'] = sorted(fallbacks)
        removed = {old['id'] for old in replaced}
        remaining = [old for old in stored if old['id'] not in removed]
        return replaced, resolve_rules(remaining + [rule], '', self.directory)

    def restore_saved_choice(self):
        if hasattr(self, 'keywords'):
            self.keywords.pending = None
        self._loading = True
        try:
            if self.current_items and not self._library_rule_id:
                previous = (self._selected_target or {}).get('previous')
                if previous:
                    self.current_items[self.occurrence_position] = previous
                    if self._source_panel:
                        self._source_panel.replace_keyword(previous)
                self.set_finding_rule(self.current_items[self.occurrence_position])
                self._baseline = self.form_state()
            elif self._library_rule_id:
                self.load_rule(next(old for old in self.rules if old['id'] == self._library_rule_id))
            else:
                self.reset_form()
        finally:
            self._loading = False
        self.schedule_matches()
        self.update_state()
        self.schedule_sentence_preview()
        if hasattr(self, 'keywords'):
            self.refresh_reading_results()
        self.status.set('已取消修改，原有读法不变。')

    def save_reading(self, rule, stored):
        replaced, applicable = self.reading_plan(rule, stored)
        if rule['enabled'] and self.current_items and (not self._library_rule_id or rule.get('edge_split')):
            item = self.current_items[self.occurrence_position]
            raw = validate_finding(self.directory, item)
            validate_reading_target(raw, item['source'], self.target_offset(), rule, applicable)
        target = next((old for old in replaced if rule_key(old) == rule_key(rule)), None)
        conflicts = [old for old in replaced if (old['id'] != rule['id'] or
                     (self.current_items and not old.get('occurrence') and not self._library_rule_id and not rule.get('occurrence'))) and
                     (old['term'] != rule['term'] or old['replacement'] != rule['replacement']
                      or old.get('match_usage') != rule.get('match_usage')
                      or old['enabled'] != rule['enabled'])]
        if conflicts:
            def describe(entry):
                value = '原音' if entry.get('use_original') else display_reading(entry['replacement'])
                if entry.get('edge_split'):
                    value = entry['replacement'].replace(MARK, '｜')
                state = '' if entry['enabled'] else '（已停用）'
                return f"{self.rule_scope(entry)} · {entry['term']} → {value}{state}"
            previous = '\n'.join(map(describe, conflicts))
            message = f"将用以下读法\n{describe(rule)}\n\n替换已有记录\n{previous}"
            if not ask_replace_reading(self.window, message):
                self.restore_saved_choice()
                return False
        if target:
            # 同一条已保存的自定义读法改用分词或推荐时，保留可选的原输入。
            # 未提交的临时输入从不随推荐写入词库。
            if rule.get('edge_guide') or rule.get('edge_split'):
                alternative = target.get('alternative', '')
                if not any(target.get(k) for k in ('use_original', 'edge_guide', 'edge_split')):
                    alternative = target['replacement']
                if alternative and MARK not in alternative:
                    rule['alternative'] = alternative
            rule['id'] = target['id']
            if target.get('origin') and target not in conflicts:
                rule['origin'] = target['origin']
        if (target and target not in conflicts and getattr(self, '_pending_usage', None) and rule.get('confirmed_positions')
                and all(target.get(k) == rule.get(k) for k in ('edge_guide', 'edge_split', 'use_original'))):
            # 只增加核准位置时，沿用原记录的出处、例句和备用读法。
            rule = dict(target, **{k: rule[k] for k in ('confirmed_positions', 'split_fallback_ids') if k in rule})
        else:
            self.record_review_source(rule)
        self.current_id = self.store.upsert(rule, superseded=[old['id'] for old in replaced])
        if getattr(self, '_selected_target', None):
            self._selected_target.pop('previous', None)
        if getattr(self, '_library_rule_id', None):
            self._library_rule_id = self.current_id
        return True

    def preview_rules(self, *, verify_target=False):
        rules = list(self.rules)
        if self.fields['term'].get().strip() and self.fields['replacement'].get().strip():
            draft = self.draft_rule()
            if hasattr(self, 'version'):
                draft['enabled'] = True  # 两版试听独立于最终选择，可比较尚未采用的读法。
            applicable = self.reading_plan(draft, rules)[1]
            if verify_target and self.current_items:
                # 不能因为句中另一处纠音有效，就把未命中当前选词的声音当作试听结果。
                item = self.current_items[self.occurrence_position]
                raw = validate_finding(self.directory, item)
                validate_reading_target(raw, item['source'], self.target_offset(), draft, applicable)
            return applicable
        return resolve_rules(rules, '', self.directory)

    def compose_sentence(self):
        rules = self.preview_rules()
        item = self.preview_finding() if self.current_items else None
        return sentence_preview(self.fields['sample'].get(), rules, self.directory, item)

    def schedule_sentence_preview(self):
        if self._sentence_job is not None:
            self.window.after_cancel(self._sentence_job)
        self._sentence_job = self.window.after(250, self.show_sentence_effects)

    def show_sentence_effects(self):
        self._sentence_job = None
        try:
            _, _, effects = self.compose_sentence()
            words = list(dict.fromkeys(f"{rule['term']}→{rule['replacement']}" for rule in effects))
            pending = '（含未保存修改）' if self.dirty() else ''
            self.sentence_effect_text.set(f'本句 {len(effects)} 处纠音{pending}：' + '；'.join(words) if effects else '本句暂无纠音；可继续选中文字添加。')
        except (OSError, UnicodeError, ValueError) as error:
            self.sentence_effect_text.set(str(error))

    def request_library_locations(self, rule, prefer=None):
        self._location_revision += 1
        revision, identity = self._location_revision, rule['id']
        self._preferred_location = prefer
        directory, rules = self.directory, list(self.rules)
        # Tk 可能在下一轮才派发旧行的选中事件。先清除旧选择，避免定位期间
        # 把词库编辑误当成重新点击了正文，进而套用另一条读法。
        self.manual_panel.clear_selection()
        self.current_items = []
        self.update_occurrence_controls()
        self.rebuild_btn.configure(state='disabled')
        if not directory or not Path(directory).is_dir():
            self.source_text.set('主界面选择 TXT 目录后，可查看本书匹配位置。')
            return
        self.source_text.set('正在查找已保存词条在本书的位置…')
        self.match_text.set('正在查找当前书的词组匹配…')
        def worker():
            try:
                items, error = find_rule_locations(directory, rules, identity, include_disabled=True), None
            except (OSError, UnicodeError, ValueError) as exc:
                items, error = [], str(exc)
            self._events.put(('locations', (revision, identity, items, error)))
        threading.Thread(target=worker, daemon=True).start()

    def open_chapter_rebuild(self):
        if self.busy or self.dirty() or not self._library_rule_id or not self.enabled.get():
            self.status.set('请先停止试听、保存修改并启用词条，再查看重做章节。')
            return
        if getattr(self.app, 'is_generating', False):
            self.status.set('已有转换正在进行，请等待完成或停止后重做。')
            return
        if book_key(self.app.txt_dir.get()) != book_key(self.directory):
            self.status.set('主界面已切换书籍，请重新打开当前书的纠音词库。')
            return
        from chapter_rebuild import build_rebuild_plan, RebuildChaptersDialog, UnsupportedAudioLayout
        self.explain_organized_audio()
        try:
            rules = resolve_rules(self.store.load(), '', self.directory)
            locations = find_rule_locations(self.directory, rules, self._library_rule_id)
            settings = (self.app.voice_var.get(), self.app.speed_var.get(), self.app.pitch_var.get(), self.app.volume_var.get())
            plan = build_rebuild_plan(self.directory, self.app.get_audio_output_dir(), locations, rules, settings,
                                      qwen_options=self.app.current_qwen_options())
            dialog = RebuildChaptersDialog(self.window, plan, self.app)
            if dialog.location_result:
                self.locate_audio_change(dialog.location_result)
            elif dialog.result and self.app.start_generation(rebuild_plan=dialog.result):
                self.close()
        except UnsupportedAudioLayout as error:
            messagebox.showinfo('暂不支持更新此音频', str(error) + '\n纠音已保存，已有 MP3 未改变。', parent=self.window)
            self.status.set(str(error))
        except (OSError, UnicodeError, ValueError) as error:
            self.status.set('无法准备章节重做：' + str(error))

    def stop_preview(self):
        self._cancel.set()
        self.status.set('正在停止试听…')

    def preview_mode_changed(self):
        self.status.set('将按整章转换的分段试听目标词所在片段。' if self.production_preview.get()
                        else '将试听上方显示的例句。')
        self.update_state()

    def preview(self, candidate):
        if self.busy:
            if candidate == self.active_preview:
                self.stop_preview()
            return
        if self._keyword_input and not self.commit_keyword():
            return
        signature = self.signature()
        term, replacement, sample, voice = signature[:4]
        signature = signature if candidate else signature[2:]
        try:
            qwen_options = self.app.current_qwen_options()
            if candidate and self.is_guide_value(replacement) and qwen_options is not None:
                raise ValueError('朗读引擎已切换，请重新打开读音纠正。')
            production = qwen_options is not None and self.current_items and self.production_preview.get()
            rules = self.preview_rules(verify_target=True) if candidate else []
            if production:
                item = self.current_items[self.occurrence_position]
                finding = dict(item, term=term, offset=self.target_offset())
                text = qwen_production_preview(self.directory, finding, rules, require_correction=candidate)
            else:
                error = preview_input_error(term, replacement, sample, False)
                if error:
                    self.status.set(error)
                    return
                item = self.preview_finding() if self.current_items else None
                original, corrected, effects = sentence_preview(self.fields['sample'].get(), rules, self.directory, item)
                if candidate and not effects:
                    self.status.set('本句暂无可试听的纠音，请先填写替代文字或添加词条。')
                    return
                text = corrected if candidate else original
        except (OSError, UnicodeError, ValueError) as error:
            self.status.set('无法试听：' + str(error))
            return
        settings = (VOICE_MAPPING.get(voice, voice), self.app.speed_var.get(), self.app.pitch_var.get(), self.app.volume_var.get())
        self.busy = True
        self.active_preview = candidate
        self._cancel.clear()
        self.original_btn.configure(text='停止原文' if not candidate else '试听原文', state='normal' if not candidate else 'disabled')
        self.candidate_btn.configure(text='停止纠音' if candidate else '试听纠音', state='normal' if candidate else 'disabled')
        version = '纠音版' if candidate else '原文版'
        if qwen_options is not None and self.app.is_generating:
            self.status.set(f'正在准备{version}试听，需等当前朗读片段完成。')
        else:
            self.status.set(f'正在生成{version}试听片段…' if production else f'正在生成{version}…')
        self.update_state()

        def worker():
            error = None
            try:
                with tempfile.TemporaryDirectory(prefix='reading-preview-') as folder:
                    path = Path(folder) / 'preview.mp3'
                    if qwen_options is not None:
                        self.app.synthesize_selected(text, *settings, str(path), total_timeout=35,
                                                     cancel_event=self._cancel, qwen_options=qwen_options)
                    else:
                        self.app.edge.text_to_speech(text, *settings, str(path), total_timeout=35, cancel_event=self._cancel)
                    if self._cancel.is_set():
                        raise TTSRequestStopped('试听已停止')
                    if platform.system() != 'Darwin':
                        raise RuntimeError('当前对照试听播放支持 macOS')
                    self._events.put(('status', '正在播放纠音版…' if candidate else '正在播放原文版…'))
                    process = subprocess.Popen(['afplay', str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    try:
                        while process.poll() is None:
                            if self._cancel.wait(0.05):
                                raise TTSRequestStopped('试听已停止')
                        if process.returncode:
                            raise RuntimeError('音频播放失败')
                    finally:
                        if process.poll() is None:
                            process.terminate()
                            process.wait()
            except Exception as exc:
                error = f'{type(exc).__name__}: {str(exc).split("url=")[0]}'
            self._events.put(('preview_done', (signature, candidate, error)))
        threading.Thread(target=worker, daemon=True).start()

    def poll_events(self):
        try:
            while True:
                kind, payload = self._events.get_nowait()
                if kind == 'status':
                    self.status.set(payload)
                elif kind == 'matches':
                    revision, term, hits, eligible, uncertain, info = payload
                    if revision == self._count_revision and term == self.fields['term'].get().strip():
                        self._counted_term = term if hits else None
                        self._uncertain_matches = uncertain
                        count = f'{eligible}/{hits}' if eligible is not None and eligible != hits else str(hits)
                        self.count_link.configure(text=f'（{count} 处）' if hits is not None else '')
                        self.layout_version_content()
                        if (not self._library_rule_id or self.using_split()) and self.scope.get() != self.here_label:
                            self.match_text.set(info)
                        if hits is None:
                            self.status.set(info)
                elif kind == 'locations':
                    revision, identity, items, error = payload
                    if revision != self._location_revision or identity != self._library_rule_id:
                        continue
                    self.current_items = items
                    self.manual_panel.show_results(items)
                    self.manual_panel.status.set(f'记录适用位置：{len(items)} 处')
                    self.occurrence_position = next((index for index, item in enumerate(items)
                                                    if self._preferred_location == (item['source'], item['offset'])), 0)
                    if error:
                        self.source_text.set('查找位置失败：' + error)
                        self.match_text.set('匹配位置未能读取，请重新选择词条重试。')
                    elif items:
                        if not self.dirty():
                            item = items[self.occurrence_position]
                            actual = location_states([item], self.rules, self.directory, self.confirmed)[item['review_id']]
                            current = next((rule for rule in self.rules if rule['id'] == identity), {})
                            self._loading = True
                            self.version.set('original' if current.get('use_original') else 'corrected')
                            if current.get('use_original') and actual == '已设纠音':
                                active = next((rule for _, _, rule in matches_at(item, resolve_rules(self.rules, '', self.directory))
                                               if rule['enabled'] and not rule.get('use_original')), None)
                                if active:
                                    self.load_guide_choice(active)
                                    self.fields['replacement'].set(active['replacement'])
                            self._loading = False
                            self._baseline = self.form_state()
                        self.render_occurrence()
                        count = f'本书匹配 {len({item["source"] for item in items})} 章、{len(items)} 处。'
                        self.match_text.set(count + ('可查看对应章节并选择重做。' if self.enabled.get() else '词条已停用，仅供查看，不参与转换。'))
                    else:
                        current = next((rule for rule in self.rules if rule['id'] == identity), {})
                        self.source_text.set('这条局部纠音的位置已变化或被其他词条覆盖，请重新定位或删除旧词条。' if current.get('occurrence') else '本书没有此词条的有效匹配；可能被本书或更长词条覆盖。')
                        self.match_text.set('本书匹配 0 处。')
                    self.update_state()
                elif kind == 'audio_updates':
                    pending, error = payload
                    self._update_jobs = max(0, self._update_jobs - 1)
                    if not error:
                        self.pending_chapters = pending
                    self.updates_error = error or ''
                    self.update_audio_summary()
                    if not self._update_jobs and self._after_updates:
                        resume, self._after_updates = self._after_updates, None
                        if error:
                            self.status.set('汇总音频清单失败：' + error)
                        elif not self.dirty() and not self._keyword_input:
                            self.window.after_idle(resume)
                elif kind == 'preview_done':
                    signature, candidate, error = payload
                    self.busy = False
                    self.active_preview = None
                    self.original_btn.configure(text='试听原文', state='normal')
                    self.candidate_btn.configure(text='试听纠音', state='normal')
                    if self._cancel.is_set():
                        self.status.set('试听已停止。')
                    elif error:
                        self.status.set('试听失败：' + error)
                    elif (self.signature() if candidate else self.signature()[2:]) == signature:
                        self.heard.add(candidate)
                        self.status.set('播放完成。')
                    else:
                        self.status.set('输入已变化，请重新试听。')
                    self.update_state()
        except queue.Empty:
            pass
        if self._converting != getattr(self.app, 'is_generating', False):
            self.has_existing_audio = has_chapter_audio(self.output_directory)
            self.update_audio_summary()
        if self.update_store and not self._update_jobs:
            try:
                stamp = self.update_store.path.stat().st_mtime_ns if self.update_store.path.exists() else None
                if stamp != self._update_stamp:
                    self._update_stamp = stamp
                    self.pending_chapters = self.update_store.pending(self.directory, self.output_directory)
                    self.updates_error = ''
                    self.update_audio_summary()
            except (OSError, ValueError) as error:
                self.updates_error = str(error)
                self.update_audio_summary()
        self._poll_job = self.window.after(100, self.poll_events)

    def preview_matches(self):
        self._count_job = None
        self._count_revision += 1
        term = self.fields['term'].get().strip()
        if not term or len(term) > 80 or not self.directory or not Path(self.directory).is_dir():
            self.match_text.set('请填写原词，并在主窗口选择有效的 TXT 目录。')
            return
        if self.scope.get() == self.here_label:
            try:
                self.target_offset()
                item = self.current_items[self.occurrence_position]
                self.match_text.set(f"仅修改 {item['source']} 第 {item['line']} 行选中的这一处。")
            except ValueError as error:
                self.match_text.set(str(error))
        if not hasattr(self, '_count_executor'):
            return
        revision = self._count_revision
        plan = {}
        match_label = ''
        if self.scope.get() != self.here_label and self.current_items and (not self._library_rule_id or self.using_split()):
            try:
                if self.version.get() == 'original':
                    rule = dict(id=self.editing_rule_id() or 'draft', term=term, replacement=term,
                                use_original=True, enabled=True,
                                book='' if self.scope.get() == '所有书籍' else book_key(self.directory))
                    self.bind_usage(rule)
                else:
                    rule = self.draft_rule()
                    if rule.get('edge_split'):
                        match_label = ('按相同文字匹配' if self.current_usage(term, split=True) == 'literal'
                                       else '按相同用法匹配')
                plan = dict(rules=self.reading_plan(rule, self.rules)[1], target=rule['id'])
            except (OSError, ValueError):
                pass  # 草稿不完整时仍可查找字面位置。
        def worker():
            uncertain = set()
            applied = None
            try:
                files, hits, *eligible = count_rule_matches(self.directory, term, uncertain=uncertain, **plan)
                if eligible:
                    applied = eligible[0]
                    parts = [match_label] if match_label else []
                    parts.append(f'本书可应用 {applied} 处')
                    if uncertain:
                        parts.append(f'{len(uncertain)} 处用法待确认')
                    other = hits - applied - len(uncertain)
                    if other > 0:
                        parts.append(f'{other} 处保留现有读法')
                    result = '，'.join(parts) + '。'
                else:
                    result = f'共涉及 {files} 章，单独设置的例外优先。'
            except (OSError, UnicodeError) as error:
                hits, result = None, '范围检查失败：' + str(error)
            self._events.put(('matches', (revision, term, hits, applied, frozenset(uncertain), result)))
        if self._count_future:
            self._count_future.cancel()
        self._count_future = self._count_executor.submit(worker)

    def show_book_matches(self, _event=None):
        term = self.fields['term'].get().strip()
        if term and term == self._counted_term and not self._keyword_input:
            self.manual_panel.find_all(term, uncertain=self._uncertain_matches)
        return 'break'

    def save(self, advance=False, preserve_location=False):
        if self.busy:
            self.stop_preview()
        if self.scope.get() != '所有书籍' and not self.directory:
            self.status.set('请先在主窗口选择 TXT 目录。')
            return False
        try:
            error = correction_input_error(self.fields['term'].get().strip(), self.fields['replacement'].get().strip())
            if error:
                raise ValueError(error)
            rule = self.draft_rule()
            if rule['enabled'] and not rule.get('occurrence') and not rule.get('match_usage') and shared_phrase_error(rule['term']):
                raise ValueError(shared_phrase_error(rule['term']))
            rule['id'] = self.editing_rule_id() or ''
            stored = self.store.load()
            if not self.save_reading(rule, stored):
                return False
            if getattr(self, 'update_store', None):
                self.track_rule_change(stored)
            if self.current_items and not preserve_location:
                self._library_rule_id = self.current_id
                self.current_group = None
                self.clear_check_selection()
            self.validated_signature = self.signature()
            self._baseline = self.form_state()
            self.refresh()
            self.update_state()
            self.schedule_sentence_preview()
            self.status.set('' if rule['enabled'] else '此词条已停用。')
            return True
        except (OSError, UnicodeError, ValueError) as error:
            self.status.set('无法保存：' + str(error))
            return False

    def record_review_source(self, rule):
        if self.current_items and rule['enabled']:
            item = self.current_items[self.occurrence_position]
            rule['review_engine'] = review_settings(getattr(self, 'app', None))[0]
            rule['sample_offset'] = item['context_offset'] + self.target_offset() - item['offset']

    def confirm_choice(self):
        if self.version.get() == 'corrected' and self._library_rule_id and not self.enabled.get():
            return self.save()
        item = self.current_items[self.occurrence_position] if self.current_items else None
        try:
            if item:
                validate_finding(self.directory, item)
                self.preview_finding()
            if self.version.get() == 'corrected':
                if not self._library_rule_id:
                    self.enabled.set(True)
                if not self.save(preserve_location=bool(item)):
                    return False
            else:
                if not item and not self._library_rule_id:
                    raise ValueError('请先选择一处原文。')
                before = self.store.load()
                if item:
                    term, offset = self.fields['term'].get().strip(), self.target_offset()
                    rule = original_choice_rule(self.directory, item, before, term, offset, self.voice.get(),
                                                reselect=not self._library_rule_id)
                    rule['origin'] = origin_for(item, self.directory, offset)
                else:
                    old = next(rule for rule in before if rule['id'] == self._library_rule_id)
                    rule = dict(old, replacement=old['term'], use_original=True)
                    rule.pop('edge_guide', None)
                    rule.pop('edge_split', None)
                    rule.pop('split_fallback_ids', None)
                identity = self.editing_rule_id()
                previous = next((old for old in before if old['id'] == identity), None)
                if previous and previous.get('origin'):
                    rule['origin'] = previous['origin']
                if self._library_rule_id:
                    rule['enabled'] = self.enabled.get()
                if self.scope.get() != self.here_label:
                    error = self.scope_error(rule['term'])
                    if error:
                        raise ValueError(error)
                    rule.pop('occurrence', None)
                    rule['book'] = '' if self.scope.get() == '所有书籍' else book_key(self.directory)
                    self.bind_usage(rule)
                rule['id'] = identity or ''
                if not self.save_reading(rule, before):
                    return False
                self._loading = True
                self.reset_reading_method()
                self.fields['replacement'].set(self.alternative_text(rule))
                self._loading = False
                self._baseline = self.form_state()
                self.track_rule_change(before)
                self.refresh()
            self._pending_usage = None
            self._explicit_choice = self._needs_approval = False
            self._baseline = self.form_state()
            if item and self._source_panel:
                self._source_panel.reflect(item)
            self.update_state()
            self.status.set('已自动保存')
            if item and self._source_panel and not self._library_rule_id:
                target = dict(item, term=self.fields['term'].get().strip(), offset=self.target_offset())
                target['context_offset'] += target['offset'] - item['offset']
                _, (_, approval), effective = next(iter_location_details(
                    [target], self.rules, self.directory, self.confirmed))
                if not effective or effective['id'] != self.current_id:
                    self.status.set('记录已保存，当前位置有其他规则优先。请检查纠音记录。')
                elif approval == '已核准':
                    self.status.set('已核准，保留原音。' if self.version.get() == 'original' else '已自动保存，已核准。')
            return True
        except (OSError, ValueError) as error:
            self._loading = False
            self.status.set('未保存：' + str(error))
            return False

    def remember_phrase(self):
        if hasattr(self, 'version') and self.version.get() == 'original':
            self.status.set('请选择纠音读法后再记住搭配。')
            return
        if self.busy or self.dirty() or not self.current_items or not self.current_id:
            self.status.set('请先保存这处纠音，再选择要记住的完整搭配。')
            return
        item = self.current_items[self.occurrence_position]
        try:
            target = self.target_offset()
            phrase = self.fields['term'].get().strip()
            offset = target
            try:
                selection = self.sample_text.get('sel.first', 'sel.last')
                selected = selection.strip()
                start = len(self.sample_text.get('1.0', 'sel.first')) + len(selection)-len(selection.lstrip())
                original_start = source_span(item['context'], self.fields['sample'].get(), start, len(selected),
                    item['context_offset'], len(item['term']))
                absolute = item['offset']-item['context_offset']+original_start
                if absolute <= target and absolute+len(selected) >= target+len(phrase):
                    phrase, offset = selected, absolute
            except tk.TclError:
                pass
            if len(phrase) < 2 or len(phrase) > 80 or '\n' in phrase:
                self.status.set('先在原句中选中完整搭配（例如“投降”），再点“复用这个搭配”。单字仍只用于当前位置。')
                return
            if shared_phrase_error(phrase):
                self.status.set(shared_phrase_error(phrase))
                return
            local = target-offset
            term = self.fields['term'].get().strip()
            replacement = phrase[:local] + self.fields['replacement'].get().strip() + phrase[local+len(term):]
            existing = next((rule for rule in self.rules if not rule.get('occurrence') and rule['book'] == book_key(self.directory) and rule['term'] == phrase), None)
            if existing:
                self.status.set('本书已有这个搭配词条，可在“我的词库”编辑；当前这处纠音仍独立保留，不重复创建。')
                return
            self._loading = True
            self.current_items = [dict(item, term=phrase, offset=offset, context_offset=item['context_offset']+offset-item['offset'])]
            self.occurrence_position = 0
            self._selected_target = dict(source=item['source'], offset=offset, term=phrase)
            self.fields['term'].set(phrase)
            self.fields['replacement'].set(replacement)
            self.scope.set(self.book_label)
            self._loading = False
            self.update_occurrence_controls()
            self.update_state()
            self.schedule_sentence_preview()
            self.status.set('已准备记住这个搭配，默认用于本书相同词组。试听并保存后生效；放弃修改会保留原来的局部纠音。')
        except (OSError, ValueError) as error:
            self._loading = False
            self.status.set('无法准备搭配词条：' + str(error))

    def clear_check_selection(self):
        self.check_panel.chosen = None
        selected = self.check_panel.listing.selection()
        if selected:
            self.check_panel.listing.selection_remove(*selected)

    def clear_library_selection(self):
        selected = self.tree.selection()
        if selected:
            self.tree.selection_remove(*selected)

    def scan_book(self):
        if not self.discard_or_save():
            return
        if self._auto_job is not None:
            self.window.after_cancel(self._auto_job)
            self._auto_job = None
        if not self.directory or not Path(self.directory).is_dir():
            self.status.set('请先在主窗口选择有效的 TXT 目录。')
            return
        self.notebook.select(self.check_tab)
        self.check_panel.scan()

    def load_manual_locations(self, items, position=0, panel=None):
        if not items or not self.discard_or_save():
            return False
        self._return_location = None
        self._loading = True
        self._source_panel = panel
        self._library_rule_id = None
        self._location_revision += 1
        self.clear_library_selection()
        self.clear_check_selection()
        self.current_items = list(items)
        self.current_group = items[position]['term'] if panel is self.check_panel else None
        self.occurrence_position = position
        self.set_finding_rule(items[position])
        self.render_occurrence()
        self._loading = False
        self._last_audio_signature = self.signature()
        self._baseline = self.form_state()
        self.update_state()
        self.schedule_matches()
        self.status.set('')
        return True

    def load_findings(self, items):
        if not items:
            return False
        key = items[0]['term']
        if key == self.current_group:
            clean = not self.dirty()
            current = self.current_items[self.occurrence_position]['review_id'] if self.current_items else None
            if not clean and self.scope.get() == self.here_label and not any(item['review_id'] == current for item in items):
                if not self.discard_or_save():
                    return False
                # 保存会异步刷新词库位置；这里继续执行用户的切换，旧结果不能再覆盖编辑区。
                self._library_rule_id = None
                self._location_revision += 1
                self.clear_library_selection()
                self.current_group = key
                clean = True
            self.current_items = items
            self.occurrence_position = next((pos for pos, item in enumerate(items) if item['review_id'] == current), min(self.occurrence_position, len(items) - 1))
            if clean:
                self._loading = True
                self.set_finding_rule(items[self.occurrence_position])
            self.render_occurrence()
            if clean:
                self._loading = False
                self._baseline = self.form_state()
                self.update_state()
            return True
        if not self.discard_or_save():
            return False
        self._library_rule_id = None
        self._location_revision += 1
        self.clear_library_selection()
        self._loading = True
        self.current_items = items
        self.current_group = key
        self.occurrence_position = 0
        rule = self.set_finding_rule(items[0])
        self.render_occurrence()
        self._loading = False
        self._last_audio_signature = self.signature()
        self._baseline = self.form_state()
        self.update_state()
        self.schedule_matches()
        self.status.set('已有规则已带入，可逐处试听核对。' if rule else '可先听原文，再填写替代文字；不会自动认定读错。')
        return True

    def set_finding_rule(self, finding):
        self._selected_target = None
        self.reset_reading_method()
        self._needs_approval = self._explicit_choice = False
        applicable = resolve_rules(self.rules, '', self.directory)
        start = finding['context_offset']
        matches = rule_matches(finding['context'], applicable, finding['source'], finding.get('source_hash'),
            finding['offset']-start, coordinates='raw')
        rule = covering_record(finding, applicable)
        pair = None
        if finding.get('selected_keyword') and rule and rule['term'] != finding['term']:
            # 同读法时显示短词本身的替代文字，避免留空或把长词的尾字重复读出。
            pair, _ = merge_candidate(finding, self.rules, self.directory)
            rule = pair[1] if pair else None
        self.current_id = rule['id'] if rule else None
        self.load_guide_choice(rule)
        self.fields['term'].set(rule['term'] if rule else finding['term'])
        self.fields['replacement'].set(self.alternative_text(rule) if rule and rule.get('use_original') else rule['replacement'] if rule else '')
        if not rule:
            # 较长搜索词内部已有纠音时，带入完整目标的有效读法，不改写较短旧记录。
            inside = [(a, b, r) for a, b, r in matches if r['enabled'] and not r.get('use_original')
                      and start <= a and b <= start + len(finding['term'])]
            if inside:
                text, cursor = '', start
                for a, b, r in inside:
                    text += finding['context'][cursor:a] + r['replacement']
                    cursor = b
                self.fields['replacement'].set(text + finding['context'][cursor:start+len(finding['term'])])
        self.fields['reading'].set(rule['reading'] if rule else '')
        scope = self.rule_scope(rule)
        if hasattr(self, 'version') and not self._library_rule_id:
            _, decision, _ = next(iter_location_details([finding], self.rules, self.directory, self.confirmed))
            self._needs_approval = decision[1] == '未审核'
            if decision[1] == '遵循记录' or pair:
                scope = self.here_label
        self.scope.set(scope)
        self.enabled.set(rule['enabled'] if rule else True)
        if hasattr(self, 'version'):
            state = location_states([finding], self.rules, self.directory, self.confirmed)[finding['review_id']]
            self.version.set('corrected' if state == '已设纠音' else 'original')
        return rule

    def use_selected_phrase(self, *, mode='corrected', scope=None, keyword_only=False):
        try:
            selection = self.sample_text.get('sel.first', 'sel.last')
            phrase = selection.strip()
            selection_start = len(self.sample_text.get('1.0', 'sel.first')) + len(selection)-len(selection.lstrip())
        except tk.TclError:
            self.status.set('先在原句中选中要纠正的字或词组。')
            return
        if not phrase or len(phrase) > 80 or '\n' in phrase:
            self.status.set('请选择 1～80 字、同一行内的字或词组。')
            return
        if self.busy:
            self.stop_preview()
        if not self.current_items:
            self.status.set('请从本书检查或词库打开正文位置，再选择要纠正的文字。')
            return
        item = self.current_items[self.occurrence_position]
        try:
            selection_start = source_span(item['context'], self.fields['sample'].get(), selection_start, len(phrase),
                item['context_offset'], len(item['term']))
        except ValueError as error:
            self.status.set(str(error))
            return
        if keyword_only:
            return self.select_keyword(phrase, selection_start)
        offset = item['offset'] - item['context_offset'] + selection_start
        if self.fields['replacement'].get().strip() and self.dirty() and not self.discard_or_save():
            return
        try:
            position = make_occurrence(self.directory, item['source'], offset, phrase)
        except (OSError, UnicodeError, ValueError) as error:
            self.status.set(str(error))
            return
        applicable = resolve_rules(self.rules, '', self.directory)
        key = rule_key(dict(term=phrase, book=book_key(self.directory), occurrence=position))
        existing = next((rule for rule in applicable if rule_key(rule) == key), None)
        existing = existing or next((rule for rule in applicable if rule['term'] == phrase and not rule.get('occurrence')), None)
        self._loading = True
        self.reset_reading_method()
        positioned = bool(getattr(self, '_source_panel', None))
        self.current_items[self.occurrence_position] = dict(item, term=phrase, offset=offset, context_offset=selection_start)
        if not positioned:
            self.current_group = None
            self.clear_check_selection()
        self.current_id = existing['id'] if existing else None
        self._library_rule_id = existing['id'] if existing and not positioned else None
        self.load_guide_choice(existing)
        self._location_revision += 1
        self._selected_target = dict(source=item['source'], offset=offset, term=phrase,
                                     previous=(self._selected_target or {}).get('previous', item))
        self.fields['term'].set(phrase)
        self.fields['replacement'].set(self.alternative_text(existing) if existing and existing.get('use_original') else existing['replacement'] if existing else '')
        self.fields['reading'].set(existing['reading'] if existing else '')
        old_scope = self.rule_scope(existing)
        # 新选区直接保留原音时先限于本处。若用户明确点击范围，改用其选择。
        requested = scope or (self.here_label if mode == 'original' else old_scope)
        if (mode == 'original' and existing and not existing.get('use_original')
                and not existing.get('occurrence') and requested != self.here_label):
            # 选区新带入的共享纠音需要先确认，不能由范围按钮静默覆盖。
            self.current_id = None
        self.scope.set(self.here_label if is_single_hanzi(phrase) else requested)
        self.enabled.set(existing['enabled'] if existing else True)
        if hasattr(self, 'version'):
            self.version.set(mode)
        self._loading = False
        if existing:
            self._baseline = self.form_state() if positioned else self.form_state()[:3] + (old_scope, self.enabled.get()) + ((self.version.get(),) if hasattr(self, 'version') else ())
        else:
            self._baseline = ()
        self.update_occurrence_controls()
        self.update_state()
        self.schedule_matches()
        self.schedule_sentence_preview()
        if positioned:
            self._source_panel.reflect(item)
        self.sample_text.tag_remove('sel', '1.0', 'end')
        self.status.set(f'已选中“{phrase}”')
        if mode == 'corrected':
            self.window.after_idle(self.reveal_replacement)
        return True

    def render_occurrence(self):
        self._selected_target = None
        if self.current_items:
            item = self.current_items[self.occurrence_position]
            term = self.fields['term'].get().strip()
            try:
                local = self.target_offset() - item['offset'] + item['context_offset']
                sample = audition_excerpt(item['context'], local, term)
            except ValueError:
                sample = item['context']
            self.fields['sample'].set(sample)
            self.sample_text.edit_reset()
            self.sample_text.yview_moveto(0)
            if self.sample_text.tag_ranges('term'):
                self.sample_text.see('term.first')
            self.editor_canvas.yview_moveto(0)
            self.source_text.set(f"{item['source']} · 第 {item['line']} 行")
        self.update_occurrence_controls()
        self.check_panel.show_current()
        if getattr(self, '_source_panel', None):
            self._source_panel.reflect(self.current_items[self.occurrence_position])
        self.schedule_sentence_preview()

    def update_occurrence_controls(self):
        total = len(self.current_items)
        self.sample_text.configure(state='normal')
        self.sample_label.set('正文原句（选中文字纠音）' if total else '试听例句（可编辑，最多 500 字）')
        samples = getattr(getattr(self, '_source_panel', None), 'sample_mode', False)
        counter = (f'抽查第 {self.occurrence_position + 1} 句，共 {total} 句' if samples else
                   f'第 {self.occurrence_position + 1} 处，共 {total} 处') if total else ''
        self.occurrence_counter.set(counter)
        self.previous_btn.configure(text='上一句' if samples else '上一处', state='normal' if total and self.occurrence_position > 0 else 'disabled')
        self.next_btn.configure(text='下一句' if samples else '下一处', state='normal' if total and self.occurrence_position < total - 1 else 'disabled')
        self.next_word_btn.pack_forget()

    def move_occurrence(self, direction):
        if getattr(self, '_keyword_input', False) and not self.commit_keyword():
            return
        target = self.occurrence_position + direction
        if 0 <= target < len(self.current_items):
            if self.busy:
                self.stop_preview()
            clean = not self.dirty()
            if not clean and (getattr(self, '_source_panel', None) or self.scope.get() == self.here_label):
                items, group = self.current_items, self.current_group
                if not self.discard_or_save():
                    return
                # 仅此处的草稿不能跟随“下一处”改绑；先处理旧位置，再加载新位置自己的规则。
                self._library_rule_id = None
                self._location_revision += 1
                self.clear_library_selection()
                self.current_items, self.current_group = items, group
                clean = True
            self._return_location = None
            self.occurrence_position = target
            if getattr(self, '_source_panel', None) is self.check_panel:
                self.current_group = self.current_items[target]['term']
            if clean and not self._library_rule_id:
                self._loading = True
                self.set_finding_rule(self.current_items[target])
            self.render_occurrence()
            if clean:
                self._loading = False
                self._baseline = self.form_state()
                self.update_state()
            self.schedule_matches()
            self.status.set('已切换原句，带入对应已保存规则。' if clean else '当前原句已切换，保留纠音草稿；保存只替换填写的完整词组。')

    def import_finding(self, item):
        return self.load_findings([item])
