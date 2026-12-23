"""本地模拟两个章节一起更新、同一章连续两轮失败后再重试。"""
from dataclasses import replace
import json
from pathlib import Path
import shutil
import sys
import tempfile
import tkinter as tk
import traceback
from types import SimpleNamespace
from unittest.mock import patch

from edge_tts.exceptions import NoAudioReceived
from pydub.generators import Sine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from chapter_rebuild import build_rebuild_plan
from main import AudiobookGenerator
from smoke_pronunciation_ui import wait


def main():
    with tempfile.TemporaryDirectory() as folder:
        base = Path(folder)
        book, audio = base / 'demo_txt', base / 'demo_Audio'
        book.mkdir()
        audio.mkdir()
        chapters = ['001 甲.txt', '002 乙.txt']
        (book / chapters[0]).write_text('天晴了。')
        (book / chapters[1]).write_text(''.join(ch * 300 + '。' for ch in '甲乙丙'))
        tone = base / 'tone.mp3'
        Sine(400).to_audio_segment(duration=300).export(tone, format='mp3').close()
        for name in chapters:
            shutil.copyfile(tone, audio / Path(name).with_suffix('.mp3'))
        old = audio / '002 乙.mp3'
        report = audio / '纠音备份' / '002 乙_纠音记录.txt'
        config = base / 'config.json'
        config.write_text(json.dumps(dict(last_txt_dir=str(book), merge_audio=False)))
        calls, attempts, errors = [], [], []

        def synthesize(text, voice, speed, pitch, volume, output_file, **kwargs):
            calls.append(text[0])
            if '丙' in text and len(attempts) < 2:
                raise NoAudioReceived('No audio was received.')
            shutil.copyfile(tone, output_file)

        def retry(title, body, **kwargs):
            attempts.append(body)
            assert len(attempts) <= 2, body
            assert 'Edge 仍未返回音频' in body and '复用' in body, body
            assert old.read_bytes() == tone.read_bytes() and not report.exists()
            assert app.files_tree.set(chapters[0], 'status') == '已生成'
            assert '生成失败' in app.files_tree.set(chapters[1], 'status')
            return True

        root = tk.Tk()
        root.report_callback_exception = lambda *args: errors.append(''.join(traceback.format_exception(*args)))
        edge = SimpleNamespace(voices=['云健(男)'], text_to_speech=synthesize)
        with patch.object(AudiobookGenerator, '_get_config_path', return_value=str(config)), \
             patch.object(AudiobookGenerator, '_create_root_window', return_value=(root, False)), \
             patch.object(AudiobookGenerator, 'log_tts_attempt'), \
             patch('main.EdgeTTSWrapper', return_value=edge), \
             patch('generation_manager.messagebox.askyesno', side_effect=retry), \
             patch('generation_manager.messagebox.showinfo') as result, \
             patch('generation_manager.messagebox.showerror', side_effect=lambda *a, **k: errors.append(a)):
            app = AudiobookGenerator()
            app.pronunciation_store.save([])
            wait(root, lambda: not app._audio_check_running and not app.pronunciation_preflight.running, '加载未完成')
            plan = build_rebuild_plan(book, audio, [dict(source=name) for name in chapters], [],
                                      ('云健(男)', 1, 0, 100))
            with patch.object(app.tts_cancel_event, 'wait', return_value=False):
                assert app.start_generation(rebuild_plan=replace(plan, replace_original=True))
                cached = Path(app._edge_retry_cache.name)
                wait(root, lambda: not app.is_generating, '重试未结束', seconds=25)
            assert not errors, errors
            assert len(attempts) == 2 and result.called, attempts
            assert calls == ['天', '甲', '乙'] + ['丙'] * 7, calls
            assert not cached.exists() and old.read_bytes() != tone.read_bytes()
            assert report.is_file() and len(list(report.parent.iterdir())) == 2
            assert app.files_tree.set(chapters[1], 'status') == '已生成'
            app._close_app()
        print('PASS: 连续两轮失败仅补做缺段、保留原音频、成功后同步记录和列表、清理临时语音')


if __name__ == '__main__':
    main()
