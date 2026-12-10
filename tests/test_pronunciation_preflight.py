import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from pronunciation_preflight import PronunciationPreflight
from pronunciation_scan_dialog import scan_book_groups
from pronunciation_store import PronunciationStore


class PronunciationPreflightTests(unittest.TestCase):
    def fixture(self, directory):
        folder = Path(directory, 'book')
        folder.mkdir()
        text = '她经历了重重的考验。'
        (folder/'001.txt').write_text(text, encoding='utf-8')
        store = PronunciationStore(Path(directory, 'rules.json'))
        store.save([])
        app = SimpleNamespace(root=Mock(), txt_dir=Mock(get=Mock(return_value=str(folder))),
                              pronunciation_btn=Mock(), pronunciation_store=store,
                              open_pronunciation_manager=Mock())
        preflight = PronunciationPreflight(app)
        preflight.directory, preflight.signature = str(folder.resolve()), 'text-v1'
        preflight.groups = scan_book_groups(folder)
        return folder, app, preflight

    def test_review_choice_opens_editor_and_does_not_allow_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            _, app, preflight = self.fixture(directory)
            with patch('ui_dialogs.ask_pronunciation_preflight', return_value='review'):
                self.assertFalse(preflight.before_generation())
            app.open_pronunciation_manager.assert_called_once()

    def test_direct_generation_is_not_asked_again_for_same_text_in_session(self):
        with tempfile.TemporaryDirectory() as directory:
            _, _, preflight = self.fixture(directory)
            with patch('ui_dialogs.ask_pronunciation_preflight', return_value='generate') as ask:
                self.assertTrue(preflight.before_generation())
                self.assertTrue(preflight.before_generation())
                ask.assert_called_once()
                preflight.signature = 'text-v2'
                self.assertTrue(preflight.before_generation())
                self.assertEqual(ask.call_count, 2)

    def test_cancel_keeps_generation_stopped(self):
        with tempfile.TemporaryDirectory() as directory:
            _, app, preflight = self.fixture(directory)
            with patch('ui_dialogs.ask_pronunciation_preflight', return_value=None):
                self.assertFalse(preflight.before_generation())
            self.assertEqual(preflight.dismissed, '')
            app.open_pronunciation_manager.assert_not_called()

    def test_old_background_result_cannot_replace_new_book(self):
        with tempfile.TemporaryDirectory() as directory:
            folder, _, preflight = self.fixture(directory)
            other = Path(directory, 'other')
            other.mkdir()
            with patch('pronunciation_preflight.threading.Thread') as thread:
                preflight.start(folder, [dict(filename='old.txt', text='他呜咽着。')])
                old_worker = thread.call_args.kwargs['target']
                preflight.start(other, [dict(filename='new.txt', text='她模样清秀。')])
                new_worker = thread.call_args.kwargs['target']
                new_worker()
                old_worker()
                preflight.poll()
            self.assertEqual(preflight.directory, str(other.resolve()))
            self.assertFalse(preflight.running)
            self.assertTrue(preflight.groups)
            self.assertTrue(all(item['source'] == 'new.txt' for group in preflight.groups for item in group))

    def test_corrupt_dictionary_uses_existing_generation_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            _, app, preflight = self.fixture(directory)
            app.pronunciation_store.path.write_text('broken')
            with patch('ui_dialogs.ask_pronunciation_preflight') as ask:
                self.assertTrue(preflight.before_generation())
                ask.assert_not_called()


if __name__ == '__main__':
    unittest.main()
