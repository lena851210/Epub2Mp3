"""TXT 就绪后的本地读音预检；扫描线程不访问 Tk 或语音服务。"""
import hashlib
import queue
import threading
from pathlib import Path

from pronunciation_memory import review_history, review_settings
from pronunciation_keywords import KeywordStore
from pronunciation_review_store import ReviewStore
from pronunciation_scan_dialog import scan_book_groups, sample_review


def pending_samples(samples):
    return [row for row in samples if not row['done'] and not row['remembered']]


def pending_auditions(groups, rules, directory, confirmed, history=None, *, keywords=None):
    return pending_samples(sample_review(groups, rules, directory, confirmed, history, keywords=keywords).samples)


class PronunciationPreflight:
    def __init__(self, app):
        self.app = app
        self.directory, self.signature, self.dismissed = '', '', ''
        self.groups, self.running, self.error = [], False, ''
        self.cancel = threading.Event()
        self.events, self.revision, self.job = queue.Queue(), 0, None

    def clear(self):
        self.cancel.set()
        self.revision += 1
        if self.job is not None:
            self.app.root.after_cancel(self.job)
            self.job = None
        self.directory, self.groups, self.signature = '', [], ''
        self.running, self.error = False, ''
        if hasattr(self.app, 'pronunciation_btn'):
            self.app.pronunciation_btn.configure(text='读音纠正…')

    def start(self, directory, entries):
        self.clear()
        self.directory = str(Path(directory).resolve())
        self.cancel = threading.Event()
        revision, cancel = self.revision, self.cancel
        texts = [(item['filename'], item['text'].removeprefix('\ufeff'))
                 for item in entries if item['text'] is not None]
        digest = hashlib.sha256()
        digest.update(self.directory.encode())
        settings = review_settings(self.app)
        store = self.app.pronunciation_store
        digest.update(settings[0].encode())
        for name, text in texts:
            digest.update(name.encode()+b'\0'+hashlib.sha256(text.encode()).digest())
        self.signature = digest.hexdigest()
        self.running = True
        self.update_button()
        def worker():
            try:
                history = review_history(store.load(), *settings, directory=directory)
                groups = scan_book_groups(directory, cancel=cancel, texts=texts, history=history, engine=settings[0])
                self.events.put((revision, groups, ''))
            except Exception as error:
                self.events.put((revision, [], str(error)))
        threading.Thread(target=worker, daemon=True, name='pronunciation-preflight').start()
        self.job = self.app.root.after(100, self.poll)

    def poll(self):
        self.job = None
        while True:
            try:
                revision, groups, error = self.events.get_nowait()
            except queue.Empty:
                break
            if revision != self.revision:
                continue
            self.groups, self.error, self.running = groups, error, False
            self.update_button()
            editor = getattr(self.app, 'pronunciation_dialog', None)
            if editor is not None:
                self.update_editor(editor)
        if self.running:
            self.job = self.app.root.after(100, self.poll)

    def update_editor(self, editor):
        if (self.running or not editor.window.winfo_exists()
                or str(Path(editor.directory).resolve()) != self.directory
                or editor.check_panel.running
                or editor.check_panel.preflight_signature == self.signature):
            return
        if editor.dirty() or editor.busy:
            editor.status.set('正文检查结果已更新；处理当前修改后可重新打开检查。')
            return
        editor.check_panel.preflight_signature = self.signature
        if self.error:
            editor.check_panel.failed = True
            editor.check_panel.status.set('检查未完成：'+self.error)
            editor.check_panel.refresh_empty()
        else:
            editor.check_panel.set_groups(self.groups)

    def pending(self):
        if not self.directory or self.running or self.error:
            return []
        rules = self.app.pronunciation_store.load()
        confirmed = ReviewStore(self.app.pronunciation_store.path.with_name('pronunciation_reviews.json')).confirmed(self.directory)
        settings = review_settings(self.app)
        history = review_history(rules, *settings, directory=self.directory)
        positions = self.app.pronunciation_store.path.with_name('pronunciation_keywords.json')
        keywords = KeywordStore(positions, self.directory, settings[0])
        return pending_auditions(self.groups, rules, self.directory, confirmed, history, keywords=keywords)

    def update_button(self, count=None):
        if self.running:
            label = '读音检查中…'
        elif self.error:
            label = '读音检查未完成…'
        else:
            try:
                if count is None:
                    count = len(self.pending())
                label = f'读音抽查 · {count} 组…' if count else '读音纠正…'
            except (OSError, ValueError):
                label = '读音纠正…'
        self.app.pronunciation_btn.configure(text=label)

    def before_generation(self):
        """只在正常生成前提示；用户可直接生成，本次相同正文不重复询问。"""
        if not self.directory or str(Path(self.app.txt_dir.get()).resolve()) != self.directory:
            return True
        if self.dismissed == self.signature:
            return True
        try:
            count = len(self.pending())
        except (OSError, ValueError):
            return True  # 正常生成入口会显示词库读取错误，避免覆盖原有校验。
        if not self.running and not self.error and not count:
            return True
        from ui_dialogs import ask_pronunciation_preflight
        choice = ask_pronunciation_preflight(self.app.root, count, self.running, self.error)
        if choice == 'generate':
            self.dismissed = self.signature
            return True
        if choice == 'review':
            self.app.open_pronunciation_manager()
            editor = getattr(self.app, 'pronunciation_dialog', None)
            if editor is not None and str(Path(editor.directory).resolve()) == self.directory:
                editor.notebook.select(editor.check_tab)
        return False
