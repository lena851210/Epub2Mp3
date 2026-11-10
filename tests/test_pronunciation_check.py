import unittest
from pronunciation_check import scan_text
from audio_processor import prepare_reading_text, preprocess_text


class PronunciationCheckTests(unittest.TestCase):
    def test_same_word_has_context_dependent_reading(self):
        findings = scan_text('重重难关。他重重踹了一脚。一行四五个人。一行文字。')
        self.assertEqual([i['suggested_reading'] for i in findings],
                         ['chóng chóng', 'zhòng zhòng', 'yī xíng', 'yī háng'])

    def test_positions_and_candidates_preserve_surrounding_text(self):
        text = '第一句。\n他屏住呼吸，等着她还价。'
        results = scan_text(text, 'sample.txt')
        for item in results:
            self.assertEqual(text[item['offset']:item['offset']+len(item['term'])], item['term'])
            self.assertEqual(item['line'], 2)
            self.assertEqual(item['status'], '未试听，未确认误读')
        self.assertEqual(results[0]['candidate_context'], '他丙住呼吸，等着她还价。')

    def test_uncertain_usage_does_not_get_guessed_reading(self):
        findings = scan_text('此事还需斟酌。')
        self.assertEqual(findings[0]['category'], '待判断')
        self.assertFalse(findings[0]['suggested_reading'])
        self.assertFalse(findings[0]['candidate_context'])

    def test_specific_phrase_does_not_get_duplicate_character_flags(self):
        self.assertEqual(len(scan_text('干一行爱一行')), 1)
        self.assertEqual(scan_text(''), [])

    def test_breath_holding_candidate_does_not_replace_other_ping_words(self):
        text = '屏幕亮着，屏风后的人屏住呼吸。'
        result = next(item for item in scan_text(text) if item['term'] == '屏住')
        self.assertEqual(result['candidate_context'], '屏幕亮着，屏风后的人丙住呼吸。')
        self.assertFalse(any(item['candidate_context'] for item in scan_text('屏幕和屏风。')))

    def test_candidate_changes_only_target_occurrence(self):
        findings = scan_text('她屏住呼吸，他也屏住了呼吸。')
        candidates = [item['candidate_context'] for item in findings if item['term'] == '屏住']
        self.assertEqual(candidates, ['她丙住呼吸，他也屏住了呼吸。',
                                      '她屏住呼吸，他也丙住了呼吸。'])

    def test_preparation_precedes_split_and_respects_switch_and_voice(self):
        text = '屏幕旁，2000人屏住呼吸。'
        prepared = prepare_reading_text(text, 'zh-CN-YunjianNeural')
        self.assertEqual(prepared, '屏幕旁，两千人丙住呼吸。')
        self.assertEqual(''.join(preprocess_text(prepared, max_length=8)), prepared)
        self.assertEqual(prepare_reading_text(text, 'zh-CN-YunjianNeural', False),
                         '屏幕旁，两千人屏住呼吸。')
        self.assertEqual(prepare_reading_text(text, 'zh-CN-XiaoxiaoNeural'),
                         '屏幕旁，两千人丙住呼吸。')
        self.assertEqual(prepare_reading_text(prepared, 'zh-CN-YunjianNeural'), prepared)
