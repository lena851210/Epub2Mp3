"""本书核对任务：逐处处理；纠音规则另存在个人词库。"""
import queue
import threading
import re
from collections import namedtuple
from hashlib import sha256
from pathlib import Path
import tkinter as tk
from tkinter import ttk
from file_manager import chapter_sort_key
from pronunciation_review import review_tasks, finding_is_clear
from pronunciation_store import is_single_hanzi, compile_rule_matcher, resolve_rules
from pronunciation_guide import possible_guides, suggested_reading
from pronunciation_choices import matches_at
from pronunciation_workflow import iter_location_details
from pronunciation_lexicon import review_findings, audition_groups
from pronunciation_memory import review_history, review_settings
from pronunciation_usage import USAGES
from ui_dialogs import ReviewChapterDialog


UNREVIEWED_VIEWS = ('未审核', '未核对', '待处理')
SampleReview = namedtuple('SampleReview', 'items decisions terms states samples history')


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


def scan_book_groups(directory, cancel=None, texts=None, history=None, *, engine='Edge'):
    groups = {}
    history = history or {}
    phrases = [term for (term, usage), (_, corrections) in history.items()
               if corrections and (not usage or term in USAGES)]
    sources = texts if texts is not None else [(path.name, path.read_text(encoding='utf-8-sig'))
                                              for path in sorted(Path(directory).glob('*.txt')) if not path.is_symlink()]
    for name, text in sources:
        if cancel is not None and cancel.is_set():
            return []
        items = review_findings(text, name, cancel, phrases, keep_positions=True)
        if engine == 'Edge':
            from pronunciation_check import _finding, _attach_source
            guides = [_finding(text, name, match.start(), match.end(), '', '可试读不同的词语划分', '')
                      for match in possible_guides(text)]
            if guides:
                covered = {(it['offset'], it['term']) for it in guides}
                covered.update((it['offset']+1, it['term'][1:]) for it in guides if it['term'] in ('握着笔', '抱着手'))
                items = [item for item in items if (item['offset'], item['term']) not in covered]
                items.extend(_attach_source(text, name, guides))
                items.sort(key=lambda item: item['offset'])
        for item in items:
            if (item['category'] == '待判断' and item['term'] != '重重'
                    and history.get((item['term'], '需看原句'), (0, 0))[1]):
                item['category'] = '历史纠音'
            if item['category'] in ('词组建议', '词典参考', '历史纠音') or item['term'] == '重重':
                # 成语检测返回完整搭配；工作台仍按其中的每处目标词核对，
                # 不能因纠正“干一行”就把“爱一行”一并判为已处理。
                if item['term'] == '干一行爱一行':
                    for match in re.finditer('一行', item['term']):
                        finding = dict(item, term='一行', suggested_reading='yī háng',
                                       offset=item['offset'] + match.start(),
                                       context_offset=item['context_offset'] + match.start(),
                                       review_id=sha256(f"{item['review_id']}:{match.start()}".encode()).hexdigest())
                        if suggested_reading(item['term'], text, item['offset'], engine):
                            finding['guide_target'] = (item['offset'], item['term'])
                        groups.setdefault('一行', []).append(finding)
                else:
                    phrase = {'一行': '一行人名', '重重': '重重难关'}.get(item['term'])
                    if phrase and suggested_reading(phrase, text, item['offset'], engine):
                        item['guide_target'] = (item['offset'], phrase)
                    groups.setdefault(item['term'], []).append(item)
    return sorted(groups.values(), key=lambda items: (-len(items), items[0]['term']))


def expand_guide_targets(candidates, rules, directory, confirmed):
    """自动列表展示完整试读词组，保留原扫描编号、已单独核准的位置和手动选词。"""
    items = list(candidates)
    protected = {(it['source'], it['guide_target']) for it in items if 'guide_target' in it
                 and (it.get('selected_keyword') or it['review_id'] in confirmed)}
    matcher = compile_rule_matcher(resolve_rules(rules, '', directory))
    for item in items:
        target = item.get('guide_target')
        if not target or (item['source'], target) in protected:
            yield item
            continue
        offset, term = target
        expanded = dict(item, term=term, offset=offset,
                        context_offset=item['context_offset'] + offset - item['offset'])
        # 两个「一行」中若已有一个单独处理，仍逐处显示，不能把另一处也算作已核准。
        if matches_at(expanded, (), matcher=matcher):
            yield item
        else:
            yield expanded


def sample_review(groups, rules, directory, confirmed, history, *, keywords=None):
    candidates = (item for group in groups for item in group)
    # 始终按原始候选分组。改选关键词只影响该位置的显示与核准，
    # 不应把它从原组抽走，导致重开后同组的第二句递补上来。
    if keywords and (keywords.positions or keywords.pending):
        candidates = map(keywords.restore, candidates)
    candidates = expand_guide_targets(candidates, rules, directory, confirmed)
    decisions, terms, positions = {}, {}, {}
    for item, decision, record in iter_location_details(candidates, rules, directory, confirmed):
        identity = item['review_id']
        if item.get('record_only') and decision[1] == '未审核':
            continue
        decisions[identity] = decision
        terms[identity] = record['term'] if record else item['term']
        key = item['source'], item['source_hash'], item['offset'], item['term']
        if key in positions:
            first = positions[key]
            positions[key] = dict(first, aliases=(*first.get('aliases', ()), identity))
        else:
            positions[key] = item
    items = sorted(positions.values(), key=lambda item: (item['source'], item['offset']))
    states = {identity: '未核对' if status == '未审核' else '保留原文' if reading == '原音' else '已设纠音'
              for identity, (reading, status) in decisions.items()}
    samples = audition_groups(groups, states, limit=0, contextual_only=True, history=history)
    return SampleReview(items, decisions, terms, states, samples, history)


def prepare_book_review(groups, rules, directory, confirmed, history=None, *, keywords=None):
    return (review_tasks(groups, rules, directory, confirmed),
            sample_review(groups, rules, directory, confirmed, history, keywords=keywords))


class BookCheckPanel:
    """嵌在纠音工作台左侧；同词各读法合为一组，按位置记录处理状态。"""
    def __init__(self, editor, parent):
        self.editor, self.parent = editor, parent
        self.groups, self.reviews = [], []
        self.locations = []
        self.review_items, self.decisions, self.terms, self.states = [], {}, {}, {}
        self.audition_rows = []
        self.history = {}
        self.chapter_filter = frozenset()
        self.sample_session = None
        self.select_first_after_review = False
        self.events = queue.Queue()
        self.job = None
        self.running = self.rebuilding = False
        self._setting_filters = False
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
        ttk.Label(toolbar, text='读音建议').grid(row=0, column=0, sticky='w')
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
        self.listing.heading('chapter', text='位置 ▾ 全部章节', command=self.choose_chapters)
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
        self.footer = footer = ttk.Frame(parent)
        footer.grid(row=2, column=0, columnspan=2, sticky='ew', pady=8)
        ttk.Label(footer, textvariable=self.status, wraplength=330).pack(side='left')
        self.find_character_btn = ttk.Button(footer, text='查找原文', command=self.show_manual_search)
        self.status.trace_add('write', self.update_footer)

    def update_footer(self, *_args):
        if self.status.get() or self.find_character_btn.winfo_manager():
            self.footer.grid()
        else:
            self.footer.grid_remove()

    def choose_chapters(self):
        chapters = sorted((path.name for path in Path(self.editor.directory).glob('*.txt')
                           if path.is_file() and not path.is_symlink()), key=chapter_sort_key) if self.editor.directory else []
        if not chapters:
            return
        selected = ReviewChapterDialog(self.editor.window, chapters, self.chapter_filter).result
        if selected is None:
            return
        self.set_chapter_filter(selected if len(selected) < len(chapters) else ())

    def set_chapter_filter(self, chapters, *, all_candidates=False):
        if not self.editor.discard_or_save():
            return False
        if self.editor.dirty():
            self.editor.reset_form()
        if self.chapter_filter != frozenset(chapters):
            self.sample_session = None
        self.chapter_filter = frozenset(chapters)
        scope = f'已选 {len(chapters)} 章' if chapters else '全部章节'
        self.listing.heading('chapter', text=f'位置 ▾ {scope}')
        if all_candidates:
            self._setting_filters = True
            try:
                self.search.set('')
                self.view.set('全部候选')
            finally:
                self._setting_filters = False
        self.filter('chapter')
        return True

    def show_candidates(self, chapter):
        if self.editor.notebook.select() != str(self.parent):
            return
        if not self.set_chapter_filter((chapter,) if chapter else (), all_candidates=True):
            return
        rows = self.listing.get_children()
        if self.chosen is None and rows:
            self.listing.selection_set(rows[0])
            self.select()
        if not self.scanned and not self.running and not self.failed:
            preflight = getattr(self.editor.app, 'pronunciation_preflight', None)
            if not getattr(preflight, 'running', False):
                self.scan()

    def set_groups(self, groups):
        fresh_ids = {item['review_id'] for group in groups for item in group}
        current = None
        if getattr(self.editor, '_source_panel', None) is self and self.editor.current_items:
            identity = self.editor.current_items[self.editor.occurrence_position]['review_id']
            if identity in fresh_ids and identity == self.chosen:
                current = identity
            elif not self.editor.dirty():
                self.editor.reset_form()
        self.groups, self.scanned, self.failed = groups, True, False
        self.sample_session = None
        # 章节增减或重新检查后按原文位置保持选中，不能按旧的行号重新定位。
        self.chosen = current
        self.locations = []
        self.scan_btn.configure(text='重新检查')
        self.select_first_after_review = True
        self.editor.refresh_reading_results()

    def show_manual_search(self):
        if not self.editor.discard_or_save():
            return
        panel = self.editor.manual_panel
        query = self.search.get().strip()
        chapter = '全部章节'
        if len(self.chapter_filter) == 1:
            chapter = next(iter(self.chapter_filter))
        elif self.chosen:
            chapter = next((item['source'] for item in self.locations if item['review_id'] == self.chosen), chapter)
        self.editor.notebook.select(self.editor.manual_tab)
        panel.query.set(query)
        panel.chapter.set(chapter)
        panel.entry.focus_set()
        self.parent.after_idle(panel.search)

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
            message = '没有匹配的候选词组'
            if not is_single_hanzi(self.search.get().strip()):
                self.empty_manual_btn.pack(side='left', padx=3)
            self.empty_clear_btn.pack(side='left', padx=3)
        elif not self.scanned and getattr(getattr(self.editor.app, 'pronunciation_preflight', None), 'running', False):
            message = '正在检查参考词组…'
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
        elif self.chapter_filter:
            message = '所选章节没有读音候选'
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
        rules, settings = self.editor.rules, review_settings(self.editor.app)
        def worker():
            try:
                history = review_history(rules, *settings, directory=directory)
                self.events.put((scan_book_groups(directory, history=history, engine=settings[0]), None))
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
        preflight = getattr(self.editor.app, 'pronunciation_preflight', None)
        if preflight and preflight.directory == str(Path(self.editor.directory).resolve()) and not preflight.running:
            preflight.groups = groups
            preflight.error = ''
            preflight.revision += 1
        self.set_groups(groups)

    def visible_items(self, row):
        if self.view.get() in UNREVIEWED_VIEWS:
            return row['pending']
        if self.view.get() in ('已处理', '已核对'):
            return row['handled']
        return row['items']

    def filter(self, *_args):
        if self._setting_filters:
            return
        query = self.search.get().strip().lower()
        if is_single_hanzi(query):
            self.find_character_btn.pack(side='right')
        else:
            self.find_character_btn.pack_forget()
        self.rebuilding = True
        previous = self.chosen
        existing = self.listing.get_children()
        self.sample_mode = self.view.get() in ('词组抽查', '建议试听', '建议样句')
        if self.sample_mode:
            top = self.listing.yview()[0]
            if existing:
                self.listing.delete(*existing)
            self.filter_samples(query, previous)
            if not _args and existing:
                self.listing.yview_moveto(top)
            self.rebuilding = False
            self.sync_navigation()
            self.parent.after_idle(self.editor.sync_visible_selection)
            return
        self.sample_rows = {}
        view = self.view.get()
        unreviewed = view in UNREVIEWED_VIEWS
        previous_rows = {item['review_id'] for item in self.locations} if not _args and unreviewed else set()
        self.locations = []
        visible = []
        existing_ids = set(existing)
        pending = approved = 0
        for item in self.review_items:
            if previous and previous in item.get('aliases', ()):
                # 新确认的长词与旧候选合为一行时，继续选中正在编辑的那一行。
                item = dict(item, review_id=previous)
            identity = item['review_id']
            in_chapters = not self.chapter_filter or item['source'] in self.chapter_filter
            state = self.states[identity]
            matches_view = matches_check_view(item, state, view)
            term = self.terms[identity]
            matches_query = query in term.lower()
            decision = self.decisions[identity]
            # 已在列表中且亲自核准的行保留至下一次主动筛选。
            keep_approved = identity in previous_rows and decision[1] == '已核准'
            if not (in_chapters and matches_query and (matches_view or keep_approved)) and not (not _args and identity == previous):
                continue
            pending += unreviewed and in_chapters and matches_query and matches_view
            approved += in_chapters and matches_query and keep_approved
            values = (term, f"{Path(item['source']).stem} · {item['line']}行", *decision)
            tags = ('alternate',) if len(visible) % 2 else ()
            if identity in existing_ids:
                if tuple(self.listing.item(identity, 'values')) != values or tuple(self.listing.item(identity, 'tags')) != tags:
                    self.listing.item(identity, values=values, tags=tags)
            else:
                self.listing.insert('', 'end', iid=identity, values=values, tags=tags)
            visible.append(identity)
            self.locations.append(item)
        removed = existing_ids.difference(visible)
        if removed:
            self.listing.delete(*removed)
        if tuple(visible) != self.listing.get_children():
            self.listing.set_children('', *visible)
        summary = f'共 {len(visible)} 处' if visible and view != '全部候选' else ''
        if unreviewed and self.scanned:
            summary = f'待核准 {pending} 处 · 本轮已核准 {approved} 处'
        self.status.set(summary)
        self.refresh_empty()
        self.chosen = None
        if previous is not None and self.listing.exists(previous):
            self.listing.selection_set(previous)
        self.rebuilding = False
        # 换筛选时右侧也只翻阅该类别；有草稿时先明确询问。
        if previous is not None and self.listing.exists(previous):
            self.chosen = previous
        self.sync_navigation()
        self.parent.after_idle(self.editor.sync_visible_selection)

    def sync_navigation(self):
        if getattr(self.editor, '_source_panel', None) is self and self.editor.current_items:
            current = self.editor.current_items[self.editor.occurrence_position]['review_id']
            position = next((index for index, item in enumerate(self.locations) if item['review_id'] == current), None)
            if position is not None:
                # 改筛选后，右侧导航使用新列表；不重载原句或覆盖当前草稿。
                selected = self.editor.current_items[self.editor.occurrence_position]
                self.editor.current_items = list(self.locations)
                if selected.get('selected_keyword') or self.editor.dirty():
                    self.editor.current_items[position] = selected
                self.editor.occurrence_position = position
                self.editor.update_occurrence_controls()

    def filter_samples(self, query, previous):
        # 本轮只选一次样句。核准、修改关键词、返回搜索前的列表均不抽取新位置。
        if self.sample_session is None and self.scanned and self.states:
            rows = self.audition_rows
            if self.chapter_filter:
                groups = [[item for item in group if item['source'] in self.chapter_filter] for group in self.groups]
                rows = audition_groups(groups, self.states, limit=0, contextual_only=True, history=self.history)
            self.sample_session = [(item, row['id']) for row in rows if not row['done'] and not row['remembered']
                                   for item in row['samples']]
        self.locations, self.sample_rows = [], {}
        targets = {identity: it for it in self.review_items if it.get('guide_target')
                   for identity in (it['review_id'], *it.get('aliases', ()))}
        for item, group_id in self.sample_session or ():
            identity = item['review_id']
            if identity not in self.decisions or query not in self.terms[identity].lower():
                continue
            if identity in targets:
                item = dict(targets[identity], review_id=identity)
            item = self.editor.keywords.restore(item)
            decision = self.decisions[identity]
            self.sample_rows[identity] = dict(id=group_id, done=decision[1] != '未审核')
            self.locations.append(item)
            self.listing.insert('', 'end', iid=identity, values=(self.terms[identity],
                f"{Path(item['source']).stem} · {item['line']}行", *decision))
        total = len(self.locations)
        self.status.set(f'本轮共 {total} 条样句，可按需试听' if total else '')
        self.chosen = previous if previous in self.sample_rows else None
        if self.chosen:
            self.listing.selection_set(self.chosen)
            self.listing.see(self.chosen)
        self.refresh_empty()

    def replace_keyword(self, item):
        identity = item['review_id']
        self.terms[identity] = item['term']
        if self.listing.exists(identity):
            self.listing.set(identity, 'term', item['term'])
        self.locations = [item if x['review_id'] == identity else x for x in self.locations]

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
            history = review_history(self.editor.rules, *review_settings(self.editor.app), directory=self.editor.directory)
            prepared = prepare_book_review(self.groups, self.editor.rules, self.editor.directory,
                                           self.editor.confirmed, history, keywords=self.editor.keywords)
        self.reviews, review = prepared
        (self.review_items, self.decisions, self.terms, self.states, self.audition_rows, self.history) = review
        self.sync_editor = sync_editor
        self.filter()
        self.sync_editor = True
        self.show_current()
        if self.select_first_after_review:
            self.select_first_after_review = False
            if (not self.chosen and self.listing.get_children() and not self.editor.dirty() and not self.editor.busy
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

    def close(self):
        if self.job is not None:
            self.parent.after_cancel(self.job)
            self.job = None
