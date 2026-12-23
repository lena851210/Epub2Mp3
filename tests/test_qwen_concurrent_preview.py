import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from models import TTSRequestStopped
from qwen_engine import QwenEngine


class QwenConcurrentPreviewTests(unittest.TestCase):
    def test_preview_waits_for_segment_and_can_cancel_independently(self):
        engine = QwenEngine()
        entered, release = threading.Event(), threading.Event()
        chapter_stop, preview_stop = threading.Event(), threading.Event()
        order = []

        def segment(request, output, cancel):
            order.append(output)
            if output == 'chapter':
                entered.set()
                self.assertTrue(release.wait(3))
            self.assertFalse(cancel.is_set())

        with patch.object(engine, '_run_batch_request', side_effect=segment), \
                patch('qwen_engine.subprocess.Popen', side_effect=AssertionError('重复加载模型')), \
                engine.batch(), ThreadPoolExecutor(2) as pool:
            chapter = pool.submit(engine._run_request, {}, 'chapter', chapter_stop)
            self.assertTrue(entered.wait(1))
            try:
                preview = pool.submit(engine._run_request, {}, 'cancelled', preview_stop)
                preview_stop.set()
                with self.assertRaises(TTSRequestStopped):
                    preview.result(timeout=1)
                self.assertFalse(chapter.done())
                self.assertFalse(chapter_stop.is_set())
                preview_stop.clear()
                preview = pool.submit(engine._run_request, {}, 'preview', preview_stop)
                self.assertEqual(order, ['chapter'])
            finally:
                release.set()
            chapter.result(timeout=1)
            preview.result(timeout=1)
            engine._run_request({}, 'next', chapter_stop)
        self.assertEqual(order, ['chapter', 'preview', 'next'])
