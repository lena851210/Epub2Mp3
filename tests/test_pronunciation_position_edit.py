import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from audio_processor import prepare_reading_text
from pronunciation_check import scan_text
from pronunciation_context import make_occurrence
from pronunciation_dialog import PronunciationDialog
from pronunciation_store import PronunciationStore, resolve_rules


class Value:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class PositionEditTests(unittest.TestCase):
    text = '她要强留。他也强留。'

    def editor(self, folder):
        Path(folder, '001.txt').write_text(self.text, encoding='utf-8')
        editor = object.__new__(PronunciationDialog)
        editor.directory = folder
        editor.store = PronunciationStore(Path(folder, 'rules.json'))
        editor.store.save([])
        editor.rules = []
        editor.current_items = [item for item in scan_text(self.text, '001.txt') if item['term'] == '强留']
        editor.current_group = '强留'
        editor.occurrence_position = 0
        editor.current_id = editor._library_rule_id = editor._selected_target = None
        editor._loading = editor.busy = False
        editor._location_revision = editor._count_revision = 0
        editor.here_label, editor.book_label = '仅此处', '本书相同词组'
        editor.scope, editor.voice, editor.enabled = Value('仅此处'), Value('voice'), Value(True)
        editor.fields = {key: Value(value) for key, value in
                         dict(term='强留', replacement='', reading='', sample=editor.current_items[0]['context']).items()}
        editor._baseline = editor.form_state()
        editor.status, editor.match_text = Value(''), Value('')
        editor.check_panel = SimpleNamespace(correction_for=Mock(return_value=None), refresh_review=Mock())
        editor.window = Mock()
        editor.tree = Mock()
        editor.tree.selection.return_value = ()
        for name in ('render_occurrence', 'update_state', 'schedule_matches', 'schedule_sentence_preview',
                     'clear_check_selection', 'request_library_locations', 'refresh'):
            setattr(editor, name, Mock())
        return editor

    def test_local_draft_can_cancel_navigation_without_changing_its_target(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            editor.fields['replacement'].set('抢留')
            before = editor.draft_rule()['occurrence']
            with patch('pronunciation_dialog.ask_unsaved_changes', return_value=None):
                editor.move_occurrence(1)
            self.assertEqual(editor.occurrence_position, 0)
            self.assertEqual(editor.draft_rule()['occurrence'], before)
            self.assertTrue(editor.dirty())
            self.assertEqual(editor.store.load(), [])

    def test_save_before_navigation_saves_old_position_and_leaves_next_unmodified(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            editor.fields['replacement'].set('抢留')

            def refresh_locations():
                editor.rules = editor.store.load()
                editor.current_items = []  # 保存后，真实界面在后台重新查找位置。

            editor.refresh.side_effect = refresh_locations
            with patch('pronunciation_dialog.ask_unsaved_changes', return_value=True):
                editor.move_occurrence(1)
            rules = resolve_rules(editor.store.load(), '', folder)
            self.assertEqual(len(rules), 1)
            self.assertEqual(rules[0]['occurrence']['raw_offset'], self.text.index('强留'))
            self.assertEqual(prepare_reading_text(self.text, 'voice', True, rules, source='001.txt'), '她要抢留。他也强留。')
            self.assertEqual(editor.occurrence_position, 1)
            self.assertIsNone(editor.current_id)
            self.assertIsNone(editor._library_rule_id)
            self.assertEqual(editor.fields['replacement'].get(), '')
            self.assertFalse(editor.dirty())

    def test_discard_before_navigation_does_not_copy_the_draft(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            editor.fields['replacement'].set('抢留')
            with patch('pronunciation_dialog.ask_unsaved_changes', return_value=False):
                editor.move_occurrence(1)
            self.assertEqual(editor.fields['replacement'].get(), '')
            self.assertEqual(editor.occurrence_position, 1)
            self.assertEqual(editor.store.load(), [])
            self.assertFalse(editor.dirty())

    def test_phrase_draft_can_still_browse_without_prompt(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            editor.scope.set(editor.book_label)
            editor.fields['replacement'].set('抢留')
            with patch('pronunciation_dialog.ask_unsaved_changes') as prompt:
                editor.move_occurrence(1)
            prompt.assert_not_called()
            self.assertEqual(editor.fields['replacement'].get(), '抢留')
            self.assertTrue(editor.dirty())

    def test_filter_cannot_retarget_an_unsaved_local_draft(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            editor.fields['replacement'].set('抢留')
            second = editor.current_items[1]
            with patch('pronunciation_dialog.ask_unsaved_changes', return_value=None):
                self.assertFalse(editor.load_findings([second]))
            self.assertEqual(len(editor.current_items), 2)
            self.assertEqual(editor.occurrence_position, 0)

            with patch('pronunciation_dialog.ask_unsaved_changes', return_value=False):
                self.assertTrue(editor.load_findings([second]))
            self.assertEqual(editor.current_items, [second])
            self.assertEqual(editor.fields['replacement'].get(), '')

    def test_checking_a_different_position_does_not_load_a_local_rule_by_word_alone(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            local = editor.draft_rule()
            local.update(id='first', replacement='抢留')
            editor.rules = [local]
            editor.set_finding_rule(editor.current_items[1])
            self.assertIsNone(editor.current_id)
            self.assertEqual(editor.fields['replacement'].get(), '')
            # 检查结果明确指出此处有规则时仍正常带入。
            editor.check_panel.correction_for.return_value = local
            editor.set_finding_rule(editor.current_items[0])
            self.assertEqual(editor.current_id, 'first')

    def test_same_saved_position_without_optional_line_metadata_is_edited_in_place(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            position = make_occurrence(folder, '001.txt', self.text.index('强留'), '强留')
            position.pop('line')
            local = editor.draft_rule()
            local.update(id='first', replacement='抢留', occurrence=position)
            editor.store.upsert(local)
            editor.rules = editor.store.load()
            editor.sample_text = Mock()
            editor.sample_text.get.side_effect = lambda start, end: '强留' if start == 'sel.first' else '她要'
            editor.update_occurrence_controls = Mock()
            editor.use_selected_phrase()
            self.assertEqual(editor.current_id, 'first')
            editor.fields['replacement'].set('蔷留')
            self.assertTrue(editor.save())
            self.assertEqual(len(editor.store.load()), 1)
            self.assertEqual(editor.store.load()[0]['id'], 'first')

    def test_refresh_does_not_erase_or_relocate_a_dirty_library_draft(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            local = editor.draft_rule()
            local.update(id='first', replacement='抢留')
            editor.store.upsert(local)
            editor._library_rule_id = editor.current_id = 'first'
            editor.fields['term'].set('别的词')
            editor.fields['replacement'].set('别地词')
            editor.tree = Mock()
            editor.tree.get_children.return_value = []
            editor.tree.selection.return_value = ()
            editor.app = SimpleNamespace(checkbox_checked_image=None, checkbox_unchecked_image=None)
            editor.refresh_reading_results = Mock()
            items = editor.current_items
            PronunciationDialog.refresh(editor)
            editor.refresh_reading_results.assert_called_once()
            self.assertIs(editor.current_items, items)
            editor.request_library_locations.assert_not_called()
            self.assertEqual(editor.fields['replacement'].get(), '别地词')

    def test_local_scope_statistics_describe_one_position_without_counting_full_book(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            with patch('pronunciation_dialog.count_rule_matches') as count:
                editor.preview_matches()
            count.assert_not_called()
            self.assertIn('001.txt 第 1 行', editor.match_text.get())
            self.assertIn('这一处', editor.match_text.get())
