import json
import tempfile
import unittest
from pathlib import Path

from audio_processor import prepare_reading_text
from pronunciation_context import make_occurrence, qwen_production_preview, sentence_preview
from pronunciation_locations import find_rule_locations
from pronunciation_review import review_tasks
from pronunciation_scan_dialog import scan_book_groups
from pronunciation_store import PronunciationStore, apply_rules, book_key, resolve_rules, text_hash, validate_synthesis_rules
from pronunciation_readings import contextual_pinyin
from qwen_segments import MODEL_SEGMENT_LIMIT, qwen_chapter_chunks, split_qwen_text


def rule(term, replacement, **changes):
    item = dict(id=term, term=term, replacement=replacement, book='', enabled=True, reading='',
                voice='voice', sample='', validation='手动保存')
    item.update(changes)
    return item


class ContextCorrectionTests(unittest.TestCase):
    sentence = '陈谤能降最好，若实在不降，杀以儆效才是对策。'

    def test_pinyin_reference_does_not_claim_to_know_tts_output_for_jiang_xiang(self):
        self.assertEqual(contextual_pinyin('不降', '气温不降。'), 'bù xiáng / bù jiàng')
        self.assertEqual(contextual_pinyin('降', self.sentence), 'xiáng / jiàng')

    def test_sentence_preview_and_final_generation_combine_both_rules(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, '025.txt'); path.write_text(self.sentence)
            rules = [rule('能降', '能祥'), rule('不降', '不祥')]
            finding = find_rule_locations(folder, rules, '不降')[0]
            original, preview, effects = sentence_preview(finding['context'], rules, folder, finding)
            self.assertEqual(original, self.sentence)
            self.assertEqual(preview, '陈谤能祥最好，若实在不祥，杀以儆效才是对策。')
            self.assertEqual(len(effects), 2)
            self.assertEqual(preview, prepare_reading_text(self.sentence, 'voice', True, rules, source='025.txt'))

    def test_long_sentence_uses_the_visible_excerpt_for_audition(self):
        with tempfile.TemporaryDirectory() as folder:
            text = '叙述' * 400 + self.sentence.rstrip('。') + '后续' * 200 + '。'
            Path(folder, '025.txt').write_text(text)
            rules = [rule('能降', '能祥'), rule('不降', '不祥')]
            finding = find_rule_locations(folder, rules, '不降')[0]
            original, preview, effects = sentence_preview(finding['context'], rules, folder, finding)
            self.assertEqual(original, finding['context'])
            self.assertEqual(len(effects), 2)
            self.assertLessEqual(len(preview), 500)

    def test_qwen_production_preview_keeps_chapter_boundaries_after_earlier_correction(self):
        with tempfile.TemporaryDirectory() as folder:
            source = '025.txt'
            term = '没齿难忘'
            text = '引子' + term + '云' * 488 + term + '山路。'
            path = Path(folder, source)
            path.write_text(text, encoding='utf-8')
            offset = text.rindex(term)
            finding = dict(source=source, term=term, offset=offset, source_hash=text_hash(text))
            rules = [rule('引子', '这是一段引子'),
                     rule(term, '莫齿难忘', book=book_key(folder),
                          occurrence=make_occurrence(folder, source, offset, term))]

            reading = prepare_reading_text(text, '', True, rules, source=source)
            self.assertEqual(reading.index(term), len('这是一段引子'))
            chapter_segments = [segment for chunk in qwen_chapter_chunks(reading)
                                for segment in split_qwen_text(chunk, MODEL_SEGMENT_LIMIT)]
            preview = qwen_production_preview(folder, finding, rules)

            self.assertEqual(preview, chapter_segments[-2:])
            self.assertEqual(preview, ['云' * 18 + '莫齿', '难忘山路。'])
            self.assertEqual(path.read_text(encoding='utf-8'), text)
            self.assertEqual(list(Path(folder).iterdir()), [path])

    def test_qwen_production_preview_rejects_an_outdated_finding(self):
        with tempfile.TemporaryDirectory() as folder:
            source = '025.txt'
            text = '这份恩情，我没齿难忘。'
            path = Path(folder, source)
            path.write_text(text, encoding='utf-8')
            term = '没齿难忘'
            finding = dict(source=source, term=term, offset=text.index(term), source_hash=text_hash(text))
            self.assertEqual(qwen_production_preview(folder, finding, []), [text])

            # 新章节内容会改变切分，因此即使所选词仍在原处，也需要重新定位。
            path.write_text(text + '他笑着点了点头。', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '原文已变化'):
                qwen_production_preview(folder, finding, [])

    def test_two_local_characters_can_coexist_without_changing_other_readings(self):
        with tempfile.TemporaryDirectory() as folder:
            text = self.sentence + '天子婚制略降一级。' + self.sentence
            Path(folder, '025.txt').write_text(text)
            offsets = [text.index('降'), text.index('降', text.index('降')+1)]
            rules = [rule('降', '祥', id=str(index), book=book_key(folder),
                          occurrence=make_occurrence(folder, '025.txt', offset, '降')) for index, offset in enumerate(offsets)]
            store = PronunciationStore(Path(folder, 'rules.json'))
            for item in rules:
                store.upsert(item)
            rules = resolve_rules(store.load(), '', folder)
            result = prepare_reading_text(text, 'voice', True, rules, source='025.txt')
            self.assertEqual(result, self.sentence.replace('降', '祥') + '天子婚制略降一级。' + self.sentence)
            self.assertEqual(len(find_rule_locations(folder, rules, '0')), 1)
            self.assertEqual(len(find_rule_locations(folder, rules, '1')), 1)
            # The same text in a different chapter must not inherit this local correction.
            self.assertEqual(prepare_reading_text(text, 'voice', True, rules, source='026.txt'), text)

    def test_numeric_normalization_does_not_shift_the_selected_occurrence(self):
        with tempfile.TemporaryDirectory() as folder:
            text = '他20岁。' + self.sentence
            Path(folder, '025.txt').write_text(text)
            position = make_occurrence(folder, '025.txt', text.index('降'), '降')
            rules = [rule('降', '祥', book=book_key(folder), occurrence=position)]
            result = prepare_reading_text(text, 'voice', True, rules, source='025.txt')
            self.assertEqual(result, '他二十岁。' + self.sentence.replace('能降', '能祥'))

    def test_same_sentence_repeated_uses_its_exact_selected_occurrence(self):
        with tempfile.TemporaryDirectory() as folder:
            text = self.sentence * 3
            Path(folder, '025.txt').write_text(text)
            offset = len(self.sentence) + self.sentence.index('降')
            rules = [rule('降', '祥', book=book_key(folder), occurrence=make_occurrence(folder, '025.txt', offset, '降'))]
            result = prepare_reading_text(text, 'voice', True, rules, source='025.txt')
            self.assertEqual(result, self.sentence + self.sentence.replace('能降', '能祥') + self.sentence)

    def test_stale_location_fails_instead_of_applying_to_a_different_position(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, '025.txt'); path.write_text(self.sentence)
            rules = [rule('降', '祥', book=book_key(folder), occurrence=make_occurrence(folder, '025.txt', self.sentence.index('降'), '降'))]
            changed = '新增一句。' + self.sentence
            path.write_text(changed)
            self.assertEqual(find_rule_locations(folder, rules, '降'), [])
            with self.assertRaises(ValueError):
                prepare_reading_text(changed, 'voice', True, rules, source='025.txt')

    def test_local_correction_overrides_broad_phrase_only_at_its_position(self):
        with tempfile.TemporaryDirectory() as folder:
            text = '她屏住呼吸。他也屏住呼吸。'
            Path(folder, '001.txt').write_text(text)
            rules = [rule('屏住', '丙住'), rule('屏', '平', id='local', book=book_key(folder),
                     occurrence=make_occurrence(folder, '001.txt', text.index('屏'), '屏'))]
            self.assertEqual(prepare_reading_text(text, 'voice', True, rules, source='001.txt'), '她平住呼吸。他也丙住呼吸。')
            rows = review_tasks(scan_book_groups(folder), rules, folder)
            self.assertEqual(len(rows[0]['handled']), 2)

    def test_unscoped_single_character_cannot_be_saved_or_used_to_generate(self):
        with tempfile.TemporaryDirectory() as folder:
            store = PronunciationStore(Path(folder, 'rules.json'))
            with self.assertRaises(ValueError):
                store.upsert(rule('降', '祥', book=book_key(folder)))
            legacy = dict(version=2, rules=[rule('降', '祥', book=book_key(folder))])
            store.path.write_text(json.dumps(legacy))
            loaded = store.load()  # Keep old dictionaries readable so the user can fix them.
            with self.assertRaises(ValueError):
                validate_synthesis_rules(loaded)
            loaded[0]['enabled'] = False
            store.upsert(loaded[0])
            validate_synthesis_rules(store.load())

    def test_v2_dictionary_is_backed_up_before_saving_positions(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, '025.txt').write_text(self.sentence)
            store = PronunciationStore(Path(folder, 'rules.json'))
            original = json.dumps(dict(version=2, rules=[rule('不降', '不祥')]))
            store.path.write_text(original)
            local = rule('降', '祥', book=book_key(folder), occurrence=make_occurrence(folder, '025.txt', self.sentence.index('降'), '降'))
            store.upsert(local)
            self.assertEqual(store.path.with_name('rules.json.v2.bak').read_text(), original)
            self.assertEqual(json.loads(store.path.read_text())['version'], 6)
