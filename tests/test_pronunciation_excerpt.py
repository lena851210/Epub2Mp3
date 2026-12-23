import tempfile
import unittest
from pathlib import Path

from pronunciation_check import literal_findings
from pronunciation_context import sentence_preview, make_occurrence
from pronunciation_excerpt import audition_excerpt, excerpt_finding, source_span
from pronunciation_store import book_key, resolve_rules


class AuditionExcerptTests(unittest.TestCase):
    def test_default_excerpt_keeps_one_clause_either_side(self):
        raw = '天色已晚，店里没客人，他在前厅当差，忙到日落，才回去。'
        self.assertEqual(audition_excerpt(raw, raw.index('当差'), '当差'),
                         '店里没客人，他在前厅当差，忙到日落，')
        self.assertEqual(audition_excerpt(raw, 0, '天色'), '天色已晚，店里没客人，')
        self.assertEqual(audition_excerpt(raw, raw.index('回去'), '回去'), '忙到日落，才回去。')
        short = '他在前厅当差。'
        self.assertEqual(audition_excerpt(short, short.index('当差'), '当差'), short)

    def test_default_excerpt_limits_long_unbroken_text_without_clipping_target(self):
        term = '这是一段跨过，标点的完整关键词' * 3
        raw = '甲' * 70 + term + '乙' * 120
        self.assertEqual(audition_excerpt(raw, 70, term), '甲' * 24 + term + '乙' * 24)

    def test_auto_and_manual_trim_preserve_second_location(self):
        raw = '他在楼上当差，天还没亮，店里开了门，她在楼下当差，忙到日落，才回去。'
        item = literal_findings(raw, '当差', '001.txt')[1]
        sample = audition_excerpt(item['context'], item['context_offset'], item['term'])
        self.assertEqual(sample, '店里开了门，她在楼下当差，忙到日落，')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, '001.txt')
            path.write_text(raw)
            pos = make_occurrence(folder, '001.txt', item['offset'], '当差')
            rules = [dict(id='local', term='当差', replacement='当拆', book=book_key(folder),
                          enabled=True, reading='', voice='', sample='', validation='测试', occurrence=pos)]
            for excerpt in (sample, '她在楼下当差'):
                finding = excerpt_finding(item, excerpt)
                self.assertEqual(finding['offset'], raw.rindex('当差'))
                original, corrected, _ = sentence_preview(excerpt, resolve_rules(rules, '', folder), folder, finding)
                self.assertEqual(original, excerpt)
                self.assertEqual(corrected, excerpt.replace('当差', '当拆'))
            self.assertEqual(path.read_text(), raw)

    def test_trimmed_preview_keeps_both_local_corrections_and_raw_coordinates(self):
        with tempfile.TemporaryDirectory() as directory:
            book = Path(directory)
            raw = '前面是很长的背景介绍。陈某能降最好，若实在不降，就另作安排。'
            (book/'001.txt').write_text(raw)
            item = literal_findings(raw, '不降', '001.txt')[0]
            sample = '能降最好，若实在不降'
            rules = []
            for term, replacement in [('能降', '能祥'), ('不降', '不祥')]:
                rules.append(dict(id=term, term=term, replacement=replacement, book=book_key(book),
                    enabled=True, reading='', voice='', sample='', validation='测试',
                    occurrence=make_occurrence(book, '001.txt', raw.index(term), term)))
            finding = excerpt_finding(item, sample)
            self.assertEqual(finding['offset'], item['offset'])
            _, corrected, effects = sentence_preview(sample, resolve_rules(rules, '', book), book, finding)
            self.assertEqual(corrected, '能祥最好，若实在不祥')
            self.assertEqual(len(effects), 2)
            selected = source_span(item['context'], sample, 0, 2, item['context_offset'], len(item['term']))
            self.assertEqual(raw[item['offset']-item['context_offset']+selected:][:2], '能降')
            self.assertEqual((book/'001.txt').read_text(), raw)

    def test_target_removal_or_insertion_cannot_be_used_to_confirm_position(self):
        item = literal_findings('她屏住呼吸，听着声音。', '屏住', '001.txt')[0]
        for sample in ('听着声音。', '她丙住呼吸，听着声音。', '她屏住听着声音。'):
            with self.assertRaises(ValueError):
                excerpt_finding(item, sample)

    def test_identical_excerpt_selects_only_the_known_original_occurrence(self):
        raw = '他屏住呼吸，又屏住呼吸。'
        item = literal_findings(raw, '屏住', '001.txt')[1]
        finding = excerpt_finding(item, '屏住呼吸')
        self.assertEqual(finding['offset'], raw.rindex('屏住'))
        self.assertEqual(finding['context_offset'], 0)


if __name__ == '__main__':
    unittest.main()
