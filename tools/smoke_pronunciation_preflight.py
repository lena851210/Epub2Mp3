"""普通用户两条路径：临时 TXT 首次生成，再搜索纠音并更新；不访问 TTS 网络。"""
import json
import shutil
import sys
import tempfile
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pydub.generators import Sine
from main import AudiobookGenerator
from chapter_rebuild import RebuildChaptersDialog
from pronunciation_store import PronunciationStore
from smoke_pronunciation_ui import wait, visible, search_term


def main():
    if sys.platform != 'darwin':
        raise SystemExit('此界面验证脚本只在 macOS 手动运行。')
    with tempfile.TemporaryDirectory(prefix='pronunciation-two-paths-') as folder:
        base = Path(folder)
        book, audio = base/'demo_txt', base/'demo_Audio'
        book.mkdir()
        texts = {
            '001 第一章.txt': '她屏住呼吸。收藏这一行为令人快乐。一行人走来。',
            '002 第二章.txt': '林悦放下书。他投降了。',
            '003 第三章.txt': '天气晴朗。',
        }
        for name, text in texts.items():
            (book/name).write_text(text, encoding='utf-8')
        fixture, repaired = base/'speech.mp3', base/'repaired.mp3'
        Sine(400).to_audio_segment(duration=300).export(fixture, format='mp3', bitrate='32k')
        Sine(800).to_audio_segment(duration=400).export(repaired, format='mp3', bitrate='32k')
        active_fixture, spoken, settings, errors = [fixture], [], [], []
        def tts(text, voice, speed, pitch, volume, output_file, **kwargs):
            spoken.append(text)
            settings.append((voice, speed, pitch, volume))
            shutil.copyfile(active_fixture[0], output_file)
        edge = SimpleNamespace(voices=['云健(男)'], text_to_speech=tts)
        config = base/'config.json'
        config.write_text(json.dumps(dict(last_txt_dir=str(book), merge_audio=False,
            edge=dict(voice_name='zh-CN-YunjianNeural', speed=.8, pitch=0, volume=100))))
        root = tk.Tk()
        root.report_callback_exception = lambda kind, value, trace: errors.append((kind.__name__, str(value)))
        with patch.object(AudiobookGenerator, '_get_config_path', return_value=str(config)), \
             patch.object(AudiobookGenerator, '_create_root_window', return_value=(root, False)), \
             patch('main.EdgeTTSWrapper', return_value=edge), \
             patch('ui_dialogs.ask_pronunciation_preflight', return_value='generate'), \
             patch('generation_manager.messagebox.showinfo'), \
             patch('generation_manager.messagebox.showerror', side_effect=lambda *a, **k: errors.append(a)):
            app = AudiobookGenerator()
            app.pronunciation_store.save([])
            wait(root, lambda: not getattr(app, '_audio_check_running', False), '初始章节列表未就绪')
            wait(root, lambda: not app.pronunciation_preflight.running, '主动预检未完成')
            assert len(app.get_selected_files()) == 3
            with patch('ui_dialogs.ask_pronunciation_preflight', return_value='review'):
                app.start_btn.invoke()
            assert not app.is_generating and not spoken
            original_selection = dict(app.selection_states)
            app.open_pronunciation_manager()
            editor = app.pronunciation_dialog
            assert editor.notebook.select() == str(editor.check_tab)
            assert not editor.has_existing_audio and not editor.check_panel.running
            root.update_idletasks()
            visible(editor, editor.audio_update_btn)
            assert editor.audio_update_btn.cget('text') == '生成音频…'
            search_term(root, editor, '屏住')
            editor.activate_version_tab(1)
            editor.fields['replacement'].set('丙住')
            with patch('pronunciation_dialog.subprocess.Popen', return_value=Mock(poll=Mock(return_value=0), returncode=0)):
                editor.original_btn.invoke()
                wait(root, lambda: not editor.busy, '生成前原文试听未结束')
                assert '屏住' in spoken[-1]
                editor.candidate_btn.invoke()
                wait(root, lambda: not editor.busy, '生成前修正试听未结束')
                assert '丙住' in spoken[-1] and settings[-1] == settings[-2]
            assert not editor.store.load()
            search_term(root, editor, '一行')
            assert len(editor.store.load()) == 1 and not editor.pending_chapters
            editor.activate_version_tab(0)
            assert editor.commit_current()
            editor.show_library()
            ids = editor.tree.get_children()
            assert editor.library_window.title() == '纠音记录'
            assert len(ids) == 2
            editor.library_window.withdraw()
            records = PronunciationStore(editor.store.path).load()
            assert len(records) == 2 and any(r.get('use_original') for r in records)
            assert editor.close()
            assert not editor.window.winfo_exists() and dict(app.selection_states) == original_selection
            assert not audio.exists() or not list(audio.glob('*.mp3'))
            spoken.clear()
            assert str(app.start_btn.cget('state')) != 'disabled'
            app.start_btn.invoke()
            wait(root, lambda: not app.is_generating, '首次生成未结束', seconds=25)
            assert len(list(audio.glob('*.mp3'))) == 3
            assert any('丙住' in text for text in spoken)
            assert not any('屏住' in text for text in spoken)
            assert any('一行人' in text for text in spoken)
            old = {path.name: path.read_bytes() for path in audio.glob('*.mp3')}

            # 模拟收听后回来搜索人名；这不是自动检查候选，也能定位和纠音。
            app.open_pronunciation_manager()
            editor = app.pronunciation_dialog
            assert editor.has_existing_audio and editor.notebook.select() == str(editor.check_tab)
            assert editor.tree.get_children() == ids
            search_term(root, editor, '一行')
            assert editor.manual_panel.listing.set('0', 'status') == '已核准'
            search_term(root, editor, '林悦')
            editor.activate_version_tab(1)
            editor.fields['replacement'].set('林月')
            assert editor.commit_current()
            wait(root, lambda: not editor._update_jobs, '待更新章节统计未结束')
            assert not editor.updates_error and set(editor.pending_chapters) == {'002 第二章.txt'}
            assert '1 章音频待更新' in editor.audio_update_text.get()
            assert all((audio/name).read_bytes() == data for name, data in old.items())
            active_fixture[0] = repaired
            class Approve(RebuildChaptersDialog):
                def body(self, master):
                    value = super().body(master)
                    self.after(80, self.ok)
                    return value
            with patch('chapter_rebuild.RebuildChaptersDialog', Approve), patch('chapter_rebuild.ask_existing_audio', return_value='overwrite'):
                editor.audio_update_btn.invoke()
            wait(root, lambda: not app.is_generating, '修正章节更新未结束', seconds=25)
            assert any('林月' in text for text in spoken)
            assert (audio/'002 第二章.mp3').read_bytes() != old['002 第二章.mp3']
            assert all((audio/name).read_bytes() == old[name] for name in ('001 第一章.mp3', '003 第三章.mp3'))
            assert not (app.task_rebuild_plan.backup_dir/'002 第二章.mp3').exists()
            report = app.task_rebuild_plan.backup_dir/'002 第二章_纠音记录.txt'
            assert '林悦 → 林月' in report.read_text() and '音频位置：主音频目录' in report.read_text()
            assert all((book/name).read_text() == text for name, text in texts.items())
            assert not errors, errors
            if editor.window.winfo_exists():
                editor.close()
            # 在另一本书保存全局读法，再切回这本已生成的书。
            other = base/'other_txt'
            other.mkdir()
            (other/'001 测试.txt').write_text('天气晴朗。')
            def switch_book(path):
                app.txt_dir.set(str(path))
                app.load_file_list(str(path))
                wait(root, lambda: not app._audio_check_running and not app.pronunciation_preflight.running,
                     '切书后检查未结束')
            switch_book(other)
            editor = app.open_pronunciation_manager()
            search_term(root, editor, '天气晴朗')
            editor.activate_version_tab(1)
            editor.fields['replacement'].set('天气晴郎')
            editor.scope_radios[2].invoke()
            assert editor.close()
            assert not app.audio_update_store.pending(book, audio)
            switch_book(book)
            chapter = '003 第三章.txt'
            assert app._home_update_rows == {chapter}, app._home_update_rows
            target = audio/'003 第三章.mp3'
            repaired.replace(target)
            # 换入外部音频后撤销全局读法，不能默认勾选这章。
            before = app.pronunciation_store.load()
            rule = next(r for r in before if r['term'] == '天气晴朗')
            app.pronunciation_store.delete(rule['id'])
            app.audio_update_store.record_change(book, audio, before, app.pronunciation_store.load())
            inspected = []
            class InspectReplacement(RebuildChaptersDialog):
                def buttonbox(self):
                    super().buttonbox()
                    inspected.append((self.table.set(chapter, 'action'), self.detail_label.get(), set(self.selected)))
                    self.flip(chapter)
                    inspected.append(set(self.selected))
                    self.after(60, self.cancel)
            with patch('chapter_rebuild.RebuildChaptersDialog', InspectReplacement):
                app.review_pending_audio(source=chapter)
            assert inspected[0][0] == '需核对音频' and '无法确认' in inspected[0][1], inspected
            assert not inspected[0][2] and inspected[1] == {chapter}
            assert target.read_bytes() != old[target.name] and not app.is_generating
            assert not errors, errors
            app.correction_update_executor.shutdown(wait=True)
            root.destroy()
            print('PASS: 临时 TXT → 检查重点疑点 → 对照试听 → 离开时保存纠音和原音 → 返回首次生成 → 重开搜索人名 → 只覆盖对应章节、跨书补查及外部文件保护；无网络请求。')


if __name__ == '__main__':
    main()
