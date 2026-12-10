import tempfile
import unittest
from pathlib import Path

from pronunciation_check import literal_findings
from pronunciation_context import sentence_preview, make_occurrence
from pronunciation_excerpt import excerpt_finding, source_span
from pronunciation_store import book_key, resolve_rules


class AuditionExcerptTests(unittest.TestCase):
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
