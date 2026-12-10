import unittest
from pronunciation_check import scan_text
from pronunciation_review import review_tasks
from pronunciation_readings import contextual_pinyin
from pronunciation_store import builtin_rules,book_key


def groups(text):
    result={}
    for finding in scan_text(text):
        if finding['category']=='词组建议':
            result.setdefault((finding['term'],finding['suggested_reading']),[]).append(finding)
    return list(result.values())


def saved(term,replacement,**changes):
    rule=dict(id='test',term=term,replacement=replacement,book='',enabled=True)
    rule.update(changes)
    return rule


class PronunciationReviewTests(unittest.TestCase):
    def test_known_rule_and_clear_context_do_not_claim_audio_is_correct(self):
        reviews=review_tasks(groups('她屏住呼吸。一行人走来。他想强留。'),builtin_rules(),'')
        statuses={row['items'][0]['term']:next(iter(row['states'].values())) for row in reviews}
        self.assertEqual(statuses,{'屏住':'已有纠音','一行':'常见搭配','强留':'待核对'})
        self.assertEqual(reviews[0]['items'][0]['term'],'强留')

    def test_known_misreading_remains_pending_without_enabled_rule(self):
        self.assertEqual(review_tasks(groups('她屏住呼吸。'),[],'')[0]['states'][groups('她屏住呼吸。')[0][0]['review_id']],'待核对')
        rules=builtin_rules();rules[0]['enabled']=False
        self.assertEqual(len(review_tasks(groups('她屏住呼吸。'),rules,'')[0]['pending']),1)

    def test_book_override_and_unrelated_book(self):
        rule=saved('屏住','丙住',book=book_key('/tmp/book-a'))
        self.assertEqual(len(review_tasks(groups('屏住呼吸。'),[rule],'/tmp/book-b')[0]['pending']),1)
        rules=builtin_rules()+[saved('屏住','丙住',book=book_key('/tmp/book-a'),enabled=False)]
        self.assertEqual(len(review_tasks(groups('屏住呼吸。'),rules,'/tmp/book-a')[0]['pending']),1)

    def test_longer_rule_can_cover_only_some_occurrences(self):
        rules=[saved('屏住呼吸','丙住呼吸')]
        review=review_tasks(groups('她屏住呼吸。他屏住气息。'),rules,'')[0]
        self.assertEqual((len(review['pending']),len(review['handled'])),(1,1))

    def test_longest_disabled_rule_shields_short_enabled_rule(self):
        rules=[saved('屏住','丙住'),saved('屏住呼吸','丙住呼吸',enabled=False)]
        review=review_tasks(groups('她屏住呼吸。'),rules,'')[0]
        self.assertEqual(len(review['pending']),1)

    def test_same_sentence_multiple_readings_use_exact_occurrence(self):
        text='一行人查看一行文字。'
        findings=[item for item in scan_text(text) if item['term']=='一行']
        self.assertEqual(len(findings),2)
        for finding in findings:
            self.assertEqual(contextual_pinyin('一行',finding['context'],finding['context_offset']),finding['suggested_reading'])
        self.assertEqual(contextual_pinyin('一行','纸上写着一行人名。'),'yī háng')
        self.assertEqual(contextual_pinyin('一行','他们一行四五个人。'),'yī xíng')
        self.assertIn('/',contextual_pinyin('一行',''))

    def test_occurrence_coverage_does_not_use_first_match_in_sentence(self):
        review=review_tasks(groups('她屏住呼吸，他屏住气息。'),[saved('屏住呼吸','丙住呼吸')],'')[0]
        self.assertEqual((len(review['pending']),len(review['handled'])),(1,1))

    def test_unknown_collocation_is_weak_reference_instead_of_an_automatic_task(self):
        text='他做这一行。纸上一行四五个字。同行者一行四五个人。'
        finding_groups=groups(text)
        unknown=next(item for item in scan_text(text) if item['term']=='一行' and not item['suggested_reading'])
        self.assertEqual(unknown['category'], '待判断')
        self.assertFalse(any(not items[0]['suggested_reading'] for items in finding_groups))
        readings=[items[0]['suggested_reading'] for items in finding_groups]
        self.assertIn('yī háng',readings)
        self.assertIn('yī xíng',readings)
