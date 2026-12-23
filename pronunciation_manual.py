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
    chapters = set(chapter) if isinstance(chapter, (set, frozenset)) else set()
    if chapters:
        chapter = ''
    if chapter and (Path(chapter).name != chapter or not chapter.lower().endswith('.txt')):
        raise ValueError('所选章节无效。')
    paths = [Path(directory)/chapter] if chapter else sorted(Path(directory).glob('*.txt'))
    items = []
    for path in paths:
        if cancel and cancel.is_set():
            return [], False
        if path.is_symlink() or (chapters and path.name not in chapters):
            continue
        text = path.read_text(encoding='utf-8-sig')
        items.extend(literal_findings(text, query.strip(), path.name, limit=limit+1-len(items) if limit is not None else None))
        if limit is not None and len(items) > limit:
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
        self.debounce = None
        self.anchor = None
        self.chapter_filter = frozenset()
        self.query = tk.StringVar()
        bar = editor.search_bar
        self.entry = ttk.Entry(bar, textvariable=self.query, width=18)
        self.entry.grid(row=0, column=0, sticky='ew')
        self.query_hint = ttk.Label(self.entry, text='查找原文，留空查看读音建议', foreground='#767676',
                                   background=ttk.Style(parent).lookup('TEntry', 'fieldbackground') or 'white')
        self.query_hint.bind('<Button-1>', lambda _event: self.entry.focus_set())
        self.entry.bind('<FocusIn>', lambda _event: self.query_hint.place_forget())
        self.entry.bind('<FocusOut>', self.update_query_hint)
        self.query.trace_add('write', self.update_query_hint)
        self.update_query_hint()
        self.entry.bind('<Return>', lambda _event: self.search())
        self.entry.bind('<KeyRelease>', self.typed)
        self.entry.bind('<<Paste>>', lambda event: self.parent.after_idle(self.typed))
        self.entry.bind('<<Cut>>', lambda event: self.parent.after_idle(self.typed))
        self.entry.bind('<Escape>', self.clear_query)
        self.clear_btn = ttk.Button(bar, text='清空', width=4, command=self.clear_query)
        self.clear_btn.grid(row=0, column=2, padx=(4, 0))
        self.clear_btn.grid_remove()
        self.search_btn = ttk.Button(bar, text='查找', command=self.search)
        self.search_btn.grid(row=0, column=1, padx=(6, 0))
        self.chapter = tk.StringVar(value='全部章节')
        filters = ttk.Frame(parent)
        filters.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(8, 10))
        filters.columnconfigure(0, weight=1)
        self.chapter_btn = ttk.Button(filters, text='全部章节 ▾', command=self.choose_chapters)
        self.chapter_btn.grid(row=0, column=0, sticky='ew')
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
        self.listing = ttk.Treeview(table, columns=('term', 'chapter', 'reading', 'status'), show='headings', selectmode='browse', style='ReadingScan.Treeview', height=10)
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
        if hasattr(self, 'clear_btn'):
            self.clear_btn.grid() if self.query.get() else self.clear_btn.grid_remove()
        if not self.query.get() and self.entry.focus_get() != self.entry:
            self.query_hint.place(x=6, rely=.5, anchor='w')
        else:
            self.query_hint.place_forget()

    def typed(self, event=None):
        if event and event.keysym in ('Return', 'Escape', 'Tab', 'Left', 'Right', 'Up', 'Down'):
            return
        self.cancel_query()
        self.debounce = self.parent.after(320, self.search if self.query.get().strip() else self.clear_query)

    def cancel_query(self):
        if self.debounce is not None:
            self.parent.after_cancel(self.debounce)
            self.debounce = None

    def clear_query(self, _event=None):
        self.cancel_query()
        if not self.editor.return_from_matches() and not self.editor.discard_or_save():
            return 'break'
        self.close()
        self.query.set('')
        self.editor.check_panel.search.set('')
        self.editor.notebook.select(self.editor.check_tab)
        self.entry.focus_set()
        return 'break'

    def set_chapters(self, chapters):
        self.chapter_filter = frozenset(chapters)
        self.chapter.set(next(iter(chapters)) if len(chapters) == 1 else '全部章节')
        self.chapter_btn.configure(text=(f'已选 {len(chapters)} 章' if chapters else '全部章节')+' ▾')

    def choose_chapters(self):
        from ui_dialogs import ReviewChapterDialog
        from file_manager import chapter_sort_key
        names = sorted((p.name for p in Path(self.editor.directory).glob('*.txt')
                        if p.is_file() and not p.is_symlink()), key=chapter_sort_key)
        selected = ReviewChapterDialog(self.editor.window, names, self.chapter_filter).result
        if selected is not None and self.editor.discard_or_save():
            self.set_chapters(selected if len(selected) < len(names) else ())
            self.search()

    def find_all(self, term, *, uncertain=()):
        if self.editor.busy:
            self.editor.status.set('请先停止试听，再查看本书位置。')
            return
        current = self.editor.current_items
        anchor = None
        if current:
            item = current[self.editor.occurrence_position]
            try:
                anchor = item['source'], self.editor.target_offset()
            except ValueError as error:
                self.editor.status.set(str(error))
                return
        self.query.set(term)
        self.set_chapters(())
        self.approval.set('核准：全部')
        self._applied_approval = self.approval.get()
        self.search(anchor=anchor, full_book=True, uncertain=uncertain)

    def search(self, *, anchor=None, full_book=False, uncertain=()):
        self.cancel_query()
        query = self.query.get().strip()
        if not self.editor.directory or not Path(self.editor.directory).is_dir():
            self.status.set('请先在主界面选择本书 TXT 目录。')
            return
        if len(query) > 80:
            self.status.set('请输入 1～80 字的原文字词或短句。')
            return
        ed = self.editor
        if not query:
            self.clear_query()
            return
        if not anchor and not ed.discard_or_save():
            return
        if ed.notebook.select() != str(self.parent):
            if not full_book:
                self.set_chapters(ed.check_panel.chapter_filter)
            ed._panel_drafts[ed._active_tab] = ed.capture_editor()
            ed._active_tab = str(self.parent)
            ed.notebook.select(self.parent)
        self.anchor = anchor
        self.uncertain = uncertain
        chapter = self.chapter_filter if len(self.chapter_filter) > 1 else (
            '' if self.chapter.get() == '全部章节' else self.chapter.get())
        # 用户已发起新查找，丢弃先前词库定位的迟到结果。
        self.editor._location_revision += 1
        self.cancel.set()
        self.cancel = threading.Event()
        self.revision += 1
        revision, cancel = self.revision, self.cancel
        self.status.set('正在查找原文…')
        def worker():
            try:
                items, truncated = find_book_text(self.editor.directory, query, chapter, cancel, limit=None)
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
                if self.editor.notebook.select() != str(self.parent):
                    return
                if error:
                    self.status.set('查找失败：' + error)
                    return
                ed = self.editor
                pending = 0
                if self.uncertain:
                    # 点击范围数字时才调整顺序，普通查找和后续核准都不自动跳行。
                    def needs_review(item):
                        return (item['source'], item['source_hash'], item['offset']) in self.uncertain
                    pending = sum(map(needs_review, items))
                    items.sort(key=needs_review, reverse=True)
                index = next((i for i, item in enumerate(items) if self.anchor == (item['source'], item['offset'])), None)
                current = ed.current_items[ed.occurrence_position] if ed.current_items else None
                keep = (index is not None and current and not ed._library_rule_id
                        and current['source_hash'] == items[index]['source_hash']
                        and ed.fields['term'].get().strip() == items[index]['term'])
                if not keep and not ed.discard_or_save():
                    return
                self.show_results(items)
                self.status.set(f'显示 {len(self.results)} / {len(items)} 处' if items else '未找到，请检查字词或切换章节。')
                if truncated:
                    self.status.set(f'先显示 {len(items)} 处；请限定章节或输入更完整的文字。')
                if keep:
                    # 只展开左侧列表，保留右侧当前范围、试听草稿和删减过的原句。
                    if ed._source_panel is ed.check_panel:
                        ed._return_location = current, self.results[index]['review_id']
                    self.keep_editing(current, index)
                elif self.results:
                    ed.load_manual_locations(self.results, index or 0, panel=self)
                else:
                    ed.reset_form()
                self.editor.sync_visible_selection()
                if pending:
                    self.listing.yview_moveto(0)
                    self.status.set(f'已将 {pending} 处用法待确认的原句排在最前 · 共 {len(items)} 处')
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
        self.all_results = [self.editor.keywords.restore(item) for item in items]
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
        self.set_chapters((chapter,))
        self._applied_approval = '核准：全部'
        self.approval.set(self._applied_approval)
        self.show_results(items)

    def keep_editing(self, current, index):
        ed = self.editor
        ed.current_items = list(self.results)
        ed.current_items[index] = dict(current, review_id=self.results[index]['review_id'])
        ed.occurrence_position = index
        ed._source_panel = self
        ed.current_group = None
        self.reflect(self.results[index])
        ed.update_occurrence_controls()

    def filter_results(self, _event=None):
        ed = self.editor
        current = ed.current_items[ed.occurrence_position] if ed.current_items else None
        # 只改变左侧可见行时保留右侧草稿。当前行确实要被筛掉才离开。
        keep = (current and ed._source_panel is self and self.has_location(current)
                and (self.approval.get() == '核准：全部'
                     or self.listing.set(str(ed.occurrence_position), 'status') == self.approval.get()))
        if not keep and not ed.discard_or_save():
            self.approval.set(self._applied_approval)
            return
        self._applied_approval = self.approval.get()
        self.show_results(self.all_results)
        position = next((i for i, item in enumerate(self.results) if current and item['review_id'] == current['review_id']), None)
        if keep and position is not None:
            self.keep_editing(current, position)
        elif self.results:
            ed.load_manual_locations(self.results, position or 0, panel=self)
        else:
            ed.sync_visible_selection()

    def replace_keyword(self, item):
        for items in (self.results, self.all_results):
            for index, old in enumerate(items):
                if old['review_id'] == item['review_id']:
                    items[index] = item
                    if items is self.results:
                        self.listing.set(str(index), 'term', item['term'])
                    break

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
        self.cancel_query()
        self.cancel.set()
        if self.job is not None:
            self.parent.after_cancel(self.job)
            self.job = None
