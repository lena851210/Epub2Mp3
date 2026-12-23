"""离线复现 Edge 空响应、同一批重试及发布保护。"""
from dataclasses import replace
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch, call

from edge_tts.exceptions import NoAudioReceived

from audio_processor import preprocess_text
from chapter_rebuild import build_rebuild_plan
from models import TTSResult
from tests.test_generation_manager import TestGeneration, Value


class EdgeRetryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.gen = TestGeneration()
        self.gen.tts_cancel_event.wait = Mock(return_value=False)
        self.out = self.base/'segment.mp3'

    def test_empty_response_waits_and_keeps_stop_responsive(self):
        g = self.gen
        g.edge.text_to_speech.side_effect = NoAudioReceived('No audio was received.')
        self.assertEqual(g.tts_with_retry('内容', self.out, '01.txt'), TTSResult.FAILED)
        self.assertEqual(g.tts_cancel_event.wait.call_args_list, [call(2), call(6)])
        self.assertIn('Edge 仍未返回音频', str(g.errors[0][1]))
        g.tts_cancel_event.wait.return_value = True
        self.assertEqual(g.tts_with_retry('内容', self.out, '01.txt'), TTSResult.STOPPED)
        self.assertEqual(g.edge.text_to_speech.call_count, 4)
        self.assertFalse(self.out.exists())

    def test_retry_result_passes_only_failed_chapters_and_discards_cache_when_done(self):
        g = self.gen
        g.task_qwen_options = g.task_rebuild_plan = None
        g._edge_retry_cache = tempfile.TemporaryDirectory(dir=self.base)
        cache = g._edge_retry_cache
        g.root = Mock()
        g.root.after.side_effect = lambda _, callback: callback()
        g.stop_elapsed_timer = g.finish_chapter_view = g.update_action_buttons_state = Mock()
        g.generate = g.get_audio_output_dir = Mock(return_value=str(self.base))
        g.update_overall_progress = Mock(return_value=dict(success=1, failed=1, skipped=0, stopped=0, pending=0))
        g.merge_var = Value(False)
        g.task_files = ['01.txt', '02.txt']
        g.task_statuses = dict(zip(g.task_files, ['已完成', '失败']))
        g.error_detail = {'02.txt':'Edge 仍未返回音频'}
        g.task_voice_profile = ['Edge', 'voice']
        def retry(**kwargs):
            g.is_generating = True
        g.start_generation = Mock(side_effect=retry)
        with patch('generation_manager.messagebox.askyesno', side_effect=[True, False]):
            g._run_generation_task()
            g.start_generation.assert_called_once_with(retry_files=['02.txt'], retry_profile=g.task_voice_profile,
                                                        retry_cache=cache)
            self.assertTrue(Path(cache.name).is_dir())
            g._run_generation_task()
        self.assertFalse(Path(cache.name).exists())

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), '需要 ffmpeg 和 ffprobe')
    def test_rebuilt_chapter_resumes_only_valid_identical_audio(self):
        from pydub import AudioSegment
        source = '001 章节.txt'
        audio = self.base/'audio'
        audio.mkdir()
        raw = ''.join(word*300+'。' for word in '甲乙丙')
        (self.base/source).write_text(raw)
        old = audio/'001 章节.mp3'
        old.write_bytes(b'original')
        plan = replace(build_rebuild_plan(self.base, audio, [dict(source=source)], [],
                                         ('测试音色', 1, 0, 100)), replace_original=True)
        g = self.gen
        g.task_voice_profile = ['Edge', '测试音色', 'voice', 1, 0, 100]
        g._edge_retry_cache = tempfile.TemporaryDirectory(dir=self.base)
        self.addCleanup(g._edge_retry_cache.cleanup)
        g.task_reading_options = ('voice', True, [])
        g.current_cover_path = g.current_book_metadata = None
        g.set_file_progress = Mock()
        g.get_mp3_duration_str = lambda _: '00:01'
        g.seconds_to_str = str
        calls = []
        parts = preprocess_text(raw)
        self.assertEqual(len(parts), 3)
        sound = self.base/'sound.mp3'
        AudioSegment.silent(duration=240).export(sound, format='mp3').close()
        def synth(**kwargs):
            calls.append(kwargs['text'])
            p = Path(kwargs['output_file'])
            if kwargs['text'] == parts[-1] and fail:
                p.write_bytes(b'partial')
                raise NoAudioReceived('No audio was received.')
            shutil.copyfile(sound, p)
        g.edge.text_to_speech.side_effect = synth
        for change in ('same', 'corrupt', 'voice', 'reading'):
            with self.subTest(change=change):
                fail = True
                calls.clear()
                g.generate_rebuilt_files(plan)
                self.assertEqual(calls, parts[:2]+[parts[-1]]*3, g.errors)
                self.assertEqual(old.read_bytes(), b'original')
                self.assertFalse(plan.backup_dir.exists())
                files = sorted(Path(g._edge_retry_cache.name).rglob('*.mp3'))
                self.assertEqual(len(files), 2)
                expected = [parts[-1]]
                if change == 'corrupt':
                    files[0].write_bytes(b'corrupt')
                    expected.insert(0, parts[0])
                elif change == 'voice':
                    g.task_voice_profile[-1] = 90
                    g.volume_var.value = 90
                    expected = parts
                elif change == 'reading':
                    g.task_reading_options = ('voice', True, [dict(term='甲甲', replacement='丙丙',
                        book='', enabled=True, id='test')])
                    expected = preprocess_text(raw.replace('甲甲','丙丙'))
                fail = False
                calls.clear()
                g.generate_rebuilt_files(plan)
                self.assertEqual(calls, expected, g.errors)
                self.assertNotEqual(old.read_bytes(), b'original')
                self.assertTrue((plan.backup_dir/'001 章节_纠音记录.txt').exists())
                subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(old),'-f','null','-'],check=True)
                self.assertGreater(len(AudioSegment.from_mp3(old)), 2900)
                # 下一轮从新的独立任务开始。
                g._edge_retry_cache.cleanup()
                g._edge_retry_cache = tempfile.TemporaryDirectory(dir=self.base)
                self.addCleanup(g._edge_retry_cache.cleanup)
                old.write_bytes(b'original')
                shutil.rmtree(plan.backup_dir)
                g.task_voice_profile[-1] = g.volume_var.value = 100
                g.task_reading_options = ('voice', True, [])
                plan = replace(build_rebuild_plan(self.base, audio, [dict(source=source)], [],
                                                 ('测试音色', 1, 0, 100)), replace_original=True)
