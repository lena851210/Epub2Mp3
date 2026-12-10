import tempfile
import unittest
from pathlib import Path
from audio_processor import prepare_reading_text
from pronunciation_check import scan_text, literal_findings
from pronunciation_context import make_occurrence
from pronunciation_manual import find_book_text
from pronunciation_scan_dialog import scan_book_groups
from pronunciation_store import apply_rules, book_key


class PronunciationBoundaryTests(unittest.TestCase):
    def test_behavior_and_other_words_do_not_produce_a_false_yixing_word(self):
        examples = ['收藏这一行为在人痛苦时能够带来甜蜜慰藉。', '这是一种统一行动。', '某一行业逐渐兴起。',
                    '对这一行政决定提出异议。', '这唯一行人还在路边。', '某一行星有卫星。', '安排这一行程。']
        for text in examples:
            with self.subTest(text=text):
                self.assertFalse(any(item['term'] == '一行' for item in scan_text(text)))

    def test_other_cross_word_fragments_are_not_word_advice(self):
        for text, fragment in [('我们尊重重视每个人。', '重重'), ('他爱好恶作剧。', '好恶'),
                               ('核对名单名额。', '单名'), ('合并州县。', '并州'), ('病中伤心难免。', '中伤'), ('回归降温周期。', '归降')]:
            with self.subTest(text=text):
                self.assertFalse(any(item['term'] == fragment for item in scan_text(text)))

    def test_real_people_rows_and_idiom_are_preserved(self):
        cases = [('一行人来了。', '一行', 'yī xíng'), ('一行四五个人。', '一行', 'yī xíng'),
                 ('一行文字。', '一行', 'yī háng'), ('一行人名。', '一行', 'yī háng'),
                 ('干一行爱一行。', '干一行爱一行', 'gàn yī háng ài yī háng'), ('重重难关。', '重重', 'chóng chóng')]
        for text, term, reading in cases:
            with self.subTest(text=text):
                item = next(item for item in scan_text(text) if item['term'] == term)
                self.assertEqual(item['suggested_reading'], reading)

    def test_weak_fragments_do_not_become_automatic_review_tasks(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, '001.txt').write_text('他做这一行。气温不降，树叶随风而降。')
            self.assertEqual(scan_book_groups(folder), [])
            findings = [item for item in scan_text('他做这一行。气温不降。') if len(item['term']) > 1]
            self.assertTrue(findings)
            self.assertTrue(all(item['category'] == '待判断' and not item['suggested_reading'] for item in findings))

    def test_reusable_rules_do_not_corrupt_behavior_or_industry(self):
        rules = [dict(term='一行', replacement='一航', enabled=True), dict(term='这一行', replacement='这一航', enabled=True)]
        text = '收藏这一行为。某一行业。一行文字。这一行为很好。'
        self.assertEqual(apply_rules(text, rules), '收藏这一行为。某一行业。一航文字。这一行为很好。')

    def test_explicit_local_selection_remains_under_user_control(self):
        with tempfile.TemporaryDirectory() as folder:
            text = '收藏这一行为。'
            Path(folder, '001.txt').write_text(text)
            offset = text.index('行为')
            rule = dict(term='行为', replacement='形为', enabled=True, book=book_key(folder),
                        occurrence=make_occurrence(folder, '001.txt', offset, '行为'))
            self.assertEqual(prepare_reading_text(text, '', True, [rule], source='001.txt'), '收藏这一形为。')

    def test_manual_find_can_locate_any_text_without_automatic_advice(self):
        text = '收藏这一行为。接着收藏这一行为。'
        hits = literal_findings(text, '行为', 'chapter.txt')
        self.assertEqual(len(hits), 2)
        for item in hits:
            self.assertEqual(item['category'], '手动定位')
            self.assertEqual(item['suggested_reading'], '')
            self.assertEqual(text[item['offset']:item['offset']+2], '行为')
            self.assertEqual(item['status'], '未试听，未确认误读')
        self.assertEqual(len(literal_findings('a.b和axb', 'a.b')), 1)

    def test_manual_find_can_filter_chapters_and_reports_limits(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, '001.txt').write_text('行为。行为。')
            Path(folder, '002.txt').write_text('行为。')
            items, truncated = find_book_text(folder, '行为', chapter='002.txt')
            self.assertEqual(len(items), 1)
            self.assertFalse(truncated)
            self.assertEqual(items[0]['source'], '002.txt')
            items, truncated = find_book_text(folder, '行为', limit=2)
            self.assertEqual(len(items), 2)
            self.assertTrue(truncated)
            with self.assertRaises(ValueError):
                find_book_text(folder, '行为', chapter='../outside.txt')
