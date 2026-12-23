"""单章 MP3 重做计划与安全发布；旧文件在新音频成功前保持不变。"""
import os
import re
import tempfile
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import tkinter as tk
from tkinter import simpledialog, ttk

from audio_processor import build_output_path, find_existing_outputs_for_txt, get_original_chapter_number, prepare_reading_text
from pronunciation_guide import MARK
from pronunciation_store import rule_matches, text_hash, validate_synthesis_rules
from ui_dialogs import ask_existing_audio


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
    unverified: bool = False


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


def decode_chapter_source(data):
    # 和首次读取、定位纠音的文本模式一致。文件变化校验仍按原始字节进行。
    return data.decode('utf-8-sig').replace('\r\n', '\n').replace('\r', '\n')


def build_rebuild_plan(directory, out_dir, locations, rules, settings, from_changes=False, *,
                       qwen_options=None, replace_original=False):
    validate_synthesis_rules(rules)
    directory, out_dir = Path(directory).resolve(), Path(out_dir).resolve()
    counts, details, blocked = {}, {}, {}
    pending_updates, unverified = set(), set()
    for item in locations:
        filename = item['source']
        counts[filename] = counts.get(filename, 0) + 1
        details.setdefault(filename, []).extend(item.get('changes', []))
        if item.get('pending_update'):
            pending_updates.add(filename)
        if item.get('unverified'):
            unverified.add(filename)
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
        entries.append(ChapterEntry(filename, source_hash, output, old_fingerprint, count,
                                    filename in pending_updates, filename in unverified))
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
    return decode_chapter_source(data)


def chapter_correction_details(plan, entry, raw):
    from correction_updates import changed_positions

    digest = text_hash(raw)
    changes = [change for change in plan.details.get(entry.filename, []) if change['raw_hash'] == digest]
    if changes:
        return '本次纠音修改', sorted(changes, key=lambda change: change['offset'])
    return '当前生效的纠音', changed_positions(raw, [], plan.rules, entry.filename)


def _reading_label(value):
    return value.replace(MARK, '｜') + '（分词引导）' if MARK in value else value


def change_description(change):
    return f"{_reading_label(change['before'])} → {_reading_label(change['after'])}"


def correction_report(plan, entry, raw, audio_name=None):
    from correction_updates import changed_positions

    heading, changes = chapter_correction_details(plan, entry, raw)
    location = '主音频目录（覆盖原音频）' if plan.replace_original else '纠音备份（另存为纠音版）'
    lines = [f'章节：{entry.filename}', f'对应音频：{audio_name or entry.output.name}',
             f"生成时间：{datetime.now():%Y-%m-%d %H:%M:%S}", f'音频位置：{location}', '']
    effective = changes if heading == '当前生效的纠音' else changed_positions(raw, [], plan.rules, entry.filename)
    # 数字转换等可能让真实替换无法映射回原文行号。按朗读正文补齐这些词，不猜位置。
    normalized = prepare_reading_text(raw, '', False)
    unlocated = Counter((normalized[a:b], rule['replacement']) for a, b, rule in
                        rule_matches(normalized, plan.rules, entry.filename, text_hash(normalized))
                        if rule['enabled'] and not rule.get('use_original') and rule['replacement'] != normalized[a:b])
    unlocated -= Counter((item['term'], item['after']) for item in effective)
    pending = {(change['offset'], change['term'], change['after']): change
               for change in changes if heading == '本次纠音修改'}
    count = len(effective) + sum(unlocated.values())
    if count:
        lines.append(f'当前生效的纠音（{count} 处）')
    else:
        lines.append('本章按原音朗读，没有使用纠音替换或分词引导。')
    for change in effective:
        key = (change['offset'], change['term'], change['after'])
        latest = pending.pop(key, None)
        note = ''
        if latest:
            note = ('（本次新增）' if latest['before'] == change['term']
                    else f"（本次修改，原读法：{_reading_label(latest['before'])}）")
        lines.append(f"第 {change['line']} 行｜{change_description(change)}{note}")
    for (term, value), occurrences in unlocated.items():
        lines.append(f'原文行号不确定｜{term} → {_reading_label(value)}（{occurrences} 处）')
    if pending:
        lines.extend(('', f'本次其他改动（{len(pending)} 处）'))
        for change in pending.values():
            start = change['offset']
            overlaps = any(item['offset'] < start + len(change['term']) and
                           start < item['offset'] + len(item['term']) for item in effective)
            restored = change['after'] == change['term'] and not overlaps and not unlocated
            note = '（恢复原音）' if restored else ''
            lines.append(f"第 {change['line']} 行｜{change_description(change)}{note}")
    return '\n'.join(lines) + '\n'


def backup_pair(plan, entry):
    """上传时靠同名覆盖。只认正式 MP3 文件名，不能改章名或追加版本号。"""
    directory = plan.backup_dir
    if directory.is_symlink():
        raise ValueError('纠音备份目录是链接，请改用普通目录。')
    backup = directory / entry.output.name
    record = directory / (entry.output.stem + '_纠音记录.txt')
    audio_stamp, record_stamp = fingerprint(backup), fingerprint(record)
    if audio_stamp is None and record_stamp is None:
        return backup, record, None, None

    # 只有本章生成的记录才允许覆盖。旧版 TXT 可能在 MP3 被移走后单独留下。
    if record_stamp is not None:
        try:
            with record.open(encoding='utf-8-sig') as stream:
                chapter, audio, date = (stream.readline(512).rstrip('\n') for _ in range(3))
        except UnicodeError:
            chapter = audio = date = ''
        if chapter == f'章节：{entry.filename}' and (
                (audio == f'对应音频：{backup.name}' and date.startswith('生成时间：'))
                or audio.startswith('更新时间：')):
            return backup, record, audio_stamp, record_stamp
    raise ValueError(f'无法确认「纠音备份」中同名文件的来源，已保留原件。请检查 {backup.name} 和 {record.name}。')


def publish_rebuilt_chapter(plan, entry, staged_path, stop_check=lambda: False, *, expected_pair=None):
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
    plan.backup_dir.mkdir(parents=True, exist_ok=True)
    pair = expected_pair or backup_pair(plan, entry)
    backup, record, previous, previous_record = pair
    # 两种方式共用一份最新记录。覆盖时只替换主音频，保留曾经另存的 MP3。
    target = entry.output if plan.replace_original else backup
    create_audio = not plan.replace_original and previous is None
    if plan.backup_dir.is_symlink():
        raise ValueError('纠音备份目录是链接，请改用普通目录。')
    report = correction_report(plan, entry, raw, target.name)
    with tempfile.TemporaryDirectory(prefix='.reading-report-', dir=plan.backup_dir) as folder:
        draft = Path(folder) / 'report.txt'
        draft.write_text(report, encoding='utf-8')
        read_planned_chapter(plan, entry)
        if stop_check():
            raise InterruptedError('已停止，原音频已保留')
        if backup_pair(plan, entry) != pair:
            raise ValueError('纠音版音频或记录已变化，请重新确认后再生成。')
        # 先写记录，最后发布 MP3。回退也可能失败，旧记录放在临时目录外。
        old_report = Path(folder).with_suffix('.txt')
        if previous_record is None:
            os.link(draft, record)
        else:
            os.link(record, old_report)
            try:
                os.replace(draft, record)
            except OSError:
                old_report.unlink()
                raise
        try:
            if create_audio:
                os.link(staged_path, target)
            else:
                os.replace(staged_path, target)
        except OSError:
            if previous_record is None:
                record.unlink()
                raise
            try:
                os.replace(old_report, record)
            except OSError as error:
                raise OSError(f'音频保存失败，原记录无法自动恢复，已保留在 {old_report}') from error
            raise
        if previous_record is not None:
            old_report.unlink()
        if create_audio:
            staged_path.unlink()
    return None if plan.replace_original else backup


class RebuildChaptersDialog(simpledialog.Dialog):
    def __init__(self, parent, plan, app, focus_source=None):
        self.plan, self.app = plan, app
        self.entries = {entry.filename: entry for entry in plan.entries}
        self.selected = set(self.entries)
        if plan.from_changes and (plan.blocked or any(entry.old_fingerprint or entry.pending_update for entry in plan.entries)):
            self.selected = {entry.filename for entry in plan.entries if entry.old_fingerprint and entry.pending_update
                             and not entry.unverified}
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
            if entry.unverified:
                status = '需核对音频'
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
        self.engine_label = ttk.Label(master, text='Edge TTS 需要联网，将发送本次生成章节的朗读正文。' if
                                      self.plan.qwen_options is None else 'Qwen 在本机生成音频。', foreground='#555555')
        self.engine_label.pack(anchor='w', pady=(10, 4))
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
                if entry.unverified:
                    reason = '音频已变动或缺失，无法确认当前读法。请核对文件，需要重新生成时手动勾选。'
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
        self.detail_panel.pack(fill='both', expand=True, before=self.engine_label)
        self.details_table.heading('change', text=heading)
        for index, change in enumerate(changes):
            self.details_table.insert('', 'end', iid=str(index), values=(f"第 {change['line']} 行", change_description(change)))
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
        plan = self.plan.select(self.selected)
        missing = [entry.filename for entry in plan.entries if entry.old_fingerprint is None]
        existing = len(plan.entries) - len(missing)
        if existing:
            try:
                action = ask_existing_audio(self, existing, len(missing))
            finally:
                self.grab_set()
            if action == 'skip' and missing:
                plan = plan.select(missing)
            elif action in ('overwrite', 'archive'):
                plan = replace(plan, replace_original=action == 'overwrite')
            else:
                return False
        self.result = plan
        return True
