import unittest
from pronunciation_dialog import PronunciationDialog


class Value:
    def __init__(self, value):
        self.value = value
    def get(self):
        return self.value


class PronunciationEditStateTests(unittest.TestCase):
    def editor(self, checking):
        editor = object.__new__(PronunciationDialog)
        editor.fields = {key: Value(value) for key, value in
                         {'term':'屏住', 'replacement':'丙住', 'reading':'', 'sample':'她屏住呼吸。'}.items()}
        editor.current_items = [{'term':'屏住'}] if checking else []
        editor.scope = Value('当前书')
        editor.voice = Value('云健(男)')
        editor.enabled = Value(True)
        editor._baseline = editor.form_state()
        return editor

    def test_browsing_occurrences_does_not_dirty_saved_rule(self):
        editor = self.editor(True)
        editor.fields['sample'].value = '另一个人屏住了呼吸。'
        self.assertFalse(editor.dirty())

    def test_browsing_does_not_erase_unsaved_replacement(self):
        editor = self.editor(True)
        editor.fields['replacement'].value = '秉住'
        editor.fields['sample'].value = '他屏住气息。'
        self.assertTrue(editor.dirty())
        self.assertEqual(editor.fields['replacement'].get(), '秉住')

    def test_manual_example_edit_is_still_a_real_edit(self):
        editor = self.editor(False)
        editor.fields['sample'].value = '他屏住气息。'
        self.assertTrue(editor.dirty())

    def test_audition_voice_change_does_not_require_resaving_rule(self):
        editor = self.editor(True)
        editor.voice.value = '晓晓(女)'
        self.assertFalse(editor.dirty())
