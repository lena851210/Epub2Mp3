import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from audio_processor import prepare_reading_text
from pronunciation_check import literal_findings, scan_text
from pronunciation_choices import original_choice_rule
from pronunciation_context import make_occurrence
from pronunciation_dialog import PronunciationDialog
from pronunciation_store import PronunciationStore, book_key, resolve_rules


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

    def crossing_editor(self, folder, old_original=True):
        editor = self.editor(folder)
        text = '他站着装死。她站着装死。旁人着装整齐。'
        Path(folder, '001.txt').write_text(text)
        items = literal_findings(text, '着装', '001.txt')
        for i in (0, 2):
            old = original_choice_rule(folder, items[i], [])
            if not old_original:
                old.update(use_original=False, replacement='卓装')
            editor.store.upsert(old)
        editor.rules = editor.store.load()
        editor._source_panel = Mock()
        editor.version = Value('original')
        editor.confirmed, editor.update_store = [], None
        editor.refresh.side_effect = lambda: setattr(editor, 'rules', editor.store.load())
        editor.current_items = items
        editor.set_finding_rule(items[0])
        editor.fields['sample'].set(items[0]['context'])
        editor._baseline = editor.form_state()
        editor.sample_text = Mock()
        editor.sample_text.get.side_effect = lambda start, end: '站着' if start == 'sel.first' else '他'
        editor.update_occurrence_controls = Mock()
        self.assertTrue(editor.use_selected_phrase())
        return editor, text

    def test_crossing_local_original_is_replaced_only_after_confirmation(self):
        for scope in ('仅此处', '本书相同词组', '所有书籍'):
            with self.subTest(scope=scope), tempfile.TemporaryDirectory() as folder:
                ed, text = self.crossing_editor(folder)
                ed.fields['replacement'].set('站这')
                ed.scope.set(scope)
                before = ed.store.load()
                self.assertEqual(ed.compose_sentence()[1], '他站这装死。')
                self.assertEqual(ed.store.load(), before)
                with patch('pronunciation_dialog.ask_replace_reading', return_value=True) as ask:
                    self.assertTrue(ed.confirm_choice(), ed.status.get())
                    ask.assert_called_once()
                    self.assertIn('着装', ask.call_args.args[1])
                saved = PronunciationStore(ed.store.path).load()
                self.assertIn(before[1], saved)
                self.assertNotIn(before[0], saved)
                self.assertEqual(ed.compose_sentence()[1], '他站这装死。')
                spoken = prepare_reading_text(text, '', True, resolve_rules(saved, '', folder), source='001.txt')
                self.assertEqual(spoken, text.replace('站着', '站这', 1 if scope == ed.here_label else 2))
                self.assertEqual(Path(folder, '001.txt').read_text(), text)

    def test_cancel_crossing_restores_previous_selection_and_reading(self):
        with tempfile.TemporaryDirectory() as folder:
            ed, _ = self.crossing_editor(folder)
            before = ed.store.path.read_bytes()
            ed.fields['replacement'].set('站这')
            with patch('pronunciation_dialog.ask_replace_reading', return_value=False):
                self.assertFalse(ed.confirm_choice())
            self.assertEqual(ed.store.path.read_bytes(), before)
            self.assertEqual(ed.fields['term'].get(), '着装')
            self.assertEqual(ed.target_offset(), 2)
            self.assertEqual(ed.version.get(), 'original')
            self.assertFalse(ed.dirty())
            self.assertTrue(ed.discard_or_save())

    def test_crossing_local_correction_can_be_reselected_as_original(self):
        with tempfile.TemporaryDirectory() as folder:
            ed, text = self.crossing_editor(folder, old_original=False)
            ed.version.set('original')
            with patch('pronunciation_dialog.ask_replace_reading', return_value=True) as ask:
                self.assertTrue(ed.confirm_choice(), ed.status.get())
                ask.assert_called_once()
            spoken = prepare_reading_text(text, '', True, resolve_rules(ed.store.load(), '', folder), source='001.txt')
            self.assertEqual(spoken, '他站着装死。她站着装死。旁人卓装整齐。')

    def test_reselection_keeps_crossing_shared_rule_elsewhere(self):
        with tempfile.TemporaryDirectory() as folder:
            ed, text = self.crossing_editor(folder, old_original=False)
            shared = dict(ed.rules[0], book='')
            shared.pop('occurrence')
            ed.store.save([shared])
            ed.rules = ed.store.load()
            ed.version.set('original')
            with patch('pronunciation_dialog.ask_replace_reading') as ask:
                self.assertTrue(ed.confirm_choice(), ed.status.get())
                ask.assert_not_called()
            self.assertIn(shared, ed.store.load())
            spoken = prepare_reading_text(text, '', True, resolve_rules(ed.store.load(), '', folder), source='001.txt')
            self.assertEqual(spoken, '他站着装死。她站卓装死。旁人卓装整齐。')

    def test_blocked_shared_change_does_not_save_or_remove_existing_records(self):
        with tempfile.TemporaryDirectory() as folder:
            ed = self.editor(folder)
            ed._source_panel = Mock()
            ed.version, ed.confirmed = Value('corrected'), []
            phrase = literal_findings(self.text, '要强留', '001.txt')[0]
            longer = original_choice_rule(folder, phrase, [])
            longer.pop('occurrence')
            ed.store.upsert(longer)
            ed.rules = ed.store.load()
            ed.refresh.side_effect = lambda: setattr(ed, 'rules', ed.store.load())
            ed.fields['replacement'].set('抢留')
            self.assertTrue(ed.confirm_choice(), ed.status.get())
            before = ed.store.path.read_bytes()
            ed.scope.set(ed.book_label)
            self.assertFalse(ed.confirm_choice())
            self.assertIn('要强留', ed.status.get())
            self.assertIn('仅此处', ed.status.get())
            self.assertEqual(ed.store.path.read_bytes(), before)
            self.assertTrue(ed.dirty())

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

    def test_reopening_a_result_restores_the_saved_shared_scope(self):
        for all_books in (True, False):
            with self.subTest(all_books=all_books), tempfile.TemporaryDirectory() as folder:
                editor = self.editor(folder)
                editor.refresh.side_effect = lambda: setattr(editor, 'rules', editor.store.load())
                editor.clear_library_selection = Mock()
                items = editor.current_items + literal_findings(self.text, '也', '001.txt')
                scope = '所有书籍' if all_books else editor.book_label
                editor.scope.set(scope)
                editor.fields['replacement'].set('抢留')
                self.assertTrue(editor.save(preserve_location=True))
                saved = editor.store.load()
                panel = Mock()
                self.assertTrue(editor.load_manual_locations(items, 2, panel=panel))
                self.assertEqual(editor.scope.get(), editor.here_label)
                self.assertTrue(editor.load_manual_locations(items, 0, panel=panel))
                self.assertEqual(editor.scope.get(), scope)
                self.assertEqual(editor.current_id, saved[0]['id'])
                self.assertFalse(editor.dirty())
                self.assertEqual(editor.store.load(), saved)
                other_book = Path(folder, 'other-book')
                rules = resolve_rules(saved, '', other_book)
                spoken = prepare_reading_text(self.text, 'voice', True, rules, source='001.txt')
                self.assertEqual(spoken, self.text.replace('强留', '抢留') if all_books else self.text)

    def test_audition_checks_selected_word_even_when_another_correction_would_play(self):
        with tempfile.TemporaryDirectory() as folder:
            ed = self.editor(folder)
            ed._source_panel = Mock()
            ed.scope.set(ed.book_label)
            ed.fields['replacement'].set('蔷留')
            long = dict(ed.draft_rule(), term='要强留', replacement='要抢留', id='long')
            ed.store.upsert(long)
            ed.rules = ed.store.load()
            before = ed.store.path.read_bytes()
            with self.assertRaisesRegex(ValueError, '要强留'):
                ed.preview_rules(verify_target=True)
            ed.scope.set(ed.here_label)
            ed.preview_rules(verify_target=True)
            self.assertEqual(ed.compose_sentence()[1], '她要蔷留。')
            self.assertEqual(ed.store.path.read_bytes(), before)

    def test_switch_to_split_keeps_saved_custom_but_never_persists_a_draft(self):
        with tempfile.TemporaryDirectory() as folder:
            ed = self.editor(folder)
            ed._source_panel = Mock()
            ed.version = Value('corrected')
            ed.refresh.side_effect = lambda: setattr(ed, 'rules', ed.store.load())
            ed.fields['replacement'].set('蔷留')
            self.assertTrue(ed.save(preserve_location=True))
            ed._custom_draft = '临时输入'
            ed._split_choice = '强\u2060留'
            ed.fields['replacement'].set(ed._split_choice)
            self.assertTrue(ed.save(preserve_location=True), ed.status.get())
            saved, = ed.store.load()
            self.assertTrue(saved['edge_split'])
            self.assertEqual(saved['alternative'], '蔷留')
            self.assertNotIn('临时输入', ed.store.path.read_text())

    def test_promoting_local_over_book_and_global_is_one_confirmed_change(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            editor._source_panel = Mock()
            editor.refresh.side_effect = lambda: setattr(editor, 'rules', editor.store.load())
            for scope, text in [('所有书籍', '抢留'), (editor.book_label, '墙留'), (editor.here_label, '蔷留')]:
                editor.scope.set(scope)
                editor.fields['replacement'].set(text)
                self.assertTrue(editor.save(preserve_location=True))
            before = editor.store.load()
            self.assertEqual(len(before), 3)
            editor.scope.set('所有书籍')
            self.assertEqual(editor.compose_sentence()[1], '她要蔷留。')
            with patch('pronunciation_dialog.ask_replace_reading', return_value=False) as ask:
                self.assertFalse(editor.save(preserve_location=True))
                self.assertIn('墙留', ask.call_args.args[1])
                self.assertIn('抢留', ask.call_args.args[1])
            self.assertFalse(editor.dirty())
            self.assertEqual(editor.scope.get(), editor.here_label)
            self.assertEqual(editor.store.load(), before)
            editor.scope.set('所有书籍')
            with patch('pronunciation_dialog.ask_replace_reading', return_value=True) as ask:
                self.assertTrue(editor.save(preserve_location=True))
                ask.assert_called_once()
            self.assertEqual(len(editor.store.load()), 1)
            for book in (folder, Path(folder, 'other')):
                rules = resolve_rules(editor.store.load(), '', book)
                self.assertEqual(prepare_reading_text(self.text, 'voice', True, rules, source='001.txt'),
                                 self.text.replace('强留', '蔷留'))

    def test_local_or_book_override_preserves_the_global_rule(self):
        for local in (True, False):
            with self.subTest(local=local), tempfile.TemporaryDirectory() as folder:
                editor = self.editor(folder)
                editor.refresh.side_effect = lambda: setattr(editor, 'rules', editor.store.load())
                editor.clear_library_selection = Mock()
                editor.scope.set('所有书籍')
                editor.fields['replacement'].set('抢留')
                self.assertTrue(editor.save(preserve_location=True))
                global_rule = editor.store.load()[0]
                self.assertTrue(editor.load_manual_locations(editor.current_items, 0, panel=Mock()))
                editor.scope.set(editor.here_label if local else editor.book_label)
                editor.fields['replacement'].set('蔷留')
                self.assertTrue(editor.save(preserve_location=True))
                saved = editor.store.load()
                self.assertIn(global_rule, saved)
                self.assertEqual(len(saved), 2)
                self.assertEqual(saved[1]['book'], book_key(folder))
                rules = resolve_rules(saved, '', folder)
                spoken = prepare_reading_text(self.text, 'voice', True, rules, source='001.txt')
                self.assertEqual(spoken, '她要蔷留。他也抢留。' if local else '她要蔷留。他也蔷留。')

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
