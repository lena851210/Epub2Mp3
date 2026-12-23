"""桌面确认提示：按钮直接描述动作，不依赖系统的 Yes/No 翻译。"""
import tkinter as tk
from tkinter import simpledialog, ttk
from typing import Literal


class ExistingAudioDialog(simpledialog.Dialog):
    def __init__(self, parent, existing, missing):
        self.existing, self.missing = existing, missing
        super().__init__(parent, title='更新已有音频')

    def body(self, master):
        summary = f'已选章节中有 {self.existing} 章已有音频，如何保存新版？'
        ttk.Label(master, text=summary, font=('TkDefaultFont', 14, 'bold'),
                  padding=(16, 14, 16, 8)).pack(anchor='w')
        details = ('「覆盖原音频」替换主目录中的原文件。\n'
                   '「另存为纠音版」保留原文件，在「纠音备份」中保存同名 MP3。\n'
                   '两种方式都会在「纠音备份」中更新每章的完整纠音记录。')
        if self.missing:
            details += f'\n\n另有 {self.missing} 章将首次生成，直接保存到音频目录。'
        ttk.Label(master, text=details, padding=(16, 0, 16, 16)).pack(anchor='w')

    def buttonbox(self):
        buttons = ttk.Frame(self, padding=(16, 0, 16, 16))
        buttons.pack(fill='x')
        cancel = ttk.Button(buttons, text='取消', command=self.cancel)
        cancel.pack(side='left', padx=(0, 16))
        ttk.Button(buttons, text='另存为纠音版', command=lambda: self.choose('archive')).pack(side='right')
        ttk.Button(buttons, text='覆盖原音频', command=lambda: self.choose('overwrite')).pack(side='right', padx=8)
        self.initial_focus = cancel
        if self.missing:
            skip = ttk.Button(buttons, text='跳过已有音频', command=lambda: self.choose('skip'), default=tk.ACTIVE)
            skip.pack(side='right')
            self.initial_focus = skip
            self.bind('<Return>', lambda _event: self.choose('skip'))
        self.bind('<Escape>', self.cancel)

    def choose(self, action):
        self.result = action
        self.cancel()


def ask_existing_audio(parent, existing, missing) -> Literal['overwrite', 'archive', 'skip'] | None:
    """整批共用一次选择，关闭窗口等同于取消。"""
    return ExistingAudioDialog(parent, existing, missing).result


class MergeReadingDialog(simpledialog.Dialog):
    """在后台检查整本书，检查完成前只允许取消。"""
    def __init__(self, parent, future, cancelled):
        self.future = future
        self.cancelled = cancelled
        self.preview = None
        self.poll_job = None
        super().__init__(parent, title='合并同类项')

    def body(self, master):
        master.columnconfigure(0, minsize=390)
        master.rowconfigure(0, minsize=116)
        self.summary = ttk.Label(master, text='正在核对全书读法和单独设置的例外…', wraplength=369)
        self.summary.grid(row=0, column=0, sticky='w', padx=14, pady=(10, 4))

    def buttonbox(self):
        buttons = ttk.Frame(self, padding=(16, 4, 16, 14))
        buttons.pack(fill='x')
        self.confirm = ttk.Button(buttons, text='确认合并', state='disabled', command=self.ok)
        self.confirm.pack(side='right')
        self.initial_focus = ttk.Button(buttons, text='取消', command=self.cancel)
        self.initial_focus.pack(side='right', padx=8)
        self.bind('<Escape>', self.cancel)
        self.poll_job = self.after(40, self.check_preview)

    def check_preview(self):
        self.poll_job = None
        if not self.future.done():
            self.poll_job = self.after(60, self.check_preview)
            return
        try:
            plan = self.future.result()
        except (OSError, ValueError) as error:
            self.summary.configure(text=f'未合并。{error}')
            return
        if plan is None:
            return
        self.preview = plan
        self.summary.configure(text=(
            f"将「{plan.long['term']}」并入「{plan.short['term']}」？\n\n"
            f"本书 {plan.chapters} 章共 {plan.count} 处将改用短词记录，合并后共 {plan.total} 处。\n"
            "朗读文字和单独设置的例外不变。原记录可在「纠音记录」中重新启用。"))
        self.confirm.configure(state='normal')

    def cancel(self, event=None):
        self.cancelled.set()
        self.future.cancel()
        if self.poll_job is not None:
            self.after_cancel(self.poll_job)
        super().cancel(event)

    def apply(self):
        self.result = self.preview


class UnsavedChangesDialog(simpledialog.Dialog):
    def __init__(self, parent, can_save=True, reason=''):
        self.can_save, self.reason = can_save, reason
        super().__init__(parent, title='未保存修改')

    def body(self, master):
        text = '当前修改尚未保存。' + ('\n' + self.reason if not self.can_save else '')
        ttk.Label(master, text=text, padding=(16, 14), wraplength=360).pack(anchor='w')
        return None

    def buttonbox(self):
        buttons = ttk.Frame(self, padding=(16, 0, 16, 16))
        buttons.pack(fill='x')
        self.save_button = ttk.Button(buttons, text='保存修改', command=lambda: self.choose(True), default=tk.ACTIVE)
        self.save_button.pack(side='left', padx=(0, 8))
        if not self.can_save:
            self.save_button.configure(state='disabled')
        self.discard_button = ttk.Button(buttons, text='不保存', command=lambda: self.choose(False))
        self.discard_button.pack(side='left', padx=(0, 8))
        self.continue_button = ttk.Button(buttons, text='继续编辑', command=self.cancel)
        self.continue_button.pack(side='left')
        self.bind('<Return>', lambda _event: self.choose(True) if self.can_save else None)
        self.bind('<Escape>', self.cancel)

    def choose(self, result):
        self.result = result
        self.cancel()


def ask_unsaved_changes(parent, can_save=True, reason=''):
    """True 保存，False 丢弃，None 继续编辑；关闭窗口视为继续编辑。"""
    return UnsavedChangesDialog(parent, can_save, reason).result


class ReplaceReadingDialog(simpledialog.Dialog):
    def __init__(self, parent, description):
        self.description = description
        super().__init__(parent, title='已有其他读法')

    def body(self, master):
        ttk.Label(master, text=self.description, padding=(16, 14), wraplength=390).pack(anchor='w')

    def buttonbox(self):
        buttons = ttk.Frame(self, padding=(16, 0, 16, 16))
        buttons.pack(fill='x')
        ttk.Button(buttons, text='取消修改', command=self.cancel).pack(side='right')
        ttk.Button(buttons, text='替换已有读法', command=self.ok).pack(side='right', padx=8)
        self.bind('<Escape>', self.cancel)

    def apply(self):
        self.result = True


def ask_replace_reading(parent, description):
    return ReplaceReadingDialog(parent, description).result is True


class ConfirmUsageDialog(simpledialog.Dialog):
    def __init__(self, parent, term, scope, options):
        self.term, self.scope, self.options = term, scope, options
        self.choice = tk.StringVar(parent, value=next(iter(options)) if len(options) == 1 else '')
        super().__init__(parent, title='确认用法')

    def body(self, master):
        body = ttk.Frame(master, padding=(16, 14))
        body.pack(fill='x')
        if len(self.options) == 1:
            question = f'这里的「{self.term}」表示「{next(iter(self.options.values()))}」吗？'
        else:
            question = f'这里的「{self.term}」是哪种用法？'
        ttk.Label(body, text=question, font=('TkDefaultFont', 14, 'bold')).pack(anchor='w')
        if len(self.options) > 1:
            for value, label in self.options.items():
                ttk.Radiobutton(body, text=label, variable=self.choice, value=value,
                                command=self.enable_join).pack(anchor='w', pady=(8, 0))
        where = '本书' if self.scope != '所有书籍' else self.scope
        ttk.Label(body, wraplength=360, text=(
            f'此处将与{where}中相同用法的词组共享读法。其他未确定的位置保持不变。'
            '离开词条时保存。')).pack(anchor='w', pady=(10, 0))

    def buttonbox(self):
        buttons = ttk.Frame(self, padding=(16, 0, 16, 16))
        buttons.pack(fill='x')
        self.join_button = ttk.Button(buttons, text='确认加入', command=self.ok, state='disabled')
        self.join_button.pack(side='right')
        self.initial_focus = ttk.Button(buttons, text='取消', command=self.cancel)
        self.initial_focus.pack(side='right', padx=8)
        self.enable_join()
        self.bind('<Escape>', self.cancel)

    def enable_join(self):
        if self.choice.get() in self.options:
            self.join_button.configure(state='normal')

    def apply(self):
        self.result = self.choice.get()


class DiscardCorrectionDialog(simpledialog.Dialog):
    def body(self, master):
        ttk.Label(master, text='确认原文正确后，将放弃尚未保存的纠音修改。', padding=(16, 14)).pack()

    def buttonbox(self):
        buttons = ttk.Frame(self, padding=16)
        buttons.pack(fill='x')
        ttk.Button(buttons, text='原文正确，放弃修改', command=self.accept).pack(side='left', padx=(0, 8))
        ttk.Button(buttons, text='继续编辑', command=self.cancel).pack(side='left')

    def accept(self):
        self.result = True
        self.cancel()


def ask_discard_correction(parent):
    return DiscardCorrectionDialog(parent, title='确认原文正确').result is True


class DeleteRuleDialog(simpledialog.Dialog):
    def __init__(self, parent, term, discard_edits=False, *, replacement='', scope=''):
        self.term, self.discard_edits = term, discard_edits
        self.replacement, self.scope = replacement, scope
        super().__init__(parent, title='删除词条')

    def body(self, master):
        text = f'删除“{self.term}”的纠音记录？'
        if self.replacement:
            text += f'\n朗读为 {self.replacement}'
        if self.scope:
            text += f'\n适用范围 {self.scope}'
        text += '\n删除后，下次生成时会重新按其余适用规则朗读。'
        if self.discard_edits:
            text += '\n这条词条尚未保存的修改也会放弃。'
        ttk.Label(master, text=text, padding=(16, 14), wraplength=360).pack(anchor='w')

    def buttonbox(self):
        buttons = ttk.Frame(self, padding=(16, 0, 16, 16))
        buttons.pack(fill='x')
        ttk.Button(buttons, text='取消', command=self.cancel).pack(side='right')
        ttk.Button(buttons, text='删除词条', command=self.accept).pack(side='right', padx=(0, 8))
        self.bind('<Escape>', self.cancel)

    def accept(self):
        self.result = True
        self.cancel()


def ask_delete_rule(parent, term, discard_edits=False, *, replacement='', scope=''):
    return DeleteRuleDialog(parent, term, discard_edits, replacement=replacement, scope=scope).result is True


class ReviewChapterDialog(simpledialog.Dialog):
    def __init__(self, parent, chapters, selected):
        self.chapters = chapters
        self.selected = set(selected).intersection(chapters)
        self.visible = []
        super().__init__(parent, title='筛选章节')

    def body(self, master):
        master.columnconfigure(0, weight=1)
        master.rowconfigure(2, weight=1)
        ttk.Label(master, text='搜索章节号或章名').grid(row=0, column=0, sticky='w', padx=12, pady=(10, 4))
        self.query = tk.StringVar(master)
        entry = ttk.Entry(master, textvariable=self.query)
        entry.grid(row=1, column=0, sticky='ew', padx=12, pady=(0, 8))
        self.listing = tk.Listbox(master, selectmode=tk.MULTIPLE, exportselection=False, width=44, height=14)
        self.listing.grid(row=2, column=0, sticky='nsew', padx=(12, 0))
        scroll = ttk.Scrollbar(master, orient='vertical', command=self.listing.yview)
        scroll.grid(row=2, column=1, sticky='ns', padx=(0, 12))
        self.listing.configure(yscrollcommand=scroll.set)
        self.listing.bind('<<ListboxSelect>>', self.remember_selection)
        self.count = tk.StringVar(master)
        ttk.Label(master, textvariable=self.count).grid(row=3, column=0, sticky='w', padx=12, pady=(6, 0))
        self.show_chapters('')
        self.query.trace_add('write', lambda *_args: self.show_chapters(self.query.get().strip().casefold()))
        return entry

    def remember_selection(self, _event=None):
        self.selected.difference_update(self.visible)
        self.selected.update(self.visible[index] for index in self.listing.curselection())
        self.count.set(f'已选 {len(self.selected)} 章' if self.selected else '未选章节时显示全部')

    def show_chapters(self, query):
        self.visible = [chapter for chapter in self.chapters if query in chapter.casefold()]
        self.listing.delete(0, tk.END)
        for chapter in self.visible:
            self.listing.insert(tk.END, chapter[:-4])
        for index, chapter in enumerate(self.visible):
            if chapter in self.selected:
                self.listing.selection_set(index)
        self.remember_selection()

    def buttonbox(self):
        buttons = ttk.Frame(self, padding=(12, 6, 12, 12))
        buttons.pack(fill='x')
        ttk.Button(buttons, text='全部章节', command=self.show_all).pack(side='left')
        ttk.Button(buttons, text='取消', command=self.cancel).pack(side='right')
        ttk.Button(buttons, text='应用筛选', command=self.ok, default=tk.ACTIVE).pack(side='right', padx=(0, 8))
        self.bind('<Return>', self.ok)
        self.bind('<Escape>', self.cancel)

    def apply(self):
        self.remember_selection()
        self.result = frozenset(self.selected)

    def show_all(self):
        self.result = frozenset()
        self.cancel()


class PronunciationPreflightDialog(simpledialog.Dialog):
    def __init__(self, parent, count, running, error):
        self.count, self.running, self.error = count, running, error
        super().__init__(parent, title='生成前检查读音')

    def body(self, master):
        text = ('本书正在检查读音。' if self.running else
                '读音检查未完成，可进入检查页重试。' if self.error else
                f'本书有 {self.count} 组读音可先抽查。')
        ttk.Label(master, text=text+'\n每组先听几句，确认后再生成。', padding=(18, 16), wraplength=360).pack()

    def buttonbox(self):
        buttons = ttk.Frame(self, padding=(18, 0, 18, 16))
        buttons.pack(fill='x')
        ttk.Button(buttons, text='先试听', command=lambda: self.choose('review'), default=tk.ACTIVE).pack(side='left', padx=(0, 8))
        ttk.Button(buttons, text='直接生成', command=lambda: self.choose('generate')).pack(side='left', padx=(0, 8))
        ttk.Button(buttons, text='返回', command=self.cancel).pack(side='left')
        self.bind('<Escape>', self.cancel)
        self.bind('<Return>', lambda _event: self.choose('review'))

    def choose(self, value):
        self.result = value
        self.cancel()


def ask_pronunciation_preflight(parent, count, running=False, error=''):
    return PronunciationPreflightDialog(parent, count, running, error).result
