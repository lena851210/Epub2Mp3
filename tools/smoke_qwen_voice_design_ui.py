"""Validate local voice design, persistence and chapter generation with a test voice."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import tkinter as tk
import wave
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from main import AudiobookGenerator, CREATE_QWEN_VOICE
from qwen_segments import MODEL_SEGMENT_LIMIT, split_qwen_text
from qwen_engine import DESIGN_TEXT, QWEN_AUDIO_LIMITS, QWEN_VOICE, load_voice_references
from smoke_pronunciation_ui import wait, search_term


def main():
    with tempfile.TemporaryDirectory(prefix='qwen-designed-voice-ui-') as folder:
        base = Path(folder)
        book = base / 'sample_txt'
        book.mkdir()
        sample_text = '天长日久练出鉴别古玩字画的能耐，因他身无长物，故没有体面人家愿意同他说亲，偏他还是有些眼界的，等闲的闺女又看不上。'
        (book / '001 样章.txt').write_text(sample_text, encoding='utf-8')
        config = base / 'config.json'
        config.write_text(json.dumps({'last_txt_dir': str(book), 'merge_audio': False}), encoding='utf-8')
        root = tk.Tk()
        errors = []
        root.report_callback_exception = lambda kind, value, trace: errors.append(str(value))

        with patch.object(AudiobookGenerator, '_get_config_path', return_value=str(config)), \
             patch.object(AudiobookGenerator, '_create_root_window', return_value=(root, False)), \
             patch('tkinter.messagebox.showerror', side_effect=lambda *a, **k: errors.append(str(a))), \
             patch.object(AudiobookGenerator, 'show_task_result'):
            app = AudiobookGenerator()
            app.engine_var.set('Qwen（本地）')
            app._engine_changed()
            app._choose_qwen_voice(CREATE_QWEN_VOICE)
            assert not errors, errors
            dialog = app.voice_design_dialog
            dialog.choices[0][1].set('青年男性')
            dialog.choices[0][1].event_generate('<<ComboboxSelected>>')
            assert '青年男性' in dialog.description.get('1.0', 'end-1c')
            dialog.choices[2][1].set('清澈明亮')
            dialog.choices[2][1].event_generate('<<ComboboxSelected>>')
            assert dialog.description['height'] == dialog.sample_text['height'] == 4
            assert dialog.sample_text.get('1.0', 'end-1c') == DESIGN_TEXT
            custom_transcript = DESIGN_TEXT + (
                '数九寒天，瓦市的地上结着霜，牛车轧过，碎了一地的冰碴子。\n'
                '“看路看路，别挡道——”\n'
                '瓦市嘈杂，人牙子扬鞭这一吆喝，引得不少人驻足，对着牛车木笼里的几名女子指指点点。'
            )
            dialog.sample_text.delete('1.0', 'end')
            dialog.sample_text.insert('1.0', custom_transcript)
            player = SimpleNamespace(poll=lambda: 0, returncode=0)
            real_popen = subprocess.Popen

            def play_or_run(args, *extra, **kwargs):
                return player if args[0] == 'afplay' else real_popen(args, *extra, **kwargs)

            with patch('voice_design_dialog.subprocess.Popen', side_effect=play_or_run) as launch:
                dialog.play_btn.invoke()
                assert dialog.play_btn['text'] == '生成中…'
                assert dialog.play_btn.instate(['disabled'])
                wait(root, lambda: not dialog.busy, '设计试听超时', seconds=90)
                assert launch.call_args.args[0][-1] == str(dialog.sample)
                with patch.object(app.qwen, 'design') as design:
                    dialog.play_btn.invoke()
                    wait(root, lambda: not dialog.busy, '播放未结束')
                    design.assert_not_called()
            assert dialog.sample.is_file() and dialog.generated_description, dialog.status.get()
            with wave.open(str(dialog.sample)) as wav:
                assert wav.getnframes() / wav.getframerate() > 20
            dialog.name.insert(0, '测试旁白')
            dialog.save_btn.invoke()
            assert app.voice_var.get() == '测试旁白'
            assert '测试旁白' in app._qwen_voices
            stored = load_voice_references(app.qwen_voice_dir)['测试旁白']
            assert stored.transcript == custom_transcript and Path(stored.filename).is_file()
            assert app.current_qwen_options() == ('测试旁白', 1.0, 0.0, 0.0)
            for var, value in zip(app._qwen_audio_vars, (3.0, -5.0, 10.0)):
                var.set(value)
            assert app.current_qwen_options() == ('测试旁白', 3.0, -5.0, 10.0)
            scales = [child for frame in app.qwen_sliders
                      for child in frame.winfo_children() if child.winfo_class() == 'TScale']
            assert tuple((float(scale['from']), float(scale['to'])) for scale in scales) == QWEN_AUDIO_LIMITS
            wait(root, lambda: not app._audio_check_running, '章节检查未完成')
            app.select_all_files()
            with patch.object(app.pronunciation_preflight, 'before_generation', return_value=True):
                assert app.start_generation()
                wait(root, lambda: not app.is_generating, '章节合成未完成', seconds=90)
            audio = Path(app.get_audio_output_dir()) / '001 样章.mp3'
            assert audio.is_file() and not errors, errors
            subprocess.run(['ffmpeg', '-v', 'error', '-xerror', '-i', str(audio), '-f', 'null', '-'], check=True)
            editor = app.open_pronunciation_manager()
            search_term(root, editor, '天长日久')
            editor.production_preview_btn.invoke()
            assert editor.production_preview.get()
            with patch.object(app, 'synthesize_selected') as synthesize, \
                 patch('pronunciation_dialog.subprocess.Popen', return_value=player):
                editor.original_btn.invoke()
                wait(root, lambda: not editor.busy, '纠音试听未完成')
                assert synthesize.call_args.args[0] == split_qwen_text(sample_text, MODEL_SEGMENT_LIMIT)[:1]
                assert synthesize.call_args.kwargs['qwen_options'] == app.current_qwen_options()
            editor.close()
            app._qwen_audio_vars[0].set(1.08)
            app._edit_designed_voice(app.voice_var.get())
            edit = app.voice_design_dialog
            assert edit.name.get() == '测试旁白' and edit.sample == Path(stored.filename)
            assert edit.sample_text.get('1.0', 'end-1c') == custom_transcript
            edit.name.delete(0, 'end')
            edit.name.insert(0, '修改后的旁白')
            edit.save_btn.invoke()
            assert app.current_qwen_options() == ('修改后的旁白', 1.08, -5.0, 10.0)
            assert load_voice_references(app.qwen_voice_dir)['修改后的旁白'] == stored
            assert Path(app.get_audio_output_dir()) == audio.parent
            app._edit_designed_voice(app.voice_var.get())
            edit = app.voice_design_dialog
            edit.sample_text.delete('1.0', 'end')
            edit.sample_text.insert('1.0', DESIGN_TEXT)
            edit.save_btn.invoke()
            assert '请先点击「试听」' in edit.status.get()
            with patch('voice_design_dialog.subprocess.Popen', side_effect=play_or_run):
                edit.play_btn.invoke()
                wait(root, lambda: not edit.busy, '重新设计试听超时', seconds=90)
            assert edit.generated_description and edit.sample.is_file(), edit.status.get()
            edit.save_btn.invoke()
            revised = load_voice_references(app.qwen_voice_dir)['修改后的旁白']
            assert revised.transcript == DESIGN_TEXT
            assert revised.output_suffix != stored.output_suffix and audio.is_file()
            app._edit_designed_voice('修改后的旁白')
            edit = app.voice_design_dialog
            with patch('tkinter.messagebox.askyesno', return_value=False):
                edit.delete_btn.invoke()
            assert '修改后的旁白' in app._qwen_voices
            with patch('tkinter.messagebox.askyesno', return_value=True):
                edit.delete_btn.invoke()
            assert '修改后的旁白' not in load_voice_references(app.qwen_voice_dir)
            assert app.voice_var.get() == QWEN_VOICE and audio.is_file()
            app.qwen_picker.event_generate('<ButtonPress-1>', x=5, y=5)
            root.update()
            tree = app.qwen_picker.tree
            x, y, width, height = tree.bbox('0', '#2')
            tree.event_generate('<ButtonPress-1>', x=x + width // 2, y=y + height // 2)
            edit = app.voice_design_dialog
            assert edit.window.title() == '编辑音色'
            assert edit.name.get() == QWEN_VOICE
            edit.name.delete(0, 'end')
            edit.name.insert(0, '女声旁白')
            edit.save_btn.invoke()
            assert app.voice_var.get() == '女声旁白'
            assert app.qwen.reference_path('女声旁白').is_file()
            with patch('tkinter.messagebox.askyesno', return_value=True):
                male = next(name for name in app._qwen_voices if name != '女声旁白')
                app._edit_designed_voice(male)
                app.voice_design_dialog.delete_btn.invoke()
            app._edit_designed_voice('女声旁白')
            assert str(app.voice_design_dialog.delete_btn['state']) == 'disabled'
            app.voice_design_dialog.close()
            app._close_app()
        saved = json.loads(config.read_text(encoding='utf-8'))['qwen']
        assert saved['base_voice'] == '女声旁白'
        assert tuple(load_voice_references(app.qwen_voice_dir, saved['preset_names'])) == ('女声旁白',)
    print('PASS: VoiceDesign 创建、Base 导出、改名、重生成和删除')


if __name__ == '__main__':
    main()
