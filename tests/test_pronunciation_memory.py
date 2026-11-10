import tempfile
import unittest
from pathlib import Path

from pronunciation_check import literal_findings
from pronunciation_lexicon import review_findings, audition_groups
from pronunciation_memory import PronunciationMemoryStore, original_memory_candidate, remembered_original, shared_phrase_error
from pronunciation_scan_dialog import scan_book_groups
from pronunciation_preflight import PronunciationPreflight
from pronunciation_store import PronunciationStore
from types import SimpleNamespace
from unittest.mock import Mock


class OriginalMemoryTests(unittest.TestCase):
    def test_stable_phrase_survives_restart_and_reduces_other_book_suggestions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = review_findings('老佛爷走来了。', '001.txt')[0]
            second = review_findings('第二天，老佛爷离开了。', 'other.txt')[0]
            store = PronunciationMemoryStore(root/'memory.json')
            store.remember(original_memory_candidate(first, '云健(男)'))
            records = PronunciationMemoryStore(store.path).load()
            self.assertTrue(remembered_original(second, records, 'zh-CN-YunjianNeural'))
            self.assertFalse(remembered_original(second, records, '晓晓(女)'))
            row = audition_groups([[second]], {}, memories=records, voice='云健(男)')[0]
            self.assertTrue(row['remembered'])
            self.assertFalse(row['done'])  # 从未听过的位置不冒充逐句核对。

    def test_ambiguous_terms_never_become_global_original_memory(self):
        for term in ('一行', '重重', '降', '不降', '能降'):
            item = literal_findings(term+'。', term, '001.txt')[0]
            self.assertIsNone(original_memory_candidate(item, '云健(男)'))
            self.assertTrue(shared_phrase_error(term))
        item = literal_findings('一行人走来了。', '一行人', '001.txt')[0]
        self.assertIsNotNone(original_memory_candidate(item, '云健(男)'))

    def test_cross_word_search_confirmation_cannot_suppress_real_phrase(self):
        item = literal_findings('他爱好恶作剧。', '好恶', '001.txt')[0]
        self.assertIsNone(original_memory_candidate(item, '云健(男)'))

    def test_disabled_deleted_and_restored_memories_never_change_speech_rules(self):
        with tempfile.TemporaryDirectory() as directory:
            store = PronunciationMemoryStore(Path(directory)/'memory.json')
            item = review_findings('老佛爷走来了。', '001.txt')[0]
            record = original_memory_candidate(item, '云健(男)')
            store.remember(record)
            store.set_enabled(record['id'], False)
            self.assertFalse(remembered_original(item, store.load(), '云健(男)'))
            removed = store.delete(record['id'])
            self.assertEqual(store.load(), [])
            store.remember(removed)
            self.assertFalse(store.load()[0]['enabled'])
            self.assertNotIn('replacement', store.load()[0])

    def test_corrupt_memory_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'memory.json'
            path.write_text('broken')
            with self.assertRaises(ValueError):
                PronunciationMemoryStore(path).save([])
            self.assertEqual(path.read_text(), 'broken')

    def test_preflight_keeps_old_memory_file_and_uses_current_book_context(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            book = root/'book'; book.mkdir()
            raw = '老佛爷走来了。他重重地摔下。'
            (book/'001.txt').write_text(raw)
            rules = PronunciationStore(root/'rules.json'); rules.save([])
            app = SimpleNamespace(pronunciation_store=rules, voice_var=Mock(get=Mock(return_value='云健(男)')))
            preflight = PronunciationPreflight(app)
            preflight.directory = str(book)
            preflight.groups = scan_book_groups(book)
            item = next(group[0] for group in preflight.groups if group[0]['term'] == '老佛爷')
            memory = PronunciationMemoryStore(root/'pronunciation_memories.json')
            memory.remember(original_memory_candidate(item, '云健(男)'))
            previous = memory.path.read_bytes()
            self.assertEqual([row['term'] for row in preflight.pending()], ['重重'])
            self.assertEqual(memory.path.read_bytes(), previous)
            self.assertEqual(rules.load(), [])
            self.assertEqual((book/'001.txt').read_text(), raw)


if __name__ == '__main__':
    unittest.main()
