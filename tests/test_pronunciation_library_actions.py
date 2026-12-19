import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from pronunciation_context import make_occurrence
from pronunciation_dialog import PronunciationDialog, correction_input_error
from pronunciation_locations import find_rule_locations
from pronunciation_store import PronunciationStore, apply_rules, book_key, resolve_rules


class Value:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


def rule(**changes):
    item = dict(id='one', term='禅让', replacement='善让', reading='', voice='voice', book='',
                enabled=True, sample='他禅让帝位。', validation='手动保存')
    item.update(changes)
    return item


class LibraryActionTests(unittest.TestCase):
    def editor(self, folder):
        editor = object.__new__(PronunciationDialog)
        editor.store = PronunciationStore(Path(folder, 'rules.json'))
        editor.store.save([rule()])
        editor.rules = editor.store.load()
        editor.directory = folder
        editor.fields = {key: Value(value) for key, value in dict(term='禅让', replacement='善让',
                                                                reading='', sample='他禅让帝位。').items()}
        editor.current_id = editor._library_rule_id = 'one'
        editor.current_items = []
        editor.scope, editor.voice, editor.enabled = Value('所有书籍'), Value('voice'), Value(True)
        editor.here_label = '仅此处'
        editor._baseline = editor.form_state()
        editor.busy = editor._loading = False
        editor._deleted_rules = []
        editor.tree = Mock()
        editor.tree.selection.return_value = ('one',)
        editor.status = Value('')
        editor.window = Mock()
        for name in ('refresh', 'update_state', 'schedule_sentence_preview', 'reset_form', 'load_rule'):
            setattr(editor, name, Mock())
        return editor

    def test_delete_is_persistent_and_keeps_other_rules(self):
        with tempfile.TemporaryDirectory() as folder:
            store = PronunciationStore(Path(folder, 'rules.json'))
            store.save([rule(), rule(id='two', term='屏住', replacement='丙住')])
            removed = store.delete('one')
            self.assertEqual(removed['term'], '禅让')
            self.assertEqual([item['id'] for item in PronunciationStore(store.path).load()], ['two'])
            self.assertEqual(apply_rules('禅让帝位，屏住呼吸。', resolve_rules(store.load(), '')), '禅让帝位，丙住呼吸。')

    def test_deleting_last_builtin_does_not_recreate_it_on_reopen(self):
        with tempfile.TemporaryDirectory() as folder:
            store = PronunciationStore(Path(folder, 'rules.json'))
            store.delete('hold-breath')
            self.assertEqual(PronunciationStore(store.path).load(), [])

    def test_restore_preserves_disabled_state_and_exact_position(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, '001.txt').write_text('他禅让帝位。')
            position = make_occurrence(folder, '001.txt', 1, '禅让')
            local = rule(book=book_key(folder), enabled=False, occurrence=position)
            store = PronunciationStore(Path(folder, 'rules.json'))
            store.save([local])
            removed = store.delete('one')
            store.restore(removed)
            self.assertEqual(store.load(), [dict(local, engine='Edge')])

    def test_restore_does_not_overwrite_a_newer_rule(self):
        with tempfile.TemporaryDirectory() as folder:
            store = PronunciationStore(Path(folder, 'rules.json'))
            store.save([rule()])
            removed = store.delete('one')
            store.upsert(rule(id='new', replacement='扇让'))
            before = store.path.read_bytes()
            with self.assertRaises(ValueError):
                store.restore(removed)
            self.assertEqual(store.path.read_bytes(), before)

    def test_delete_does_not_overwrite_corrupt_dictionary(self):
        with tempfile.TemporaryDirectory() as folder:
            store = PronunciationStore(Path(folder, 'rules.json'))
            store.path.write_text('broken')
            with self.assertRaises(ValueError):
                store.delete('one')
            self.assertEqual(store.path.read_text(), 'broken')

    def test_disabled_positions_remain_viewable_but_are_not_generation_targets(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, '001.txt').write_text('他禅让帝位。她也禅让。')
            entries = [rule(enabled=False)]
            self.assertEqual(len(find_rule_locations(folder, entries, 'one', include_disabled=True)), 2)
            self.assertEqual(find_rule_locations(folder, entries, 'one'), [])
            self.assertEqual(apply_rules('他禅让帝位。', resolve_rules(entries, '', folder)), '他禅让帝位。')

    def test_disable_saves_immediately_despite_invalid_unsaved_fields(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            editor.fields['term'].set('禅')
            editor.fields['replacement'].set('禅')
            editor.toggle_rule('one')
            saved = PronunciationStore(editor.store.path).load()[0]
            self.assertFalse(saved['enabled'])
            self.assertEqual((saved['term'], saved['replacement']), ('禅让', '善让'))
            self.assertTrue(editor.dirty())
            self.assertIn('已自动保存', editor.status.get())
            self.assertIn('右侧修改尚未保存', editor.status.get())

    def test_disabled_valid_rule_can_be_saved_without_becoming_enabled(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            editor.toggle_rule('one')
            editor.fields['replacement'].set('扇让')
            self.assertTrue(editor.save())
            saved = editor.store.load()[0]
            self.assertFalse(saved['enabled'])
            self.assertEqual(saved['replacement'], '扇让')
            self.assertFalse(editor.dirty())

    def test_toggle_updates_enabled_baseline_without_corrupting_version_state(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            editor.version = Value('corrected')
            editor._baseline = editor.form_state()
            editor.toggle_rule('one')
            self.assertFalse(editor.dirty())
            self.assertFalse(editor.store.load()[0]['enabled'])
            editor.fields['replacement'].set('扇让')
            self.assertTrue(editor.dirty())

    def test_disabled_local_rule_can_edit_reading_without_reloading_its_source(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            path = Path(folder, '001.txt')
            path.write_text('他禅让帝位。')
            position = make_occurrence(folder, path.name, 1, '禅让')
            local = rule(book=book_key(folder), enabled=False, occurrence=position)
            editor.store.save([local])
            editor.rules = editor.store.load()
            editor.scope.set(editor.here_label)
            editor.enabled.set(False)
            editor.fields['replacement'].set('扇让')
            path.unlink()
            self.assertTrue(editor.save())
            saved = editor.store.load()[0]
            self.assertFalse(saved['enabled'])
            self.assertEqual(saved['occurrence'], position)
            self.assertEqual(saved['replacement'], '扇让')

    def test_primary_save_of_disabled_rule_does_not_require_its_old_source(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            path = Path(folder, '001.txt')
            path.write_text('他禅让帝位。')
            position = make_occurrence(folder, path.name, 1, '禅让')
            editor.store.save([rule(book=book_key(folder), enabled=False, occurrence=position)])
            editor.rules = editor.store.load()
            editor.scope.set(editor.here_label)
            editor.enabled.set(False)
            editor.version = Value('corrected')
            editor.fields['replacement'].set('扇让')
            path.unlink()
            self.assertTrue(editor.confirm_choice())
            saved = editor.store.load()[0]
            self.assertFalse(saved['enabled'])
            self.assertEqual(saved['occurrence'], position)
            self.assertEqual(saved['replacement'], '扇让')

    def test_delete_invalid_current_draft_does_not_require_saving_it(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            editor.fields['term'].set('禅')
            editor.fields['replacement'].set('禅')
            with patch('pronunciation_dialog.ask_delete_rule', return_value=True) as confirm:
                editor.delete_rule()
            confirm.assert_called_once_with(editor.window, '禅让', discard_edits=True,
                                            replacement='善让', scope='所有书籍的相同搭配')
            self.assertEqual(editor.store.load(), [])
            editor.reset_form.assert_called_once()
            self.assertEqual(editor._deleted_rules[0]['id'], 'one')
            editor.undo_delete()
            self.assertEqual(editor.store.load()[0]['term'], '禅让')

    def test_cancel_delete_preserves_saved_rule_and_unsaved_draft(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            editor.fields['replacement'].set('扇让')
            with patch('pronunciation_dialog.ask_delete_rule', return_value=False):
                editor.delete_rule()
            self.assertEqual(editor.store.load()[0]['replacement'], '善让')
            self.assertEqual(editor.fields['replacement'].get(), '扇让')
            self.assertTrue(editor.dirty())
            editor.reset_form.assert_not_called()

    def test_discard_loads_persisted_disabled_rule_instead_of_reenabling_it(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            editor.toggle_rule('one')
            editor.fields['replacement'].set('禅让')
            editor.discard_edits()
            loaded, prefer = editor.load_rule.call_args.args
            self.assertFalse(loaded['enabled'])
            self.assertEqual(loaded['replacement'], '善让')
            self.assertIsNone(prefer)

    def test_identical_text_is_explained_before_attempting_position_validation(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            editor.fields['replacement'].set('禅让')
            editor.draft_rule = Mock(side_effect=AssertionError('must not locate an invalid correction'))
            self.assertFalse(editor.save())
            self.assertIn('两栏文字相同', editor.status.get())
            editor.draft_rule.assert_not_called()
            with patch('pronunciation_dialog.ask_unsaved_changes', return_value=None) as confirm:
                self.assertFalse(editor.discard_or_save())
            self.assertFalse(confirm.call_args.kwargs['can_save'])
            self.assertEqual(confirm.call_args.kwargs['reason'], correction_input_error('禅让', '禅让'))
