# -*- coding: utf-8 -*-
"""
文件列表管理与目录监测模块
"""

import os
import re
import platform
import subprocess
import threading
import tkinter as tk

from audio_processor import build_output_path, find_existing_outputs_for_txt, get_original_chapter_number


def display_txt_name(filename: str) -> str:
    """仅在列表中隐藏 TXT 后缀，不改变真实文件名。"""
    name = os.path.basename(filename or "")
    return os.path.splitext(name)[0] if name.lower().endswith(".txt") else name


def display_task_status(status_text: str) -> str:
    """把内部任务状态转换为简洁的用户可见文案。"""
    status = (status_text or "").strip().lstrip("✅").strip()
    if not status or status == "待处理" or status.startswith("等待合并"):
        return "等待处理"
    if status.startswith("检查中"):
        return "正在检查"
    if status.startswith("正在重试"):
        return status
    if status.startswith("已完成"):
        return "✅ 已完成"
    if status.startswith("已存在") or status.startswith("跳过"):
        return "↪ 已跳过"
    if status.startswith("已中断"):
        return "■ 已停止"
    if status.startswith("失败") or "合成失败" in status:
        return "❌ 生成失败"
    if status.startswith(("准备合成", "合成中")):
        return "正在生成语音"
    if status.startswith(("合并中", "合并音频", "导出 MP3", "正在写入书籍信息")):
        return "正在合成"
    return status


def display_task_progress(status_text: str) -> str:
    """从内部状态中提取可靠的当前步骤，供进度列展示。"""
    match = re.search(r"[（(]\s*(\d+)\s*/\s*(\d+)\s*[）)]", status_text or "")
    return f"{match.group(1)} / {match.group(2)}" if match else ""


def resolve_scanned_selection(current: bool, scanned: bool, user_overridden: bool) -> bool:
    """后台音频检查不得覆盖用户已经明确做出的选择。"""
    return current if user_overridden else scanned


PENDING_AUDIO_STATUS = '待更新…'
CHAPTER_COLUMNS = {
    "name": "章节", "est": "预估时长", "size": "大小(KB)", "chars": "字数",
    "status": "状态", "progress": "进度",
}
CHAPTER_STATUS_ORDER = (
    "正在处理", "本轮排队", "待更新", "失败 / 停止", "未生成", "已生成", "已跳过", "正在检查",
)
CHAPTER_STATUS_FILTERS = (
    "全部状态", "本轮任务", "正在处理", "待更新", "失败 / 停止", "未生成", "已生成", "已跳过",
)


def chapter_sort_key(filename: str):
    stem = display_txt_name(filename).strip()
    match = re.match(r"^\s*(\d{1,4})(?:-(\d{1,4}))?[\s_-]*(.*)$", stem)
    if match:
        return (int(match[1]), int(match[2] or 0), match[3].strip(), filename)
    return (10**9, 0, stem, filename)


def chapter_status_group(status: str) -> str:
    if "待更新" in status:
        return "待更新"
    if status.startswith("正在检查"):
        return "正在检查"
    if status.startswith(("正在", "新音频已生成")):
        return "正在处理"
    if status in {"本轮排队", "等待处理"}:
        return "本轮排队"
    if status.startswith(("❌", "■")):
        return "失败 / 停止"
    if status.startswith("↪"):
        return "已跳过"
    return "已生成" if status == "已生成" else "未生成"


def chapter_number_value(column: str, value: str):
    """用秒数、数值或完成比例排序，空值排在最后。"""
    try:
        if column == "est":
            seconds = 0
            for part in value.split(":"):
                seconds = seconds * 60 + int(part)
            return seconds
        if column == "progress":
            if value.endswith("%"):
                return float(value[:-1]) / 100
            done, total = value.split("/")
            return int(done) / int(total)
        return float(value)
    except (ValueError, ZeroDivisionError):
        return None


class FileManagerMixin:
    """文件列表、目录监测、选择状态相关方法"""

    def setup_chapter_view(self):
        self._chapter_sort = ("name", False)
        self._chapter_filter = "全部状态"
        self._chapter_task_files = set()
        self._chapter_view_job = None
        self._chapter_column_drag = None
        self._chapter_selection_anchor = None
        self._chapter_single_click = None
        self.files_tree.bind("<B1-Motion>", self.drag_chapter_column)
        self.files_tree.bind("<ButtonRelease-1>", self.finish_chapter_column_drag)
        self.chapter_status_menu = tk.Menu(self.files_tree, tearoff=False)
        self.chapter_filter_choice = tk.StringVar(master=self.files_tree, value=self._chapter_filter)
        for column in CHAPTER_COLUMNS:
            command = self.open_chapter_status_menu if column == "status" else lambda col=column: self.sort_chapter_view(col)
            self.files_tree.heading(column, command=command)
        self.chapter_status_menu.add_command(label="排序 · 正在处理优先", command=lambda: self.sort_chapter_view("status", False))
        self.chapter_status_menu.add_command(label="排序 · 反向", command=lambda: self.sort_chapter_view("status", True))
        self.chapter_status_menu.add_separator()
        for label in CHAPTER_STATUS_FILTERS:
            self.chapter_status_menu.add_radiobutton(
                label=label, variable=self.chapter_filter_choice, value=label,
                command=lambda value=label: self.set_chapter_filter(value),
            )
        self.update_chapter_headings()

    def open_chapter_status_menu(self):
        tree = self.files_tree
        x, y = tree.winfo_pointerxy()
        try:
            self.chapter_status_menu.tk_popup(x, y)
        finally:
            self.chapter_status_menu.grab_release()

    def update_chapter_headings(self):
        sort_column, descending = self._chapter_sort
        for column, label in CHAPTER_COLUMNS.items():
            if column == sort_column:
                label += " ↓" if descending else " ↑"
            if column == "status":
                label += " ▾" if self._chapter_filter == "全部状态" else f" ▾ {self._chapter_filter}"
            self.files_tree.heading(column, text=label)

    def sort_chapter_view(self, column, descending=None):
        if descending is None:
            descending = self._chapter_sort == (column, False)
        self._chapter_sort = (column, descending)
        self.update_chapter_headings()
        self.refresh_chapter_view()
        self.files_tree.yview_moveto(0)

    def set_chapter_filter(self, label):
        if label not in CHAPTER_STATUS_FILTERS:
            label = "全部状态"
        self._chapter_filter = label
        self.chapter_filter_choice.set(label)
        self.update_chapter_headings()
        self.refresh_chapter_view()
        self.files_tree.yview_moveto(0)

    def queue_chapter_view_refresh(self, *columns):
        """合并后台状态刷新，避免随动画或每个扫描结果重排。"""
        needs_refresh = (not columns or self._chapter_sort[0] in columns
                         or ("status" in columns and self._chapter_filter not in {"全部状态", "本轮任务"}))
        if needs_refresh and self._chapter_view_job is None:
            self._chapter_view_job = self.root.after(50, self.refresh_chapter_view)

    def refresh_chapter_view(self):
        if self._chapter_view_job is not None:
            self.root.after_cancel(self._chapter_view_job)
            self._chapter_view_job = None
        tree = self.files_tree
        column, descending = self._chapter_sort
        status_filter = self._chapter_filter
        files = list(self.selection_states)  # 始终保留加载时的章节顺序。
        if status_filter == "本轮任务":
            files = [name for name in files if name in self._chapter_task_files]
        groups = {}
        if column == "status" or status_filter not in {"全部状态", "本轮任务"}:
            groups = {name: chapter_status_group(tree.set(name, "status")) for name in files}
        if status_filter not in {"全部状态", "本轮任务"}:
            files = [name for name in files if groups[name] == status_filter]
        if column == "name":
            if descending:
                files.reverse()
        elif column == "status":
            files.sort(key=lambda name: CHAPTER_STATUS_ORDER.index(groups[name]), reverse=descending)
        else:
            numeric = {name: chapter_number_value(column, tree.set(name, column)) for name in files}
            present = [name for name in files if numeric[name] is not None]
            present.sort(key=numeric.__getitem__, reverse=descending)
            files = present + [name for name in files if numeric[name] is None]
        if tuple(files) != tree.get_children():
            tree.set_children("", *files)
        self.update_selection_info()

    def show_chapter_task(self, files, *, focus):
        self._chapter_task_files = set(files)
        for name in files:
            if self.files_tree.exists(name):
                self.files_tree.set(name, "status", "本轮排队")
                self.files_tree.set(name, "progress", "—")
        if focus:
            self._chapter_sort = ("status", False)
            self.set_chapter_filter("本轮任务")
        else:
            self.refresh_chapter_view()

    def finish_chapter_view(self):
        """异常退出时，清除仍显示为处理中或排队的章节。"""
        for name in self._chapter_task_files.intersection(self.selection_states):
            status = self.files_tree.set(name, "status")
            if chapter_status_group(status) in {"本轮排队", "正在处理"}:
                self.spinner_active.pop(name, None)
                self.files_tree.set(name, "status", "■ 已停止" if self.stop_flag else "❌ 生成失败")
                self.files_tree.set(name, "progress", "—")
        self.queue_chapter_view_refresh("status", "progress")

    def _get_dir_snapshot(self):
        """获取当前 TXT 目录快照，用于检测外部变化"""
        directory = self.txt_dir.get().strip()
        if not directory:
            return ("", False, ())

        if not os.path.isdir(directory):
            return (directory, False, ())

        try:
            txt_files = []
            for filename in sorted(f for f in os.listdir(directory) if f.lower().endswith('.txt')):
                try:
                    info = os.stat(os.path.join(directory, filename))
                    txt_files.append((filename, info.st_size, info.st_mtime_ns))
                except OSError:
                    txt_files.append((filename, None, None))
        except Exception:
            txt_files = []

        return (directory, True, tuple(txt_files))

    def _refresh_dir_snapshot(self):
        """刷新目录快照"""
        self.last_dir_snapshot = self._get_dir_snapshot()

    def _start_dir_watch(self):
        """启动目录轮询监测"""
        self._refresh_dir_snapshot()
        self._schedule_dir_watch()

    def _schedule_dir_watch(self):
        """定时检查目录变化"""
        if self.dir_watch_job is not None:
            try:
                self.root.after_cancel(self.dir_watch_job)
            except Exception:
                pass

        self.dir_watch_job = self.root.after(1500, self._poll_dir_changes)

    def _poll_dir_changes(self):
        """轮询检测当前 TXT 目录是否变化"""
        try:
            current_snapshot = self._get_dir_snapshot()
            if current_snapshot != self.last_dir_snapshot:
                previous_snapshot = self.last_dir_snapshot
                self.last_dir_snapshot = current_snapshot
                self._handle_dir_change(current_snapshot, previous_snapshot)
            self.refresh_home_audio_updates()
        finally:
            self._schedule_dir_watch()

    def _handle_dir_change(self, snapshot, previous_snapshot=None):
        """处理目录变化"""
        directory, exists, txt_files = snapshot

        if not directory:
            self._clear_file_list_ui('当前目录未加载')
            return

        if not exists:
            self._clear_file_list_ui("当前TXT目录不存在或已被删除")
            self.set_status("检测到当前TXT目录已不存在")
            return

        if exists and not txt_files:
            self.load_file_list(directory)
            self.set_status("检测到当前目录中的TXT文件已发生变化")
            return

        same_files = (previous_snapshot is not None and previous_snapshot[:2] == snapshot[:2]
                      and tuple(item[0] for item in previous_snapshot[2]) == tuple(item[0] for item in txt_files))
        self.load_file_list(directory, preserve_selection=same_files)
        self.set_status("检测到TXT目录内容已更新")

    def _clear_file_list_ui(self, info_text: str):
        """清空文件列表 UI 状态"""
        self._chapter_selection_anchor = None
        self._chapter_single_click = None
        self.files_tree.delete(*self.selection_states)
        self.selection_states.clear()
        self._chapter_task_files.clear()
        self.set_chapter_filter("全部状态")
        self._audio_check_running = False
        self._manual_selection_overrides = set()
        self.file_chars.clear()
        self._home_update_rows = set()
        self._home_update_stamp = None
        self._loaded_audio_directory = None

        self.files_info_var.set(info_text)
        if hasattr(self, 'pronunciation_preflight'):
            self.pronunciation_preflight.clear()
        self.update_action_buttons_state()

    def refresh_txt_dir_state(self) -> bool:
        """
        重新检查当前 TXT 目录是否仍有效。
        返回 True 表示目录有效且至少有一个 TXT 文件；
        返回 False 表示目录无效或没有 TXT，并同步刷新界面状态。
        """
        directory = self.txt_dir.get().strip()

        if not directory or not os.path.isdir(directory):
            self._clear_file_list_ui("当前TXT目录不存在或已被删除")
            self._refresh_dir_snapshot()
            return False

        txt_files = [f for f in os.listdir(directory) if f.lower().endswith(".txt")]
        if not txt_files:
            self.load_file_list(directory)
            self.update_action_buttons_state()
            self._refresh_dir_snapshot()
            return False

        self._refresh_dir_snapshot()
        return True

    def update_action_buttons_state(self):
        """根据当前 TXT 列表状态，更新操作按钮启用/禁用状态"""
        try:
            directory = self.txt_dir.get().strip()
            has_txt_dir = bool(directory and os.path.isdir(directory))
            has_files_in_tree = bool(self.selection_states)

            has_real_txt_files = False
            if has_txt_dir:
                try:
                    has_real_txt_files = any(
                        f.lower().endswith(".txt") for f in os.listdir(directory)
                    )
                except Exception:
                    has_real_txt_files = False

            is_generating = bool(getattr(self, "is_generating", False))
            is_importing_epub = bool(getattr(self, "is_importing_epub", False))
            can_start = (
                has_txt_dir
                and has_files_in_tree
                and has_real_txt_files
                and not is_generating
                and not is_importing_epub
            )

            if hasattr(self, "start_btn"):
                self._set_primary_button_state(self.start_btn, can_start)

            if hasattr(self, "stop_btn"):
                self.stop_btn.configure(
                    state=("normal" if is_generating else "disabled")
                )
            if hasattr(self, 'correction_folder_btn'):
                if has_txt_dir and self.correction_audio_folder() is not None:
                    self.correction_folder_btn.pack(side='left', padx=(8, 0))
                else:
                    self.correction_folder_btn.pack_forget()
            if hasattr(self, "import_epub_btn"):
                self._set_primary_button_state(
                    self.import_epub_btn,
                    not is_generating and not is_importing_epub
                )
            if hasattr(self, 'pronunciation_btn'):
                self.pronunciation_btn.configure(state='disabled' if is_importing_epub else 'normal')
            for name in ('txt_dir_entry', 'txt_dir_btn', 'merge_check', 'target_duration_spin'):
                widget = getattr(self, name, None)
                if widget is not None:
                    widget.configure(state='disabled' if is_generating else 'normal')

        except Exception:
            pass

    def load_file_list(self, directory: str, preserve_selection: bool = False):
        """快速加载 TXT 文件列表；音频存在性检查异步进行，避免界面卡顿"""
        self._load_token = getattr(self, "_load_token", 0) + 1
        load_token = self._load_token
        previous_selection = dict(self.selection_states) if preserve_selection else {}
        task_rows = {}
        if directory != getattr(self, "_loaded_audio_directory", None):
            self._chapter_selection_anchor = None
            if not self.is_generating and hasattr(self, '_apply_latest_book_voice'):
                self._apply_latest_book_voice(prompt=False)
            self._chapter_task_files.clear()
            self.set_chapter_filter("全部状态")
        elif self.is_generating:
            task_rows = {
                name: (self.files_tree.set(name, "status"), self.files_tree.set(name, "progress"))
                for name in self._chapter_task_files.intersection(self.selection_states)
            }
        self._home_update_rows = set()
        self._home_update_stamp = None
        self._loaded_audio_directory = directory

        self._chapter_single_click = None
        self.files_tree.delete(*self.selection_states)
        self.selection_states.clear()
        self._audio_check_running = False
        self._manual_selection_overrides = set(previous_selection)
        self.file_chars.clear()

        if not os.path.isdir(directory):
            self.files_info_var.set("当前目录无效")
            if hasattr(self, 'pronunciation_preflight'):
                self.pronunciation_preflight.clear()
            self.update_action_buttons_state()
            self._refresh_dir_snapshot()
            return

        all_txt = [f for f in os.listdir(directory) if f.lower().endswith(".txt")]

        files = sorted(all_txt, key=chapter_sort_key)
        if not files:
            self.files_info_var.set("该目录下没有 TXT 文件")
            if hasattr(self, 'pronunciation_preflight'):
                self.pronunciation_preflight.clear()
            self.update_action_buttons_state()
            self._refresh_dir_snapshot()
            return

        # 重置“正在异步检查”状态
        self._audio_check_running = True
        self._audio_check_total = len(files)
        self._audio_check_done = 0

        preflight = getattr(self, 'pronunciation_preflight', None)
        preflight_entries = []

        # 第一步：先快速显示列表，不做耗时音频检查
        for idx, fname in enumerate(files):
            full_path = os.path.join(directory, fname)

            try:
                size_kb = os.path.getsize(full_path) / 1024.0
                size_str = f"{size_kb:.1f}"
            except Exception:
                size_str = "-"

            text = self.read_text_file(full_path)
            if preflight is not None:
                preflight_entries.append(dict(filename=fname, text=text))
            chars = self.duration_estimator.count_chars(text) if text is not None else 0

            self.file_chars[fname] = chars
            est_str = self.estimate_duration_str(chars)

            iid = fname

            # 初始状态：未决定是否勾选
            self.selection_states[iid] = previous_selection.get(iid, False)

            tag = "oddrow" if idx % 2 else "evenrow"

            status, progress = task_rows.get(iid, ("正在检查", ""))
            self.files_tree.insert(
                "", "end", iid=iid,
                image=(self.checkbox_checked_image if self.selection_states[iid] else self.checkbox_unchecked_image),
                values=(
                    display_txt_name(fname),
                    est_str,
                    size_str,
                    str(chars),
                    status,
                    progress,
                ),
                tags=(tag,)
            )

        if preflight is not None:
            preflight.start(directory, preflight_entries)

        # 顶部先显示“检查中”
        self.refresh_chapter_view()
        self.update_action_buttons_state()
        self._refresh_dir_snapshot()

        # 先把界面渲染出来，再异步扫描
        self.root.after(50, lambda: self._start_async_audio_status_check(directory, files, load_token))

    def _start_async_audio_status_check(self, directory: str, files, load_token: int):
        """启动后台线程，异步检查哪些 TXT 已有正式音频"""
        updates = getattr(self, 'audio_update_store', None)
        dictionary = getattr(self, 'pronunciation_store', None)

        def worker():
            try:
                out_dir = ""
                try:
                    out_dir = self.get_audio_output_dir()
                except Exception:
                    out_dir = ""

                total = len(files)
                # 合并音频在正式文件名里标注涵盖的章节范围。
                merged_chapters = set()
                if out_dir and os.path.isdir(out_dir):
                    try:
                        with os.scandir(out_dir) as outputs:
                            for output in outputs:
                                match = re.match(r'^(\d{3,4})-(\d{3,4})\s.*\.mp3$', output.name, re.IGNORECASE)
                                if match and output.is_file():
                                    merged_chapters.update(range(int(match[1]), int(match[2]) + 1))
                    except OSError:
                        pass

                for idx, fname in enumerate(files, 1):
                    if load_token != getattr(self, "_load_token", None):
                        return

                    try:
                        existing_outputs = find_existing_outputs_for_txt(out_dir, fname) if out_dir else []
                        has_audio = bool(existing_outputs) or get_original_chapter_number(fname) in merged_chapters
                    except OSError:
                        has_audio = False
                    status_text = "已生成" if has_audio else "未生成"
                    is_selected = not has_audio

                    self.root.after(
                        0,
                        lambda f=fname, st=status_text, sel=is_selected, i=idx, t=total, token=load_token:
                            self._apply_audio_check_result(f, st, sel, i, t, token)
                    )

                if (updates and dictionary and out_dir and load_token == getattr(self, '_load_token', None)):
                    # 加载书籍或切换引擎时复查一次，不在每次界面轮询时读取正文。
                    updates.refresh_targets(directory, out_dir, dictionary.load)
                self.root.after(
                    0,
                    lambda token=load_token: self._finish_async_audio_status_check(token)
                )

            except Exception:
                self.root.after(
                    0,
                    lambda token=load_token: self._finish_async_audio_status_check(token)
                )

        threading.Thread(target=worker, daemon=True).start()

    def _apply_audio_check_result(self, iid: str, status_text: str, is_selected: bool, idx: int, total: int, token: int):
        """把后台检查结果应用到界面"""
        if token != getattr(self, "_load_token", None):
            return

        if not self.files_tree.exists(iid):
            return

        click = self._chapter_single_click
        if click and click[0] == iid and not click[2]:
            # 如果随后的双击撤销勾选，仍应采用这次后台检查的结果。
            self._chapter_single_click = (iid, is_selected, False, click[3])
        self.selection_states[iid] = resolve_scanned_selection(
            self.selection_states.get(iid, False),
            is_selected,
            iid in getattr(self, "_manual_selection_overrides", set()),
        )
        current_values = self.files_tree.item(iid, "values")
        if not current_values or len(current_values) < 6:
            return

        new_values = current_values
        if current_values[4] == "正在检查":
            new_values = (*current_values[:4], display_task_status(status_text), "—")
        self.files_tree.item(
            iid,
            image=(self.checkbox_checked_image if self.selection_states[iid] else self.checkbox_unchecked_image),
            values=new_values,
        )

        self._audio_check_done = idx
        self.files_info_var.set(f"正在检查音频状态 {idx}/{total} ...")
        self.queue_chapter_view_refresh("status", "progress")

    def _finish_async_audio_status_check(self, token: int):
        """结束异步音频状态检查"""
        if token != getattr(self, "_load_token", None):
            return

        self._audio_check_running = False
        self.update_selection_info()
        self.update_action_buttons_state()
        self.set_status("TXT 列表已加载")
        self.refresh_home_audio_updates()
        self.queue_chapter_view_refresh("status", "progress")

    def refresh_home_audio_updates(self, force=False):
        """从持久化清单刷新状态列，不重载章节或改动勾选。"""
        store = getattr(self, 'audio_update_store', None)
        directory = self.txt_dir.get().strip() if store is not None else ''
        if (not directory or directory != getattr(self, '_loaded_audio_directory', None)
                or self.is_generating or getattr(self, '_audio_check_running', False)):
            return
        out_dir = self.get_audio_output_dir()
        if not out_dir:
            return
        try:
            try:
                stat = store.path.stat()
                journal_stamp = stat.st_ino, stat.st_mtime_ns, stat.st_size
            except FileNotFoundError:
                journal_stamp = None
            stamp = (directory, out_dir, journal_stamp)
            if not force and stamp == self._home_update_stamp:
                return
            self._home_update_stamp = stamp
            pending = store.pending(directory, out_dir)
        except (OSError, ValueError) as error:
            self.set_status(f'无法读取待更新章节：{error}')
            return

        marked = set()
        changed = False
        for filename in self._home_update_rows | pending.keys():
            if not self.files_tree.exists(filename):
                continue
            current = self.files_tree.set(filename, 'status')
            has_single = os.path.isfile(build_output_path(out_dir, [filename], 1))
            if filename in pending and (has_single or pending[filename].get('blocked')):
                marked.add(filename)
                if current in {'❌ 生成失败', '更新失败 · 待更新'}:
                    label = '更新失败 · 待更新'
                elif pending[filename].get('blocked'):
                    label = '待更新 · 暂不支持'
                else:
                    label = PENDING_AUDIO_STATUS
            elif filename in self._home_update_rows and '待更新' in current:
                label = '已生成' if has_single else '未生成'
            else:
                continue
            if label != current:
                self.files_tree.set(filename, 'status', label)
                changed = True
            if filename in marked and self.files_tree.set(filename, 'progress') != '—':
                self.files_tree.set(filename, 'progress', '—')
                changed = True
        self._home_update_rows = marked
        if changed:
            self.queue_chapter_view_refresh("status", "progress")

    def _on_tree_click(self, event):
        """点击任一单元格切换章节勾选；表头分隔线调整列宽。"""
        tree = self.files_tree
        self._chapter_single_click = None
        col = tree.identify_column(event.x)
        region = tree.identify_region(event.x, event.y)
        if region == 'separator' and col:
            index = int(col[1:])
            if index < len(tree['columns']):
                next_col = f'#{index + 1}'
                self._chapter_column_drag = (col, next_col, event.x,
                                             tree.column(col, 'width'), tree.column(next_col, 'width'))
            return 'break'
        if region in {'tree', 'cell'} and (row := tree.identify_row(event.y)):
            self._chapter_single_click = (row, self.selection_states[row], row in self._manual_selection_overrides,
                                          self._chapter_selection_anchor)
            self._chapter_selection_anchor = row
            self._focus_chapter_row(row)
            self._toggle_selection(row)
            return 'break'

    def _on_tree_shift_click(self, event):
        """沿当前筛选和排序选中从起点到目标的连续章节。"""
        tree = self.files_tree
        self._chapter_single_click = None
        if tree.identify_region(event.x, event.y) not in {'tree', 'cell'}:
            return self._on_tree_click(event)
        row = tree.identify_row(event.y)
        if not row:
            return 'break'
        rows = tree.get_children()
        if self._chapter_selection_anchor not in rows:
            self._chapter_selection_anchor = row
        first, last = sorted((rows.index(self._chapter_selection_anchor), rows.index(row)))
        for chapter in rows[first:last + 1]:
            self._set_chapter_checked(chapter, True)
        self._focus_chapter_row(row)
        self.update_selection_info()
        return 'break'

    def _focus_chapter_row(self, row):
        self.files_tree.focus_set()
        self.files_tree.focus(row)
        self.files_tree.selection_set(row)

    def drag_chapter_column(self, event):
        if self._chapter_column_drag is None:
            return
        left, right, start_x, left_width, right_width = self._chapter_column_drag
        tree = self.files_tree
        delta = max(tree.column(left, 'minwidth') - left_width,
                    min(event.x - start_x, right_width - tree.column(right, 'minwidth')))
        if left_width + delta != tree.column(left, 'width'):
            tree.column(left, width=left_width + delta)
            tree.column(right, width=right_width - delta)
        return 'break'

    def finish_chapter_column_drag(self, event):
        if self._chapter_column_drag is None:
            return
        self.drag_chapter_column(event)
        self._chapter_column_drag = None
        return 'break'

    def _toggle_selection(self, iid: str):
        """切换单个文件的选择状态"""
        if not self.files_tree.exists(iid):
            return

        self._set_chapter_checked(iid, not self.selection_states.get(iid, False))
        self.update_selection_info()

    def _set_chapter_checked(self, iid, checked, *, manual=True):
        self.selection_states[iid] = checked
        if manual:
            self._manual_selection_overrides.add(iid)
        else:
            self._manual_selection_overrides.discard(iid)
        self.files_tree.item(iid, image=self.checkbox_checked_image if checked else self.checkbox_unchecked_image)

    def update_selection_info(self):
        """更新选择信息"""
        total = len(self.selection_states)
        selected = sum(1 for v in self.selection_states.values() if v)

        # 检查过程中显示“正在检查...”
        if getattr(self, "_audio_check_running", False):
            done = getattr(self, "_audio_check_done", 0)
            total_check = getattr(self, "_audio_check_total", total)
            self.files_info_var.set(f"正在检查音频状态 {done}/{total_check} ...")
        else:
            summary = f"已选 {selected}/{total} 章"
            if self._chapter_filter != "全部状态":
                visible = self.files_tree.get_children()
                hidden_selected = selected - sum(self.selection_states[iid] for iid in visible)
                summary = f"显示 {len(visible)} 章 · 已选 {selected} 章"
                if hidden_selected:
                    summary += f"（含隐藏 {hidden_selected} 章）"
            self.files_info_var.set(summary)

    def select_all_files(self):
        self._select_visible_chapters(True)

    def unselect_all_files(self):
        self._select_visible_chapters(False)

    def invert_selection(self):
        self._select_visible_chapters()

    def _select_visible_chapters(self, selected=None):
        """批量操作覆盖当前筛选结果，含滚动区以外的行。"""
        self._chapter_single_click = None
        for iid in self.files_tree.get_children():
            checked = not self.selection_states[iid] if selected is None else selected
            self._set_chapter_checked(iid, checked)
        self.update_selection_info()

    def on_tree_double_click(self, event):
        """双击打开文件预览"""
        region = self.files_tree.identify_region(event.x, event.y)
        if region == 'separator':
            return self._on_tree_click(event)
        if region not in {'tree', 'cell'}:
            return

        row = self.files_tree.identify_row(event.y)
        if not row:
            return
        # Tk 先派发第一次单击，双击打开原文时恢复该次单击前的勾选。
        click = self._chapter_single_click
        self._chapter_single_click = None
        if click and click[0] == row:
            _, checked, was_manual, self._chapter_selection_anchor = click
            self._set_chapter_checked(row, checked, manual=was_manual)
            self.update_selection_info()
        self.open_text_preview(os.path.join(self.txt_dir.get().strip(), row))
        return 'break'

    def open_text_preview(self, path: str):
        """打开文本预览"""
        try:
            sysname = platform.system()
            if sysname == "Darwin":
                subprocess.run(["open", path], check=False)
            elif sysname == "Windows":
                os.startfile(path)
            else:
                subprocess.run(["xdg-open", path], check=False)
            self.set_status(f"已打开预览: {os.path.basename(path)}")
        except Exception as e:
            self.set_status(f"预览失败: {e}")
