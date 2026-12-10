import tempfile
import unittest
from pathlib import Path

from pronunciation_check import literal_findings, scan_text
from pronunciation_choices import original_choice_rule, location_states
from pronunciation_dialog import correction_library_rules, has_chapter_audio
from pronunciation_scan_dialog import matches_check_view
from pronunciation_store import PronunciationStore, book_key


class PronunciationWorkflowTests(unittest.TestCase):
    def test_original_choice_survives_restart_in_unified_correction_records(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, '001.txt').write_text('她屏住呼吸。', encoding='utf-8')
            item = literal_findings('她屏住呼吸。', '屏住', '001.txt')[0]
            store = PronunciationStore(Path(directory, 'rules.json'))
            store.save([])
            store.upsert(original_choice_rule(directory, item, []))
            restored = PronunciationStore(store.path).load()
            self.assertEqual(location_states([item], restored, directory)[item['review_id']], '保留原文')
            before = store.path.read_bytes()
            self.assertEqual(correction_library_rules(restored, directory), restored)
            self.assertEqual(store.path.read_bytes(), before)

    def test_library_keeps_disabled_corrections_and_current_book_scopes(self):
        with tempfile.TemporaryDirectory() as directory:
            global_rule = dict(id='global', term='屏住', replacement='丙住', book='', enabled=False)
            local_rule = dict(id='local', term='单名', replacement='善名', book=book_key(directory), enabled=True)
            foreign_rule = dict(local_rule, id='foreign', book=book_key(directory + '-other'))
            self.assertEqual(correction_library_rules([global_rule, local_rule, foreign_rule], directory), [global_rule, local_rule])

    def test_priority_checks_do_not_require_common_phrases_or_finished_corrections(self):
        items = scan_text('一行人走来。她屏住呼吸。他投降了。收藏这一行为令人快乐。', '001.txt')
        suggestions = [item for item in items if item['category'] == '词组建议']
        priority = [item['term'] for item in suggestions if matches_check_view(item, '未核对', '重点疑点')]
        self.assertEqual(priority, ['屏住'])
        self.assertTrue(any(item['term'] == '一行' for item in suggestions))
        self.assertTrue(all(matches_check_view(item, '未核对', '全部疑点') for item in suggestions))
        self.assertTrue(all(not matches_check_view(item, '已设纠音', '重点疑点') for item in suggestions))
        self.assertEqual(sum(item['term'] == '一行' for item in suggestions), 1)

    def test_first_generation_detects_audio_only_in_selected_output_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            self.assertFalse(has_chapter_audio(folder / 'not-created'))
            (folder / '001.txt').write_text('正文')
            (folder / 'nested').mkdir()
            (folder / 'nested' / 'old.mp3').write_bytes(b'old')
            self.assertFalse(has_chapter_audio(folder))
            (folder / '001.MP3').write_bytes(b'audio')
            self.assertTrue(has_chapter_audio(folder))


if __name__ == '__main__':
    unittest.main()
