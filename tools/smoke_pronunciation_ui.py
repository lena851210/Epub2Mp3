"""手动运行的 macOS 界面回归；只使用临时书籍、词库和模拟语音。"""
import json
import shutil
import sys
import tempfile
import time
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pydub.generators import Sine
from main import AudiobookGenerator
from chapter_rebuild import RebuildChaptersDialog
from correction_updates import CorrectionUpdateStore
from models import TTSResult


def wait(root, condition, message, seconds=15):
    deadline, done = time.monotonic()+seconds, [False]
    def check():
        if condition():
            done[0] = True
            root.quit()
        elif time.monotonic() >= deadline:
            root.quit()
        else:
            root.after(20, check)
    root.after(0, check)
    root.mainloop()
    root.update_idletasks()
    if not done[0]:
        raise AssertionError(message)


def visible(editor, widget):
    assert widget.winfo_ismapped(), str(widget)
    x = widget.winfo_rootx()-editor.window.winfo_rootx()
    y = widget.winfo_rooty()-editor.window.winfo_rooty()
    assert x >= 0 and y >= 0 and x+widget.winfo_width() <= editor.window.winfo_width()
    assert y+widget.winfo_height() <= editor.window.winfo_height()
    assert widget.winfo_width() >= widget.winfo_reqwidth()


def search_term(root, editor, term):
    editor.notebook.select(editor.manual_tab)
    root.update()
    panel = editor.manual_panel
    panel.chapter.set('全部章节')
    panel.query.set(term)
    panel.search_btn.invoke()
    wait(root, lambda: panel.job is None and bool(editor.current_items)
         and editor.fields['term'].get() == term, '查找未完成 ' + term)
    root.update()


def main():
    if sys.platform != 'darwin':
        raise SystemExit('此界面验证脚本只在 macOS 手动运行。')
    with tempfile.TemporaryDirectory(prefix='pronunciation-ui-') as folder:
        base = Path(folder)
        book, audio = base/'demo_txt', base/'demo_Audio'
        book.mkdir(); audio.mkdir()
        texts = {
            '001 第一章.txt': '心理学家研究过这种现象——收藏这一行为在人痛苦时能够带来的甜蜜慰藉。\n他能降就好，若实在不降，就另作安排。',
            '002 第二章.txt': '一行人走来。重重难关。他能降就好。她也不降。',
            '003 第三章.txt': '天气晴朗，无须修改。',
        }
        for name, text in texts.items():
            (book/name).write_text(text, encoding='utf-8')
        fixture = base/'generated.mp3'
        Sine(500).to_audio_segment(duration=300).export(fixture, format='mp3', bitrate='32k')
        for name in texts:
            Sine(200).to_audio_segment(duration=200).export(audio/Path(name).with_suffix('.mp3'), format='mp3', bitrate='32k')
        old = {path.name: path.read_bytes() for path in audio.glob('*.mp3')}
        config = base/'config.json'
        config.write_text(json.dumps(dict(last_txt_dir=str(book), merge_audio=False,
            edge=dict(voice_name='zh-CN-YunjianNeural', speed=.8, pitch=0, volume=100))))
        spoken, audition_settings, errors = [], [], []
        def tts(text, voice, speed, pitch, volume, output_file, **kwargs):
            spoken.append(text)
            audition_settings.append((voice, speed, pitch, volume))
            shutil.copyfile(fixture, output_file)
        edge = SimpleNamespace(voices=['云健(男)'], text_to_speech=tts)
        root = tk.Tk()
        root.report_callback_exception = lambda kind, value, trace: errors.append((kind.__name__, str(value)))
        with patch.object(AudiobookGenerator, '_get_config_path', return_value=str(config)), \
             patch.object(AudiobookGenerator, '_create_root_window', return_value=(root, False)), \
             patch.object(AudiobookGenerator, '_start_async_audio_status_check'), \
             patch('main.EdgeTTSWrapper', return_value=edge), \
             patch('chapter_rebuild.ask_existing_audio', return_value='archive'), \
             patch('generation_manager.messagebox.askyesno', return_value=False), \
             patch('generation_manager.messagebox.showinfo'), \
             patch('generation_manager.messagebox.showerror', side_effect=lambda *a, **k: errors.append(a)):
            app = AudiobookGenerator()
            app.pronunciation_store.save([])
            selection = dict(app.selection_states)
            def open_editor():
                wait(root, lambda: not app.pronunciation_preflight.running, '主动预检未完成')
                app.open_pronunciation_manager()
                editor = app.pronunciation_dialog
                assert editor._auto_job is None and not editor.check_panel.running
                return editor
            def settled(editor):
                wait(root, lambda: not editor._update_jobs, '章节统计未结束')
                assert not editor.updates_error, editor.updates_error
            editor = open_editor()
            assert editor.notebook.select() == str(editor.check_tab)
            assert editor.library_window.state() == 'withdrawn'
            assert editor.check_panel.scanned
            search_term(root, editor, '行为')
            assert editor.target_caption.get() == '行为'
            search_term(root, editor, '一行')
            assert len(editor.current_items) == 2
            search_term(root, editor, '不降')
            assert editor.version.get() == 'original'
            listing = editor.manual_panel.listing
            assert listing.set('0', 'reading') == '原音' and listing.set('0', 'status') == '未审核'
            anchor = (editor.current_items[0]['source'], editor.current_items[0]['offset'])
            editor.activate_version_tab(1)
            editor.fields['replacement'].set('不祥')
            with patch('pronunciation_dialog.subprocess.Popen', return_value=Mock(poll=Mock(return_value=0), returncode=0)):
                editor.original_btn.invoke()
                wait(root, lambda: not editor.busy, '原文试听未结束')
                original = spoken[-1]
                editor.candidate_btn.invoke()
                wait(root, lambda: not editor.busy, '修正试听未结束')
                assert '不降' in original and '不祥' in spoken[-1]
                assert audition_settings[-1] == audition_settings[-2]
            assert not editor.store.load()
            assert editor.commit_current(), editor.status.get()
            local_id = editor.current_id
            assert len(editor.current_items) == 2
            assert (editor.current_items[0]['source'], editor.current_items[0]['offset']) == anchor
            assert listing.set('0', 'reading') == '纠音' and listing.set('0', 'status') == '已核准'
            assert listing.set('1', 'reading') == '原音' and listing.set('1', 'status') == '未审核'
            settled(editor)
            editor.activate_version_tab(0)
            assert editor.commit_current()
            settled(editor)
            assert not editor.pending_chapters
            assert listing.set('0', 'reading') == '原音' and listing.set('0', 'status') == '已核准'
            editor.activate_version_tab(1)
            assert editor.fields['replacement'].get() == '不祥'
            editor.move_occurrence(1)
            assert listing.selection() == ('1',)
            before_cancel = editor.store.path.read_bytes()
            editor.activate_version_tab(1)
            editor.fields['replacement'].set('不降')  # 与关键词相同，不能保存
            with patch('pronunciation_dialog.ask_unsaved_changes', return_value=None) as ask:
                editor.move_occurrence(-1)
                ask.assert_called_once()
            assert listing.selection() == ('1',) and editor.occurrence_position == 1
            with patch('pronunciation_dialog.ask_unsaved_changes', return_value=False):
                editor.move_occurrence(-1)
            assert editor.store.path.read_bytes() == before_cancel
            assert editor.fields['replacement'].get() == '不祥' and listing.selection() == ('0',)
            search_term(root, editor, '能降就好')
            editor.activate_version_tab(1)
            editor.fields['replacement'].set('能祥就好')
            editor.scope.set(editor.book_label)
            editor.scope_selected()
            assert editor.commit_current(), editor.status.get()
            settled(editor)
            assert set(editor.pending_chapters) == {'001 第一章.txt', '002 第二章.txt'}
            assert listing.set('1', 'status') == '遵循记录'
            editor.show_library()
            assert editor.library_window.state() == 'normal'
            assert '不祥' in editor.tree.set(local_id, 'replacement')
            editor.tree.selection_set(local_id)
            editor.select()
            wait(root, lambda: editor.current_items and editor.current_id == local_id, '词库条目未带入')
            assert editor.library_window.state() == 'withdrawn'
            tkfont.nametofont('TkDefaultFont').configure(size=17)
            editor.window.geometry('980x620')
            root.update_idletasks()
            for button in (editor.previous_btn, editor.next_btn, editor.original_btn,
                           editor.candidate_btn, editor.audio_update_btn):
                visible(editor, button)
            assert editor.original_btn.cget('text') == '试听原文'
            assert editor.candidate_btn.cget('text') == '试听纠音'
            tkfont.nametofont('TkDefaultFont').configure(size=13)
            class LocateFirst(RebuildChaptersDialog):
                def body(self, master):
                    value = super().body(master)
                    self.after(80, self.locate_first)
                    return value
                def locate_first(self):
                    name = self.plan.entries[0].filename
                    self.table.selection_set(name)
                    self.show_details()
                    assert len(self.details_table.get_children()) == 2
                    assert self.table.item(name, 'values')[1] == Path(name).with_suffix('.mp3').name
                    self.details_table.selection_set('0')
                    self.locate_change()
            with patch('chapter_rebuild.RebuildChaptersDialog', LocateFirst):
                editor.open_pending_audio()
            assert editor.current_items[0]['source'] == '001 第一章.txt'
            assert not app.is_generating
            assert len(editor.pending_chapters) == 2
            class ApproveFirst(RebuildChaptersDialog):
                def body(self, master):
                    value = super().body(master)
                    self.after(80, self.approve)
                    return value
                def approve(self):
                    assert len(self.plan.entries) == 2
                    self.flip('002 第二章.txt')
                    self.ok()
            with patch('chapter_rebuild.RebuildChaptersDialog', ApproveFirst):
                editor.open_pending_audio()
            wait(root, lambda: not app.is_generating, '第一章更新未完成', seconds=25)
            updates = CorrectionUpdateStore(base/'pronunciation_audio_updates.json')
            assert set(updates.pending(book, audio)) == {'002 第二章.txt'}
            assert any('能祥' in text and '不祥' in text for text in spoken)
            assert (app.task_rebuild_plan.backup_dir/'001 第一章.mp3').read_bytes() != old['001 第一章.mp3']
            assert (audio/'001 第一章.mp3').read_bytes() == old['001 第一章.mp3']
            assert '当前生效的纠音（2 处）' in (app.task_rebuild_plan.backup_dir/'001 第一章_纠音记录.txt').read_text()
            assert (audio/'002 第二章.mp3').read_bytes() == old['002 第二章.mp3']
            assert (audio/'003 第三章.mp3').read_bytes() == old['003 第三章.mp3']
            assert dict(app.selection_states) == selection
            assert all((book/name).read_text() == text for name, text in texts.items())
            editor = open_editor()
            assert len(editor.pending_chapters) == 1
            class ApproveAll(RebuildChaptersDialog):
                def body(self, master):
                    value = super().body(master)
                    self.after(80, self.ok)
                    return value
            with patch('chapter_rebuild.RebuildChaptersDialog', ApproveAll), patch('generation_manager._process_audio_chunk', return_value=TTSResult.FAILED):
                editor.open_pending_audio()
                wait(root, lambda: not app.is_generating, '失败任务未结束')
            assert len(updates.pending(book, audio)) == 1
            assert (audio/'002 第二章.mp3').read_bytes() == old['002 第二章.mp3']
            editor = open_editor()
            (book/'004 第四章.txt').write_text('她屏住呼吸。', encoding='utf-8')
            shutil.copyfile(fixture, audio/'004-1 第四章.mp3')
            before = editor.store.load()
            editor.store.upsert(dict(id='screen-test', term='屏住', replacement='丙住', reading='', voice='test',
                                    book='', enabled=True, sample='', validation='临时测试'))
            editor.track_rule_change(before)
            settled(editor)
            assert editor.pending_chapters['004 第四章.txt']['blocked']
            class InspectMixed(RebuildChaptersDialog):
                def body(self, master):
                    value = super().body(master)
                    self.after(80, self.inspect_mixed)
                    return value
                def inspect_mixed(self):
                    assert len(self.plan.blocked) == 1
                    count = len(self.selected)
                    self.flip('004 第四章.txt')
                    assert len(self.selected) == count
                    self.table.selection_set('004 第四章.txt')
                    self.show_details()
                    assert '暂不支持' in self.detail_label.get()
                    assert self.details_table.get_children()
                    if '--inspect' in sys.argv:
                        self.after(55000, self.cancel)
                        print('INSPECT: 更新清单已打开，55 秒后自动关闭。', flush=True)
                    else:
                        self.cancel()
            with patch('chapter_rebuild.RebuildChaptersDialog', InspectMixed):
                editor.open_pending_audio()
            assert len(updates.pending(book, audio)) == 2
            assert not errors, errors
            app.correction_update_executor.shutdown(wait=True)
            root.destroy()
    print('PASS: 逐处列表、单选读法、原地确认、局部原文保护、草稿取消与高亮同步、同句纠音、词库恢复、小窗口布局及安全更新；仅临时数据，无网络请求。')


if __name__ == '__main__':
    main()
