import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from audio_processor import _process_audio_chunk, build_output_path
from models import TTSResult


class AudioPublishSafetyTests(unittest.TestCase):
    def run_chunk(self, root, tts, stopped=lambda: False):
        return _process_audio_chunk(
            text='一段正文。', out_dir=str(root), part_num=1, file_list=['001 章节.txt'],
            edge_tts_wrapper=None, voice_var=None, speed_var=None, pitch_var=None, volume_var=None,
            set_file_status=Mock(), set_file_progress=Mock(), set_error=Mock(),
            get_mp3_duration_str=lambda _: '00:01', seconds_to_str=str,
            stop_flag_check=stopped, tts_with_retry=tts)

    def test_new_file_appearing_during_synthesis_is_not_replaced(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            output = Path(build_output_path(folder, ['001 章节.txt'], 1))
            def synthesize(_text, output_file, **_kwargs):
                Path(output_file).write_bytes(b'new')
                output.write_bytes(b'existing')
                return TTSResult.SUCCESS
            self.assertEqual(self.run_chunk(root, synthesize), TTSResult.FAILED)
            self.assertEqual(output.read_bytes(), b'existing')
            self.assertFalse(list(root.glob('.audio-stage-*')))

    def test_stop_before_publish_leaves_no_formal_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            stopped = [False]
            def synthesize(_text, output_file, **_kwargs):
                Path(output_file).write_bytes(b'new')
                stopped[0] = True
                return TTSResult.SUCCESS
            self.assertEqual(self.run_chunk(root, synthesize, lambda: stopped[0]), TTSResult.STOPPED)
            self.assertFalse(Path(build_output_path(folder, ['001 章节.txt'], 1)).exists())
            self.assertFalse(list(root.glob('.audio-stage-*')))
