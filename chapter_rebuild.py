"""单章 MP3 重做计划与安全发布；旧文件在新音频成功前保持不变。"""
import os
import re
import shutil
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime
from hashlib import sha256
from itertools import count
from pathlib import Path
import tkinter as tk
from tkinter import simpledialog, ttk

from audio_processor import build_output_path, find_existing_outputs_for_txt, get_original_chapter_number
from pronunciation_store import validate_synthesis_rules


ORGANIZED_AUDIO_NOTICE = ('按目标时长生成的合并、拆分 MP3，暂不支持纠音后更新。\n'
                          '当前仅支持每章一个 MP3。纠音仍可保存，并用于之后的转换。\n'
                          '取消勾选只影响之后的转换，不会改变已有音频。')


class UnsupportedAudioLayout(ValueError):
    """可保存纠音，但本轮不能安全重建此输出布局。"""


def fingerprint(path):
    path = Path(path)
    if path.is_symlink():
        raise ValueError('音频是链接文件，请先改用实际文件：' + path.name)
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError('音频位置不是普通文件：' + path.name)
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@dataclass(frozen=True)
class ChapterEntry:
    filename: str
    source_hash: str
    output: Path
    old_fingerprint: tuple | None
    matches: int
    pending_update: bool = False


@dataclass(frozen=True)
class RebuildPlan:
    directory: Path
    out_dir: Path
    entries: tuple
    rules: list
    settings: tuple
    backup_dir: Path
    from_changes: bool = False
    details: dict = field(default_factory=dict)
    blocked: tuple = ()
    qwen_options: tuple | None = None
    replace_original: bool = False

    def select(self, filenames):
        wanted = set(filenames)
        return replace(self, entries=tuple(entry for entry in self.entries if entry.filename in wanted))


def validate_single_chapter_output(out_dir, filename):
    expected = Path(build_output_path(str(out_dir), [filename], 1))
    existing = find_existing_outputs_for_txt(str(out_dir), filename)
    if any(Path(path) != expected for path in existing):
        raise UnsupportedAudioLayout('发现拆分 MP3，暂不支持更新：' + filename)
    number = get_original_chapter_number(filename)
    if number is not None and out_dir.is_dir():
        for path in out_dir.glob('*.mp3'):
            match = re.match(r'^(\d{3,4})-(\d{3,4})\s', path.name)
            if match and int(match[1]) <= number <= int(match[2]):
                raise UnsupportedAudioLayout('发现合并 MP3，暂不支持更新：' + path.name)
    return expected


def read_chapter_source(source):
    if source.is_symlink():
        raise ValueError('原文 TXT 是链接文件')
    try:
        return source.read_bytes()
    except FileNotFoundError as error:
        raise ValueError('原文 TXT 缺失') from error
    except OSError as error:
        raise ValueError('无法读取原文 TXT') from error


def build_rebuild_plan(directory, out_dir, locations, rules, settings, from_changes=False, *,
                       qwen_options=None, replace_original=False):
    validate_synthesis_rules(rules)
    directory, out_dir = Path(directory).resolve(), Path(out_dir).resolve()
    counts, details, blocked = {}, {}, {}
    pending_updates = set()
    for item in locations:
        filename = item['source']
        counts[filename] = counts.get(filename, 0) + 1
        details.setdefault(filename, []).extend(item.get('changes', []))
        if item.get('pending_update'):
            pending_updates.add(filename)
        if item.get('blocked'):
            blocked[filename] = item['blocked']
    entries, outputs = [], set()
    for filename, count in sorted(counts.items()):
        if Path(filename).name != filename or not filename.lower().endswith('.txt'):
            raise ValueError('章节文件名无效')
        if filename in blocked:
            continue
        try:
            source_hash = sha256(read_chapter_source(directory / filename)).hexdigest()
            output = validate_single_chapter_output(out_dir, filename)
            old_fingerprint = fingerprint(output)
        except (OSError, ValueError) as error:
            if not from_changes:
                raise
            blocked[filename] = str(error)
            continue
        if output in outputs:
            raise ValueError('不同章节对应同一个音频文件名，请先整理章节名称')
        outputs.add(output)
        entries.append(ChapterEntry(filename, source_hash, output, old_fingerprint, count, filename in pending_updates))
    if not entries and not blocked:
        raise ValueError('当前词条在本书没有启用的匹配位置')
    return RebuildPlan(directory, out_dir, tuple(entries), deepcopy(rules), tuple(settings),
                       out_dir / '纠音备份', from_changes, deepcopy(details), tuple(sorted(blocked.items())),
                       qwen_options=qwen_options, replace_original=replace_original)


def read_planned_chapter(plan, entry):
    data = read_chapter_source(plan.directory / entry.filename)
    if sha256(data).hexdigest() != entry.source_hash:
        raise ValueError('章节内容已变化，请重新查看匹配位置后重做')
    validate_single_chapter_output(plan.out_dir, entry.filename)
    if fingerprint(entry.output) != entry.old_fingerprint:
        raise ValueError('原音频已变化，请重新确认重做计划')
    return data.decode('utf-8-sig')


def chapter_correction_details(plan, entry, raw):
    from correction_updates import changed_positions
    from pronunciation_store import text_hash

    digest = text_hash(raw)
    changes = [change for change in plan.details.get(entry.filename, []) if change['raw_hash'] == digest]
    if changes:
        return '本次纠音修改', sorted(changes, key=lambda change: change['offset'])
    return '当前生效的纠音', changed_positions(raw, [], plan.rules, entry.filename)


def correction_report(plan, entry, raw):
    from correction_updates import changed_positions

    heading, changes = chapter_correction_details(plan, entry, raw)
    lines = [f'章节：{entry.filename}', f"更新时间：{datetime.now():%Y-%m-%d %H:%M:%S}", '']
    effective = changes if heading == '当前生效的纠音' else changed_positions(raw, [], plan.rules, entry.filename)
    pending = {(change['offset'], change['term'], change['after']): change
               for change in changes if heading == '本次纠音修改'}
    lines.append(f'当前生效的纠音（{len(effective)} 处）')
    for change in effective:
        key = (change['offset'], change['term'], change['after'])
        latest = pending.pop(key, None)
        note = ''
        if latest:
            note = ('（本次新增）' if latest['before'] == change['term']
                    else f"（本次修改，原读法：{latest['before']}）")
        lines.append(f"第 {change['line']} 行｜{change['before']} → {change['after']}{note}")
    if pending:
        lines.extend(('', f'本次其他改动（{len(pending)} 处）'))
        for change in pending.values():
            lines.append(f"第 {change['line']} 行｜{change['before']} → {change['after']}")
    return '\n'.join(lines) + '\n'


def backup_pair_paths(directory, output):
    record_suffix = '_纠音记录.txt'
    for number in count(1):
        revision = '' if number == 1 else f'（{number}）'
        # 为两份文件预留同样的文件名空间，长标题也能用相同前缀。
        limit = 255 - len((revision + record_suffix).encode('utf-8'))
        stem = output.stem.encode('utf-8')[:limit].decode('utf-8', errors='ignore') + revision
        backup = directory / (stem + output.suffix)
        record = directory / (stem + record_suffix)
        if not os.path.lexists(backup) and not os.path.lexists(record):
            return backup, record


def publish_rebuilt_chapter(plan, entry, staged_path, stop_check=lambda: False):
    staged_path = Path(staged_path)
    if not staged_path.is_file() or staged_path.stat().st_size == 0:
        raise ValueError('新音频未完整生成，原音频已保留')
    # 合成期间原文或旧音频可能被外部修改，发布前再次校验。
    raw = read_planned_chapter(plan, entry)
    if stop_check():
        raise InterruptedError('已停止，原音频已保留')
    # stage 目录位于同一输出目录，替换为原文件名，不出现半个正式文件。
    if entry.old_fingerprint is None:
        os.link(staged_path, entry.output)  # 独占创建，不能覆盖确认后新出现的文件。
        staged_path.unlink()
        return None

    report = correction_report(plan, entry, raw)
    plan.backup_dir.mkdir(parents=True, exist_ok=True)
    if plan.backup_dir.is_symlink():
        raise ValueError('纠音备份目录是链接，请改用普通目录。')
    backup, record = backup_pair_paths(plan.backup_dir, entry.output)
    if not plan.replace_original:
        record_created = False
        audio_created = False
        try:
            with record.open('x', encoding='utf-8') as saved:
                record_created = True
                saved.write(report)
            read_planned_chapter(plan, entry)
            if stop_check():
                raise InterruptedError('已停止，原音频已保留')
            os.link(staged_path, backup)
            audio_created = True
            staged_path.unlink()
        except Exception:
            if audio_created:
                backup.unlink(missing_ok=True)
            if record_created:
                record.unlink(missing_ok=True)
            raise
        return backup
    backup_created = False
    try:
        with entry.output.open('rb') as old, backup.open('xb') as saved:
            backup_created = True
            shutil.copyfileobj(old, saved)
        shutil.copystat(entry.output, backup)
    except Exception:
        if backup_created:
            backup.unlink(missing_ok=True)
        raise

    record_created = False
    try:
        with record.open('x', encoding='utf-8') as saved:
            record_created = True
            saved.write(report)
        # 写完备份和记录，再确认原音频仍是刚才校验的版本。
        if fingerprint(entry.output) != entry.old_fingerprint:
            raise ValueError('备份期间原音频发生变化，已停止替换')
        if stop_check():
            raise InterruptedError('已停止，原音频已保留')
        os.replace(staged_path, entry.output)
    except Exception:
        if record_created:
            record.unlink(missing_ok=True)
        raise
    return backup


class RebuildChaptersDialog(simpledialog.Dialog):
    def __init__(self, parent, plan, app, focus_source=None):
        self.plan, self.app = plan, app
        self.entries = {entry.filename: entry for entry in plan.entries}
        self.selected = set(self.entries)
        if plan.from_changes and (plan.blocked or any(entry.old_fingerprint or entry.pending_update for entry in plan.entries)):
            self.selected = {entry.filename for entry in plan.entries if entry.old_fingerprint and entry.pending_update}
        if focus_source is not None:
            self.selected.intersection_update({focus_source})
        self.location_result = None
        self.detail_source = None
        self.visible_changes = []
        self.focus_source = focus_source
        super().__init__(parent, title='生成／更新音频')

    def body(self, master):
        toolbar = ttk.Frame(master)
        toolbar.pack(fill='x', pady=(8, 6))
        ttk.Label(toolbar, text='选择音频章节', font=('TkDefaultFont', 14, 'bold')).pack(side='left')
        select_state = 'normal' if self.entries else 'disabled'
        self.clear_selection_btn = ttk.Button(toolbar, text='全不选', command=lambda: self.set_selection(()), state=select_state)
        self.clear_selection_btn.pack(side='right')
        self.select_all_btn = ttk.Button(toolbar, text='全选', command=lambda: self.set_selection(self.entries), state=select_state)
        self.select_all_btn.pack(side='right', padx=(0, 6))
        frame = ttk.Frame(master)
        frame.pack(fill='both', expand=True)
        self.table = ttk.Treeview(frame, columns=('chapter', 'output', 'action'), show='tree headings', height=min(7, max(3, len(self.plan.entries)+len(self.plan.blocked))), selectmode='browse')
        self.table.heading('#0', text='选择')
        self.table.column('#0', width=48, stretch=False)
        for key, label, width in [('chapter', '原文章节', 210), ('output', '音频文件', 240), ('action', '状态', 150)]:
            self.table.heading(key, text=label)
            self.table.column(key, width=width, anchor='w')
        self.table.pack(side='left', fill='both', expand=True)
        scrollbar = ttk.Scrollbar(frame, orient='vertical', command=self.table.yview)
        scrollbar.pack(side='right', fill='y')
        self.table.configure(yscrollcommand=scrollbar.set)
        for entry in self.plan.entries:
            image = self.app.checkbox_checked_image if entry.filename in self.selected else self.app.checkbox_unchecked_image
            if entry.old_fingerprint is None:
                status = '首次生成'
            else:
                status = '待更新' if entry.pending_update else '手动重录'
            self.table.insert('', 'end', iid=entry.filename, image=image,
                              values=(Path(entry.filename).stem, entry.output.name, status))
        for name, reason in self.plan.blocked:
            status = '暂不支持更新' if '暂不支持更新' in reason else reason.partition('：')[0]
            self.table.insert('', 'end', iid=name, values=(Path(name).stem, '—', status))
        self.table.bind('<Button-1>', self.toggle)
        self.table.bind('<space>', self.toggle_selected)
        self.table.bind('<<TreeviewSelect>>', self.show_details)
        self.detail_label = tk.StringVar()
        ttk.Label(master, textvariable=self.detail_label, wraplength=650).pack(anchor='w', pady=(8, 4))
        self.detail_panel = ttk.Frame(master)
        detail_frame = ttk.Frame(self.detail_panel)
        detail_frame.pack(fill='both', expand=True)
        self.details_table = ttk.Treeview(detail_frame, columns=('line', 'change'), show='headings', height=3, selectmode='browse')
        self.details_table.heading('line', text='位置')
        self.details_table.column('line', width=85, stretch=False)
        self.details_table.heading('change', text='纠音')
        self.details_table.column('change', width=525)
        self.details_table.pack(side='left', fill='both', expand=True)
        detail_scroll = ttk.Scrollbar(detail_frame, orient='vertical', command=self.details_table.yview)
        detail_scroll.pack(side='right', fill='y')
        self.details_table.configure(yscrollcommand=detail_scroll.set)
        self.locate_btn = ttk.Button(self.detail_panel, text='返回原文查看这处', command=self.locate_change, state='disabled')
        self.locate_btn.pack(anchor='e', pady=(4, 0))
        self.details_table.bind('<<TreeviewSelect>>', lambda _event: self.locate_btn.configure(
            state='normal' if self.details_table.selection() else 'disabled'))
        self.backup_label = ttk.Label(master, text='已有音频的章节会把新版 MP3 和纠音记录存入“纠音备份”，主目录的音频保留。', wraplength=620)
        self.backup_label.pack(anchor='w', pady=(10, 4))
        ttk.Label(master, text='Edge TTS 需要联网，将发送勾选章节的朗读正文。', foreground='#555555').pack(anchor='w')
        self.message = tk.StringVar(value=self.selection_summary())
        ttk.Label(master, textvariable=self.message).pack(anchor='w', pady=5)
        rows = self.table.get_children()
        if rows:
            source = self.focus_source if self.focus_source in rows else rows[0]
            self.table.selection_set(source)
            self.table.see(source)
            self.show_details()
        return self.table

    def selection_summary(self):
        return f'已选择 {len(self.selected)} 章' + (f'；另有 {len(self.plan.blocked)} 章暂不可处理，记录会保留。' if self.plan.blocked else '')

    def show_details(self, _event=None):
        rows = self.table.selection()
        name = rows[0] if rows else None
        if name == self.detail_source:
            return
        self.detail_source = name
        for row in self.details_table.get_children():
            self.details_table.delete(row)
        changes = []
        reason = dict(self.plan.blocked).get(name, '')
        heading = '本次纠音修改'
        if name in self.entries:
            try:
                entry = self.entries[name]
                raw = read_planned_chapter(self.plan, entry)
                heading, changes = chapter_correction_details(self.plan, entry, raw)
            except (OSError, ValueError) as error:
                reason = str(error)
        elif reason and (self.plan.directory / name).is_file() and not (self.plan.directory / name).is_symlink():
            changes = self.plan.details.get(name, [])
        self.visible_changes = changes
        self.detail_label.set(reason or (f'{Path(name).stem} · {len(changes)} 处' if changes else
                                        '本章没有可定位的纠音明细。' if name else ''))
        if not changes:
            self.detail_panel.pack_forget()
            return
        self.detail_panel.pack(fill='both', expand=True, before=self.backup_label)
        self.details_table.heading('change', text=heading)
        for index, change in enumerate(changes):
            self.details_table.insert('', 'end', iid=str(index), values=(f"第 {change['line']} 行", f"{change['before']} → {change['after']}"))
        self.details_table.selection_set('0')
        self.locate_btn.configure(state='normal')

    def locate_change(self):
        rows, positions = self.table.selection(), self.details_table.selection()
        if rows and rows[0] == self.detail_source and positions:
            self.location_result = dict(self.visible_changes[int(positions[0])], source=rows[0])
            self.cancel()

    def set_selection(self, filenames):
        selected = self.entries.keys() & set(filenames)
        for filename in self.selected ^ selected:
            image = self.app.checkbox_checked_image if filename in selected else self.app.checkbox_unchecked_image
            self.table.item(filename, image=image)
        self.selected = selected
        self.message.set(self.selection_summary())
        self.generate_btn.configure(state='normal' if selected else 'disabled')

    def flip(self, filename):
        if filename in self.entries:
            self.set_selection(self.selected ^ {filename})

    def toggle(self, event):
        row = self.table.identify_row(event.y)
        if row and self.table.identify_column(event.x) == '#0':
            self.flip(row)
            return 'break'

    def toggle_selected(self, _event=None):
        for row in self.table.selection():
            self.flip(row)
        return 'break'

    def buttonbox(self):
        frame = ttk.Frame(self, padding=12)
        frame.pack(fill='x')
        self.generate_btn = ttk.Button(frame, text='开始生成音频', command=self.ok, state='normal' if self.selected else 'disabled')
        self.generate_btn.pack(side='right')
        ttk.Button(frame, text='继续纠音', command=self.cancel).pack(side='right', padx=8)
        self.bind('<Escape>', self.cancel)

    def validate(self):
        if not self.selected:
            self.message.set('请至少勾选一章。')
            return False
        return True

    def apply(self):
        self.result = self.plan.select(self.selected)
