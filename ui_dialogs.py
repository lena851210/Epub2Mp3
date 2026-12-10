"""桌面确认提示：按钮直接描述动作，不依赖系统的 Yes/No 翻译。"""
import tkinter as tk
from tkinter import simpledialog, ttk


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
