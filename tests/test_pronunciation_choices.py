import json
import tempfile
import unittest
from pathlib import Path

from audio_processor import prepare_reading_text
from pronunciation_choices import location_states, original_choice_rule, original_batch, undo_original_batch
from pronunciation_check import literal_findings
from pronunciation_context import make_occurrence, sentence_preview
from pronunciation_locations import find_rule_locations
from pronunciation_store import PronunciationStore, book_key, resolve_rules


def correction(**changes):
    rule = dict(id='global', term='屏住', replacement='丙住', book='', enabled=True,
                reading='', voice='test', sample='', validation='测试')
    rule.update(changes)
    return rule


class VersionChoiceTests(unittest.TestCase):
    def fixture(self, folder):
        book = Path(folder)/'book'; book.mkdir()
        text = '她屏住呼吸。他屏住气息。'
        (book/'001.txt').write_text(text)
        store = PronunciationStore(Path(folder)/'rules.json'); store.save([])
        return book, text, store, literal_findings(text, '屏住', '001.txt')

    def reading(self, book, text, store):
        return prepare_reading_text(text, '', True, resolve_rules(store.load(), '', book), source='001.txt')

    def test_default_original_is_unreviewed_and_confirmation_has_no_text_change(self):
        with tempfile.TemporaryDirectory() as folder:
            book, text, store, items = self.fixture(folder)
            self.assertEqual(set(location_states(items, [], book).values()), {'未核对'})
            store.upsert(original_choice_rule(book, items[0], []))
            states = location_states(items, store.load(), book)
            self.assertEqual([states[item['review_id']] for item in items], ['保留原文', '未核对'])
            self.assertEqual(self.reading(book, text, store), text)

    def test_explicit_original_survives_a_later_shared_rule_and_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            book, text, store, items = self.fixture(folder)
            store.upsert(original_choice_rule(book, items[0], []))
            store.upsert(correction())
            store = PronunciationStore(store.path)
            self.assertEqual(self.reading(book, text, store), '她屏住呼吸。他丙住气息。')
            states = location_states(items, store.load(), book)
            self.assertEqual([states[item['review_id']] for item in items], ['保留原文', '已设纠音'])

    def test_reconfirming_shared_original_keeps_the_saved_alternative(self):
        with tempfile.TemporaryDirectory() as folder:
            book, text, store, items = self.fixture(folder)
            store.upsert(correction())
            shared = original_choice_rule(book, items[0], store.load())
            shared.pop('occurrence')
            store.upsert(shared)
            for item in items:
                original = original_choice_rule(book, item, store.load())
                self.assertEqual(original['alternative'], '丙住')
            self.assertEqual(self.reading(book, text, store), text)

    def test_other_positions_do_not_supply_alternatives_to_local_original(self):
        with tempfile.TemporaryDirectory() as folder:
            book, text, store, items = self.fixture(folder)
            store.upsert(original_choice_rule(book, items[0], []))
            store.upsert(correction(use_original=True, replacement='屏住', alternative='丙住'))
            first, second = [original_choice_rule(book, item, store.load()) for item in items]
            self.assertEqual(first['alternative'], '')
            self.assertEqual(second['alternative'], '丙住')
            self.assertEqual(self.reading(book, text, store), text)

    def test_restoring_one_occurrence_keeps_shared_rule_and_other_occurrence(self):
        with tempfile.TemporaryDirectory() as folder:
            book, text, store, items = self.fixture(folder)
            store.upsert(correction())
            draft = original_choice_rule(book, items[0], store.load())
            identity = store.upsert(draft)
            self.assertEqual(draft['alternative'], '丙住')
            self.assertTrue(next(r for r in store.load() if r['id'] == 'global')['enabled'])
            self.assertEqual(self.reading(book, text, store), '她屏住呼吸。他丙住气息。')
            rules = store.load()
            normalized, output, effects = sentence_preview(items[0]['context'], resolve_rules(rules, '', book), book, items[0])
            self.assertEqual(output, items[0]['context'])
            self.assertFalse(effects)
            # 停用原文保护恢复共享纠音；查看位置仍然可用。
            for rule in rules:
                if rule['id'] == identity:
                    rule['enabled'] = False
            store.save(rules)
            self.assertEqual(self.reading(book, text, store), '她丙住呼吸。他丙住气息。')
            self.assertEqual(len(find_rule_locations(book, store.load(), identity, include_disabled=True)), 1)

    def test_local_correction_can_roundtrip_to_original_and_back_without_duplicates(self):
        with tempfile.TemporaryDirectory() as folder:
            book, text, store, items = self.fixture(folder)
            local = correction(id='', book=book_key(book), occurrence=make_occurrence(book, '001.txt', items[0]['offset'], '屏住'))
            identity = store.upsert(local)
            original = original_choice_rule(book, items[0], store.load())
            self.assertEqual(original['id'], identity)
            store.upsert(original)
            self.assertEqual(len(store.load()), 1)
            self.assertEqual(self.reading(book, text, store), text)
            store.upsert(dict(local, id=identity))
            self.assertEqual(len(store.load()), 1)
            self.assertEqual(self.reading(book, text, store), '她丙住呼吸。他屏住气息。')

    def test_v3_is_backed_up_exactly_before_first_original_choice(self):
        with tempfile.TemporaryDirectory() as folder:
            book, _, store, items = self.fixture(folder)
            store.path.write_text(json.dumps(dict(version=3, rules=[correction()])))
            before = store.path.read_bytes()
            self.assertEqual(json.loads(before)['version'], 3)
            store.upsert(original_choice_rule(book, items[0], store.load()))
            self.assertEqual(json.loads(store.path.read_bytes())['version'], 6)
            self.assertEqual(store.path.with_name('rules.json.v3.bak').read_bytes(), before)
            self.assertEqual(len(store.load()), 2)

    def test_changed_source_cannot_rebind_old_choice(self):
        with tempfile.TemporaryDirectory() as folder:
            book, text, store, items = self.fixture(folder)
            store.upsert(original_choice_rule(book, items[0], []))
            before = store.path.read_bytes()
            (book/'001.txt').write_text(text+'新增正文。')
            with self.assertRaises(ValueError):
                original_choice_rule(book, items[0], store.load())
            with self.assertRaises(ValueError):
                self.reading(book, text+'新增正文。', store)
            self.assertEqual(store.path.read_bytes(), before)

    def test_existing_different_backup_is_kept_and_current_v3_is_backed_up_separately(self):
        with tempfile.TemporaryDirectory() as folder:
            book, _, store, items = self.fixture(folder)
            store.path.write_text(json.dumps(dict(version=3, rules=[])))
            previous_backup = store.path.with_name('rules.json.v3.bak')
            previous_backup.write_bytes(b'older backup')
            before = store.path.read_bytes()
            store.upsert(original_choice_rule(book, items[0], store.load()))
            self.assertEqual(previous_backup.read_bytes(), b'older backup')
            self.assertTrue(any(path.read_bytes() == before for path in store.path.parent.glob('rules.json.v3.*.bak')))

    def test_partial_selection_cannot_cancel_adjacent_changes_in_a_phrase(self):
        with tempfile.TemporaryDirectory() as folder:
            book, _, store, items = self.fixture(folder)
            store.upsert(correction(term='屏住呼吸', replacement='丙住胡吸'))
            before = store.path.read_bytes()
            with self.assertRaisesRegex(ValueError, '完整词组'):
                original_choice_rule(book, items[0], store.load())
            self.assertEqual(store.path.read_bytes(), before)

    def test_batch_original_choices_are_atomic_to_prepare_and_undo_keeps_later_edits(self):
        with tempfile.TemporaryDirectory() as folder:
            book, text, store, items = self.fixture(folder)
            updated, changes = original_batch(book, items, [])
            store.save(updated)
            first = changes[0]['after']
            # 后续单独改变第一处，不应被“撤销旧批次”覆盖。
            store.upsert(correction(id=first['id'], book=first['book'], occurrence=first['occurrence']))
            store.upsert(correction())
            restored = undo_original_batch(store.load(), changes, {item['review_id'] for item in items})
            store.save(restored)
            self.assertEqual(self.reading(book, text, store), '她丙住呼吸。他丙住气息。')
            self.assertTrue(any(rule['id'] == first['id'] for rule in store.load()))
            self.assertFalse(any(rule.get('use_original') for rule in store.load()))

    def test_bad_position_in_batch_does_not_mutate_input_or_saved_dictionary(self):
        with tempfile.TemporaryDirectory() as folder:
            book, _, store, items = self.fixture(folder)
            before = store.path.read_bytes()
            invalid = dict(items[1], source_hash='0'*64)
            with self.assertRaises(ValueError):
                original_batch(book, [items[0], invalid], [])
            self.assertEqual(store.path.read_bytes(), before)
