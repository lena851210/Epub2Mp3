"""主动审音原生验证；临时 TXT 与词库，不请求真实语音。"""
import json
import sys
import tempfile
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from main import AudiobookGenerator
from pronunciation_choices import location_states
from ui_dialogs import PronunciationPreflightDialog
from smoke_pronunciation_ui import wait, visible


def main():
    if sys.platform != 'darwin':
        raise SystemExit('此界面验证只在 macOS 手动运行。')
    with tempfile.TemporaryDirectory(prefix='proactive-pronunciation-') as folder:
        base = Path(folder)
        book = base/'book_txt'
        book.mkdir()
        texts = {'001 第一章.txt':'第一章\n\n'+'这是较长的背景说明，'*15+'他重重地摔倒了。\n\n她又重重地摔倒了。\n\n后来他重重地摔倒了。',
                 '002 第二章.txt':'第二章\n\n她独自重重地摔倒了。',
                 '003 第三章.txt':'第三章\n\n孩子重重地摔倒了。'}
        for name, text in texts.items():
            (book/name).write_text(text, encoding='utf-8')
        config = base/'config.json'
        config.write_text(json.dumps(dict(last_txt_dir=str(book), edge=dict(voice_name='zh-CN-YunjianNeural'))))
        errors = []
        edge = SimpleNamespace(voices=['云健(男)'], text_to_speech=Mock(side_effect=AssertionError('不应请求真实语音')))
        root = tk.Tk()
        root.report_callback_exception = lambda kind, value, trace: errors.append((kind.__name__, str(value)))
        with patch.object(AudiobookGenerator, '_get_config_path', return_value=str(config)), \
             patch.object(AudiobookGenerator, '_create_root_window', return_value=(root, False)), \
             patch('main.EdgeTTSWrapper', return_value=edge):
            app = AudiobookGenerator()
            app.pronunciation_store.save([])
            wait(root, lambda: not app.pronunciation_preflight.running and not app._audio_check_running, '主动检查未完成')
            assert '读音抽查' in app.pronunciation_btn.cget('text')
            assert not getattr(app, 'pronunciation_dialog', None)
            selected = dict(app.selection_states)
            class Review(PronunciationPreflightDialog):
                def body(self, master):
                    value = super().body(master)
                    self.after(80, lambda: self.choose('review'))
                    return value
            with patch('ui_dialogs.PronunciationPreflightDialog', Review):
                app.start_btn.invoke()
            assert not app.is_generating
            editor = app.pronunciation_dialog
            panel = editor.check_panel
            assert panel.scanned and panel.sample_mode
            row = next(row for row in panel.sample_rows.values() if row['term'] == '重重')
            assert len(row['items']) == 5 and len(row['samples']) == 3
            assert all(len(item['context']) <= 72 for item in row['samples'])
            assert len({item['source'] for item in row['samples']}) == 3
            panel.listing.selection_set(row['id'])
            panel.select()
            assert '抽查第 1 句，共 3 句' == editor.occurrence_counter.get()
            for index in range(3):
                original = editor.fields['sample'].get()
                editor.activate_version_tab(0)
                assert editor.fields['sample'].get() == original
                assert editor.occurrence_position == index
                if index < 2:
                    editor.move_occurrence(1)
            assert not app.pronunciation_preflight.pending()
            states = location_states(row['items'], editor.store.load(), str(book), editor.confirmed)
            assert sum(state == '未核对' for state in states.values()) == 2
            assert editor.tree.get_children() == ()  # 原文核对未混入纠音词库。
            panel.all_positions_btn.invoke()
            assert not panel.sample_mode and len(editor.current_items) == 5
            assert panel.listing.selection() == (editor.current_items[editor.occurrence_position]['review_id'],)
            root.update_idletasks()
            editor.window.geometry('980x620')
            root.update_idletasks()
            for button in (editor.original_btn, editor.version_tabs, panel.all_positions_btn):
                if button is not panel.all_positions_btn:  # 逐处视图已收起此按钮。
                    visible(editor, button)
            assert dict(app.selection_states) == selected
            assert editor.close()
            # 连续切书时旧扫描结果不得覆盖新目录。
            other = base/'other_txt'
            other.mkdir()
            (other/'001 新书.txt').write_text('她经历了重重的考验。', encoding='utf-8')
            app.txt_dir.set(str(book))
            app.load_file_list(str(book))
            app.txt_dir.set(str(other))
            app.load_file_list(str(other))
            wait(root, lambda: not app.pronunciation_preflight.running and not app._audio_check_running, '切换后检查未结束')
            assert app.pronunciation_preflight.directory == str(other.resolve())
            assert all(item['source'] == '001 新书.txt' for group in app.pronunciation_preflight.groups for item in group)
            with patch('ui_dialogs.ask_pronunciation_preflight', return_value=None):
                assert not app.pronunciation_preflight.before_generation()
            with patch('ui_dialogs.ask_pronunciation_preflight', return_value='generate') as ask:
                assert app.pronunciation_preflight.before_generation()
                assert app.pronunciation_preflight.before_generation()
                ask.assert_called_once()
            app.open_pronunciation_manager()
            refreshed = app.pronunciation_dialog
            old_signature = app.pronunciation_preflight.signature
            (other/'001 新书.txt').write_text('新增的句子。她经历了重重的考验。', encoding='utf-8')
            wait(root, lambda: app.pronunciation_preflight.signature != old_signature
                 and not app.pronunciation_preflight.running, '改文后主动结果未刷新', seconds=8)
            assert refreshed.check_panel.preflight_signature == app.pronunciation_preflight.signature
            assert refreshed.current_items[0]['source_hash'] == app.pronunciation_preflight.groups[0][0]['source_hash']
            assert refreshed.close()
            assert all((book/name).read_text(encoding='utf-8') == text for name, text in texts.items())
            edge.text_to_speech.assert_not_called()
            assert not errors, errors
            app.pronunciation_preflight.clear()
            if hasattr(app, 'correction_update_executor'):
                app.correction_update_executor.shutdown(wait=True)
            root.destroy()
            print('PASS: 自动本地预检、生成前先试听、按词组抽查三章样句、保留当前句、未听位置不误标、全词定位、切书丢弃旧结果及直接生成；无真实 TTS。')


if __name__ == '__main__':
    main()
