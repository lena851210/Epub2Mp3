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
from smoke_pronunciation_ui import wait, visible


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
            assert '首次生成' in editor.audio_update_text.get()
            root.update_idletasks()
            visible(editor, editor.audio_update_btn)
            assert editor.audio_update_btn.cget('text') == '返回生成 MP3'
            editor.check_panel.scan_btn.invoke()
            wait(root, lambda: editor.current_items and not editor.check_panel.running, '生成前检查未完成')
            panel = editor.check_panel
            assert [item['term'] for item in panel.locations] == ['一行']
            panel.view.set('全部候选')
            item = next(item for item in panel.locations if item['term'] == '屏住')
            panel.listing.selection_set(item['review_id'])
            panel.select()
            editor.activate_version_tab(1)
            editor.fields['replacement'].set('丙住')
            with patch('pronunciation_dialog.subprocess.Popen', return_value=Mock(poll=Mock(return_value=0), returncode=0)):
                editor.original_btn.invoke()
                wait(root, lambda: not editor.busy, '生成前原文试听未结束')
                assert '屏住' in spoken[-1]
                editor.candidate_btn.invoke()
                wait(root, lambda: not editor.busy, '生成前修正试听未结束')
                assert '丙住' in spoken[-1] and settings[-1] == settings[-2]
            editor.save_btn.invoke()
            assert editor.state.get() == '当前采用纠音' and not editor.pending_chapters
            editor.check_panel.view.set('全部疑点')
            panel = editor.check_panel
            item = next(item for item in panel.locations if item['term'] == '一行')
            panel.listing.selection_set(item['review_id'])
            panel.select()
            editor.activate_version_tab(0)
            assert editor.state.get() == '当前采用原音 · 已确认'
            editor.show_library()
            ids = editor.tree.get_children()
            assert editor.library_window.title() == '纠音记录'
            assert len(ids) == 1 and editor.tree.set(ids[0], 'replacement').startswith('丙住 · ')
            editor.library_window.withdraw()
            assert len(PronunciationStore(editor.store.path).load()) == 2  # 核对仍持久化，但不列入纠音词库。
            editor.audio_update_btn.invoke()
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
            panel = editor.check_panel
            panel.view.set('已处理')
            original = next(value for value in panel.locations if value['term'] == '一行')
            panel.listing.selection_set(original['review_id'])
            panel.select()
            assert editor.state.get() == '当前采用原音 · 已确认'
            editor.notebook.select(editor.manual_tab)
            editor.manual_panel.query.set('林悦')
            editor.manual_panel.search_btn.invoke()
            wait(root, lambda: editor.current_items and editor.current_items[0]['term'] == '林悦', '人名定位失败')
            editor.activate_version_tab(1)
            editor.fields['replacement'].set('林月')
            editor.save_btn.invoke()
            wait(root, lambda: not editor._update_jobs, '待更新章节统计未结束')
            assert not editor.updates_error and set(editor.pending_chapters) == {'002 第二章.txt'}
            assert '1 章 MP3 待更新' in editor.audio_update_text.get()
            assert all((audio/name).read_bytes() == data for name, data in old.items())
            active_fixture[0] = repaired
            class Approve(RebuildChaptersDialog):
                def body(self, master):
                    value = super().body(master)
                    self.after(80, self.ok)
                    return value
            with patch('chapter_rebuild.RebuildChaptersDialog', Approve):
                editor.audio_update_btn.invoke()
            wait(root, lambda: not app.is_generating, '修正章节更新未结束', seconds=25)
            assert any('林月' in text for text in spoken)
            assert (audio/'002 第二章.mp3').read_bytes() != old['002 第二章.mp3']
            assert all((audio/name).read_bytes() == old[name] for name in ('001 第一章.mp3', '003 第三章.mp3'))
            assert (app.task_rebuild_plan.backup_dir/'002 第二章.mp3').read_bytes() == old['002 第二章.mp3']
            assert all((book/name).read_text() == text for name, text in texts.items())
            assert not errors, errors
            if editor.window.winfo_exists():
                editor.close()
            app.correction_update_executor.shutdown(wait=True)
            root.destroy()
            print('PASS: 临时 TXT → 检查重点疑点 → 对照试听 → 保存纠音／原文核对分离 → 返回首次生成 → 重开搜索人名 → 只更新对应章节并备份；无网络请求。')


if __name__ == '__main__':
    main()
