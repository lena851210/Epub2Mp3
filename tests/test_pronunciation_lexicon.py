import unittest
from collections import defaultdict
from pronunciation_check import literal_findings, scan_text
from pronunciation_lexicon import review_findings, audition_groups


def groups_for(text, source='001.txt'):
    groups = defaultdict(list)
    for item in review_findings(text, source):
        if item['category'] in ('词组建议', '词典参考'):
            groups[item['term']].append(item)
    return list(groups.values())


class PronunciationLexiconTests(unittest.TestCase):
    def test_particle_does_not_start_a_dictionary_word_at_these_boundaries(self):
        text = '站着装死，揣着手。着装整齐，着手办理。'
        items = review_findings(text, '001.txt', corrected_phrases=['着装', '着手'])
        self.assertEqual([(item['offset'], item['term']) for item in items if '着' in item['term']],
                         [(text.index(term), term) for term in ('站着', '揣着手')] +
                         [(text.rindex(term), term) for term in ('着装', '着手')])
        self.assertEqual(len(literal_findings(text, '着装')), 2)

    def test_complete_phrases_expand_recall_without_creating_replacements(self):
        text = '他呜咽着，望着参差的树影，模样十分倔强。'
        items = review_findings(text, '001.txt')
        words = {item['term']: item for item in items}
        self.assertEqual(words['呜咽']['suggested_reading'], 'wū yè')
        self.assertEqual(words['参差']['suggested_reading'], 'cēn cī')
        self.assertEqual(words['模样']['category'], '词典参考')
        for item in items:
            self.assertEqual(text[item['offset']:item['offset']+len(item['term'])], item['term'])
            self.assertFalse(item['candidate_context'])
            self.assertEqual(item['status'], '未试听，未确认误读')

    def test_boundary_guard_still_rejects_cross_word_yihang(self):
        items = review_findings('收藏这一行为。某一行业。统一行动。一行人走来。')
        yihang = [item for item in items if item['term'] == '一行']
        self.assertEqual(len(yihang), 1)
        self.assertIn('一行人', yihang[0]['context'])

    def test_known_context_rules_take_precedence_without_duplicate_flags(self):
        items = review_findings('重重难关。他重重地踹了一脚。她屏住呼吸。')
        self.assertEqual([(item['term'], item['suggested_reading']) for item in items],
                         [('重重', 'chóng chóng'), ('重重', 'zhòng zhòng'), ('屏住', 'bǐng zhù')])

    def test_zhe_boundary_removes_false_matches_but_keeps_real_words_and_search(self):
        text = '他眯着眼盯着眼前的书。她执着壶添酒。他着眼长远。她对这件事很执着。'
        found = [(item['term'], item['context']) for item in review_findings(text)
                 if item['term'] in ('着眼', '执着')]
        self.assertEqual(found, [('着眼', '他着眼长远。'), ('执着', '她对这件事很执着。')])
        self.assertEqual(len(literal_findings(text, '着')), 5)

    def test_zhe_before_hand_is_not_the_start_work_verb_in_the_reported_sentence(self):
        text = '他逼着手，垂着头。她着手整理。有人逼着手下道歉。'
        findings = review_findings(text)
        self.assertNotIn('他逼着手，垂着头。', [item['context'] for item in findings if item['term'] == '着手'])
        self.assertTrue(any(item['term'] == '着手' and item['context'] == '她着手整理。' for item in findings))
        self.assertEqual(len(literal_findings('他逼着手，垂着头。', '着')), 2)

    def test_default_character_cli_findings_are_unchanged(self):
        self.assertTrue(any(item['category'] == '待判断' for item in scan_text('此事还需斟酌。')))
        self.assertFalse(any(item['category'] == '待判断' for item in review_findings('此事还需斟酌。')))

    def test_same_word_with_two_readings_has_two_audition_groups(self):
        groups = groups_for('重重难关。他重重地踹了一脚。')
        states = {item['review_id']: '未核对' for group in groups for item in group}
        rows = audition_groups(groups, states)
        self.assertEqual(len(rows), 2)
        self.assertEqual({row['reading'] for row in rows}, {'chóng chóng', 'zhòng zhòng'})

    def test_default_suggestions_focus_on_context_and_keep_readings_separate(self):
        from pronunciation_scan_dialog import scan_book_groups
        text = ('柏拉图发人深省。未来是什么模样？收藏这一行为。'
                '她经历了重重的考验。一路困难重重。他重重地摔在地上。'
                '一行人走来。她写了一行字。干一行爱一行。')
        groups = scan_book_groups('', texts=[('chapter.txt', text)])
        self.assertTrue({'柏拉图', '模样'} <= {item['term'] for group in groups for item in group})
        rows = audition_groups(groups, {}, contextual_only=True)
        self.assertEqual({(row['term'], row['reading'], row['usage']): len(row['items']) for row in rows}, {
            ('重重', 'chóng chóng', '多层或多道'): 2,
            ('重重', 'zhòng zhòng', '动作力度'): 1,
            ('一行', 'yī xíng', '同行的一伙人'): 1,
            ('一行', 'yī háng', '文字的行列'): 1,
            ('一行', 'yī háng', '职业'): 2,
        })
        self.assertTrue(all(len(row['samples']) == 1 for row in rows))

    def test_contextual_samples_put_unclear_usages_first_and_keep_other_positions(self):
        text = '她经历了重重考验。他撞开重重障碍。她心事重重。他早已心事重重。'
        from pronunciation_scan_dialog import scan_book_groups
        groups = scan_book_groups('', texts=[('chapter.txt', text)])
        rows = audition_groups(groups, {}, contextual_only=True)
        self.assertEqual(rows[0]['usage'], '需看原句')
        self.assertEqual(len(rows[0]['samples']), 1)
        self.assertEqual(len(rows[0]['items']), 2)

    def test_samples_spread_over_chapters_but_all_positions_remain_available(self):
        groups = [sum((groups_for(f'{prefix}呜咽着。', source)[0]
                       for prefix, source in [('他', '001.txt'), ('她', '001.txt'), ('忽然她', '002.txt'), ('后来他', '003.txt')]), [])]
        rows = audition_groups(groups, {})
        self.assertEqual(len(rows[0]['samples']), 3)
        self.assertEqual(len({item['source'] for item in rows[0]['samples']}), 3)
        self.assertEqual(len(rows[0]['items']), 4)
        self.assertFalse(rows[0]['done'])

    def test_identical_sentences_do_not_require_three_identical_samples(self):
        groups = groups_for('他呜咽着。他呜咽着。他呜咽着。')
        row = audition_groups(groups, {})[0]
        self.assertEqual(len(row['samples']), 1)
        self.assertEqual(len(row['items']), 3)

    def test_reviewing_samples_does_not_mark_unheard_locations_correct(self):
        groups = groups_for('甲呜咽着。乙呜咽着。丙呜咽着。丁呜咽着。')
        states = {item['review_id']: '未核对' for group in groups for item in group}
        row = audition_groups(groups, states)[0]
        for item in row['samples']:
            states[item['review_id']] = '保留原文'
        self.assertTrue(audition_groups(groups, states)[0]['done'])
        self.assertEqual(sum(value == '未核对' for value in states.values()), 1)

    def test_short_sample_keeps_exact_target_coordinates(self):
        text = '前面的背景文字' * 20 + '他呜咽着，' + '后面的说明文字' * 30
        row = next(row for row in audition_groups(groups_for(text), {}, limit=0) if row['term'] == '呜咽')
        sample = row['samples'][0]
        self.assertLessEqual(len(sample['context']), 72)
        self.assertEqual(sample['context'][sample['context_offset']:sample['context_offset']+2], '呜咽')
        self.assertEqual(text[sample['offset']:sample['offset']+2], '呜咽')
