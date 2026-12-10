import unittest

from qwen_segments import MODEL_SEGMENT_LIMIT, qwen_chapter_chunks, qwen_chapter_excerpt, split_qwen_text


class QwenSegmentTests(unittest.TestCase):
    def test_keeps_text_and_limits_long_sentences(self):
        text = '第一段。“你好！”\n' + '长' * 145 + '，结束。\n第二段。'
        pieces = split_qwen_text(text, 70)
        self.assertEqual(''.join(pieces), text)
        self.assertTrue(all(0 < len(piece) <= 70 for piece in pieces))

    def test_empty_and_invalid_limit(self):
        self.assertEqual(split_qwen_text(''), [])
        with self.assertRaises(ValueError):
            split_qwen_text('文字', 0)

    def test_excerpt_keeps_chapter_boundaries_even_when_target_crosses_a_cut(self):
        text = '\n' + '雨' * 498 + '窗前小树。' + '风吹过屋顶。'
        chunks = qwen_chapter_chunks(text)
        expected = [segment for chunk in chunks for segment in split_qwen_text(chunk, MODEL_SEGMENT_LIMIT)]
        start = text.index('窗前')
        self.assertEqual(qwen_chapter_excerpt(text), expected[0])
        self.assertEqual(qwen_chapter_excerpt(text, start, start + len('窗前小树')), expected[-2:])
