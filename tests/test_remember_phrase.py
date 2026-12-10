import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import Mock

from pronunciation_context import make_occurrence
from pronunciation_dialog import PronunciationDialog
from pronunciation_store import PronunciationStore, book_key


class Value:
    def __init__(self, value): self.value = value
    def get(self): return self.value
    def set(self, value): self.value = value


class RememberPhraseTests(unittest.TestCase):
    def editor(self, folder, term='投降', offset=1):
        text = '他投降就好，她不降。'
        Path(folder, '001.txt').write_text(text)
        editor = object.__new__(PronunciationDialog)
        editor.directory, editor.here_label, editor.book_label = folder, '仅此处', '本书相同词组'
        editor.store = PronunciationStore(Path(folder, 'rules.json'))
        local = dict(id='local', term=term, replacement=term.replace('降', '祥'), reading='', voice='voice',
            sample=text, enabled=True, book=book_key(folder), validation='手动保存',
            occurrence=make_occurrence(folder, '001.txt', offset, term))
        editor.store.save([local]); editor.rules = [local]
        editor.fields = {key: Value(local[key]) for key in ('term', 'replacement', 'reading', 'sample')}
        editor.current_items = [dict(term=term, source='001.txt', line=1, offset=offset, context_offset=offset, context=text)]
        editor.occurrence_position = 0
        editor.current_id = editor._library_rule_id = 'local'
        editor._selected_target = None
        editor.scope, editor.voice, editor.enabled = Value('仅此处'), Value('voice'), Value(True)
        editor.busy = editor._loading = False
        editor._baseline = editor.form_state()
        editor.status = Value('')
        editor.sample_text = Mock()
        editor.sample_text.get.side_effect = tk.TclError('no selection')
        for name in ('update_occurrence_controls', 'update_state', 'schedule_sentence_preview', 'clear_check_selection', 'refresh'):
            setattr(editor, name, Mock())
        return editor

    def test_remembering_is_a_draft_and_only_promotes_the_local_rule_after_save(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            editor.remember_phrase()
            self.assertEqual(editor.scope.get(), editor.book_label)
            self.assertTrue(editor.dirty())
            self.assertIn('occurrence', editor.store.load()[0])
            self.assertTrue(editor.save())
            stored = editor.store.load()
            self.assertEqual(len(stored), 1)
            self.assertEqual(stored[0]['id'], 'local')
            self.assertNotIn('occurrence', stored[0])
            self.assertEqual(stored[0]['book'], book_key(folder))

    def test_single_character_must_be_expanded_to_a_collocation(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder, term='降', offset=2)
            editor.remember_phrase()
            self.assertEqual(editor.scope.get(), editor.here_label)
            self.assertIn('完整搭配', editor.status.get())
            editor.sample_text.get.side_effect = lambda start, end: '投降' if start == 'sel.first' else '他'
            editor.remember_phrase()
            self.assertEqual(editor.fields['term'].get(), '投降')
            self.assertEqual(editor.fields['replacement'].get(), '投祥')
            self.assertEqual(editor.scope.get(), editor.book_label)

    def test_existing_collocation_is_not_duplicated_or_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            existing = dict(editor.rules[0], id='existing')
            existing.pop('occurrence')
            editor.store.upsert(existing); editor.rules = editor.store.load()
            before = editor.store.path.read_bytes()
            editor.remember_phrase()
            self.assertFalse(editor.dirty())
            self.assertIn('不重复创建', editor.status.get())
            self.assertEqual(editor.store.path.read_bytes(), before)

    def test_unsaved_local_correction_is_not_promoted_implicitly(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder)
            editor.fields['replacement'].set('能翔')
            editor.remember_phrase()
            self.assertEqual(editor.scope.get(), editor.here_label)
            self.assertIn('请先保存', editor.status.get())

    def test_ambiguous_short_phrase_cannot_be_promoted(self):
        with tempfile.TemporaryDirectory() as folder:
            editor = self.editor(folder, term='不降', offset=7)
            before = editor.store.path.read_bytes()
            editor.remember_phrase()
            self.assertEqual(editor.scope.get(), editor.here_label)
            self.assertIn('不同读法', editor.status.get())
            self.assertEqual(editor.store.path.read_bytes(), before)
