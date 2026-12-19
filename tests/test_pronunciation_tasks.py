import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from pronunciation_check import scan_text
from pronunciation_review import review_tasks
from pronunciation_review_store import ReviewStore
from pronunciation_scan_dialog import scan_book_groups
from pronunciation_store import PronunciationStore, apply_rules, resolve_rules
from pronunciation_dialog import PronunciationDialog


def groups(text, source='chapter.txt'):
    # 用于逐处覆盖测试，也包含人工主动选中的弱片段；不代表自动检查列表。
    result = {}
    for item in scan_text(text, source):
        if item['category'] == '词组建议' or item['category'] == '待判断' and len(item['term']) > 1:
            result.setdefault(item['term'], []).append(item)
    return list(result.values())


class PronunciationTaskTests(unittest.TestCase):
    def test_refining_existing_rule_replaces_its_old_broad_definition(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PronunciationStore(Path(directory) / 'rules.json')
            broad = dict(id='', term='一行', replacement='一航', reading='', voice='test',
                         book='', enabled=True, sample='', validation='手动保存')
            identity = store.upsert(broad)
            # 编辑已有规则是在收窄其范围，不能暗中保留旧的宽泛替换。
            fields = {key: SimpleNamespace(get=Mock(return_value=value)) for key, value in
                      dict(term='干一行', replacement='干一航', reading='', sample='').items()}
            editor = object.__new__(PronunciationDialog)
            editor.__dict__.update(busy=False, scope=SimpleNamespace(get=lambda: '所有书籍'),
                                     book_label='仅本书', directory=directory, fields=fields,
                                     voice=SimpleNamespace(get=lambda: 'test'), current_id=identity,
                                     enabled=SimpleNamespace(get=lambda: True), store=store,
                                     signature=Mock(), form_state=Mock(), refresh=Mock(), update_state=Mock(),
                                     status=SimpleNamespace(set=Mock()), current_items=[], schedule_sentence_preview=Mock())
            editor.draft_rule = lambda: dict(broad, term='干一行', replacement='干一航')
            self.assertTrue(editor.save())
            stored = store.load()
            self.assertEqual(len([rule for rule in stored if rule['term'] == '一行']), 0)
            self.assertEqual(len([rule for rule in stored if rule['term'] == '干一行']), 1)
            self.assertEqual(editor.current_id, identity)
            editor.current_id = None  # 再次新建相同词组应更新，不新增重复项。
            self.assertTrue(editor.save())
            self.assertEqual(len(store.load()), len(stored))

    def test_same_word_multiple_readings_is_one_group(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / 'chapter.txt').write_text('一行人来了。一行文字。他做这一行。', encoding='utf-8')
            items = scan_book_groups(directory)
            self.assertEqual(len(items), 1)
            self.assertEqual(len(items[0]), 2)
            row = review_tasks(items, [], directory)[0]
            self.assertEqual((len(row['pending']), row['clear']), (0, 2))

    def test_confirming_one_occurrence_does_not_confirm_the_same_word_elsewhere(self):
        items = groups('他要强留。她不强留。')[0]
        row = review_tasks([items], [], '', {items[0]['review_id']})[0]
        self.assertEqual(row['handled'], [items[0]])
        self.assertEqual(row['pending'], [items[1]])

    def test_narrow_phrase_rule_only_handles_matching_occurrence(self):
        text = '他们一行人走来。干一行就爱它。另有一行文字。他做这一行。'
        rule = dict(id='narrow', term='干一行', replacement='干一航', book='', enabled=True)
        row = review_tasks(groups(text), [rule], '')[0]
        self.assertEqual(len(row['handled']), 1)
        self.assertIn('干一行', row['handled'][0]['context'])
        self.assertEqual(len(row['pending']), 1)
        self.assertEqual(row['clear'], 2)
        self.assertEqual(apply_rules(text, resolve_rules([rule], '')), text.replace('干一行', '干一航'))

    def test_fifty_occurrences_are_independent_tasks(self):
        text = '他们是这一行的。' * 49 + '干一行就爱它。'
        items = groups(text)[0]
        self.assertEqual(len(items), 50)
        confirmed = {item['review_id'] for item in items[:-1]}
        row = review_tasks([items], [], '', confirmed)[0]
        self.assertEqual((len(row['pending']), len(row['handled'])), (1, 49))
        rule = dict(id='narrow', term='干一行', replacement='干一航', book='', enabled=True)
        row = review_tasks([items], [rule], '', confirmed)[0]
        self.assertEqual((len(row['pending']), len(row['handled'])), (0, 50))

    def test_idiom_keeps_both_targets_in_one_group_without_over_completing(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / 'chapter.txt').write_text('一行人来了。干一行爱一行。', encoding='utf-8')
            items = scan_book_groups(directory)
            self.assertEqual(len(items), 1)
            self.assertEqual(len(items[0]), 3)
            rule = dict(term='干一行', replacement='干一航', book='', enabled=True)
            row = review_tasks(items, [rule], directory)[0]
            self.assertEqual((len(row['pending']), len(row['handled']), row['clear']), (1, 1, 1))
            self.assertEqual(row['pending'][0]['context_offset'], 4)

    def test_disabled_long_rule_does_not_complete_tasks(self):
        rules = [dict(term='屏住', replacement='丙住', book='', enabled=True),
                 dict(term='屏住呼吸', replacement='丙住呼吸', book='', enabled=False)]
        row = review_tasks(groups('屏住呼吸。屏住气息。'), rules, '')[0]
        self.assertEqual((len(row['pending']), len(row['handled'])), (1, 1))

    def test_confirmation_persists_is_scoped_and_can_be_undone(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'review.json'
            store = ReviewStore(path)
            identity = groups('强留。')[0][0]['review_id']
            store.set_confirmed('/tmp/book-one', [identity])
            self.assertEqual(ReviewStore(path).confirmed('/tmp/book-one'), {identity})
            self.assertEqual(store.confirmed('/tmp/book-two'), set())
            self.assertNotIn('强留', path.read_text())
            store.set_confirmed('/tmp/book-one', [identity], False)
            self.assertEqual(store.confirmed('/tmp/book-one'), set())

    def test_changed_chapter_does_not_inherit_previous_confirmation(self):
        original = groups('强留。')[0][0]['review_id']
        self.assertEqual(original, groups('强留。')[0][0]['review_id'])
        self.assertNotEqual(original, groups('他强留。')[0][0]['review_id'])
        self.assertNotEqual(original, groups('强留。', 'other.txt')[0][0]['review_id'])

    def test_corrupt_review_file_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'review.json'
            for invalid in ('broken', json.dumps({'version': 1, 'books': {'one': [True]}})):
                path.write_text(invalid)
                with self.assertRaises(ValueError):
                    ReviewStore(path).set_confirmed('/tmp/book-one', ['id'])
                self.assertEqual(path.read_text(), invalid)
