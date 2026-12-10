"""Design and audition a local Qwen reference voice."""
from pathlib import Path
import platform
from queue import Empty, Queue
import subprocess
import tempfile
import threading
import tkinter as tk
from tkinter import ttk

from models import TTSRequestStopped
from qwen_engine import DESIGN_TEXT

DIMENSIONS = (
    ('音色与人设', ('青年女性', '青年男性', '成熟磁性男中音', '年迈老者', '稚嫩的少女声')),
    ('音域', ('高亢嘹亮', '偏高', '中音区', '低沉浑厚')),
    ('音质', ('略带沙哑', '清澈明亮', '气声偏多', '质感圆润')),
    ('情绪', ('平静', '喜悦', '愤怒', '悲伤', '恐惧', '惊讶')),
    ('语速', ('匀速', '中等偏快', '中等偏慢', '渐快', '渐慢')),
    ('节奏与停顿', ('平稳自然', '可听见呼吸', '句间长停顿', '急促连读')),
)


class VoiceDesignDialog:
    def __init__(self, parent, engine, on_save, *, name='', description='', reference=None,
                 on_delete=None, can_delete=True):
        self.engine = engine
        self.on_save = on_save
        self.temp = tempfile.TemporaryDirectory(prefix='qwen-design-')
        self.sample = Path(reference.filename) if reference else Path(self.temp.name) / 'audition.wav'
        self.events = Queue()
        self.cancel = threading.Event()
        self.busy = False
        self.closing = False
        self.generated_description = description
        self.window = tk.Toplevel(parent)
        title = '编辑音色' if reference else '创建音色'
        self.window.title(title)
        self.window.transient(parent)
        self.window.protocol('WM_DELETE_WINDOW', self.close)
        self.window.minsize(540, 450)
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(0, weight=1)

        panel = ttk.Frame(self.window, padding=18)
        panel.grid(row=0, column=0, sticky='nsew')
        panel.columnconfigure(0, weight=1)
        choices = ttk.Frame(panel)
        choices.grid(row=2, sticky='ew')
        self.choices = []
        for index, (label, options) in enumerate(DIMENSIONS):
            row, col = divmod(index, 2)
            choices.columnconfigure(col, weight=1)
            field = ttk.Frame(choices)
            field.grid(row=row, column=col, sticky='ew', padx=(0, 12), pady=(0, 8))
            ttk.Label(field, text=label, width=10).pack(side='left')
            combo = ttk.Combobox(field, values=('由模型决定', *options), state='readonly', width=14)
            combo.current(0)
            combo.pack(side='left', fill='x', expand=True)
            combo.bind('<<ComboboxSelected>>', self._update_description)
            self.choices.append((label, combo))
        description_row = ttk.Frame(panel)
        description_row.grid(row=3, sticky='ew', pady=(6, 4))
        ttk.Label(description_row, text='声音描述').pack(side='left')
        self.description = tk.Text(panel, width=60, height=4, wrap='word', font='TkDefaultFont')
        self.description.grid(row=4, sticky='ew')
        self.description.insert('1.0', description if reference else '使用清晰自然的普通话朗读有声书旁白。')
        if reference:
            for label, combo in self.choices:
                for value in combo['values'][1:]:
                    if f'{label}为{value}' in description:
                        combo.set(value)
                        break
        sample_panel = ttk.Frame(panel)
        sample_panel.grid(row=5, sticky='ew', pady=(10, 8))
        ttk.Label(sample_panel, text='试听文字').pack(anchor='w', pady=(0, 4))
        self.generated_transcript = reference.transcript if reference else ''
        self.sample_text = tk.Text(sample_panel, width=60, height=4, wrap='word', font='TkDefaultFont')
        self.sample_text.insert('1.0', self.generated_transcript or DESIGN_TEXT)
        self.sample_text.pack(fill='x')
        actions = ttk.Frame(panel)
        actions.grid(row=6, sticky='ew', pady=(0, 10))
        self.play_btn = ttk.Button(actions, text='▶︎ 试听', command=self.play, width=12)
        self.play_btn.pack(side='left')

        name_row = ttk.Frame(panel)
        name_row.grid(row=7, sticky='ew')
        ttk.Label(name_row, text='音色名称').pack(side='left')
        self.name = ttk.Entry(name_row)
        self.name.pack(side='left', fill='x', expand=True, padx=8)
        self.name.insert(0, name)
        self.save_btn = ttk.Button(name_row, text='保存并使用', command=self.save, state='disabled')
        self.save_btn.pack(side='left')
        if on_delete:
            self.delete_btn = ttk.Button(name_row, text='删除音色', command=self.delete)
            self.delete_btn.pack(side='left', padx=(8, 0))
        self.on_delete = on_delete
        self.can_delete = can_delete
        self.task = ''
        self.status = tk.StringVar()
        ttk.Label(panel, textvariable=self.status, wraplength=500).grid(row=8, sticky='w', pady=(6, 0))
        self._set_busy(False)
        self.window.grab_set()
        self.window.focus_set()

    def _update_description(self, event):
        combo = event.widget
        label = next(label for label, field in self.choices if field is combo)
        description = self.description.get('1.0', 'end-1c').strip()
        for value in combo['values'][1:]:
            clause = f'{label}为{value}'
            if clause in description:
                if combo.current() > 0:
                    description = description.replace(clause, f'{label}为{combo.get()}', 1)
                elif f'，{clause}' in description:
                    description = description.replace(f'，{clause}', '', 1)
                elif f'{clause}，' in description:
                    description = description.replace(f'{clause}，', '', 1)
                else:
                    description = description.replace(f'{clause}。', '', 1).replace(clause, '', 1)
                break
        else:
            if combo.current() > 0:
                if description and description[-1] not in '。！？.!?':
                    description += '。'
                description += f'{label}为{combo.get()}。'
        self.description.delete('1.0', 'end')
        self.description.insert('1.0', description)

    def _set_busy(self, busy):
        self.busy = busy
        generating = busy and self.task == 'generate'
        playing = busy and self.task == 'play'
        state = 'normal' if not busy and self.generated_description else 'disabled'
        button_text = '生成中…' if generating else '◼︎ 停止试听' if playing else '▶︎ 试听'
        self.play_btn.configure(text=button_text, state='disabled' if generating else 'normal')
        if self.on_delete:
            self.delete_btn.configure(state='normal' if self.can_delete and not busy else 'disabled')
        self.save_btn.configure(state=state)
        self.description.configure(state='disabled' if busy else 'normal')
        self.sample_text.configure(state='disabled' if busy else 'normal')
        for _, combo in self.choices:
            combo.configure(state='disabled' if busy else 'readonly')

    def _start(self, kind, task, success_message):
        self.task = kind
        self.cancel.clear()
        self._set_busy(True)

        def worker():
            try:
                task()
                self.events.put((not self.cancel.is_set(), '已停止。' if self.cancel.is_set() else success_message))
            except TTSRequestStopped:
                self.events.put((False, '已停止。'))
            except Exception as error:
                self.events.put((False, str(error)))

        threading.Thread(target=worker, daemon=True).start()
        self.window.after(60, self._poll)

    def _poll(self):
        try:
            success, message = self.events.get_nowait()
        except Empty:
            self.window.after(60, self._poll)
            return
        if self.closing:
            self._destroy()
            return
        if success and self.task == 'generate':
            self._play_sample()
            return
        self._set_busy(False)
        self.status.set(message)

    def _generate(self):
        description = self.description.get('1.0', 'end-1c').strip()
        if not description or len(description) > 500:
            self.status.set('请输入 1 到 500 字的声音描述。')
            return
        transcript = self.sample_text.get('1.0', 'end-1c').strip()
        if not transcript:
            self.status.set('请输入试听文字。')
            return
        candidate = Path(self.temp.name) / ('candidate.wav' if self.sample.name != 'candidate.wav' else 'audition.wav')
        candidate.unlink(missing_ok=True)
        self.status.set('正在生成试听音频…')

        def generate_sample():
            self.engine.design(description, candidate, self.cancel, transcript=transcript)
            if not self.cancel.is_set():
                self.sample = candidate
                self.generated_transcript = transcript
                self.generated_description = description

        self._start('generate', generate_sample, '试听已生成。')

    def play(self):
        if self.busy:
            self.stop()
            return
        if self._matches_generated_sample():
            self._play_sample()
        else:
            self._generate()

    def _play_sample(self):
        self.status.set('正在播放…')

        def play_sample():
            command = (['afplay', str(self.sample)] if platform.system() == 'Darwin' else
                       ['ffplay', '-nodisp', '-autoexit', '-loglevel', 'error', str(self.sample)])
            proc = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                while proc.poll() is None:
                    if self.cancel.wait(0.05):
                        raise TTSRequestStopped()
                if proc.returncode:
                    raise RuntimeError('试听播放失败。')
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()

        self._start('play', play_sample, '试听播放完成。')

    def stop(self):
        self.cancel.set()
        self.status.set('正在停止…')

    def _matches_generated_sample(self):
        return (self.sample.is_file() and
                self.description.get('1.0', 'end-1c').strip() == self.generated_description and
                self.sample_text.get('1.0', 'end-1c').strip() == self.generated_transcript)

    def save(self):
        if not self._matches_generated_sample():
            self.status.set('声音描述或试听文字已修改，请先点击「试听」。')
            return
        try:
            self.on_save(self.name.get().strip(), self.generated_description, self.sample, self.generated_transcript)
        except (OSError, ValueError) as error:
            self.status.set(str(error))
            return
        self._destroy()

    def delete(self):
        if self.can_delete and not self.busy and self.on_delete():
            self._destroy()

    def close(self):
        if self.busy:
            self.closing = True
            self.stop()
        else:
            self._destroy()

    def _destroy(self):
        self.temp.cleanup()
        self.window.destroy()
