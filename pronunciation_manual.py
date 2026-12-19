"""主动纠音入口：用户查找文字、定位原句，独立于自动多音词检查。"""
import queue
import threading
from pathlib import Path
import tkinter as tk
from tkinter import ttk
from pronunciation_check import literal_findings
from pronunciation_workflow import location_details


def find_book_text(directory, query, chapter='', cancel=None, limit=5000):
    if not query.strip() or len(query) > 80:
        raise ValueError('请输入 1～80 字的原文字词或短句。')
    if chapter and (Path(chapter).name != chapter or not chapter.lower().endswith('.txt')):
        raise ValueError('所选章节无效。')
    paths = [Path(directory)/chapter] if chapter else sorted(Path(directory).glob('*.txt'))
    items = []
    for path in paths:
        if cancel and cancel.is_set():
            return [], False
        if path.is_symlink():
            continue
        text = path.read_text(encoding='utf-8-sig')
        items.extend(literal_findings(text, query.strip(), path.name, limit=limit+1-len(items)))
        if len(items) > limit:
            return items[:limit], True
    return items, False


class ManualCorrectionPanel:
    def __init__(self, editor, parent):
        self.editor, self.parent = editor, parent
        self.results, self.events = [], queue.Queue()
        self.all_results = []
        self.revision, self.job, self.rebuilding = 0, None, False
        self.cancel = threading.Event()
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(2, weight=1)
        self.query = tk.StringVar()
        self.entry = ttk.Entry(parent, textvariable=self.query, width=18)
        self.entry.grid(row=0, column=0, sticky='ew', pady=(8, 0))
        self.query_hint = ttk.Label(self.entry, text='查找字词（留空查看读音候选）', foreground='#767676',
                                   background=ttk.Style(parent).lookup('TEntry', 'fieldbackground') or 'white')
        self.query_hint.bind('<Button-1>', lambda _event: self.entry.focus_set())
        self.entry.bind('<FocusIn>', lambda _event: self.query_hint.place_forget())
        self.entry.bind('<FocusOut>', self.update_query_hint)
        self.query.trace_add('write', self.update_query_hint)
        self.update_query_hint()
        self.entry.bind('<Return>', lambda _event: self.search())
        self.search_btn = ttk.Button(parent, text='查找', command=self.search)
        self.search_btn.grid(row=0, column=1, padx=(6, 0), pady=(8, 0))
        self.chapter = tk.StringVar(value='全部章节')
        chapters = ['全部章节'] + [path.name for path in sorted(Path(editor.directory).glob('*.txt'))] if editor.directory else ['全部章节']
        filters = ttk.Frame(parent)
        filters.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(8, 10))
        filters.columnconfigure(0, weight=1)
        self.chapter_combo = ttk.Combobox(filters, textvariable=self.chapter, values=chapters, state='readonly', width=16)
        self.chapter_combo.grid(row=0, column=0, sticky='ew')
        self.chapter_combo.bind('<<ComboboxSelected>>', lambda _event: self.search() if self.query.get().strip() else None)
        self.approval = tk.StringVar(value='核准：全部')
        self.approval_combo = ttk.Combobox(filters, textvariable=self.approval,
            values=['核准：全部', '未审核', '已核准', '遵循记录'], state='readonly', width=10)
        self.approval_combo.grid(row=0, column=1, padx=(6, 0))
        self.approval_combo.bind('<<ComboboxSelected>>', self.filter_results)
        self._applied_approval = self.approval.get()
        table = ttk.Frame(parent)
        table.grid(row=2, column=0, columnspan=2, sticky='nsew')
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        self.listing = ttk.Treeview(table, columns=('term', 'chapter', 'reading', 'status'), show='headings', selectmode='browse', height=10)
        for name, label, width in [('term', '词语', 80), ('chapter', '位置', 165), ('reading', '读音', 60), ('status', '核准', 85)]:
            self.listing.heading(name, text=label)
            self.listing.column(name, width=width, minwidth=70)
        self.listing.grid(row=0, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(table, orient='vertical', command=self.listing.yview)
        scrollbar.grid(row=0, column=1, sticky='ns')
        self.listing.configure(yscrollcommand=scrollbar.set)
        self.listing.bind('<<TreeviewSelect>>', self.select)
        self.status = tk.StringVar()
        ttk.Label(parent, textvariable=self.status, wraplength=330).grid(row=3, column=0, columnspan=2, sticky='w', pady=(8, 0))

    def update_query_hint(self, *_args):
        if not self.query.get() and self.entry.focus_get() != self.entry:
            self.query_hint.place(x=6, rely=.5, anchor='w')
        else:
            self.query_hint.place_forget()

    def search(self):
        query = self.query.get().strip()
        if not self.editor.directory or not Path(self.editor.directory).is_dir():
            self.status.set('请先在主界面选择本书 TXT 目录。')
            return
        if len(query) > 80:
            self.status.set('请输入 1～80 字的原文字词或短句。')
            return
        chapter = '' if self.chapter.get() == '全部章节' else self.chapter.get()
        if not query:
            self.close()
            self.revision += 1
            self.editor.notebook.select(self.editor.check_tab)
            self.parent.after_idle(self.editor.check_panel.show_candidates, chapter)
            return
        if not self.editor.discard_or_save():
            return
        # 用户已发起新查找，丢弃先前词库定位的迟到结果。
        self.editor._location_revision += 1
        self.cancel.set()
        self.cancel = threading.Event()
        self.revision += 1
        revision, cancel = self.revision, self.cancel
        self.status.set('正在查找原文…')
        def worker():
            try:
                items, truncated = find_book_text(self.editor.directory, query, chapter, cancel)
                payload = revision, items, truncated, None
            except (OSError, UnicodeError, ValueError) as error:
                payload = revision, [], False, str(error)
            self.events.put(payload)
        threading.Thread(target=worker, daemon=True).start()
        if self.job is None:
            self.job = self.parent.after(100, self.poll)

    def poll(self):
        try:
            while True:
                revision, items, truncated, error = self.events.get_nowait()
                if revision != self.revision:
                    continue
                self.job = None
                if error:
                    self.status.set('查找失败：' + error)
                    return
                self.show_results(items)
                self.status.set(f'显示 {len(self.results)} / {len(items)} 处' if items else '未找到，请检查字词或切换章节。')
                if truncated:
                    self.status.set(f'先显示 {len(items)} 处；请限定章节或输入更完整的文字。')
                if self.results:
                    self.listing.selection_set('0')
                    self.select()
                self.editor.sync_visible_selection()
                return
        except queue.Empty:
            self.job = self.parent.after(100, self.poll)

    def select(self, _event=None):
        selected = self.listing.selection()
        if self.rebuilding or not selected or self.editor.notebook.select() != str(self.parent):
            return
        position = int(selected[0])
        current = self.editor.current_items[self.editor.occurrence_position] if self.editor.current_items else None
        if (not current and self.editor._library_rule_id
                and self.results[position].get('rule_id') == self.editor._library_rule_id):
            return  # 词库还在刷新位置，旧列表的选中事件不能重新加载已停用的规则。
        if current and current['review_id'] == self.results[position]['review_id'] and self.editor._source_panel is self:
            return
        if not self.editor.load_manual_locations(self.results, position, panel=self):
            self.reflect(current) if current else self.clear_selection()

    def refresh_status(self, details, indexes=None):
        states, terms = details
        for index in range(len(self.results)) if indexes is None else indexes:
            item = self.results[index]
            identity = item['review_id']
            row = (terms[identity], f"{Path(item['source']).stem} · {item['line']}行", *states[identity])
            if tuple(self.listing.item(str(index), 'values')) != row:
                self.listing.item(str(index), values=row)

    def show_results(self, items):
        self.all_results = list(items)
        states, terms = location_details(self.all_results, self.editor.rules, self.editor.directory, self.editor.confirmed)
        items = [item for item in self.all_results if self.approval.get() == '核准：全部'
                 or states[item['review_id']][1] == self.approval.get()]
        self.results = items
        self.rebuilding = True
        for row in self.listing.get_children():
            self.listing.delete(row)
        for index, item in enumerate(items):
            identity = item['review_id']
            self.listing.insert('', 'end', iid=str(index),
                values=(terms[identity], f"{Path(item['source']).stem} · {item['line']}行", *states[identity]))
        self.rebuilding = False
        self.status.set(f'显示 {len(items)} / {len(self.all_results)} 处')

    def show_chapter_matches(self, chapter, term, items):
        """音频明细跳转时，让左侧范围和结果对应右侧的原句。"""
        self.close()
        self.revision += 1
        self.query.set(term)
        self.chapter.set(chapter)
        self._applied_approval = '核准：全部'
        self.approval.set(self._applied_approval)
        self.show_results(items)

    def filter_results(self, _event=None):
        if not self.editor.discard_or_save():
            self.approval.set(self._applied_approval)
            return
        self._applied_approval = self.approval.get()
        current = self.editor.current_items[self.editor.occurrence_position] if self.editor.current_items else None
        self.show_results(self.all_results)
        position = next((i for i, item in enumerate(self.results) if current and item['review_id'] == current['review_id']), 0)
        if self.results:
            self.editor.load_manual_locations(self.results, position, panel=self)
        else:
            self.editor.sync_visible_selection()

    def has_location(self, item):
        return any(found['review_id'] == item['review_id'] for found in self.results)

    def reflect(self, item):
        index = next((index for index, found in enumerate(self.results) if found['review_id'] == item['review_id']), None)
        if index is not None and self.listing.exists(str(index)):
            self.listing.selection_set(str(index))
            self.listing.see(str(index))

    def clear_selection(self):
        selected = self.listing.selection()
        if selected:
            self.listing.selection_remove(*selected)

    def close(self):
        self.cancel.set()
        if self.job is not None:
            self.parent.after_cancel(self.job)
            self.job = None
