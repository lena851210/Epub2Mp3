"""Desktop smoke check with a fake local engine and temporary book."""
import json
import os
from contextlib import nullcontext
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from types import SimpleNamespace
from unittest.mock import DEFAULT, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pydub.generators import Sine
from main import AudiobookGenerator
from chapter_rebuild import build_rebuild_plan
from generation_manager import GenerationMixin
from qwen_engine import QwenEngine, QWEN_VOICE, QWEN_MALE_VOICE, QWEN_AUDIO_DEFAULTS
from qwen_resume_cache import CACHE_NAME, cache_lock, write_manifest
from audio_processor import build_output_path, prepare_reading_text
from epub_processor import SAVED_METADATA_FILENAME
from pronunciation_scan_dialog import scan_book_groups
from pronunciation_store import resolve_rules, text_hash
from qwen_segments import qwen_chapter_chunks
from smoke_pronunciation_ui import visible, wait


def main():
    chapter_source = os.environ.get('QWEN_CHAPTER')
    trial_dir = os.environ.get('QWEN_TRIAL_DIR')
    if chapter_source and not trial_dir:
        raise SystemExit('整章试验需要指定新的 QWEN_TRIAL_DIR')
    if trial_dir:
        Path(trial_dir).mkdir(parents=True, exist_ok=False)
    context = nullcontext(trial_dir) if trial_dir else tempfile.TemporaryDirectory(prefix='qwen-ui-')
    with context as temp:
        base = Path(temp).resolve()
        book = base / 'sample_txt'
        book.mkdir()
        chapter_text = Path(chapter_source).read_text(encoding='utf-8-sig') if chapter_source else '她屏住呼吸，望着窗前的书。'
        (book / '001 第一章.txt').write_text(chapter_text, encoding='utf-8')
        fixture = base / 'sample.mp3'
        wav_fixture = fixture.with_suffix('.wav')
        tone = Sine(400).to_audio_segment(duration=600).set_frame_rate(24000)
        tone.export(wav_fixture, format='wav')
        tone.export(fixture, format='mp3', bitrate='96k')
        config = base / 'config.json'
        config.write_text(json.dumps({'last_txt_dir': str(book), 'merge_audio': False}), encoding='utf-8')
        calls, audio_hashes = [], []
        real_engine = QwenEngine() if os.environ.get('QWEN_REAL') == '1' else None
        selected_voice = QWEN_MALE_VOICE
        audio_dir = base / 'sample_Audio'
        final_audio = audio_dir / '001 第一章.mp3'

        def decoded_hash(path):
            return subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(path),
                                            '-map', '0:a:0', '-f', 'hash', '-'])

        def synthesize(text, output_file, cancel_event=None, *, voice=QWEN_VOICE,
                       speed=1.0, pitch=0.0, brightness=0.0):
            calls.append((text, voice, speed, pitch, brightness))
            if real_engine:
                real_engine.synthesize(text, output_file, cancel_event, voice=voice,
                                       speed=speed, pitch=pitch, brightness=brightness)
            else:
                shutil.copyfile(wav_fixture if Path(output_file).suffix == '.wav' else fixture, output_file)
            comparison = Path(output_file)
            if comparison.suffix == '.wav':
                comparison = base / 'comparison.mp3'
                subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(output_file),
                                '-c:a', 'libmp3lame', '-b:a', '96k', str(comparison)], check=True)
            audio_hashes.append(decoded_hash(comparison))
            if real_engine and not chapter_source:
                shutil.copyfile(comparison, base / f'capture-{len(calls)}.mp3')
        fake = SimpleNamespace(check=real_engine.check if real_engine else lambda voice: None, synthesize=synthesize)
        root = tk.Tk()
        errors = []
        root.report_callback_exception = lambda kind, value, trace: errors.append(str(value))
        with patch.object(AudiobookGenerator, '_get_config_path', return_value=str(config)), \
             patch.object(AudiobookGenerator, '_create_root_window', return_value=(root, False)), \
             patch('main.QwenEngine', return_value=fake), \
             patch('generation_manager.messagebox.showerror', side_effect=lambda *a, **k: errors.append(str(a))), \
             patch.object(AudiobookGenerator, 'show_task_result'):
            app = AudiobookGenerator()
            wait(root, lambda: not app.pronunciation_preflight.running, '预检未完成')
            wait(root, lambda: not getattr(app, '_audio_check_running', False), '章节检查未完成')
            tree = app.files_tree
            menu = app.chapter_status_menu
            filters = [menu.entrycget(index, 'label') for index in range(menu.index('end') + 1)
                       if menu.type(index) == 'radiobutton']
            assert filters == ['全部状态', '本轮任务', '正在处理', '待更新', '失败 / 停止', '未生成', '已生成', '已跳过']
            original_geometry = root.geometry()
            root.geometry('960x680')
            root.update()
            columns = ('#0', *tree['columns'])
            widths = {column: tree.column(column, 'width') for column in columns}
            item = tree.get_children()[0]
            x, header_bottom, width, _ = tree.bbox(item, 'size')
            y = header_bottom // 2
            edge = x + width
            divider = next((px for px in range(edge - 4, edge + 4)
                            if tree.identify_region(px, y) == 'separator'
                            and tree.identify_column(px) == '#3'), None)
            assert divider is not None, '未找到大小列的表头分隔线'
            tree.event_generate('<ButtonPress-1>', x=divider, y=y)
            tree.event_generate('<B1-Motion>', x=divider + 26, y=y)
            tree.event_generate('<ButtonRelease-1>', x=divider + 26, y=y)
            change = min(26, widths['chars'] - tree.column('chars', 'minwidth'))
            widths['size'] += change
            widths['chars'] -= change
            root.update_idletasks()
            assert {column: tree.column(column, 'width') for column in columns} == widths
            assert app._chapter_sort == ('name', False)
            table_width = tree.winfo_width()
            assert tree.xview() == (0.0, 1.0)
            root.geometry('1060x680')
            root.update()
            app.refresh_chapter_view()
            root.update_idletasks()
            widths['name'] += tree.winfo_width() - table_width
            assert {column: tree.column(column, 'width') for column in columns} == widths
            assert tree.xview() == (0.0, 1.0)
            root.geometry(original_geometry)
            root.update_idletasks()
            if '--approval' in sys.argv:
                from ui_dialogs import ReviewChapterDialog

                approval_texts = [('002 第二章.txt', '他重重撞在门沿上，模样十分狼狈。'),
                                  ('003 第三章.txt', '她重重磕在地上。她逼着手，垂着头。'),
                                  ('004 第四章.txt', '他闯过了重重难关。'),
                                  ('005 第五章.txt', '她屏住呼吸。' * 110)]
                approval_texts = [(name, f'第{index}组，他们一行人走来。' + content)
                                  for index, (name, content) in enumerate(approval_texts, 2)]
                for name, content in approval_texts:
                    (book / name).write_text(content, encoding='utf-8')
                editor = app.open_pronunciation_manager()
                editor.notebook.select(editor.check_tab)
                root.update()
                panel = editor.check_panel
                panel.set_groups(scan_book_groups(book, texts=approval_texts))
                wait(root, lambda: editor._review_future is None, '读音检查列表未刷新')
                assert panel.listing.heading('chapter', 'text') == '位置 ▾ 全部章节'
                editor.notebook.select(editor.manual_tab)
                root.update()
                manual = editor.manual_panel
                manual.search_btn.focus_force()
                root.update()
                assert not manual.query.get() and manual.query_hint.winfo_ismapped()
                manual.query.set('模样')
                root.update_idletasks()
                assert not manual.query_hint.winfo_ismapped()
                manual.query.set('')
                manual.set_chapters(('005 第五章.txt',))
                manual.search_btn.invoke()
                root.update()
                assert editor.notebook.select() == str(editor.check_tab)
                assert panel.view.get() == '建议样句' and not panel.chapter_filter
                panel.show_candidates('005 第五章.txt')
                root.update()
                assert panel.view.get() == '全部候选'
                assert panel.locations and {item['source'] for item in panel.locations} == {'005 第五章.txt'}
                assert not panel.status.get() and not panel.footer.winfo_ismapped()
                assert f'共 {len(panel.locations)} 处' in editor.occurrence_counter.get()
                assert editor.current_items[editor.occurrence_position]['source'] == '005 第五章.txt'
                assert panel.listing.heading('chapter', 'text') == '位置 ▾ 已选 1 章'
                panel.view.set('建议样句')
                panel.search.set('一行')
                assert [item['source'] for item in panel.locations] == ['005 第五章.txt']

                class SelectTwoChapters(ReviewChapterDialog):
                    def body(self, master):
                        entry = super().body(master)
                        self.after(0, self.choose)
                        return entry

                    def choose(self):
                        self.query.set('002')
                        self.listing.selection_set(0)
                        self.remember_selection()
                        self.ok()

                with patch('pronunciation_scan_dialog.ReviewChapterDialog', SelectTwoChapters):
                    panel.choose_chapters()
                assert panel.chapter_filter == {'002 第二章.txt', '005 第五章.txt'}
                panel.view.set('全部候选')
                panel.search.set('')
                assert {item['source'] for item in panel.locations} == panel.chapter_filter
                class ShowAllChapters(SelectTwoChapters):
                    def choose(self):
                        self.show_all()

                with patch('pronunciation_scan_dialog.ReviewChapterDialog', ShowAllChapters):
                    panel.choose_chapters()
                assert not panel.chapter_filter
                panel.view.set('全部候选')
                assert any(panel.listing.set(row, 'term') == '模样' for row in panel.listing.get_children())
                for view in ('建议样句', '全部候选', '未审核'):
                    panel.view.set(view)
                    panel.search.set('重')  # 正文中也出现「重重」的「模样」行不能混入。
                    count = 2 if view == '建议样句' else 3
                    assert [panel.listing.set(row, 'term') for row in panel.listing.get_children()] == ['重重'] * count
                    panel.search.set('zhòng')
                    assert not panel.listing.get_children()
                assert panel.status.get() == '待核准 0 处 · 本轮已核准 0 处'
                panel.search.set('重重')
                rows = panel.listing.get_children()
                assert len(rows) == 3
                assert panel.status.get() == '待核准 3 处 · 本轮已核准 0 处'
                for confirmed, row in enumerate(rows[:2], 1):
                    panel.listing.selection_set(row)
                    panel.select()
                    assert editor.target_caption.get() == '重重'
                    assert editor.keep_original()
                    assert editor.dirty() and panel.listing.set(row, 'status') == '未审核'
                    assert editor.discard_or_save()
                    wait(root, lambda: editor._review_future is None, '保存后的核准状态未刷新')
                    assert panel.listing.selection() == (row,)
                    assert panel.listing.get_children() == rows
                    assert panel.listing.set(row, 'status') == '已核准'
                    assert panel.status.get() == f'待核准 {3 - confirmed} 处 · 本轮已核准 {confirmed} 处'
                panel.view.set('已处理')
                assert panel.listing.get_children() == rows[:2]
                panel.search.set('门沿')
                assert not panel.listing.get_children()
                panel.search.set('重重')
                assert panel.listing.get_children() == rows[:2]
                panel.view.set('未审核')
                assert panel.listing.get_children() == rows[2:]
                assert panel.status.get() == '待核准 1 处 · 本轮已核准 0 处'
                # 两处动作义核准只影响当前引擎的抽查，新章仍保留真实审核状态。
                from pronunciation_memory import review_settings
                saved = [rule for rule in editor.store.load() if rule['term'] == '重重']
                assert len(saved) == 2 and all(rule['review_engine'] == review_settings(app)[0] for rule in saved)
                assert all(rule['sample'].startswith('重重', rule['sample_offset']) for rule in saved)
                assert next(row for row in panel.audition_rows if row['usage'] == '动作力度')['remembered']
                assert not next(row for row in panel.audition_rows if row['usage'] == '多层或多道')['remembered']
                assert panel.set_chapter_filter(('003 第三章.txt',))
                panel.search.set('着')
                assert not panel.listing.get_children()
                assert panel.find_character_btn.winfo_manager() == 'pack'
                panel.find_character_btn.invoke()
                wait(root, lambda: manual.job is None and len(manual.results) == 2, '两个“着”未分别定位')
                assert manual.chapter.get() == '003 第三章.txt'
                assert {item['term'] for item in manual.results} == {'着'}
                assert len({item['offset'] for item in manual.results}) == 2
                for index in range(2):
                    manual.listing.selection_set(str(index))
                    manual.select()
                    begin, end = editor.sample_text.tag_ranges('term')
                    assert editor.sample_text.get(begin, end) == '着'
                    assert editor.sample_text.index(begin) == editor.sample_text.index(
                        f"1.0+{manual.results[index]['context_offset']}c")
                    assert editor.target_caption.get() == '着'
                assert editor.close()
                previous = app.engine_var.get()
                app.engine_var.set('Qwen（本地）' if previous.startswith('Edge') else 'Edge（需联网）')
                app._engine_changed()
                assert all(r['term'] != '重重' for r in app.pronunciation_store.load())
                app.engine_var.set(previous)
                app._engine_changed()
                assert any(r['term'] == '重重' for r in app.pronunciation_store.load())
                app._close_app()
                print('PASS: 引擎切换、保留原音、连续核准、词语标题与列表筛选')
                return

            assert app.engine_combo.master.master.grid_info()['row'] < app.voice_combo.grid_info()['row']
            assert app.pronunciation_btn.grid_info()['column'] > app.preview_btn.grid_info()['column']
            assert app.edge_sliders[0].winfo_manager() == 'grid'
            if not chapter_source:
                editor = app.open_pronunciation_manager()
                editor.notebook.select(editor.manual_tab)
                editor.manual_panel.query.set('屏住')
                editor.manual_panel.search_btn.invoke()
                wait(root, lambda: bool(editor.current_items), 'Edge 纠音位置未找到')
                assert not editor.production_preview_btn.winfo_manager()
                editor.close()
            app.engine_var.set('Qwen（本地）')
            app._engine_changed()
            assert app.voice_var.get() == QWEN_VOICE
            assert not app.edge_sliders[0].winfo_manager()
            assert not app.refresh_voice_btn.winfo_manager()
            root.geometry('720x560')
            wait(root, lambda: not app._audio_check_running and not app.pronunciation_preflight.running, 'Qwen 状态未就绪')
            root.update()
            for widget in (app.qwen_picker, app.preview_btn, app.pronunciation_btn):
                assert widget.winfo_rootx() >= root.winfo_rootx()
                assert widget.winfo_rootx() + widget.winfo_width() <= root.winfo_rootx() + root.winfo_width()
            def geometry(widgets):
                return [(widget.winfo_rootx(), widget.winfo_rooty(), widget.winfo_width(), widget.winfo_height())
                        for widget in widgets]

            qwen_geometry = geometry((*app.qwen_sliders, app.qwen_picker, app.preview_btn))
            assert app.qwen_sliders[0].winfo_rootx() > app.engine_combo.winfo_rootx() + app.engine_combo.winfo_width()
            assert app.qwen_sliders[-1].winfo_rootx() + app.qwen_sliders[-1].winfo_width() <= root.winfo_rootx() + root.winfo_width()
            app.engine_var.set('Edge（需联网）')
            app._engine_changed()
            wait(root, lambda: not app._audio_check_running and not app.pronunciation_preflight.running, 'Edge 状态未就绪')
            root.update_idletasks()
            edge_geometry = geometry((*app.edge_sliders, app.voice_combo, app.preview_btn))
            assert edge_geometry == qwen_geometry, (edge_geometry, qwen_geometry)
            for width in (720, 960, 1100):
                root.geometry(f'{width}x560')
                root.update_idletasks()
                widths = [frame.winfo_width() for frame in app.edge_sliders]
                assert max(widths) - min(widths) <= 1, widths
            root.geometry('720x560')
            root.update_idletasks()
            assert app.edge_sliders[0].winfo_manager() == 'grid'
            assert app.pronunciation_btn.grid_info()['column'] > app.preview_btn.grid_info()['column']
            app.engine_var.set('Qwen（本地）')
            app._engine_changed()
            assert app.get_audio_output_dir().endswith('sample_Audio')
            assert selected_voice in app._qwen_voices
            with patch.object(app.qwen_picker, 'edit') as edit:
                app.qwen_picker.open()
                root.update()
                tree = app.qwen_picker.tree
                name_x, y, _, height = tree.bbox('1', '#1')
                edit_x, _, width, _ = tree.bbox('1', '#2')
                row_y = y + height // 2
                with patch.object(tree, 'winfo_pointerxy', return_value=(
                        tree.winfo_rootx() + name_x + 5, tree.winfo_rooty() + row_y)):
                    wait(root, lambda: tree.set('1', 'edit') == '编辑', '悬停时未显示第二行编辑')
                assert tree.set('0', 'edit') == ''
                assert tree.selection() == ('0',)
                tree.event_generate('<ButtonPress-1>', x=edit_x + width // 2, y=row_y)
                edit.assert_called_once_with(selected_voice)
                assert app.voice_var.get() == QWEN_VOICE

            app._choose_qwen_voice(selected_voice)
            assert app.current_qwen_options() == (selected_voice, *QWEN_AUDIO_DEFAULTS[selected_voice])
            assert app.qwen_sliders[0].winfo_manager() == 'grid'
            app._qwen_audio_vars[0].set(1.08)
            app._choose_qwen_voice(QWEN_VOICE)
            assert app.current_qwen_options() == (QWEN_VOICE, *QWEN_AUDIO_DEFAULTS[QWEN_VOICE])
            app._choose_qwen_voice(selected_voice)
            assert app.current_qwen_options()[1] == 1.08
            app._qwen_audio_vars[0].set(QWEN_AUDIO_DEFAULTS[selected_voice][0])
            assert Path(app.get_audio_output_dir()) == audio_dir
            wait(root, lambda: not app._audio_check_running, '本地音频检查未完成')
            app.select_all_files()
            if not chapter_source:
                real_popen = subprocess.Popen
                player = SimpleNamespace(poll=lambda: 0, returncode=0)
                with patch('main.subprocess.Popen', side_effect=lambda args, *a, **kw:
                           player if args[0] == 'afplay' else real_popen(args, *a, **kw)):
                    app.preview_audio()
                    wait(root, lambda: not app.is_previewing, '主界面试听未完成', seconds=60 if real_engine else 15)
                if not real_engine:
                    from models import TTSRequestStopped

                    def cancelable_synthesis(*args, cancel_event, **kwargs):
                        if cancel_event.wait(5):
                            raise TTSRequestStopped()
                        raise AssertionError('试听取消信号未到达引擎')

                    with patch.object(app.qwen, 'synthesize', side_effect=cancelable_synthesis) as request:
                        app.preview_btn.invoke()
                        wait(root, lambda: request.called, '试听未开始生成')
                        assert '停止试听' in app.preview_btn['text']
                        app.preview_btn.invoke()
                        wait(root, lambda: not app.is_previewing, '试听生成未取消')
                    player = Mock(poll=Mock(return_value=None))
                    playback_started = threading.Event()
                    real_popen = subprocess.Popen

                    def start_player(args, *extra, **kwargs):
                        if args[0] != 'afplay':
                            return real_popen(args, *extra, **kwargs)
                        playback_started.set()
                        return player

                    with patch('main.subprocess.Popen', side_effect=start_player):
                        app.preview_btn.invoke()
                        wait(root, playback_started.is_set, '试听未开始播放')
                        app.preview_btn.invoke()
                        wait(root, lambda: not app.is_previewing, '试听播放未停止')
                    player.terminate.assert_called_once()
                    assert '开始试听' in app.preview_btn['text']
                    calls.pop()
                    audio_hashes.pop()
            def chapter_audio_menu():
                chapter = '001 第一章.txt'
                tree = app.files_tree
                tree.see(chapter)
                root.update_idletasks()
                x, y, width, height = tree.bbox(chapter, 'name')
                event = SimpleNamespace(x=x + width // 2, y=y + height // 2, x_root=0, y_root=0)
                menu = app.chapter_audio_menu
                with patch.object(menu, 'tk_popup') as popup:
                    app.show_chapter_audio_menu(event)
                end = menu.index('end')
                assert popup.called == (end is not None)
                return [menu.entrycget(index, 'label') for index in range(end + 1)] if end is not None else []

            assert chapter_audio_menu() == ['在 Finder 中显示']
            with patch('main.subprocess.run') as launch:
                app.chapter_audio_menu.invoke(0)
                launch.assert_called_once_with(['open', '-R', str(book / '001 第一章.txt')], check=True)
            assert not app.correction_folder_btn.winfo_manager()
            with patch.object(app.pronunciation_preflight, 'before_generation', return_value=True), \
                 patch('generation_manager.ask_existing_audio') as first_output:
                assert app.start_generation()
                first_output.assert_not_called()
                wait(root, lambda: not app.is_generating, '生成未完成', seconds=600 if chapter_source else 90)
            assert calls and all(call[1:] == app.current_qwen_options() for call in calls)
            if not chapter_source:
                assert len(calls) == 2 and calls[0] == calls[1]
                assert audio_hashes[0] == audio_hashes[1], '同一正文片段的真实合成结果不一致'
            assert final_audio.is_file()
            assert chapter_audio_menu() == ['在 Finder 中显示', '播放原版']
            with patch('main.subprocess.run') as launch:
                app.chapter_audio_menu.invoke(1)
                launch.assert_called_once_with(['open', str(final_audio)], check=True)
            if not chapter_source:
                before = final_audio.read_bytes()
                before_calls = len(calls)
                for choice in (None, 'overwrite'):
                    with patch('generation_manager.ask_existing_audio', return_value=choice) as prompt, \
                         patch.object(app.pronunciation_preflight, 'before_generation', return_value=True):
                        assert bool(app.start_generation()) == (choice is not None)
                        prompt.assert_called_once()
                        wait(root, lambda: not app.is_generating, '同名音频处理未完成', seconds=90)
                    if not choice:
                        assert len(calls) == before_calls and final_audio.read_bytes() == before
                    else:
                        assert len(calls) == before_calls + 1
                        report = audio_dir / '纠音备份' / '001 第一章_纠音记录.txt'
                        assert '音频位置：主音频目录' in report.read_text()
                        assert not (report.parent / final_audio.name).exists()

            if real_engine and not chapter_source:
                assert decoded_hash(final_audio) == decoded_hash(base / 'capture-1.mp3')
            assert not list(base.glob('sample_Audio_Qwen*'))
            if not chapter_source:
                editor = app.open_pronunciation_manager()
                editor.notebook.select(editor.manual_tab)
                editor.manual_panel.query.set('屏住')
                editor.manual_panel.search_btn.invoke()
                wait(root, lambda: bool(editor.current_items), '纠音位置未找到')
                assert editor.target_caption.get() == '屏住'
                assert not editor.production_preview.get()
                editor.activate_version_tab(1)
                editor.fields['replacement'].set('丙住')
                root.update_idletasks()
                visible(editor, editor.production_preview_btn)
                player = SimpleNamespace(poll=lambda: 0, returncode=0)
                real_popen = subprocess.Popen

                def play_or_run(args, *extra, **kwargs):
                    return player if args[0] == 'afplay' else real_popen(args, *extra, **kwargs)

                with patch('pronunciation_dialog.subprocess.Popen', side_effect=play_or_run):
                    editor.original_btn.invoke()
                    wait(root, lambda: not editor.busy, '纠音原文试听未完成', seconds=60 if real_engine else 15)
                    assert '屏住' in calls[-1][0] and calls[-1][1:] == calls[0][1:]
                    editor.candidate_btn.invoke()
                    wait(root, lambda: not editor.busy, '纠音试听未完成', seconds=60 if real_engine else 15)
                assert '丙住' in calls[-1][0] and calls[-1][1:] == calls[0][1:]
                audition = calls[-1]
                audition_audio = audio_hashes[-1]
                audition_number = len(calls)
                with patch('pronunciation_dialog.subprocess.Popen', side_effect=play_or_run):
                    editor.production_preview_btn.invoke()
                    editor.original_btn.invoke()
                    assert editor.production_preview_btn.instate(['disabled'])
                    wait(root, lambda: not editor.busy, '成品原文试听未完成', seconds=60 if real_engine else 15)
                    assert calls[-1] == (['她屏住呼吸，望着窗前的书。'], *audition[1:])
                    editor.candidate_btn.invoke()
                    wait(root, lambda: not editor.busy, '成品纠音试听未完成', seconds=60 if real_engine else 15)
                    assert calls[-1] == ([audition[0]], *audition[1:])
                corrected_rules = editor.preview_rules()
                editor.close()
                plan = build_rebuild_plan(book, app.get_audio_output_dir(), [{'source': '001 第一章.txt'}],
                                          corrected_rules, (selected_voice, 1, 0, 0), qwen_options=app.current_qwen_options())
                original_audio = final_audio.read_bytes()
                assert app.start_generation(rebuild_plan=plan.select(['001 第一章.txt']))
                wait(root, lambda: not app.is_generating, '纠音重做未完成', seconds=90 if real_engine else 15)
                assert calls[-1] == audition
                assert audio_hashes[-1] == audition_audio, '纠音试听与章节重做的真实合成结果不一致'
                if real_engine:
                    assert decoded_hash(audio_dir / '纠音备份' / '001 第一章.mp3') == decoded_hash(base / f'capture-{audition_number}.mp3')
                assert final_audio.read_bytes() == original_audio
                correction_audio = audio_dir / '纠音备份' / '001 第一章.mp3'
                assert correction_audio.is_file()
                assert chapter_audio_menu() == ['在 Finder 中显示', '播放原版', '播放最新纠音版', '在 Finder 中显示纠音版']
                assert app.correction_folder_btn.winfo_manager() == 'pack'
                with patch('main.subprocess.run') as launch:
                    app.chapter_audio_menu.invoke(2)
                    app.chapter_audio_menu.invoke(3)
                    app.correction_folder_btn.invoke()
                    assert launch.call_args_list[0].args[0] == ['open', str(correction_audio)]
                    assert launch.call_args_list[1].args[0] == ['open', '-R', str(correction_audio)]
                    assert launch.call_args_list[2].args[0] == ['open', str(correction_audio.parent)]
                pending_rules = [dict(rule, replacement='秉住') if rule['term'] == '屏住' else rule
                                 for rule in corrected_rules]
                app.audio_update_store.record_change(book, audio_dir, corrected_rules, pending_rules)
                app.refresh_home_audio_updates(force=True)
                assert chapter_audio_menu() == ['在 Finder 中显示', '播放原版', '播放上次生成的纠音版',
                                                '在 Finder 中显示纠音版', '查看待更新音频']
                with patch.object(app, 'review_pending_audio') as review:
                    app.chapter_audio_menu.invoke(4)
                    review.assert_called_once_with(source='001 第一章.txt')
                app.audio_update_store.record_change(book, audio_dir, pending_rules, corrected_rules)
                app.refresh_home_audio_updates(force=True)
                with patch.dict(app.error_detail, {'001 第一章.txt': '测试错误'}), \
                     patch.dict(app.task_statuses, {'001 第一章.txt': '失败：测试错误'}), \
                     patch.object(app, 'show_error_detail') as show_error:
                    assert chapter_audio_menu()[-1] == '查看失败原因'
                    app.chapter_audio_menu.invoke('end')
                    show_error.assert_called_once_with('001 第一章.txt')
                with patch('main.messagebox.showinfo') as missing, patch('main.subprocess.run') as launch:
                    app.open_chapter_correction('不存在.txt', book, audio_dir)
                    missing.assert_called_once()
                    launch.assert_not_called()
            if not chapter_source:
                assert not hasattr(app, 'resume_cache_btn')
                cache_root = audio_dir / CACHE_NAME
                first_source, locked_source = '002 第二章.txt', '003 第三章.txt'
                raw_text = {first_source: '清晨，风吹过树林。', locked_source: '傍晚，微风吹过田野。\r\n'}
                for source, content in raw_text.items():
                    (book / source).write_text(content, encoding='utf-8', newline='')
                (book / SAVED_METADATA_FILENAME).write_text(json.dumps({
                    'album': '测试书名', 'artist': '测试作者', 'tracks': {first_source: '第二章标题'},
                }, ensure_ascii=False), encoding='utf-8')
                app.load_file_list(str(book))
                app.set_chapter_filter('全部状态')
                wait(root, lambda: not app.pronunciation_preflight.running, '新测试章节预检未完成')
                wait(root, lambda: not app._audio_check_running, '章节音频状态未更新')
                app.unselect_all_files()
                finished_source = '001 第一章.txt'
                app._toggle_selection(finished_source)
                app.set_chapter_filter('未生成')
                assert app.files_tree.get_children() == (first_source, locked_source)
                tree = app.files_tree

                def click_row(chapter, column, time, *, shift=False):
                    x, y, width, height = tree.bbox(chapter, column)
                    options = dict(x=x + width // 2, y=y + height // 2, time=time, state=1 if shift else 0)
                    tree.event_generate('<ButtonPress-1>', **options)
                    tree.event_generate('<ButtonRelease-1>', **options)
                    root.update_idletasks()

                click_row(first_source, 'name', 1000)
                assert app.get_selected_files() == [finished_source, first_source]
                click_row(locked_source, 'size', 2000, shift=True)
                assert app.get_selected_files() == [finished_source, first_source, locked_source]
                assert tree.selection() == (locked_source,)
                with patch.object(app, 'open_text_preview') as preview:
                    click_row(first_source, 'name', 3000)
                    assert app.get_selected_files() == [finished_source, locked_source]
                    click_row(first_source, 'name', 3050)
                    preview.assert_called_once_with(str(book / first_source))
                    assert app.get_selected_files() == [finished_source, first_source, locked_source]
                app.select_all_files()
                assert app.get_selected_files() == [finished_source, first_source, locked_source]
                assert app.files_info_var.get() == '显示 2 章 · 已选 3 章（含隐藏 1 章）'
                app.invert_selection()
                assert app.get_selected_files() == [finished_source]
                app.select_all_files()
                app.unselect_all_files()
                assert app.get_selected_files() == [finished_source]
                app.set_chapter_filter('全部状态')

                assets = [['reference-stamp'], 'reference transcript']
                identity = (app.task_voice_profile[2:], assets)
                rules = resolve_rules(app.pronunciation_store.load(), '', book)
                readings = {source: prepare_reading_text(content, '', True, rules, source=source).strip()
                            for source, content in raw_text.items()}
                outputs = {source: Path(build_output_path(str(audio_dir), [source], 1)) for source in raw_text}

                def cache_group(name, source, digest=None, suffix='wav'):
                    group = cache_root / name
                    group.mkdir()
                    shutil.copyfile(wav_fixture if suffix == 'wav' else fixture, group / f'1.{suffix}')
                    if digest:
                        write_manifest(group, source, digest, identity)
                    return group

                def compatible_cache(source):
                    key = sha256(json.dumps([1, outputs[source].name, identity, qwen_chapter_chunks(readings[source]), 'wav'],
                                            ensure_ascii=False).encode('utf-8')).hexdigest()
                    return cache_group(key, source, text_hash(readings[source]))

                used = compatible_cache(first_source)
                untouched = compatible_cache(locked_source)
                rebuild_reading = prepare_reading_text(raw_text[locked_source], '', True, rules, source=locked_source)
                rebuild_cache = cache_group('5' * 64, locked_source, text_hash(rebuild_reading))
                stale = cache_group('2' * 64, first_source, text_hash('过期正文'))
                legacy = cache_group('3' * 64, first_source, suffix='mp3')
                unknown = cache_group('4' * 64, first_source)
                original = final_audio.read_bytes()

                def generate_cached_chapter(source):
                    app.unselect_all_files()
                    app._toggle_selection(source)
                    assert app.start_generation()
                    wait(root, lambda: not app.is_generating, f'{source} 转换未完成', seconds=90 if real_engine else 15)
                    assert outputs[source].is_file()

                with patch.object(app, '_qwen_cache_assets', return_value=assets), \
                     patch.object(app.pronunciation_preflight, 'before_generation', return_value=True), \
                     patch('generation_manager.ask_existing_audio') as existing_audio, \
                     patch.multiple('generation_manager.messagebox', askokcancel=DEFAULT,
                                    showinfo=DEFAULT, showwarning=DEFAULT) as dialogs:
                    before_calls = len(calls)
                    generate_cached_chapter(first_source)
                    assert len(calls) == before_calls
                    assert not any(path.exists() for path in (used, stale, legacy))
                    assert (untouched / '1.wav').read_bytes() == wav_fixture.read_bytes()
                    assert (rebuild_cache / '1.wav').read_bytes() == wav_fixture.read_bytes()
                    assert (unknown / '1.wav').read_bytes() == wav_fixture.read_bytes()

                    stale = cache_group(stale.name, locked_source, text_hash('锁定期间保留'))
                    with cache_lock(cache_root):
                        generate_cached_chapter(locked_source)
                    assert len(calls) == before_calls + 1
                    assert calls[-1][0] == readings[locked_source]
                    assert stale.is_dir()
                    assert (untouched / '1.wav').read_bytes() == wav_fixture.read_bytes()
                    assert (rebuild_cache / '1.wav').read_bytes() == wav_fixture.read_bytes()
                    assert (unknown / '1.wav').read_bytes() == wav_fixture.read_bytes()
                    for dialog in dialogs.values():
                        dialog.assert_not_called()
                    existing_audio.assert_not_called()
                tags = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries',
                                                            'format_tags', '-of', 'json', str(outputs[first_source])]))
                tags = tags['format']['tags']
                assert (tags['title'], tags['album'], tags['artist']) == ('002 第二章标题', '测试书名', '测试作者')
                assert final_audio.read_bytes() == original
                app.unselect_all_files()
                app._toggle_selection('001 第一章.txt')
            assert not errors, errors
            saved_options = app.current_qwen_options()
            if not chapter_source:
                app._qwen_audio_vars[0].set(1.25)
                saved_options = (saved_options[0], 1.25, *saved_options[2:])
                with patch.object(app.pronunciation_preflight, 'before_generation', return_value=True), \
                     patch('generation_manager.ask_existing_audio', return_value='overwrite'), \
                     patch('generation_manager.messagebox.askokcancel', return_value=False) as mismatch:
                    assert app.start_generation()
                    wait(root, lambda: not app.is_generating, '手动调整后转换未完成')
                    mismatch.assert_not_called()
                    assert app.current_qwen_options() == saved_options
                    assert calls[-1][1:] == saved_options
                app.task_statuses['001 第一章.txt'] = '失败：测试错误'
                app.error_detail['001 第一章.txt'] = '测试错误'
                with patch('generation_manager.messagebox.askyesno', return_value=True) as retry_prompt, \
                     patch.object(app, 'start_generation') as retry:
                    GenerationMixin.show_task_result(app, str(audio_dir))
                    assert '001 第一章.txt：测试错误' in retry_prompt.call_args.args[1]
                    retry.assert_called_once()
                    retry_plan = retry.call_args.kwargs['rebuild_plan']
                    assert [entry.filename for entry in retry_plan.entries] == ['001 第一章.txt']
                    assert retry_plan.qwen_options == saved_options


            app._close_app()
            saved_config = json.loads(config.read_text(encoding='utf-8'))
            saved_config['last_engine'] = 'Edge（需联网）'
            config.write_text(json.dumps(saved_config), encoding='utf-8')
            os.utime(final_audio, None)
            reopened_root = tk.Tk()
            with patch.object(AudiobookGenerator, '_create_root_window', return_value=(reopened_root, False)):
                reopened = AudiobookGenerator()
                assert reopened.engine_var.get() == 'Qwen（本地）'
                assert reopened.current_qwen_options() == saved_options
                assert reopened.qwen_sliders[0].winfo_manager() == 'grid'
                assert reopened.get_audio_output_dir() == str(audio_dir)
                wait(reopened_root, lambda: not reopened._audio_check_running, '重开后的章节检查未完成')
                reopened._close_app()
        print('PASS: Qwen 分章导出、同名音频确认和安全替换')


if __name__ == '__main__':
    main()
