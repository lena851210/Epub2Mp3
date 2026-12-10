"""Desktop smoke check with a fake local engine and temporary book."""
import json
import os
from contextlib import nullcontext
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pydub.generators import Sine
from main import AudiobookGenerator
from chapter_rebuild import build_rebuild_plan
from generation_manager import GenerationMixin
from qwen_engine import QwenEngine, QWEN_VOICE, QWEN_MALE_VOICE, QWEN_AUDIO_DEFAULTS
from qwen_resume_cache import CACHE_NAME, cache_lock, write_manifest
from audio_processor import prepare_reading_text
from pronunciation_store import resolve_rules, text_hash
from smoke_pronunciation_ui import wait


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
            assert app.engine_combo.master.master.grid_info()['row'] < app.voice_combo.grid_info()['row']
            assert app.pronunciation_btn.grid_info()['column'] > app.preview_btn.grid_info()['column']
            assert app.edge_sliders[0].winfo_manager() == 'grid'
            app.engine_var.set('Qwen（本地）')
            app._engine_changed()
            assert app.voice_var.get() == QWEN_VOICE
            assert not app.edge_sliders[0].winfo_manager()
            assert not app.refresh_voice_btn.winfo_manager()
            root.geometry('720x560')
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
            root.update_idletasks()
            assert geometry((*app.edge_sliders, app.voice_combo, app.preview_btn)) == qwen_geometry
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
            with patch.object(app.pronunciation_preflight, 'before_generation', return_value=True):
                assert app.start_generation()
                wait(root, lambda: not app.is_generating, '生成未完成', seconds=600 if chapter_source else 90)
            assert calls and all(call[1:] == app.current_qwen_options() for call in calls)
            if not chapter_source:
                assert len(calls) == 2 and calls[0] == calls[1]
                assert audio_hashes[0] == audio_hashes[1], '同一正文片段的真实合成结果不一致'
            assert final_audio.is_file()
            if not chapter_source:
                before = final_audio.read_bytes()
                before_calls = len(calls)
                for choice in (None, False, True):
                    with patch('generation_manager.messagebox.askyesnocancel', return_value=choice) as prompt, \
                         patch.object(app.pronunciation_preflight, 'before_generation', return_value=True):
                        assert bool(app.start_generation()) == (choice is not None)
                        prompt.assert_called_once()
                        wait(root, lambda: not app.is_generating, '同名音频处理未完成', seconds=90)
                    if not choice:
                        assert len(calls) == before_calls and final_audio.read_bytes() == before
                    else:
                        assert len(calls) == before_calls + 1
                        assert (audio_dir / '纠音备份' / '001 第一章.mp3').read_bytes() == before

            if real_engine and not chapter_source:
                assert decoded_hash(final_audio) == decoded_hash(base / 'capture-1.mp3')
            assert not list(base.glob('sample_Audio_Qwen*'))
            if not chapter_source:
                editor = app.open_pronunciation_manager()
                editor.notebook.select(editor.manual_tab)
                editor.manual_panel.query.set('屏住')
                editor.manual_panel.search_btn.invoke()
                wait(root, lambda: bool(editor.current_items), '纠音位置未找到')
                editor.activate_version_tab(1)
                editor.fields['replacement'].set('丙住')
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
                    assert decoded_hash(audio_dir / '纠音备份' / '001 第一章（2）.mp3') == decoded_hash(base / f'capture-{audition_number}.mp3')
                assert final_audio.read_bytes() == original_audio
                correction_audio = audio_dir / '纠音备份' / '001 第一章（2）.mp3'
                assert correction_audio.is_file()
                with patch('main.subprocess.run') as launch:
                    app.open_chapter_correction('001 第一章.txt', book, audio_dir)
                    app.open_chapter_correction('001 第一章.txt', book, audio_dir, reveal=True)
                    assert launch.call_args_list[0].args[0] == ['open', str(correction_audio)]
                    assert launch.call_args_list[1].args[0] == ['open', '-R', str(correction_audio)]
                with patch('main.messagebox.showinfo') as missing, patch('main.subprocess.run') as launch:
                    app.open_chapter_correction('不存在.txt', book, audio_dir)
                    missing.assert_called_once()
                    launch.assert_not_called()
            if not chapter_source:
                cache_root = audio_dir / CACHE_NAME
                identity = (app.task_voice_profile[2:], [['reference-stamp'], 'reference transcript'])
                source = '001 第一章.txt'
                rules = resolve_rules(app.pronunciation_store.load(), '', book)
                reading = prepare_reading_text(chapter_text, '', True, rules, source=source)
                for digit, suffix, digest in (
                        ('1', 'wav', text_hash(reading.strip())),
                        ('2', 'wav', text_hash('过期正文')),
                        ('3', 'mp3', None),
                        ('4', 'wav', None)):
                    group = cache_root / (digit * 64)
                    group.mkdir()
                    shutil.copyfile(wav_fixture if suffix == 'wav' else fixture, group / f'1.{suffix}')
                    if digest:
                        write_manifest(group, source, digest, identity)
                original = final_audio.read_bytes()
                with patch.object(app, '_qwen_cache_assets', return_value=identity[1]), \
                     patch('main.messagebox.askokcancel', side_effect=[False, True]) as confirm:
                    app.resume_cache_btn.invoke()
                    assert (cache_root / ('2' * 64)).is_dir()
                    app.resume_cache_btn.invoke()
                    assert confirm.call_count == 2
                    assert '2 组失效缓存' in confirm.call_args.args[1]
                assert {path.name for path in cache_root.iterdir() if path.is_dir()} == {'1' * 64, '4' * 64}
                assert final_audio.read_bytes() == original
                with cache_lock(cache_root), patch('main.messagebox.showwarning') as warning:
                    app.resume_cache_btn.invoke()
                    assert '正在使用' in warning.call_args.args[1]
            assert not errors, errors
            saved_options = app.current_qwen_options()
            if not chapter_source:
                app._qwen_audio_vars[0].set(1.25)
                saved_options = (saved_options[0], 1.25, *saved_options[2:])
                with patch.object(app.pronunciation_preflight, 'before_generation', return_value=True), \
                     patch('generation_manager.messagebox.askyesnocancel', return_value=True), \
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
