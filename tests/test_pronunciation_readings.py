import tempfile
import unittest
from pathlib import Path
from pronunciation_readings import contextual_pinyin, display_pinyin, original_reference_pinyin
from pronunciation_scan_dialog import scan_book_groups
from pronunciation_store import PronunciationStore


class PronunciationReadingTests(unittest.TestCase):
    def test_pinyin_follows_both_inputs_and_keeps_tones(self):
        self.assertEqual(display_pinyin('单名'), 'dān míng')
        self.assertEqual(display_pinyin('善名'), 'shàn míng')
        self.assertEqual(display_pinyin('丙住'), 'bǐng zhù')
        self.assertEqual(display_pinyin(''), '')
        self.assertIn('/', display_pinyin('重重'))
        self.assertTrue(display_pinyin('重重地踹').startswith('zhòng zhòng'))

    def test_heavy_action_reference_uses_fourth_tone_in_short_and_saved_phrases(self):
        self.assertEqual(contextual_pinyin('重重', '肘关节重重磕在地上。'), 'zhòng zhòng')
        self.assertEqual(original_reference_pinyin('重重撞', '他重重撞在桌沿上。'), 'zhòng zhòng zhuàng')
        self.assertEqual(display_pinyin('重重地撞'), 'zhòng zhòng de zhuàng')
        self.assertEqual(contextual_pinyin('重重', '他闯过了重重难关。'), 'chóng chóng')

    def test_single_character_reference_lists_dictionary_readings_including_neutral_tone(self):
        text = '逼着手，垂着头。'
        for offset in (1, 5):
            self.assertEqual(set(contextual_pinyin('着', text, offset).split(' / ')),
                             {'zhe', 'zhāo', 'zháo', 'zhuó'})
        self.assertEqual(display_pinyin('着手'), 'zhuó shǒu')

    def test_new_rule_can_save_without_example_or_audition(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PronunciationStore(Path(directory)/'rules.json')
            rule = dict(id='',term='测试词',replacement='测式词',reading='',voice='zh-CN-YunjianNeural',
                        book='',enabled=True,sample='',validation='手动保存，未试听')
            store.upsert(rule)
            self.assertEqual(store.load()[-1]['sample'], '')

    def test_scan_groups_keep_every_location_and_sort_by_frequency(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory)/'one.txt').write_text('她屏住呼吸。\n另一个人屏住气息。\n他想还价。')
            (Path(directory)/'two.txt').write_text('大家屏住了呼吸。')
            groups = scan_book_groups(directory)
            self.assertEqual(groups[0][0]['term'], '屏住')
            self.assertEqual(len(groups[0]), 3)
            self.assertEqual({item['source'] for item in groups[0]}, {'one.txt','two.txt'})
            self.assertEqual(groups[0][1]['line'], 2)
            self.assertIn('气息',groups[0][1]['context'])
