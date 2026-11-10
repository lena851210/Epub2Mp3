"""本书核对任务：逐处处理；纠音规则另存在个人词库。"""
import queue
import threading
import re
from hashlib import sha256
from pathlib import Path
import tkinter as tk
from tkinter import ttk
from pronunciation_check import scan_text
from pronunciation_review import review_tasks, finding_is_clear
from pronunciation_choices import location_states
from pronunciation_workflow import location_details
from pronunciation_lexicon import review_findings, audition_groups


UNREVIEWED_VIEWS = ('未审核', '未核对', '待处理')


def matches_check_view(item, state, view):
    if view == '重点疑点':
        return state == '未核对' and not finding_is_clear(item)
    if view in UNREVIEWED_VIEWS:
        return state == '未核对'
    if view in ('已核对', '已处理'):
        return state != '未核对'
    if view in ('保留原文', '已设纠音'):
        return state == view
    return True


def scan_book_groups(directory, cancel=None, texts=None):
    groups = {}
    sources = texts if texts is not None else [(path.name, path.read_text(encoding='utf-8-sig'))
                                              for path in sorted(Path(directory).glob('*.txt')) if not path.is_symlink()]
    for name, text in sources:
        if cancel is not None and cancel.is_set():
            return []
        for item in review_findings(text, name, cancel):
            if item['category'] in ('词组建议', '词典参考') or item['term'] == '重重':
                # 成语检测返回完整搭配；工作台仍按其中的每处目标词核对，
                # 不能因纠正“干一行”就把“爱一行”一并判为已处理。
                if item['term'] == '干一行爱一行':
                    for match in re.finditer('一行', item['term']):
                        finding = dict(item, term='一行', suggested_reading='yī háng',
                                       offset=item['offset'] + match.start(),
                                       context_offset=item['context_offset'] + match.start(),
                                       review_id=sha256(f"{item['review_id']}:{match.start()}".encode()).hexdigest())
                        groups.setdefault('一行', []).append(finding)
                else:
                    groups.setdefault(item['term'], []).append(item)
    return sorted(groups.values(), key=lambda items: (-len(items), items[0]['term']))


def prepare_book_review(groups, rules, directory, confirmed):
    items = sorted((item for group in groups for item in group), key=lambda item: (item['source'], item['offset']))
    decisions, terms = location_details(items, rules, directory, confirmed)
    states = {identity: '未核对' if status == '未审核' else '保留原文' if reading == '原音' else '已设纠音'
              for identity, (reading, status) in decisions.items()}
    samples = audition_groups(groups, states, limit=0, contextual_only=True)
    return review_tasks(groups, rules, directory, confirmed), items, decisions, terms, states, samples


class BookCheckPanel:
    """嵌在纠音工作台左侧；同词各读法合为一组，按位置记录处理状态。"""
    def __init__(self, editor, parent):
        self.editor, self.parent = editor, parent
        self.groups, self.reviews = [], []
        self.review_items, self.decisions, self.terms, self.states = [], {}, {}, {}
        self.audition_rows = []
        self.select_first_after_review = False
        self.events = queue.Queue()
        self.job = None
        self.running = self.rebuilding = False
        self.scanned = False
        self.failed = False
        self.chosen = None
        self.sync_editor = True
        self.sample_rows, self.sample_mode = {}, False
        self.preflight_signature = ''
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(1, weight=1)
        self.search = tk.StringVar()
        toolbar = ttk.Frame(parent)
        toolbar.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(8, 10))
        toolbar.columnconfigure(0, weight=1)
        ttk.Entry(toolbar, textvariable=self.search, width=14).grid(row=0, column=0, sticky='ew')
        self.view = tk.StringVar(value='建议样句')
        ttk.Combobox(toolbar, textvariable=self.view, values=['建议样句', '全部候选', '未审核', '已处理'], state='readonly', width=8).grid(row=0, column=1, padx=(6, 0))
        self.view.trace_add('write', self.filter)
        self.search.trace_add('write', self.filter)
        self.scan_btn = ttk.Button(toolbar, text='开始检查', command=editor.scan_book)
        self.scan_btn.grid(row=0, column=2, padx=(6, 0))
        result_frame = ttk.Frame(parent)
        result_frame.grid(row=1, column=0, columnspan=2, sticky='nsew')
        result_frame.columnconfigure(0, weight=1)
        result_frame.rowconfigure(0, weight=1)
        style = ttk.Style(parent)
        style.configure('ReadingScan.Treeview', rowheight=30, font=('TkDefaultFont', 12))
        self.listing = ttk.Treeview(result_frame, columns=('term', 'chapter', 'reading', 'status'), show='headings', selectmode='browse', style='ReadingScan.Treeview', height=12)
        for column, label, width, anchor in [('term', '词语', 80, 'w'), ('chapter', '位置', 165, 'w'), ('reading', '读音', 60, 'w'), ('status', '核准', 85, 'w')]:
            self.listing.heading(column, text=label)
            self.listing.column(column, width=width, minwidth=55, anchor=anchor)
        self.listing.grid(row=0, column=0, sticky='nsew')
        self.listing.tag_configure('alternate', background='#f3f5f7')
        scrollbar = ttk.Scrollbar(result_frame, orient='vertical', command=self.listing.yview)
        scrollbar.grid(row=0, column=1, sticky='ns')
        self.listing.configure(yscrollcommand=scrollbar.set)
        self.listing.bind('<<TreeviewSelect>>', self.select)
        self.empty_frame = ttk.Frame(result_frame, padding=10)
        self.empty_message = tk.StringVar()
        ttk.Label(self.empty_frame, textvariable=self.empty_message, wraplength=280, justify='center').pack(pady=(0, 8))
        actions = ttk.Frame(self.empty_frame)
        actions.pack()
        self.empty_all_btn = ttk.Button(actions, text='查看全部', command=lambda: self.view.set('全部候选'))
        self.empty_clear_btn = ttk.Button(actions, text='清除搜索', command=lambda: self.search.set(''))
        self.empty_manual_btn = ttk.Button(actions, text='查找原文', command=self.show_manual_search)
        self.status = tk.StringVar()
        ttk.Label(parent, textvariable=self.status, wraplength=330).grid(row=2, column=0, columnspan=2, sticky='w', pady=8)
        self.all_positions_btn = ttk.Button(parent, text='本词全部位置', command=self.show_word_positions)
        self.all_positions_btn.grid(row=3, column=0, sticky='w')
        self.all_positions_btn.grid_remove()

    def show_word_positions(self):
        if not self.editor.current_items or not self.editor.discard_or_save():
            return
        current = self.editor.current_items[self.editor.occurrence_position]
        self.search.set(current['term'])
        self.view.set('全部候选')
        if self.listing.exists(current['review_id']):
            self.listing.selection_set(current['review_id'])
            self.select()

    def set_groups(self, groups):
        fresh_ids = {item['review_id'] for group in groups for item in group}
        if (getattr(self.editor, '_source_panel', None) is self and self.editor.current_items
                and self.editor.current_items[self.editor.occurrence_position]['review_id'] not in fresh_ids
                and not self.editor.dirty()):
            self.editor.reset_form()
        self.groups, self.scanned, self.failed = groups, True, False
        self.chosen = None
        self.scan_btn.configure(text='重新检查')
        self.select_first_after_review = True
        self.editor.refresh_reading_results()

    def show_manual_search(self):
        self.editor.notebook.select(self.editor.manual_tab)
        self.editor.manual_panel.entry.focus_set()

    def refresh_empty(self):
        if self.listing.get_children():
            self.empty_frame.place_forget()
            return
        self.empty_all_btn.pack_forget()
        self.empty_clear_btn.pack_forget()
        self.empty_manual_btn.pack_forget()
        if self.running:
            message = '正在检查参考词组…'
        elif self.failed:
            message = '检查未完成，请重试'
        elif self.search.get().strip():
            message = '没有匹配的词组'
            self.empty_clear_btn.pack(side='left', padx=3)
        elif not self.scanned:
            message = '点击“开始检查”查找读音疑点'
        elif self.view.get() in ('重点疑点', '词组抽查', '建议试听', '建议样句'):
            message = '当前没有待抽查样句' if self.groups else '暂未找到可抽查词组'
            self.empty_all_btn.pack(side='left', padx=3)
        elif self.view.get() in UNREVIEWED_VIEWS and self.groups:
            message = '当前没有未审核项'
            self.empty_all_btn.pack(side='left', padx=3)
        elif self.view.get() in ('已处理', '已核对', '保留原文', '已设纠音') and self.groups:
            message = '暂无已处理项'
            self.empty_all_btn.pack(side='left', padx=3)
        else:
            message = '未找到参考词组'
        self.empty_message.set(message)
        self.empty_frame.place(relx=.5, rely=.45, anchor='center')

    def scan(self):
        if self.running:
            return
        self.running = True
        self.failed = False
        self.scan_btn.configure(state='disabled')
        self.status.set('')
        self.refresh_empty()
        directory = self.editor.directory
        def worker():
            try:
                self.events.put((scan_book_groups(directory), None))
            except (OSError, UnicodeError) as error:
                self.events.put(([], str(error)))
        threading.Thread(target=worker, daemon=True).start()
        self.job = self.parent.after(100, self.poll)

    def poll(self):
        try:
            groups, error = self.events.get_nowait()
        except queue.Empty:
            self.job = self.parent.after(100, self.poll)
            return
        self.job = None
        self.running = False
        self.scan_btn.configure(state='normal', text='重新检查')
        if error:
            self.failed = True
            self.status.set('扫描失败：' + error)
            self.refresh_empty()
            return
        self.set_groups(groups)

    def visible_items(self, row):
        if self.view.get() in UNREVIEWED_VIEWS:
            return row['pending']
        if self.view.get() in ('已处理', '已核对'):
            return row['handled']
        return row['items']

    def filter(self, *_args):
        query = self.search.get().strip().lower()
        self.rebuilding = True
        previous = self.chosen
        for item in self.listing.get_children():
            self.listing.delete(item)
        self.sample_mode = self.view.get() in ('词组抽查', '建议试听', '建议样句')
        if self.sample_mode:
            self.filter_samples(query, previous, bool(_args))
            self.rebuilding = False
            self.parent.after_idle(self.editor.sync_visible_selection)
            return
        self.sample_rows = {}
        self.all_positions_btn.grid_remove()
        self.locations = []
        view = self.view.get()
        for item in self.review_items:
            state = self.states[item['review_id']]
            matches_view = matches_check_view(item, state, view)
            matches_query = query in (item['term'] + ' ' + item['context'] + ' ' + item['suggested_reading']).lower()
            # 确认后当前行留在原位；只有主动改变筛选时才移除。
            if not (matches_view and matches_query) and not (not _args and item['review_id'] == previous):
                continue
            self.listing.insert('', 'end', iid=item['review_id'],
                values=(self.terms[item['review_id']], f"{Path(item['source']).stem} · {item['line']}行", *self.decisions[item['review_id']]),
                tags=('alternate',) if len(self.locations) % 2 else ())
            self.locations.append(item)
        self.status.set(f'共 {len(self.locations)} 处' if self.locations else '')
        self.refresh_empty()
        self.chosen = None
        if previous is not None and self.listing.exists(previous):
            self.listing.selection_set(previous)
        self.rebuilding = False
        # 换筛选时右侧也只翻阅该类别；有草稿时先明确询问。
        if previous is not None and self.listing.exists(previous):
            self.chosen = previous
        if getattr(self.editor, '_source_panel', None) is self and self.editor.current_items:
            current = self.editor.current_items[self.editor.occurrence_position]['review_id']
            position = next((index for index, item in enumerate(self.locations) if item['review_id'] == current), None)
            if position is not None:
                # 改筛选后，右侧导航使用新列表；不重载原句或覆盖当前草稿。
                self.editor.current_items = list(self.locations)
                self.editor.occurrence_position = position
                self.editor.update_occurrence_controls()
        self.parent.after_idle(self.editor.sync_visible_selection)

    def filter_samples(self, query, previous, explicit_filter):
        groups = self.audition_rows
        visible = [row for row in groups if not row['done'] and query in
                   (row['term']+' '+row['reading']+' '+row['usage']).lower()][:30]
        # 保存后不跳走；主动重新筛选时再收起已处理样句。
        if not explicit_filter:
            held = next((row for row in groups if any(item['review_id'] == previous for item in row['samples'])), None)
            if held and held not in visible:
                visible = [held] + visible[:29]
        self.sample_rows = {item['review_id']: row for row in visible for item in row['samples']}
        self.locations = [item for row in visible for item in row['samples']]
        for item in self.locations:
            self.listing.insert('', 'end', iid=item['review_id'], values=(self.terms[item['review_id']],
                f"{Path(item['source']).stem} · {item['line']}行", *self.decisions[item['review_id']]))
        self.status.set(f'共 {len(self.locations)} 条样句' if self.locations else '')
        self.chosen = previous if previous in self.sample_rows else None
        if self.chosen:
            self.listing.selection_set(self.chosen)
            self.all_positions_btn.grid()
        else:
            self.all_positions_btn.grid_remove()
        self.refresh_empty()

    def has_location(self, item):
        return self.listing.exists(item['review_id'])

    def next_group(self):
        if not self.editor.discard_or_save():
            return False
        identities = list(self.listing.get_children())
        start = identities.index(self.chosen)+1 if self.chosen in identities else 0
        ordered = identities[start:]+identities[:start]
        target = next((identity for identity in ordered if identity != self.chosen
            and not self.sample_rows[identity]['done']), None)
        if target:
            self.listing.selection_set(target)
            self.select()
            return True
        self.editor.status.set('当前建议已查看，可继续查找原文或生成音频。')
        return False

    def refresh_review(self, sync_editor=True, prepared=None):
        if prepared is None:
            prepared = prepare_book_review(self.groups, self.editor.rules, self.editor.directory, self.editor.confirmed)
        self.reviews, self.review_items, self.decisions, self.terms, self.states, self.audition_rows = prepared
        self.sync_editor = sync_editor
        self.filter()
        self.sync_editor = True
        self.show_current()
        if self.select_first_after_review:
            self.select_first_after_review = False
            if (self.listing.get_children() and not self.editor.dirty() and not self.editor.busy
                    and self.editor.notebook.select() == str(self.editor.check_tab)):
                self.listing.selection_set(self.listing.get_children()[0])
                self.select()

    def show_current(self):
        if self.editor.current_group and self.editor.current_items:
            self.reflect(self.editor.current_items[self.editor.occurrence_position])
        if self.editor._library_rule_id:
            self.editor.review_text.set('编辑已保存纠音 · 查看本书匹配位置')
            return
        if not self.editor.current_group:
            self.editor.review_text.set('主动纠音 · 可选择多个位置分别修改，不是误读判断')
            return
        if not self.editor.current_items:
            self.editor.review_text.set('')
            return
        item = self.editor.current_items[self.editor.occurrence_position]
        state = next((row['states'].get(item['review_id']) for row in self.reviews if item['review_id'] in row['states']), '待核对')
        label = '未确认误读' if state == '待核对' else state
        self.editor.review_text.set(f"可选参考：{self.editor.current_group} · {label}")

    def correction_for(self, item):
        return next((row['corrections'][item['review_id']] for row in self.reviews
                     if item['review_id'] in row['corrections']), None)

    def select(self, _event=None):
        if self.rebuilding or self.editor.notebook.select() != str(self.parent):
            return
        selected = self.listing.selection()
        if not selected or selected[0] == self.chosen:
            return
        target = selected[0]
        index = next((index for index, item in enumerate(self.locations) if item['review_id'] == target), None)
        if index is not None and self.editor.load_manual_locations(self.locations, index, panel=self):
            self.chosen = target
            if self.sample_mode:
                self.all_positions_btn.grid()
            self.show_current()
        elif self.chosen is not None and self.listing.exists(self.chosen):
            self.listing.selection_set(self.chosen)
        else:
            self.listing.selection_remove(target)

    def reflect(self, item):
        identity = item['review_id']
        if self.listing.exists(identity):
            self.chosen = identity
            self.listing.selection_set(identity)
            self.listing.see(identity)
            if self.sample_mode:
                self.all_positions_btn.grid()

    def close(self):
        if self.job is not None:
            self.parent.after_cancel(self.job)
            self.job = None
