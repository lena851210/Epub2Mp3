"""2.3.2 发布前补充回归。仅使用临时文件与模拟合成，断言为期望行为。"""
import json
import tempfile
from dataclasses import replace
import unittest
from pathlib import Path
from unittest.mock import patch

from tests import test_chapter_rebuild as chapters, test_correction_updates as updates
from chapter_rebuild import build_rebuild_plan
from pronunciation_workflow import pending_audio_targets
from audio_processor import build_output_path
from correction_updates import CorrectionUpdateStore
from pronunciation_store import PronunciationStore


class ReleaseChecks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.fixture = updates.CorrectionUpdateTests()
        self.journal = CorrectionUpdateStore(self.root/'pronunciation_audio_updates.json')
        self.store = PronunciationStore(self.root/'pronunciation_rules.json')
        self.store.save([])

    def new_book(self, key):
        path = self.root/key
        path.mkdir()
        book, audio, _ = self.fixture.fixture(path)
        for f in book.glob('*.txt'):
            self.journal.generated(book, audio, f.name, self.fixture.prepared(book, f.name, []),
                                   voice_profile=['Edge', 'test', 'test', 1, 0, 0])
        return book, audio

    def test_external_file_survives_repeat_archive(self):
        plan = chapters.ChapterRebuildTests().sample(self.root)
        worker = chapters.RebuildGeneration(plan)
        worker.pronunciation_store = self.store
        worker.audio_update_store = self.journal
        self.store.save([chapters.saved_rule('屏住', '丙住')])
        with patch('generation_manager._process_audio_chunk', side_effect=chapters.write_reading):
            worker.generate_rebuilt_files(plan)
            entry = plan.entries[0]
            backup = plan.backup_dir/entry.output.name
            self.assertEqual(self.journal.latest_correction_audio(plan.directory, plan.out_dir, entry.filename), backup)
            report = backup.with_name(backup.stem + '_纠音记录.txt')
            old_report = report.read_bytes()
            other = plan.backup_dir/'external.mp3'
            other.write_bytes(b'external')
            other.replace(backup)
            self.assertIsNone(self.journal.latest_correction_audio(plan.directory, plan.out_dir, entry.filename))
            worker.generate_rebuilt_files(plan)
            self.assertEqual(backup.read_bytes(), b'external')
            self.assertEqual(report.read_bytes(), old_report)
            self.assertEqual(set(plan.backup_dir.iterdir()), {backup, report})
            worker.set_error.assert_called_once()
            self.assertIn('已保留原件', str(worker.set_error.call_args.args[1]))

    def test_all_books_on_reopen(self):
        a = self.new_book('A')
        b = self.new_book('B')
        self.store.save([chapters.saved_rule('屏住', '丙住')])
        self.journal.record_change(*a, [], self.store.load())
        reopened = CorrectionUpdateStore(self.journal.path)
        for book, audio in (a, b):
            changed = {f.name for f in book.glob('*.txt') if self.fixture.prepared(book, f.name, [])
                       != self.fixture.prepared(book, f.name, self.store.load())}
            self.assertEqual(changed, {'001.txt', '002.txt'})
            self.assertEqual(set(reopened.refresh_targets(book, audio, self.store.load)), changed, book.name)

    def test_bad_chapter_does_not_hide_other_changes(self):
        book, audio = self.new_book('A')
        bad = book/'003.txt'
        original = bad.read_bytes()
        bad.write_bytes(bytes([255,254,0,127,197]))
        self.store.save([chapters.saved_rule('屏住', '丙住')])
        pending = self.journal.record_change(book, audio, [], self.store.load())
        self.assertEqual(set(pending), {'001.txt', '002.txt', '003.txt'})
        self.assertIn('编码', pending[bad.name]['blocked'])
        self.assertFalse(pending['001.txt']['blocked'] or pending['002.txt']['blocked'])
        bad.write_bytes(original)
        reopened = CorrectionUpdateStore(self.journal.path)
        self.assertEqual(set(reopened.refresh_targets(book, audio, self.store.load)), {'001.txt', '002.txt'})

    def test_changed_audio_not_silently_cleared_on_revert(self):
        book, audio = self.new_book('A')
        name = '001.txt'
        self.journal.record_change(book, audio, [], [updates.rule()])
        target = Path(build_output_path(audio, [name], 1))
        other = audio/'external.mp3'
        other.write_bytes(b'external')
        other.replace(target)
        self.journal.record_change(book, audio, [updates.rule()], [])
        pending = self.journal.refresh_targets(book, audio, [])
        self.assertEqual(set(pending), {name})
        plan = build_rebuild_plan(book, audio, pending_audio_targets(pending), [], ('voice', 1, 0, 0), from_changes=True)
        self.assertTrue(plan.entries[0].unverified)
        self.assertFalse(plan.blocked)
        self.assertEqual(target.read_bytes(), b'external')

    def test_legacy_audio_swapped_after_first_edit_stays_unverified(self):
        book, audio, journal = self.fixture.fixture(self.root)
        journal.record_change(book, audio, [], [updates.rule()])
        name = '001.txt'
        target = Path(build_output_path(audio, [name], 1))
        saved = target.rename(audio/'outside.mp3')
        target.write_bytes(b'changed')
        pending = journal.record_change(book, audio, [updates.rule()], [])
        self.assertEqual(set(pending), {name})
        self.assertTrue(journal.refresh_targets(book, audio, [])[name]['unverified'])
        saved.replace(target)
        self.assertEqual(journal.refresh_targets(book, audio, []), {})

    def test_archive_after_primary_rebuild_and_missing_receipt(self):
        plan = chapters.ChapterRebuildTests().sample(self.root)
        worker = chapters.RebuildGeneration(plan)
        worker.pronunciation_store, worker.audio_update_store = self.store, self.journal
        name = plan.entries[0].filename
        with patch('generation_manager._process_audio_chunk', side_effect=chapters.write_reading) as synth:
            worker.generate_rebuilt_files(plan)
            backup = plan.backup_dir/plan.entries[0].output.name
            record = plan.backup_dir/(backup.stem + '_纠音记录.txt')
            previous = backup.read_bytes()
            self.assertIn('音频位置：纠音备份', record.read_text())
            self.store.save([chapters.saved_rule('屏住', '秉住')])
            worker.generate_rebuilt_files(replace(plan, replace_original=True))
            worker.set_error.assert_not_called()
            self.assertEqual(backup.read_bytes(), previous)
            self.assertIn('秉住', plan.entries[0].output.read_text())
            self.assertIn('音频位置：主音频目录', record.read_text())
            self.assertIn('屏住 → 秉住', record.read_text())
            self.assertIsNone(self.journal.latest_correction_audio(plan.directory, plan.out_dir, name))
            self.store.save([chapters.saved_rule('屏住', '丙住')])
            plan = build_rebuild_plan(plan.directory, plan.out_dir, [dict(source=name)], self.store.load(), plan.settings)
            worker.generate_rebuilt_files(plan)
            worker.set_error.assert_not_called()
            self.assertIn('丙住', backup.read_text())
            self.assertIn('秉住', plan.entries[0].output.read_text())
            self.assertIn('音频位置：纠音备份', record.read_text())
            self.assertIn('屏住 → 丙住', record.read_text())
            original = {p: p.read_bytes() for p in plan.backup_dir.iterdir()}
            self.assertEqual(len(original), 2)
            worker.audio_update_store = CorrectionUpdateStore(self.root/'empty.json')
            worker.generate_rebuilt_files(plan)
            self.assertEqual(synth.call_count, 3)
            worker.set_error.assert_called_once()
            self.assertEqual({p: p.read_bytes() for p in plan.backup_dir.iterdir()}, original)

    def test_discovery_respects_engine_local_exception_and_legacy_receipts(self):
        book, audio = self.new_book('B')
        query = [updates.rule()]
        other = CorrectionUpdateStore(self.journal.path, 'Qwen')
        before = self.journal.path.read_bytes()
        self.assertFalse(other.refresh_targets(book, audio, query))
        self.assertFalse(self.journal.refresh_targets(book, audio, query, discover=False))
        local = updates.rule(id='local', book=updates.book_key(book), replacement='屏住', use_original=True)
        self.assertFalse(self.journal.refresh_targets(book, audio, query + [local]))
        self.assertEqual(self.journal.path.read_bytes(), before)
        data = json.loads(before)
        receipts = next(iter(data['books'].values()))['rendered']
        receipts['001.txt'].pop('engine')
        receipts['001.txt'].pop('voice_profile')
        receipts['002.txt'].pop('engine')
        self.journal.path.write_text(json.dumps(data))
        self.assertEqual(set(self.journal.refresh_targets(book, audio, query)), {'002.txt'})
        self.assertFalse(self.journal.refresh_targets(book, audio, []))

    def test_discovery_skips_a_chapter_finished_during_scan(self):
        book, audio = self.new_book('B')
        def during_load():
            self.journal.generated(book, audio, '001.txt', self.fixture.prepared(book, '001.txt', [updates.rule()]))
            return [updates.rule()]
        self.assertEqual(set(self.journal.refresh_targets(book, audio, during_load)), {'002.txt'})


if __name__ == '__main__':
    unittest.main(verbosity=2)
