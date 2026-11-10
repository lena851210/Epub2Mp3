import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from pronunciation_dialog import PronunciationDialog


class CompactControlTests(unittest.TestCase):
    def test_second_click_stops_current_preview(self):
        for candidate in (False, True):
            editor = SimpleNamespace(busy=True, active_preview=candidate, stop_preview=Mock())
            PronunciationDialog.preview(editor, candidate)
            editor.stop_preview.assert_called_once()

    def test_other_preview_does_not_start_overlapping_request(self):
        editor = SimpleNamespace(busy=True, active_preview=False, stop_preview=Mock())
        PronunciationDialog.preview(editor, True)
        editor.stop_preview.assert_not_called()

    def test_only_checkbox_column_toggles_rule(self):
        tree = Mock()
        tree.identify_row.return_value = 'saved-rule'
        tree.identify_column.return_value = '#0'
        editor = SimpleNamespace(tree=tree, toggle_rule=Mock())
        event = SimpleNamespace(x=12, y=40)
        self.assertEqual(PronunciationDialog.library_click(editor, event), 'break')
        editor.toggle_rule.assert_called_once_with('saved-rule')
        editor.toggle_rule.reset_mock()
        tree.identify_column.return_value = '#1'
        self.assertIsNone(PronunciationDialog.library_click(editor, event))
        editor.toggle_rule.assert_not_called()
