import json
import tempfile
import threading
import unittest
from pathlib import Path

from audio_processor import prepare_reading_text
from pronunciation_check import literal_findings
from pronunciation_choices import original_choice_rule
from pronunciation_guide import split_readings
from pronunciation_merge import apply_merge, merge_candidate, preview_merge
from pronunciation_store import PronunciationStore, book_key, resolve_rules
from pronunciation_workflow import location_details, origin_for


class KeywordMergeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.book = Path(tmp.name) / 'book'
        self.book.mkdir()
        self.store = PronunciationStore(self.book.parent / 'rules.json')
        self.rows = []
        self.rules = []
        for i, word in enumerate(('擦着眼泪', '擦着眼', '擦着眼泪', '擦着眼')):
            source = f'{i+1:03}.txt'
            raw = f'她{word}说。'
            (self.book / source).write_text(raw, encoding='utf-8')
            self.rows.append(literal_findings(raw, '擦着眼', source)[0])
            if i < 2:
                item = literal_findings(raw, word, source)[0]
                rule = dict(original_choice_rule(self.book, item, []), id=str(i), engine='Edge',
                            origin=origin_for(item, self.book))
                rule.pop('occurrence')
                self.rules.append(rule)
        self.item = dict(self.rows[2], selected_keyword=True)
        self.store.save(self.rules)

    def preview(self, rules=None):
        return preview_merge(self.book, rules or self.rules, self.item, threading.Event())

    def rendered(self):
        rules = resolve_rules(self.store.load(), '', self.book)
        return [prepare_reading_text(p.read_text(), '', True, rules, source=p.name)
                for p in sorted(self.book.glob('*.txt'))]

    def test_original_merge_preserves_audit_trail_engine_and_prior_approvals(self):
        other = PronunciationStore(self.store.path, 'Qwen')
        other.save([dict(self.rules[0], engine='Qwen', id='other')])
        old = self.store.path.read_bytes()
        qwen = other.load()
        speech = self.rendered()
        plan = self.preview()
        self.assertEqual((plan.count, plan.chapters, plan.total), (2, 2, 4))
        self.assertEqual(self.store.path.read_bytes(), old)
        apply_merge(self.store, self.book, plan)
        self.assertEqual(self.rendered(), speech)
        self.assertEqual(other.load(), qwen)
        self.assertEqual(self.store.path.with_name('rules.json.v6.bak').read_bytes(), old)
        self.assertEqual(json.loads(self.store.path.read_text())['version'], 9)
        rules = PronunciationStore(self.store.path).load()
        self.assertEqual(rules[1], self.rules[1])
        self.assertEqual(rules[0]['origin'], self.rules[0]['origin'])
        self.assertFalse(rules[0]['enabled'])
        states, terms = location_details(self.rows, rules, self.book)
        self.assertEqual(set(terms.values()), {'擦着眼'})
        self.assertEqual([state for mode, state in states.values()], ['已核准']*2 + ['遵循记录']*2)
        self.store.upsert(dict(rules[1], replacement='擦这眼', use_original=False))
        states, _ = location_details(self.rows, self.store.load(), self.book)
        self.assertEqual(states[self.rows[0]['review_id']], ('纠音', '遵循记录'))

    def test_custom_reading_preserves_other_chapter_exception(self):
        rules = [dict(r, use_original=False, replacement=r['term'].replace('着', '这')) for r in self.rules]
        local = dict(original_choice_rule(self.book, self.rows[0], []), id='local', engine='Edge')
        rules.append(local)
        self.store.save(rules)
        speech = self.rendered()
        plan = self.preview(rules)
        self.assertEqual((plan.count, plan.total), (1, 3))
        apply_merge(self.store, self.book, plan)
        self.assertEqual(self.rendered(), speech)
        self.assertEqual(self.store.load()[-1], local)
        self.assertIn('擦着眼泪', speech[0])
        self.assertIn('擦这眼泪', speech[2])

    def test_conflicting_or_unavailable_short_word_has_no_merge(self):
        long, short = self.rules
        for changed in (dict(short, enabled=False), dict(short, book=''), dict(short, book=book_key(self.book.parent)),
                        dict(short, use_original=False, replacement='擦这眼'),
                        dict(original_choice_rule(self.book, self.rows[1], []), id='local')):
            self.assertIsNone(merge_candidate(self.item, [long, changed], self.book)[0])
        self.assertIsNone(merge_candidate(self.item, [dict(long, book=''), short], self.book)[0])
        self.assertIsNone(merge_candidate(self.rows[2], self.rules, self.book)[0])

    def test_global_long_word_stays_available_only_outside_this_book(self):
        other_book = self.book.parent / 'other'
        generic = dict(self.rules[0], id='all', book='', use_original=False, replacement='擦这眼泪')
        rules = [generic, *self.rules]
        self.store.save(rules)
        spoken = self.rendered()
        plan = self.preview(rules)
        apply_merge(self.store, self.book, plan)
        self.assertEqual(self.rendered(), spoken)
        self.assertEqual(resolve_rules(self.store.load(), '', other_book), [generic])
        self.assertEqual(resolve_rules(self.store.load(), '', self.book), [self.rules[1]])

    def test_uncovered_neighbor_prevents_merge(self):
        extra = dict(self.rules[0], id='extra', term='泪说', replacement='泪硕', use_original=False)
        with self.assertRaisesRegex(ValueError, '无法安全合并'):
            self.preview([*self.rules, extra])

    def test_manual_split_must_preserve_the_exact_boundary(self):
        rules = [dict(r, use_original=False, edge_split=True, replacement=split_readings(r['term'])[2])
                 for r in self.rules]
        wrong = dict(rules[1], replacement=split_readings(rules[1]['term'])[1])
        self.assertIsNone(merge_candidate(self.item, [rules[0], wrong], self.book)[0])
        self.store.save(rules)
        speech = self.rendered()
        plan = self.preview(rules)
        self.assertEqual(plan.count, 2)
        apply_merge(self.store, self.book, plan)
        self.assertEqual(self.rendered(), speech)

    def test_short_word_usage_must_match_every_moved_position(self):
        long = dict(self.rules[0], term='一行人', replacement='一行人')
        short = dict(self.rules[1], term='一行', replacement='一行', match_usage='group')
        rules = [long, short]
        self.store.save(rules)
        before = self.store.path.read_bytes()
        rows = []
        for source, raw in [('005.txt', '一行人穿过竹林。'), ('006.txt', '纸上写着一行人名。')]:
            (self.book / source).write_text(raw, encoding='utf-8')
            rows.append(dict(literal_findings(raw, '一行', source)[0], selected_keyword=True))
        self.assertIsNone(merge_candidate(rows[1], rules, self.book)[0])
        self.assertIsNotNone(merge_candidate(rows[0], rules, self.book)[0])
        with self.assertRaisesRegex(ValueError, '无法安全合并'):
            preview_merge(self.book, rules, rows[0], threading.Event())
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_second_merge_keeps_both_earlier_approvals(self):
        source = '005.txt'
        raw = '她擦着。'
        (self.book / source).write_text(raw, encoding='utf-8')
        row = literal_findings(raw, '擦着', source)[0]
        self.rules.append(dict(self.rules[1], id='short', term='擦着', replacement='擦着',
                               origin=origin_for(row, self.book)))
        self.store.save(self.rules)
        apply_merge(self.store, self.book, self.preview())
        rows = [literal_findings(p.read_text(), '擦着', p.name)[0] for p in sorted(self.book.glob('*.txt'))]
        plan = preview_merge(self.book, self.store.load(), dict(rows[2], selected_keyword=True), threading.Event())
        apply_merge(self.store, self.book, plan)
        states, terms = location_details(rows, self.store.load(), self.book)
        self.assertEqual(set(terms.values()), {'擦着'})
        self.assertEqual([s for _, s in states.values()], ['已核准', '已核准', '遵循记录', '遵循记录', '已核准'])

    def test_book_or_dictionary_changed_since_preview(self):
        plan = self.preview()
        old = self.store.path.read_bytes()
        extra = self.book / '006.txt'
        extra.write_text('她擦着眼泪。')
        with self.assertRaisesRegex(ValueError, '已变化'):
            apply_merge(self.store, self.book, plan)
        self.assertEqual(self.store.path.read_bytes(), old)
        extra.unlink()
        self.rules[1]['enabled'] = False
        self.store.save(self.rules)
        changed = self.store.path.read_bytes()
        with self.assertRaisesRegex(ValueError, '已变化'):
            apply_merge(self.store, self.book, plan)
        self.assertEqual(self.store.path.read_bytes(), changed)

    def test_cancelled_inspection_never_changes_records(self):
        old = self.store.path.read_bytes()
        event = threading.Event()
        event.set()
        self.assertIsNone(preview_merge(self.book, self.rules, self.item, event))
        self.assertEqual(self.store.path.read_bytes(), old)
