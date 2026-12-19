import tempfile
import unittest
from pathlib import Path

from pronunciation_check import literal_findings
from pronunciation_lexicon import review_findings, audition_groups
from pronunciation_memory import (PronunciationMemoryStore, original_memory_candidate, remembered_original,
                                  review_history, shared_phrase_error)
from pronunciation_scan_dialog import scan_book_groups, prepare_book_review
from pronunciation_preflight import PronunciationPreflight, pending_auditions
from pronunciation_store import PronunciationStore, book_key, apply_rules, resolve_rules
from pronunciation_workflow import origin_for
from types import SimpleNamespace
from unittest.mock import Mock, patch


class OriginalMemoryTests(unittest.TestCase):
    def test_stable_phrase_survives_restart_and_reduces_other_book_suggestions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = review_findings('老佛爷走来了。', '001.txt')[0]
            second = review_findings('第二天，老佛爷离开了。', 'other.txt')[0]
            store = PronunciationMemoryStore(root/'memory.json')
            store.remember(original_memory_candidate(first, '云健(男)'))
            records = PronunciationMemoryStore(store.path).load()
            self.assertTrue(remembered_original(second, records, 'zh-CN-YunjianNeural'))
            self.assertFalse(remembered_original(second, records, '晓晓(女)'))
            row = audition_groups([[second]], {}, memories=records, voice='云健(男)')[0]
            self.assertTrue(row['remembered'])
            self.assertFalse(row['done'])  # 从未听过的位置不冒充逐句核对。

    def test_ambiguous_terms_never_become_global_original_memory(self):
        for term in ('一行', '重重', '降', '不降', '能降'):
            item = literal_findings(term+'。', term, '001.txt')[0]
            self.assertIsNone(original_memory_candidate(item, '云健(男)'))
            self.assertTrue(shared_phrase_error(term))
        item = literal_findings('一行人走来了。', '一行人', '001.txt')[0]
        self.assertIsNotNone(original_memory_candidate(item, '云健(男)'))

    def test_cross_word_search_confirmation_cannot_suppress_real_phrase(self):
        item = literal_findings('他爱好恶作剧。', '好恶', '001.txt')[0]
        self.assertIsNone(original_memory_candidate(item, '云健(男)'))

    def test_disabled_deleted_and_restored_memories_never_change_speech_rules(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PronunciationMemoryStore(Path(directory)/'memory.json')
            item = review_findings('老佛爷走来了。', '001.txt')[0]
            record = original_memory_candidate(item, '云健(男)')
            store.remember(record)
            store.set_enabled(record['id'], False)
            self.assertFalse(remembered_original(item, store.load(), '云健(男)'))
            removed = store.delete(record['id'])
            self.assertEqual(store.load(), [])
            store.remember(removed)
            self.assertFalse(store.load()[0]['enabled'])
            self.assertNotIn('replacement', store.load()[0])

    def test_corrupt_memory_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'memory.json'
            path.write_text('broken')
            with self.assertRaises(ValueError):
                PronunciationMemoryStore(path).save([])
            self.assertEqual(path.read_text(), 'broken')

    def test_preflight_keeps_old_memory_file_and_uses_current_book_context(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            book = root/'book'; book.mkdir()
            raw = '老佛爷走来了。他重重地摔下。'
            (book/'001.txt').write_text(raw)
            rules = PronunciationStore(root/'rules.json'); rules.save([])
            app = SimpleNamespace(pronunciation_store=rules, voice_var=Mock(get=Mock(return_value='云健(男)')))
            preflight = PronunciationPreflight(app)
            preflight.directory = str(book)
            preflight.groups = scan_book_groups(book)
            item = next(group[0] for group in preflight.groups if group[0]['term'] == '老佛爷')
            memory = PronunciationMemoryStore(root/'pronunciation_memories.json')
            memory.remember(original_memory_candidate(item, '云健(男)'))
            previous = memory.path.read_bytes()
            self.assertEqual([row['term'] for row in preflight.pending()], ['重重'])
            self.assertEqual(memory.path.read_bytes(), previous)
            self.assertEqual(rules.load(), [])
            self.assertEqual((book/'001.txt').read_text(), raw)


class ReviewHistoryTests(unittest.TestCase):
    def rule(self, term, text, name, replacement=None, index=0):
        item = literal_findings(text, term, name)[index]
        return dict(id=name, term=term, book=book_key('old'), enabled=True, voice='云健(男)', validation='手动保存',
                    sample=item['context'], sample_offset=item['context_offset'], origin=origin_for(item, 'old'),
                    reading='', replacement=replacement or term, use_original=replacement is None)

    def test_other_book_name_neither_adds_nor_suppresses_suggestions(self):
        name = self.rule('了如', '了如来了。', 'a.txt', '了茹')
        records = [name, self.rule('重重', '他重重捶了一拳。', 'b.txt'),
                   self.rule('重重', '我重重谢你。', 'c.txt')]
        self.assertFalse(review_history(records, 'Edge', directory='new'))
        history = review_history(records, 'Edge', directory='old')
        self.assertEqual(history[('重重', '动作力度')], (2, 0))
        self.assertTrue(any(term == '了如' for term, usage in history))
        shared = review_history([dict(name, book='')], 'Edge', directory='new')
        self.assertTrue(any(term == '了如' for term, usage in shared))

    def test_two_distinct_origins_reduce_only_the_same_engine_and_usage(self):
        rules = [self.rule('重重', '他重重撞在门上。', 'a.txt'), self.rule('重重', '她重重摔倒。', 'b.txt')]
        rules[1]['voice'] = 'zh-CN-YunjianNeural'
        groups = scan_book_groups('', texts=[('new.txt', '她重重磕在地上。困难重重。心事重重。')])
        for engine, records, expected in [('Edge', rules, 2), ('Qwen', rules, 3),
                                           ('Edge', [rules[0], rules[0]], 3),
                                           ('Edge', [rules[0], dict(rules[1], enabled=False)], 3)]:
            history = review_history(records, engine, directory='old')
            rows = pending_auditions(groups, records, 'new', (), history)
            self.assertEqual(len(rows), expected)
            self.assertTrue({'需看原句', '多层或多道'} <= {r['usage'] for r in rows})
        _, review = prepare_book_review(groups, rules, 'new', (), review_history(rules, 'Edge', directory='old'))
        self.assertEqual(len(review.items), 3)
        self.assertEqual(set(review.decisions.values()), {('原音', '未审核')})
        self.assertEqual([row['usage'] for row in review.samples if row['remembered']], ['动作力度'])

    def test_ambiguous_usages_and_conflicting_records_remain_visible(self):
        rules = [self.rule('重重', '他重重摔倒，心事重重。', f'{i}.txt', index=i // 2) for i in range(4)]
        rules.append(self.rule('重重', '他重重撞上门。', 'conflict.txt', '众众'))
        history = review_history(rules, 'Edge', directory='old')
        self.assertEqual(history[('重重', '动作力度')], (2, 1))
        self.assertEqual(history[('重重', '需看原句')], (2, 0))
        groups = scan_book_groups('', texts=[('new.txt', '困难重重。心事重重。他重重摔倒。')])
        rows = pending_auditions(groups, rules, 'new', (), history)
        self.assertEqual([r['usage'] for r in rows], ['动作力度', '需看原句', '多层或多道'])
        del rules[0]['sample_offset']
        self.assertFalse(review_history(rules[:1], 'Edge', directory='old'))

    def test_old_unknown_voice_and_unlocated_rules_are_ignored(self):
        rule = self.rule('一行', '她写下一行字。', 'a.txt')
        del rule['sample_offset']
        rule['voice'] = '本地旁白'
        self.assertFalse(review_history([rule], 'Edge', directory='old'))
        self.assertEqual(review_history([rule], 'Qwen', {'本地旁白'}, directory='old'), {('一行', '文字的行列'): (1, 0)})
        rule['review_engine'] = 'Qwen'
        self.assertTrue(review_history([rule], 'Qwen', directory='old'))
        del rule['origin']
        self.assertFalse(review_history([rule], 'Qwen', directory='old'))

    def test_manual_phrases_are_prioritized_without_expanding_the_rule(self):
        text = '她眯着眼说：“行了行了。”他心事重重。'
        rules = [self.rule('眯着眼', '她眯着眼。', 'a.txt', '眯这眼'),
                 self.rule('行了行了', '行了行了！', 'b.txt', '行了型了')]
        with tempfile.TemporaryDirectory() as directory:
            store = PronunciationStore(Path(directory)/'rules.json')
            for rule in rules:
                rule['book'] = book_key(directory)
                origin = rule['origin']
                rule['occurrence'] = dict(source=origin['source'], raw_hash=origin['raw_hash'],
                                          prepared_hash=origin['raw_hash'], raw_offset=origin['raw_offset'],
                                          prepared_offset=origin['raw_offset'])
            store.save(rules)
            rules = store.load()
            history = review_history(rules, 'Edge', directory=directory)
            groups = scan_book_groups('', texts=[('new.txt', text)], history=history)
            rows = pending_auditions(groups, rules, directory, (), history)
            self.assertEqual({r['term'] for r in rows[:2]}, {'眯着眼', '行了行了'})
            self.assertEqual(len(rows), 3)
            self.assertEqual(apply_rules(text, resolve_rules(rules, '', directory)), text)
            self.assertEqual([r['term'] for r in pending_auditions(groups, rules, directory, (),
                              review_history(rules, 'Qwen', directory=directory))], ['重重'])
            store.delete('a.txt')
            store.upsert(dict(rules[1], enabled=False))
            self.assertFalse(review_history(store.load(), 'Edge', directory=directory))

    def test_long_phrase_takes_priority_only_where_it_occurs(self):
        rule = self.rule('重重摔倒', '他重重摔倒。', 'a.txt', '众众摔倒')
        history = review_history([rule], 'Edge', directory='old')
        text = '他重重摔倒。她重重撞在门上。'
        groups = scan_book_groups('', texts=[('new.txt', text)], history=history)
        rows = pending_auditions(groups, [rule], 'new', (), history)
        self.assertEqual([(r['term'], r['samples'][0]['offset']) for r in rows],
                         [('重重摔倒', 1), ('重重', text.rindex('重重'))])

    def test_home_reloads_experience_on_engine_switch_and_disable(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PronunciationStore(Path(directory)/'rules.json')
            rule = self.rule('行了行了', '行了行了！', 'first.txt', '行了型了')
            rule['book'] = book_key(directory)
            origin = rule['origin']
            rule['occurrence'] = dict(source=origin['source'], raw_hash=origin['raw_hash'],
                                      prepared_hash=origin['raw_hash'], raw_offset=0, prepared_offset=0)
            store.save([rule])
            app = SimpleNamespace(pronunciation_store=store, root=Mock(), pronunciation_btn=Mock(),
                                  engine_var=Mock(get=Mock(return_value='Edge（需联网）')))
            home = PronunciationPreflight(app)
            entries = [dict(filename='new.txt', text='她说，行了行了。')]
            with patch('pronunciation_preflight.threading.Thread') as thread:
                home.start(directory, entries)
                thread.call_args.kwargs['target']()
                home.poll()
                signature = home.signature
                self.assertEqual([r['term'] for r in home.pending()], ['行了行了'])
                store.upsert(dict(rule, enabled=False))
                self.assertEqual(home.pending(), [])
                store.upsert(rule)
                app.engine_var.get.return_value = 'Qwen（本地）'
                home.start(directory, entries)
                thread.call_args.kwargs['target']()
                home.poll()
                self.assertNotEqual(home.signature, signature)
                self.assertEqual(home.pending(), [])
                self.assertFalse(home.error)

    def test_weak_context_requires_a_matching_correction_and_stops_when_disabled(self):
        rule = self.rule('一行', '他做这一行。', 'a.txt', '一航')
        history = review_history([rule], 'Edge', directory='old')
        groups = scan_book_groups('', texts=[('new.txt', '刚进入这一行。她写了一行字。')], history=history)
        rows = pending_auditions(groups, [rule], 'new', (), history)
        self.assertEqual([r['usage'] for r in rows], ['需看原句', '文字的行列'])
        self.assertEqual([r['usage'] for r in pending_auditions(groups, [], 'new', ())], ['文字的行列'])


if __name__ == '__main__':
    unittest.main()
