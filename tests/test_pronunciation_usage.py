"""在隔离书稿中核对 Edge 的同用法共享、分词试读和历史建议。"""
import json
import tempfile
import unittest
from pathlib import Path

from audio_processor import prepare_reading_text
from correction_updates import changed_positions
from pronunciation_context import make_occurrence, sentence_preview
from pronunciation_dialog import PronunciationDialog
from pronunciation_guide import MARK, split_readings
from pronunciation_memory import learned_reading
from pronunciation_store import (PronunciationStore, apply_rules, book_key, count_rule_matches,
                                 resolve_rules, rule_key, text_hash, validate_rule)
from pronunciation_usage import usage_at


class UsageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.book = Path(tmp.name)
        self.path = self.book / '01.txt'
        self.store = PronunciationStore(self.book / 'rules.json')

    def rule(self, term, value, identity, **changes):
        rule = dict(id=identity, term=term, replacement=value, voice='晓晓(女)', engine='Edge',
                    book=book_key(self.book), sample=term, reading='', enabled=True, validation='测试')
        rule.update(changes)
        return rule

    def local(self, term, value, offset, **changes):
        pos = make_occurrence(self.book, self.path.name, offset, term)
        return self.rule(term, value, str(offset), occurrence=pos, **changes)

    def test_usage_in_context(self):
        for term, sentence, usage in (
            ('还给', '她还给孩子买了书。', 'also'), ('还给', '把书还给她。', 'return'),
            ('还给', '他还给我。', ''), ('还给', '除了运费，货款都还给我了。', ''),
            ('好色', '他生性好色。', 'lust'), ('好色', '选好色号。', ''),
            ('好色', '等你调好色。', ''), ('好色', '调整好色温。', ''),
            ('重重', '困难重重。', 'layers'), ('重重', '他重重地摔倒了。', 'force'),
            ('重重', '稳重重视', ''), ('重重', '净重重新计算。', ''),
            ('一行', '他写了一行人名。', 'row'), ('一行', '一行人走过。', 'group'),
            ('一行', '干一行爱一行。', 'trade'), ('配给', '把她配给谁？', 'marriage'),
            ('配给', '实行定量配给。', 'ration'), ('着想', '替大家着想。', 'consider'),
            ('着想', '站着想着。', ''), ('着眼', '擦着眼泪。', ''), ('着眼', '着眼于未来。', 'focus'),
            ('着笔', '握着笔杆。', ''), ('着笔', '从何处着笔？', 'write'),
            ('着手', '提着手电筒。', ''), ('着手', '着手办理。', 'begin'),
            ('执着', '他执着于理想。', 'persist'), ('执着', '执着火把。', 'hold'),
            ('抹了抹', '用力抹了抹脸。', 'wipe'), ('抹了抹', '抹了抹布。', ''),
        ):
            with self.subTest(sentence=sentence):
                self.assertEqual(usage_at(term, sentence, sentence.index(term)), usage)

    def test_two_distinct_usages_and_original_exception(self):
        raw = '困难重重。她重重地摔倒。又重重地摔倒。他重重。'
        self.path.write_text(raw)
        a = self.rule('重重', '崇崇', 'a', match_usage='layers')
        b = self.rule('重重', '众众', 'b', match_usage='force')
        c = self.local('重重', '重重', raw.index('又')+1, use_original=True)
        for rule in (a, b, c):
            self.store.upsert(rule)
        rules = resolve_rules(self.store.load(), '', self.book)
        self.assertEqual(count_rule_matches(self.book, '重重', rules=rules, target='b'), (1, 4, 1))
        self.assertEqual(prepare_reading_text(raw, '', True, rules, source=self.path.name),
                         '困难崇崇。她众众地摔倒。又重重地摔倒。他重重。')
        self.assertEqual(len(changed_positions(raw, [], rules, self.path.name)), 2)

    def test_short_preview_uses_full_context(self):
        raw = '他虽好色，却没选好色号。'
        self.path.write_text(raw)
        rule = self.rule('好色', '昊色', 'a', match_usage='lust')
        for index, expected in [(raw.index('好色'), '昊色'), (raw.rindex('好色'), '好色')]:
            item = dict(source=self.path.name, offset=index, term='好色', context_offset=0)
            self.assertEqual(sentence_preview('好色', [rule], self.book, item)[1], expected)
        self.assertEqual(apply_rules(raw, [rule]), '他虽昊色，却没选好色号。')

    def test_legacy_rule_is_fallback_and_book_precedes_global(self):
        old = self.rule('还给', '旧读', 'old')
        new = self.rule('还给', '孩给', 'new', match_usage='also')
        self.assertNotEqual(rule_key(old), rule_key(new))
        raw = '她还给孩子买了书。把书还给她。'
        self.assertEqual(apply_rules(raw, [old, new]), '她孩给孩子买了书。把书旧读她。')
        self.assertEqual(apply_rules(raw, [dict(new, book=''), old]), raw.replace('还给', '旧读'))

    def test_skipped_long_phrase_does_not_swallow_another_rule(self):
        rules = [self.rule('着手', '着首', 'a', match_usage='begin'),
                 self.rule('手电筒', '手电桶', 'b')]
        self.assertEqual(apply_rules('提着手电筒。', rules), '提着手电桶。')

    def test_learning_needs_independent_consistent_local_decisions(self):
        raw = '他风流好色。她生性好色。他虽好色。'
        self.path.write_text(raw)
        a, b, c = [self.local('好色', '浩色', raw.index(word)+len(word), reading='hào sè')
                   for word in ('风流', '生性', '虽')]
        def suggest(*rules, offset=-1):
            return learned_reading(rules, self.book, '好色', 'lust', self.path.name, offset)
        self.assertEqual(suggest(a, b), '浩色')
        self.assertEqual(suggest(a, a), '')
        self.assertEqual(suggest(a, b, offset=b['occurrence']['raw_offset']), '')
        self.assertEqual(suggest(a, b, dict(c, replacement='昊色')), '')
        for change in (dict(engine='Qwen'), dict(enabled=False), dict(occurrence=None),
                       dict(book=''), dict(use_original=True, replacement='好色'), dict(reading='')):
            self.assertEqual(suggest(a, dict(b, **change)), '')
        self.path.write_text(raw+'正文有变。')
        self.assertEqual(suggest(a, b), '')

    def test_wrong_usage_never_votes(self):
        raw = '他把书还给我。她还给他买了水。'
        self.path.write_text(raw)
        rules = [self.local('还给', '孩给', i, reading='hái gěi')
                 for i in (raw.index('还给'), raw.rindex('还给'))]
        self.assertEqual(learned_reading(rules, self.book, '还给', 'also', '', 0), '')

    def test_manual_split_positions_and_limits(self):
        self.assertEqual(split_readings('抹了抹'), (MARK+'抹了抹', '抹'+MARK+'了抹', '抹了'+MARK+'抹'))
        for bad in ('', '抹。', '字'*13, '抹'+MARK):
            self.assertFalse(split_readings(bad))
        self.path.write_text('他说说看。')
        local = self.local('说说看', '说'+MARK+'说看', 1, edge_split=True)
        validate_rule(local)
        validate_rule(dict(local, occurrence=None))
        for change in (dict(engine='Qwen'), dict(match_usage='also'),
                       dict(replacement='说说看'+MARK), dict(edge_guide=True)):
            with self.assertRaises(ValueError):
                validate_rule(dict(local, **change))

    def test_shared_manual_split_needs_a_safe_phrase(self):
        for word in ('行', '大都', '好色', '抹了抹'):
            with self.subTest(word=word), self.assertRaises(ValueError):
                validate_rule(self.rule(word, MARK+word, 'bad', edge_split=True))

    def test_manual_split_book_global_and_local_priority(self):
        raw = '她抹了抹脸。他抹了抹嘴。又抹了抹药膏。'
        self.path.write_text(raw)
        term = '抹了抹'
        common = self.rule(term, '抹了'+MARK+'抹', 'global', edge_split=True, match_usage='wipe', book='')
        book = dict(common, id='book', book=book_key(self.book), replacement='抹'+MARK+'了抹')
        old = self.local(term, term, raw.index(term), use_original=True)
        for rule in (old, common, book):
            self.store.upsert(rule)
        reopened = PronunciationStore(self.store.path).load()
        self.assertIn(old, reopened)
        rules = resolve_rules(reopened, '', self.book)
        self.assertEqual(count_rule_matches(self.book, term, rules=rules, target='book'), (1, 3, 1))
        self.assertEqual(prepare_reading_text(raw, '', True, rules, source=self.path.name),
                         '她抹了抹脸。他抹'+MARK+'了抹嘴。又抹了抹药膏。')
        foreign = resolve_rules(reopened, '', self.book/'other')
        self.assertEqual(apply_rules(raw, foreign), raw.replace(term, common['replacement'], 2))
        self.assertEqual(len(changed_positions(raw, [old], rules, self.path.name)), 1)

    def test_manual_split_respects_guide_and_cross_word_boundaries(self):
        raw = '垂着手，低头。垂着手臂。'
        self.path.write_text(raw)
        split = self.rule('垂着手', '垂'+MARK+'着手', 'split', edge_split=True)
        self.assertEqual(apply_rules(raw, [split]), raw.replace('垂', '垂'+MARK, 1))
        item = dict(source=self.path.name, term='垂着手', offset=raw.rindex('垂'), context_offset=0)
        self.assertEqual(sentence_preview('垂着手', [split], self.book, item)[1], '垂着手')
        rule = self.rule('着装', '着'+MARK+'装', 'edge', edge_split=True)
        self.assertEqual(apply_rules('站着装死。着装整齐。', [rule]), '站着装死。着'+MARK+'装整齐。')

    def test_promoting_a_split_preserves_legacy_fallbacks_in_each_book(self):
        dialog = PronunciationDialog.__new__(PronunciationDialog)
        dialog.directory = self.book
        dialog.current_items = []
        term = '还给'
        old = self.rule(term, '旧读', 'old')
        other = dict(old, id='other', book=book_key(self.book/'other'), replacement='另读')
        new = self.rule(term, '还'+MARK+'给', 'new', book='', edge_split=True, match_usage='also')
        raw = '她还给孩子买了书。把书还给她。'
        replaced, plan = dialog.reading_plan(new, [old, other])
        self.assertFalse(replaced)
        self.assertEqual(apply_rules(raw, plan), '她还'+MARK+'给孩子买了书。把书旧读她。')
        self.store.save([old, other, new])
        saved = self.store.load()
        self.assertIn(old, saved)
        self.assertIn(other, saved)
        self.assertEqual(apply_rules(raw, resolve_rules(saved, '', self.book/'other')), raw.replace(term, '另读'))
        self.assertEqual(apply_rules(raw, resolve_rules(saved, '', self.book)), apply_rules(raw, plan))
        self.assertEqual(apply_rules(raw, [old, dict(new, enabled=False)]), raw.replace(term, '旧读'))

    def test_learning_manual_splits_rejects_conflicts_and_stale_evidence(self):
        raw = '抹了抹脸。抹了抹汗。抹了抹药膏。抹了抹眼。'
        self.path.write_text(raw)
        term, split = '抹了抹', '抹'+MARK+'了抹'
        a, b, other, c = [self.local(term, split, raw.index(term+suffix), edge_split=True)
                          for suffix in ('脸', '汗', '药', '眼')]
        def suggest(*rules, offset=-1):
            return learned_reading(rules, self.book, term, 'wipe', self.path.name, offset)
        self.assertEqual(suggest(a, b), split)
        self.assertEqual(suggest(a, a), '')
        self.assertEqual(suggest(a, b, offset=0), '')
        self.assertEqual(suggest(a, other), '')
        self.assertEqual(suggest(a, b, dict(c, replacement=MARK+term)), '')
        self.assertEqual(suggest(a, b, dict(c, edge_split=False, replacement='某了某', reading='mǒu le mǒu')), '')
        for change in (dict(enabled=False), dict(engine='Qwen'), dict(book=''), dict(occurrence=None)):
            self.assertEqual(suggest(a, dict(b, **change)), '')
        self.path.write_text(raw+'新')
        self.assertEqual(suggest(a, b), '')

    def test_shared_manual_split_migrates_only_on_write(self):
        self.path.write_text('他说说看。')
        old = self.local('说说看', '说'+MARK+'说看', 1, edge_split=True)
        qwen = self.rule('说说看', '说说刊', 'q', engine='Qwen')
        original = json.dumps(dict(version=7, rules=[old, qwen]), indent=2).replace('\n', '\r\n').encode()
        self.store.path.write_bytes(original)
        self.assertEqual(self.store.load(), [old])
        self.assertEqual(self.store.path.read_bytes(), original)
        self.store.upsert(self.rule('说说看', MARK+'说说看', 's', edge_split=True))
        self.assertEqual(json.loads(self.store.path.read_text())['version'], 8)
        self.assertEqual((self.book/'rules.json.v7.bak').read_bytes(), original)
        self.assertIn(old, self.store.load())
        self.assertEqual(PronunciationStore(self.store.path, 'Qwen').load(), [qwen])

    def test_new_scope_is_validated(self):
        rule = self.rule('还给', '孩给', 'new', match_usage='also')
        for change in (dict(engine='Qwen'), dict(match_usage='lust'), dict(term='陌生词')):
            with self.assertRaises(ValueError):
                self.store.upsert(dict(rule, **change))
        self.assertFalse(self.store.path.exists())

    def test_new_guide_preserves_old_book_decision_and_other_engine(self):
        raw = '他用力抹了抹脸。'*18
        self.path.write_text(raw)
        old = self.rule('抹了抹', '抹了抹', 'old', use_original=True)
        qwen = dict(old, id='q', engine='Qwen')
        self.store.path.write_text(json.dumps(dict(version=6, rules=[old, qwen])))
        before = self.store.path.read_bytes()
        self.assertEqual(self.store.load(), [old])
        self.assertEqual(self.store.path.read_bytes(), before)
        choice = self.local('抹了抹', '抹了'+MARK+'抹', raw.index('抹了抹'), edge_guide=True)
        self.store.upsert(choice)
        self.assertEqual(json.loads(self.store.path.read_text())['version'], 7)
        self.assertEqual((self.book/'rules.json.v6.bak').read_bytes(), before)
        self.assertEqual(PronunciationStore(self.store.path, 'Qwen').load(), [qwen])
        rules = PronunciationStore(self.store.path).load()
        self.assertEqual(rules, [old, choice])
        self.assertEqual(prepare_reading_text(raw, '', True, rules, source=self.path.name),
                         raw.replace('抹了抹', choice['replacement'], 1))
        self.assertEqual(len(changed_positions(raw, [old], rules, self.path.name)), 1)
        self.assertEqual(self.path.read_text(), raw)

    def test_manual_group_respects_word_boundaries_and_known_usages(self):
        from pronunciation_usage import confirmable_usage
        for term, raw in [('好色', '选好色号'), ('好色', '调好色'), ('好色', '调整好色温'),
                          ('好色', '爱好色彩'), ('好色', '风流好色'), ('着眼', '揉着眼睛'),
                          ('着手', '拿着手电筒'), ('重重', '体重重新测量'), ('一行', '统一行动'),
                          ('配给', '定量配给'), ('还给', '把书还给我'), ('好', '好色'),
                          ('抹了抹', '抹了抹药膏')]:
            with self.subTest(raw=raw):
                self.assertFalse(confirmable_usage(term, raw, raw.index(term)))
        for term, raw in [('好色', '他好色胆'), ('好色', '好色无情'), ('一行', '还有一行'),
                          ('重重', '重重而来'), ('还给', '他还给我')]:
            self.assertTrue(confirmable_usage(term, raw, raw.index(term)), raw)

    def test_confirmed_group_stays_in_sync_on_same_line_and_after_normalization(self):
        from pronunciation_check import literal_findings
        from pronunciation_workflow import location_decisions
        raw = '2025年。甲好色胆，乙好色胆，他风流好色，却选好色号。'
        self.path.write_text(raw)
        term = '好色'
        old = self.rule(term, '号色', 'group', match_usage='lust')
        pos = dict(make_occurrence(self.book, self.path.name, raw.index(term), term), book=old['book'])
        new = dict(old, confirmed_positions=[pos])
        self.store.upsert(new)
        rules = resolve_rules(self.store.load(), '', self.book)
        self.assertEqual(count_rule_matches(self.book, term, rules=rules, target='group'), (1, 4, 2))
        items = literal_findings(raw, term, self.path.name)
        decisions = location_decisions(items, rules, self.book)
        self.assertEqual([decisions[i['review_id']] for i in items],
                         [('纠音', '已核准'), ('原音', '未审核'), ('纠音', '遵循记录'), ('原音', '未审核')])
        for i, item in enumerate(items):
            preview = sentence_preview(term, rules, self.book, dict(item, context_offset=0))[1]
            self.assertEqual(preview, '号色' if i in (0, 2) else term)
        self.assertEqual([d['offset'] for d in changed_positions(raw, [old], rules, self.path.name)], [raw.index(term)])
        spoken = prepare_reading_text(raw, '', True, rules, self.path.name)
        self.assertTrue(spoken.endswith('甲号色胆，乙好色胆，他风流号色，却选好色号。'), spoken)
        self.assertEqual(self.path.read_text(), raw)

    def test_scope_counts_only_unknown_unprotected_positions_across_chapters(self):
        term = '好色'
        raw = '他好色胆。乙好色胆。丙好色无情。选好色号。风流好色。'
        self.path.write_text(raw)
        second = '他好色胆。' + '风流好色。' * 7
        (self.book / '02.txt').write_text(second)
        fallback = self.rule(term, term, 'old', use_original=True)
        group = self.rule(term, '昊色', 'group', match_usage='lust')
        exception = self.local(term, term, raw.index(term), use_original=True)
        for rule in (fallback, group, exception):
            self.store.upsert(rule)
        before = self.store.path.read_bytes()
        rules = resolve_rules(self.store.load(), '', self.book)
        pending = set()
        self.assertEqual(count_rule_matches(self.book, term, rules=rules, target='group',
                                            uncertain=pending), (2, 13, 8))
        self.assertEqual(pending, {
            (self.path.name, text_hash(raw), raw.index('乙') + 1),
            (self.path.name, text_hash(raw), raw.index('丙') + 1),
            ('02.txt', text_hash(second), second.index(term)),
        })
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_manual_approval_scope_and_saved_exception(self):
        raw = '他好色胆。风流好色。'
        self.path.write_text(raw)
        term = '好色'
        pos = dict(make_occurrence(self.book, self.path.name, raw.index(term), term), book=book_key(self.book))
        shared = self.rule(term, '昊色', 'global', book='', match_usage='lust', confirmed_positions=[pos])
        self.store.upsert(shared)
        def render(directory, source=self.path.name, text=raw):
            return prepare_reading_text(text, '', True, resolve_rules(self.store.load(), '', directory), source)
        self.assertEqual(render(self.book), '他昊色胆。风流昊色。')
        self.assertEqual(render(self.book/'other'), '他好色胆。风流昊色。')
        self.assertEqual(render(self.book, '02.txt'), '他好色胆。风流昊色。')
        self.assertEqual(render(self.book, text=raw+'变了。'), '他好色胆。风流昊色。变了。')
        self.store.upsert(self.local(term, term, raw.index(term), use_original=True))
        self.assertEqual(render(self.book), '他好色胆。风流昊色。')
        self.store.upsert(dict(shared, replacement='浩色'))
        self.assertEqual(render(self.book), '他好色胆。风流浩色。')
        self.store.delete(str(raw.index(term)))
        self.assertEqual(render(self.book), '他浩色胆。风流浩色。')
        self.store.upsert(dict(shared, enabled=False))
        self.assertEqual(render(self.book), raw)

    def test_confirmation_version_and_old_dictionary_protection(self):
        raw = '他好色无情。'
        self.path.write_text(raw)
        old = self.rule('好色', '好色', 'old', use_original=True)
        qwen = dict(old, id='q', engine='Qwen')
        self.store.path.write_text(json.dumps(dict(version=9, rules=[old, qwen])))
        before = self.store.path.read_bytes()
        self.assertEqual(self.store.load(), [old])
        pos = dict(make_occurrence(self.book, self.path.name, 1, '好色'), book=old['book'])
        new = dict(old, id='shared', match_usage='lust', confirmed_positions=[pos])
        for changes in (dict(engine='Qwen'), dict(match_usage=None), dict(confirmed_positions=[]),
                        dict(confirmed_positions=[dict(pos, raw_offset=-1)]),
                        dict(confirmed_positions=[dict(pos, book='other')])):
            with self.assertRaises(ValueError):
                self.store.upsert(dict(new, **changes))
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertFalse(list(self.book.glob('*.bak')))
        self.store.upsert(new)
        self.assertEqual((self.book/'rules.json.v9.bak').read_bytes(), before)
        self.assertEqual(json.loads(self.store.path.read_text())['version'], 10)
        self.assertEqual(PronunciationStore(self.store.path, 'Qwen').load(), [qwen])
        self.assertEqual(self.store.load(), [old, new])
        rules = resolve_rules(self.store.load(), '', self.book)
        self.assertEqual(count_rule_matches(self.book, '好色', rules=rules, target='old'), (1, 1, 0))
        self.assertEqual(changed_positions(raw, [old], rules, self.path.name), [])
