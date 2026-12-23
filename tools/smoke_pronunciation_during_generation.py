"""临时书稿和本地模拟语音，验证转换期间的试听、保存和停止。"""
import json
import shutil
import sys
import tempfile
import threading
import tkinter as tk
import traceback
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pydub.generators import Sine
from main import AudiobookGenerator
from smoke_pronunciation_ui import wait


def main():
    with tempfile.TemporaryDirectory(prefix='concurrent-reading-') as folder:
        base = Path(folder)
        book, audio = base/'demo_txt', base/'demo_Audio'
        book.mkdir()
        chapters = ['001 第一章.txt', '002 第二章.txt', '003 第三章.txt']
        texts = ['她屏住呼吸。', '他屏住呼吸。', '天气晴朗。']
        for name, raw in zip(chapters, texts):
            (book/name).write_text(raw)
        config = base/'config.json'
        config.write_text(json.dumps(dict(last_txt_dir=str(book), merge_audio=False)))
        tone = base/'tone.mp3'
        Sine(400).to_audio_segment(duration=300).export(tone, format='mp3', bitrate='32k')
        started, release = threading.Event(), threading.Event()
        hold_preview = threading.Event()
        chapters_spoken, previews, errors = [], [], []

        def synthesize(text, voice, speed, pitch, volume, output_file, cancel_event, **kwargs):
            if cancel_event is app.tts_cancel_event:
                chapters_spoken.append(text)
                if not started.is_set():
                    started.set()
                    assert release.wait(20)
            else:
                previews.append(text)
                if hold_preview.is_set():
                    assert cancel_event.wait(5)
                    return
            shutil.copyfile(tone, output_file)

        root = tk.Tk()
        root.report_callback_exception = lambda *args: errors.append(''.join(traceback.format_exception(*args)))
        edge = SimpleNamespace(voices=['云健(男)'], text_to_speech=synthesize)
        with patch.object(AudiobookGenerator, '_get_config_path', return_value=str(config)), \
             patch.object(AudiobookGenerator, '_create_root_window', return_value=(root, False)), \
             patch('main.EdgeTTSWrapper', return_value=edge), \
             patch('generation_manager.messagebox.showinfo') as result, \
             patch('generation_manager.messagebox.showerror', side_effect=lambda *args, **kw: errors.append(args)), \
             patch('generation_manager.messagebox.askyesno', return_value=False), \
             patch('ui_dialogs.ask_pronunciation_preflight', return_value='generate'):
            app = AudiobookGenerator()
            app.pronunciation_store.save([])
            wait(root, lambda: not app._audio_check_running and not app.pronunciation_preflight.running, '未载入')
            assert app.start_generation()
            wait(root, started.is_set, '未开始转换')
            try:
                assert app.is_generating and app.pronunciation_btn.instate(['!disabled'])
                assert app.txt_dir_entry.instate(['disabled']) and app.merge_check.instate(['disabled'])
                app.pronunciation_btn.invoke()
                editor = app.pronunciation_dialog
                editor.notebook.select(editor.manual_tab)
                root.update()
                panel = editor.manual_panel
                panel.query.set('屏住')
                panel.search()
                wait(root, lambda: panel.job is None and len(editor.current_items) == 2, '无法查词')
                assert editor.audio_update_btn.instate(['disabled'])
                assert '排队章节' in editor.audio_update_text.get()
                assert not app.start_generation()
                editor.activate_version_tab(1)
                editor.fields['replacement'].set('丙住')
                editor.scope_radios[1].invoke()
                with patch('pronunciation_dialog.subprocess') as player:
                    player.Popen.return_value = Mock(poll=Mock(return_value=0), returncode=0)
                    editor.candidate_btn.invoke()
                    wait(root, lambda: not editor.busy, '试听未完成')
                    assert previews and '丙住' in previews[-1], (previews, editor.status.get())
                    assert player.Popen.called
                editor.next_btn.invoke()
                assert any(r['replacement'] == '丙住' for r in editor.store.load())
                saved = editor.store.path.read_bytes()
                hold_preview.set()
                editor.original_btn.invoke()
                wait(root, lambda: len(previews) == 2, '未开始第二次试听')
                editor.original_btn.invoke()
                wait(root, lambda: not editor.busy, '未能单独停止试听')
                assert app.is_generating
                assert not app.tts_cancel_event.is_set()
            finally:
                release.set()
            wait(root, lambda: not app.is_generating and not editor._converting, '生成未完成', seconds=25)
            wait(root, lambda: set(editor.pending_chapters) == {chapters[0]}, '只有已开读的第一章需要更新')
            assert editor.audio_update_btn.instate(['!disabled'])
            assert app.txt_dir_entry.instate(['!disabled'])
            assert len(list(audio.glob('*.mp3'))) == 3
            assert '屏住' in chapters_spoken[0] and '丙住' in chapters_spoken[1], chapters_spoken
            assert app._home_update_rows == {chapters[0]}
            assert '还有 1 章需更新纠音' in result.call_args.args[1]
            assert saved == editor.store.path.read_bytes()
            assert not editor.dirty(), (editor._baseline, editor.form_state(), editor._explicit_choice)
            old = {path: path.read_bytes() for path in audio.glob('*.mp3')}
            started.clear()
            release.clear()
            with patch('generation_manager.ask_existing_audio', return_value='archive'), \
                 patch.object(editor.store, 'save', wraps=editor.store.save) as write_rules:
                assert app.start_generation()
                wait(root, lambda: started.is_set() and editor._converting, '重做未开始')
                assert editor.audio_update_btn.instate(['disabled'])
                editor.original_btn.invoke()
                wait(root, lambda: len(previews) == 3, '重做期间无法试听')
                app.stop_generation()
                release.set()
                wait(root, lambda: not app.is_generating and not editor._converting, '未停止')
                assert editor.busy and not editor._cancel.is_set()
                editor.original_btn.invoke()
                wait(root, lambda: not editor.busy, '重做结束后无法停止试听')
                write_rules.assert_not_called()
            assert '丙住' in chapters_spoken[-1]
            assert all(path.read_bytes() == data for path, data in old.items())
            assert not (audio/'纠音备份').exists()
            assert editor.store.path.read_bytes() == saved, (json.loads(saved), editor.store.load())
            assert set(app.audio_update_store.pending(book, audio)) == {chapters[0]}
            assert not errors, errors
            assert editor.close()
            app.pronunciation_preflight.clear()
            app.correction_update_executor.shutdown(wait=True)
            root.destroy()
        print('PASS: 转换中查词、试听、保存、首章与后续章复核、停止和旧音频保护。')


if __name__ == '__main__':
    main()
