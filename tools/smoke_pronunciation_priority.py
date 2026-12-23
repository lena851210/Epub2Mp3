"""主流程改造的原生验收；只用临时书籍与模拟 TTS。"""
import json
import shutil
import sys
import tempfile
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from main import AudiobookGenerator
from audio_processor import prepare_reading_text
from pronunciation_store import resolve_rules
from ui_dialogs import DeleteRuleDialog
from pydub.generators import Sine
from smoke_pronunciation_ui import wait, visible, search_term


def main():
    with tempfile.TemporaryDirectory(prefix='pronunciation-priority-') as folder:
        base = Path(folder)
        book = base/'样书_txt'; book.mkdir()
        texts = {'001 第一章.txt': '柏拉图的故事发人深省。\n陈某能降最好，若实在不降，就另作安排。\n她经历了重重的考验。他重重地摔下。',
                 '002 第二章.txt': '他们一行人走来。纸上有一行字。'}
        for name, text in texts.items():
            (book/name).write_text(text, encoding='utf-8')
        config = base/'config.json'
        config.write_text(json.dumps(dict(last_txt_dir=str(book), merge_audio=False,
            edge=dict(voice_name='zh-CN-YunjianNeural', speed=.8, pitch=0, volume=100))))
        fixture = base/'preview.mp3'
        Sine(400).to_audio_segment(duration=120).export(fixture, format='mp3')
        spoken, errors = [], []
        def tts(text, voice, speed, pitch, volume, output_file, **kwargs):
            spoken.append(text)
            shutil.copyfile(fixture, output_file)
        root = tk.Tk()
        root.report_callback_exception = lambda kind, value, trace: errors.append((kind.__name__, str(value)))
        with patch.object(AudiobookGenerator, '_get_config_path', return_value=str(config)), \
             patch.object(AudiobookGenerator, '_create_root_window', return_value=(root, False)), \
             patch('main.EdgeTTSWrapper', return_value=SimpleNamespace(voices=['云健(男)'], text_to_speech=tts)):
            app = AudiobookGenerator()
            app.pronunciation_store.save([])
            wait(root, lambda: not app.pronunciation_preflight.running and not app._audio_check_running, '预检未结束')
            app.open_pronunciation_manager()
            editor = app.pronunciation_dialog
            panel = editor.check_panel
            assert {panel.listing.set(row, 'term') for row in panel.listing.get_children()} >= {'重重', '一行'}
            panel.search.set('重重')
            identity = next(item['review_id'] for item in panel.locations if '考验' in item['context'])
            panel.listing.selection_set(identity)
            panel.select()
            root.update_idletasks()
            assert not editor.setup_frame.winfo_ismapped()
            assert not editor.candidate_btn.winfo_ismapped()
            original = editor.fields['sample'].get()
            if '--inspect' in sys.argv:
                editor.window.lift()
                print('INSPECT: 临时样书窗口，55 秒后继续验收。', flush=True)
                root.after(55000, root.quit); root.mainloop()
            editor.activate_version_tab(0)
            assert editor.fields['sample'].get() == original and editor.occurrence_position == 0
            assert not editor.tree.get_children()
            assert editor.commit_current()
            assert panel.listing.set(identity, 'status') == '已核准'
            editor.show_library()
            assert editor.library_window.state() == 'normal'
            assert len(editor.tree.get_children()) == 1
            editor.library_window.withdraw()
            panel.search.set('')
            search_term(root, editor, '不降')
            context = editor.fields['sample'].get()
            cut = context.index('能降')
            editor.sample_text.delete('1.0', f'1.0+{cut}c')
            root.update()
            target = editor.target_offset()
            assert target == texts['001 第一章.txt'].index('不降')
            assert editor.restore_sample_btn.winfo_ismapped()
            editor.activate_version_tab(1)
            root.update()
            assert not editor.dirty()  # 展开空白表单不产生保存弹窗。
            assert editor.replacement_entry.winfo_rooty() >= editor.editor_canvas.winfo_rooty()
            assert editor.replacement_entry.winfo_rooty()+editor.replacement_entry.winfo_height() <= editor.editor_canvas.winfo_rooty()+editor.editor_canvas.winfo_height()
            editor.fields['replacement'].set('不祥')
            assert editor.commit_current(), editor.status.get()
            assert editor.fields['sample'].get().startswith('能降')
            editor.sample_text.tag_add('sel', '1.0', '1.0+2c')
            editor.use_selected_phrase(keyword_only=True)
            assert editor.fields['term'].get() == '能降'
            editor.activate_version_tab(1)
            editor.fields['replacement'].set('能祥')
            with patch('pronunciation_dialog.subprocess.Popen', return_value=Mock(poll=Mock(return_value=0), returncode=0)):
                editor.candidate_btn.invoke()
                wait(root, lambda: not editor.busy, '修正试听未结束')
            assert spoken[-1].startswith('能祥最好') and '不祥' in spoken[-1]
            assert editor.commit_current(), editor.status.get()
            rules = resolve_rules(editor.store.load(), '', book)
            prepared = prepare_reading_text(texts['001 第一章.txt'], '', True, rules, source='001 第一章.txt')
            assert '能祥' in prepared and '不祥' in prepared
            assert all((book/name).read_text() == text for name, text in texts.items())
            editor.restore_sample_btn.invoke()
            assert editor.fields['sample'].get() == editor.current_items[editor.occurrence_position]['context']
            # 共享范围按语境隔离，表示力度的另一处不应读成 chóng chóng。
            search_term(root, editor, '重重')
            editor.activate_version_tab(1)
            editor.fields['replacement'].set('虫虫')
            editor.scope.set(editor.book_label)
            editor.scope_selected()
            assert editor.commit_current(), editor.status.get()
            prepared = prepare_reading_text(texts['001 第一章.txt'], '', True,
                                            resolve_rules(editor.store.load(), '', book), source='001 第一章.txt')
            assert '虫虫的考验' in prepared and '重重地摔下' in prepared, prepared
            editor.move_occurrence(1)
            assert editor.version.get() == 'original'
            editor.window.geometry('980x620'); root.update_idletasks()
            for button in (editor.original_btn, editor.version_tabs, editor.audio_update_btn):
                visible(editor, button)

            # 单击选中，取消确认时保留；确认后只删除选中的真实纠音。
            editor.show_library()
            target = next(rule['id'] for rule in editor.store.load() if rule['term'] == '不降')
            editor.tree.selection_set(target)
            root.update()
            assert editor.library_window.state() == 'normal'
            assert not editor.delete_btn.instate(['disabled'])
            assert editor.tree.set(target, 'scope') == '仅此处'

            class Delete(DeleteRuleDialog):
                def body(self, master):
                    assert self.term == '不降' and self.replacement == '不祥'
                    assert '第一章' in self.scope and '第 2 行' in self.scope
                    super().body(master)
                    self.after(60, self.accept if approve else self.cancel)

            with patch('ui_dialogs.DeleteRuleDialog', Delete):
                approve = False
                editor.delete_btn.invoke()
                assert editor.tree.exists(target)
                approve = True
                editor.delete_btn.invoke()
                assert not editor.tree.exists(target)
                assert any(rule['term'] == '能降' for rule in editor.store.load())
                editor.undo_delete_btn.invoke()
                assert editor.tree.exists(target)
            editor.library_window.withdraw()
            assert editor.close()

            # 固定搭配仍可主动查看，默认建议不会要求试听。
            other = base/'新书_txt'; other.mkdir()
            (other/'001 新书.txt').write_text('柏拉图的故事发人深省。', encoding='utf-8')
            app.txt_dir.set(str(other)); app.load_file_list(str(other))
            wait(root, lambda: not app.pronunciation_preflight.running and not app._audio_check_running, '新书检查未结束')
            assert not app.pronunciation_preflight.pending()
            app.open_pronunciation_manager(); editor = app.pronunciation_dialog
            editor.check_panel.view.set('全部候选')
            assert {item['term'] for item in editor.check_panel.locations} >= {'柏拉图', '发人深省'}
            assert all(editor.check_panel.states[item['review_id']] == '未核对' for item in editor.check_panel.locations)
            assert not errors, errors
            editor.close()
            app.pronunciation_preflight.clear()
            if hasattr(app, 'correction_update_executor'):
                app.correction_update_executor.shutdown(wait=True)
            root.destroy()
    print('PASS: 先听后改、按语境抽查、核准原音入库、记录删除确认及恢复、删减试听的原位保存、同句两处纠音、歧义短词保护及小窗口。仅临时数据与模拟 TTS。')


if __name__ == '__main__':
    main()
