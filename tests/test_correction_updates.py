import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from audio_processor import prepare_reading_text, build_output_path
from chapter_rebuild import build_rebuild_plan
from correction_updates import CorrectionUpdateStore
from generation_manager import GenerationMixin
from pronunciation_context import make_occurrence
from pronunciation_store import book_key, resolve_rules, text_hash
from pronunciation_workflow import pending_audio_targets
import correction_updates


def rule(term='屏住', replacement='丙住', **changes):
    entry = dict(id=term, term=term, replacement=replacement, enabled=True, book='')
    entry.update(changes)
    return entry


class CorrectionUpdateTests(unittest.TestCase):
    def fixture(self, folder):
        book, audio = Path(folder, 'book'), Path(folder, 'audio')
        book.mkdir(); audio.mkdir()
        for name, text in [('001.txt', '她屏住呼吸。他不降。'), ('002.txt', '他屏住气息。'), ('003.txt', '天气晴朗。')]:
            (book/name).write_text(text, encoding='utf-8')
            Path(build_output_path(str(audio), [name], 1)).write_bytes(b'old audio')
        return book, audio, CorrectionUpdateStore(Path(folder, 'updates.json'))

    def prepared(self, book, name, rules):
        return prepare_reading_text((book/name).read_text(), '', True, resolve_rules(rules, '', book), source=name)

    def test_pending_isolated_by_engine_for_same_output(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, edge = self.fixture(folder)
            qwen = CorrectionUpdateStore(edge.path, 'Qwen')
            edge.record_change(book, audio, [], [rule()])
            self.assertEqual(qwen.pending(book, audio), {})
            qwen_rules = [rule('不降', '不将')]
            qwen.record_change(book, audio, [], qwen_rules)
            qwen.generated(book, audio, '001.txt', self.prepared(book, '001.txt', qwen_rules))
            self.assertEqual(qwen.pending(book, audio), {})
            self.assertEqual(set(edge.pending(book, audio)), {'001.txt', '002.txt'})

    def test_confirming_original_does_not_require_audio_update(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            original = rule(replacement='屏住', use_original=True)
            self.assertEqual(store.record_change(book, audio, [], [original]), {})
            self.assertEqual(self.prepared(book, '001.txt', [original]), self.prepared(book, '001.txt', []))
            self.assertEqual(CorrectionUpdateStore(store.path).pending(book, audio), {})

    def test_restoring_original_after_rendered_correction_requires_update(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            corrected = [rule()]
            store.generated(book, audio, '001.txt', self.prepared(book, '001.txt', corrected))
            original = [rule(replacement='屏住', use_original=True)]
            pending = store.record_change(book, audio, corrected, original)
            self.assertIn('001.txt', pending)
            self.assertEqual(pending['001.txt']['current'], text_hash(self.prepared(book, '001.txt', [])))
            self.assertEqual(Path(build_output_path(str(audio), ['001.txt'], 1)).read_bytes(), b'old audio')

    def test_changes_merge_chapters_without_duplicates_and_survive_reopen(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            first = [rule()]
            both = first + [rule('不降', '不祥')]
            store.record_change(book, audio, [], first)
            pending = store.record_change(book, audio, first, both)
            self.assertEqual(set(pending), {'001.txt', '002.txt'})
            self.assertEqual(CorrectionUpdateStore(store.path).pending(book, audio), pending)
            self.assertEqual(pending['001.txt']['current'], text_hash(self.prepared(book, '001.txt', both)))
            self.assertNotIn('她屏住呼吸', store.path.read_text())

    def test_uncreated_audio_is_not_described_as_old_audio_needing_update(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            Path(build_output_path(str(audio), ['002.txt'], 1)).unlink()
            self.assertEqual(set(store.record_change(book, audio, [], [rule()])), {'001.txt'})

    def test_pending_details_track_exact_positions_and_net_edits_after_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            first = [rule()]
            final = [rule(replacement='秉住'), rule('不降', '不祥')]
            store.record_change(book, audio, [], first)
            store.record_change(book, audio, first, final)
            changes = CorrectionUpdateStore(store.path).pending(book, audio)['001.txt']['changes']
            self.assertEqual([(c['offset'], c['before'], c['after']) for c in changes], [(1, '屏住', '秉住'), (7, '不降', '不祥')])
            self.assertTrue(all(c['line'] == 1 and c['raw_hash'] == text_hash((book/'001.txt').read_text()) for c in changes))
            self.assertEqual((book/'001.txt').read_text(), '她屏住呼吸。他不降。')
            remaining = store.record_change(book, audio, final, [rule('不降', '不祥')])
            self.assertEqual([(c['before'], c['after']) for c in remaining['001.txt']['changes']], [('不降', '不祥')])
            self.assertNotIn('002.txt', remaining)

    def test_local_change_only_records_selected_occurrence(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            (book/'001.txt').write_text('她屏住呼吸。\n他屏住气息。')
            local = rule(book=book_key(book), occurrence=make_occurrence(book, '001.txt', 8, '屏住'))
            with patch.object(correction_updates, '_reading_hash', wraps=correction_updates._reading_hash) as digest:
                changes = store.record_change(book, audio, [], [local])['001.txt']['changes']
            self.assertEqual({call.args[2] for call in digest.call_args_list}, {'001.txt'})
            self.assertEqual(len(changes), 1)
            self.assertEqual((changes[0]['offset'], changes[0]['line']), (8, 2))
            self.assertEqual(self.prepared(book, '001.txt', [local]), '她屏住呼吸。\n他丙住气息。')

    def test_details_exclude_removed_promotion_but_keep_actual_reading_position(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            text = '更多书单，请关注微信公众号：屏住\n\n她屏住呼吸。'
            (book/'001.txt').write_text(text)
            changes = store.record_change(book, audio, [], [rule()])['001.txt']['changes']
            self.assertEqual(len(changes), 1)
            self.assertEqual(changes[0]['offset'], text.rindex('屏住'))
            self.assertEqual(changes[0]['line'], 3)

    def test_mixed_single_and_organized_outputs_keep_both_records_and_only_plan_supported(self):
        for organized in ('002-1 第二章.mp3', '002-003 合并.mp3'):
            with self.subTest(output=organized), tempfile.TemporaryDirectory() as folder:
                book, audio, store = self.fixture(folder)
                (book/'002.txt').rename(book/'002 第二章.txt')
                Path(build_output_path(str(audio), ['002.txt'], 1)).unlink()
                (audio/organized).write_bytes(b'organized original')
                pending = store.record_change(book, audio, [], [rule()])
                self.assertEqual(set(pending), {'001.txt', '002 第二章.txt'})
                self.assertIn('暂不支持', pending['002 第二章.txt']['blocked'])
                refreshed = store.refresh_targets(book, audio, [rule()])
                plan = build_rebuild_plan(book, audio,
                    [dict(source=name, changes=item['changes']) for name, item in refreshed.items()],
                    [rule()], ('voice', .8, 0, 100), from_changes=True)
                self.assertEqual([entry.filename for entry in plan.entries], ['001.txt'])
                self.assertEqual(plan.blocked[0][0], '002 第二章.txt')
                self.assertEqual(plan.details['002 第二章.txt'][0]['term'], '屏住')
                store.generated(book, audio, '001.txt', self.prepared(book, '001.txt', [rule()]))
                self.assertEqual(set(CorrectionUpdateStore(store.path).pending(book, audio)), {'002 第二章.txt'})
                self.assertEqual((audio/organized).read_bytes(), b'organized original')

    def test_legacy_journal_without_details_stays_readable(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            store.record_change(book, audio, [], [rule()])
            data = json.loads(store.path.read_text())
            for item in next(iter(data['books'].values()))['pending'].values():
                item.pop('changes'); item.pop('blocked')
            store.path.write_text(json.dumps(data))
            pending = CorrectionUpdateStore(store.path).refresh_targets(book, audio, [rule()])
            self.assertEqual(set(pending), {'001.txt', '002.txt'})
            self.assertNotIn('changes', pending['001.txt'])

    def test_invalid_position_details_are_not_silently_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            store.record_change(book, audio, [], [rule()])
            data = json.loads(store.path.read_text())
            next(iter(data['books'].values()))['pending']['001.txt']['changes'][0]['offset'] = -1
            store.path.write_text(json.dumps(data))
            original = store.path.read_bytes()
            with self.assertRaises(ValueError):
                store.record_change(book, audio, [rule()], [])
            self.assertEqual(store.path.read_bytes(), original)

    def test_disabled_new_rule_and_shadowed_rule_have_no_audio_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            self.assertFalse(store.record_change(book, audio, [], [rule(enabled=False)]))
            local = rule(book=book_key(book))
            before = [rule(id='global'), local]
            after = [rule(id='global', replacement='秉住'), local]
            self.assertFalse(store.record_change(book, audio, before, after))

    def test_disabling_and_deleting_a_rule_can_require_reverting_old_audio(self):
        for after in ([], [rule(enabled=False)]):
            with tempfile.TemporaryDirectory() as folder:
                book, audio, store = self.fixture(folder)
                self.assertEqual(set(store.record_change(book, audio, [rule()], after)), {'001.txt', '002.txt'})

    def test_reverting_an_unpublished_edit_removes_that_edit_from_queue(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            store.record_change(book, audio, [], [rule()])
            self.assertFalse(store.record_change(book, audio, [rule()], []))

    def test_refresh_uses_legacy_baseline_without_rewriting_unchanged_records(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            store.record_change(book, audio, [], [rule()])
            with patch.object(store, '_save', side_effect=AssertionError('不应重写')):
                self.assertEqual(len(store.refresh_targets(book, audio, [rule()])), 2)
            qwen = CorrectionUpdateStore(store.path, 'Qwen')
            other = qwen.record_change(book, audio, [], [rule('不降', '不将')])
            self.assertEqual(store.refresh_targets(book, audio, lambda: []), {})
            self.assertEqual(qwen.pending(book, audio), other)
            self.assertEqual(store.refresh_targets(book, audio, Mock(side_effect=AssertionError)), {})

    def test_refresh_preserves_changes_made_during_scan(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            store.record_change(book, audio, [], [rule()])
            newer = [rule(replacement='秉住')]
            def load():
                store.record_change(book, audio, [rule()], newer)
                return []
            pending = store.refresh_targets(book, audio, load)
            self.assertEqual(pending['001.txt']['current'], text_hash(self.prepared(book, '001.txt', newer)))

    def test_last_render_wins_over_old_baseline_and_metadata_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            name = '001.txt'
            corrected = self.prepared(book, name, [rule()])
            store.generated(book, audio, name, corrected)
            output = Path(build_output_path(str(audio), [name], 1))
            output.chmod(0o600)
            self.assertNotIn(name, store.record_change(book, audio, [], [rule()]))
            store.record_change(book, audio, [rule()], [])
            self.assertIn(name, store.refresh_targets(book, audio, []))
            self.assertNotIn(name, store.refresh_targets(book, audio, [rule()]))
            store.record_change(book, audio, [rule()], [])
            output.write_bytes(b'changed outside')
            self.assertIn(name, store.refresh_targets(book, audio, [rule()]))

    def test_first_render_checks_edits_saved_before_audio_existed(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            name = '001.txt'
            raw = (book/name).read_text()
            output = Path(build_output_path(str(audio), [name], 1))
            output.unlink()
            newer = [rule(replacement='屏\u2060住')]
            self.assertNotIn(name, store.record_change(book, audio, [], newer))
            output.write_bytes(b'completed')
            dictionary = Mock()
            dictionary.load.return_value = newer
            store.generated(book, audio, name, raw, raw=raw, rendered_rules=[], dictionary=dictionary)
            pending = store.pending(book, audio)[name]
            self.assertEqual(pending['baseline'], text_hash(raw))
            self.assertEqual(pending['changes'][0]['after'], '屏\u2060住')
            self.assertNotIn(name, store.record_change(book, audio, newer, []))

    def test_archive_recalculates_net_changes_when_edit_reverted_mid_render(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            name = '001.txt'
            raw = (book/name).read_text()
            store.generated(book, audio, name, raw)
            store.record_change(book, audio, [], [rule()])
            self.assertFalse(store.record_change(book, audio, [rule()], []))
            archive = audio/'纠音备份'/'001.mp3'
            archive.parent.mkdir()
            archive.write_bytes(b'corrected')
            dictionary = Mock()
            dictionary.load.return_value = []
            store.generated(book, audio, name, self.prepared(book, name, [rule()]), archive=archive,
                            raw=raw, rendered_rules=[rule()], dictionary=dictionary)
            changes = store.refresh_targets(book, audio, [])[name]['changes']
            self.assertEqual([(c['before'], c['after']) for c in changes], [('丙住', '屏住')])
            self.assertNotIn(name, store.refresh_targets(book, audio, [rule()]))

    def test_only_successful_matching_chapter_is_removed(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            store.record_change(book, audio, [], [rule()])
            store.generated(book, audio, '001.txt', self.prepared(book, '001.txt', [rule()]))
            self.assertEqual(set(store.pending(book, audio)), {'002.txt'})

    def test_old_generation_does_not_clear_a_newer_correction(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            first, second = [rule()], [rule(replacement='秉住')]
            store.record_change(book, audio, [], first)
            store.record_change(book, audio, first, second)
            store.generated(book, audio, '001.txt', self.prepared(book, '001.txt', first))
            self.assertIn('001.txt', store.pending(book, audio))

    def test_generation_finishing_before_background_scan_does_not_create_false_pending(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            store.generated(book, audio, '001.txt', self.prepared(book, '001.txt', [rule()]))
            self.assertEqual(set(store.record_change(book, audio, [], [rule()])), {'002.txt'})

    def test_publication_during_scan_uses_the_latest_audio_fingerprint(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            output = Path(build_output_path(str(audio), ['001.txt'], 1))
            actual = correction_updates.fingerprint
            published = []
            def race(path):
                stamp = actual(path)
                if Path(path) == output and not published:
                    published.append(True)
                    output.write_bytes(b'newly generated audio')
                    store.generated(book, audio, '001.txt', self.prepared(book, '001.txt', [rule()]))
                return stamp
            with patch('correction_updates.fingerprint', side_effect=race):
                pending = store.record_change(book, audio, [], [rule()])
            self.assertEqual(set(pending), {'002.txt'})

    def test_replaced_audio_invalidates_a_generation_receipt(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            store.generated(book, audio, '001.txt', self.prepared(book, '001.txt', [rule()]))
            Path(build_output_path(str(audio), ['001.txt'], 1)).write_bytes(b'replaced outside the app')
            self.assertIn('001.txt', store.record_change(book, audio, [], [rule()]))

    def test_outputs_are_tracked_separately_for_the_same_book(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            store.record_change(book, audio, [], [rule()])
            other = Path(folder, 'another-audio'); other.mkdir()
            self.assertFalse(store.pending(book, other))

    def test_single_local_correction_only_queues_its_chapter(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            local = rule(book=book_key(book), occurrence=make_occurrence(book, '001.txt', 1, '屏住'))
            self.assertEqual(set(store.record_change(book, audio, [], [local])), {'001.txt'})

    def test_changed_txt_is_rechecked_before_planning_and_can_finish(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            store.record_change(book, audio, [], [rule()])
            (book/'001.txt').write_text('后来，她屏住了呼吸。')
            fresh = store.refresh_targets(book, audio, [rule()])
            self.assertEqual(fresh['001.txt']['current'], text_hash(self.prepared(book, '001.txt', [rule()])))
            store.generated(book, audio, '001.txt', self.prepared(book, '001.txt', [rule()]))
            self.assertNotIn('001.txt', store.pending(book, audio))

    def test_stale_local_position_blocks_only_its_chapter(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            local = rule(id='local', book=book_key(book), occurrence=make_occurrence(book, '001.txt', 1, '屏住'))
            rules = [local, rule()]
            store.record_change(book, audio, [], rules)
            (book/'001.txt').write_text('新增一句。她屏住呼吸。')
            pending = store.refresh_targets(book, audio, rules)
            plan = build_rebuild_plan(book, audio, pending_audio_targets(pending), rules,
                                      ('voice', .8, 0, 100), from_changes=True)
            self.assertEqual(dict(plan.blocked), {'001.txt': '局部纠音已失效，请重新定位'})
            self.assertEqual([entry.filename for entry in plan.entries], ['002.txt'])

    def test_missing_txt_preserves_record_and_allows_other_chapter_to_update(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            rules = [rule()]
            original = store.record_change(book, audio, [], rules)
            source = book/'001.txt'
            moved = source.rename(Path(folder, 'moved.txt'))
            pending = store.refresh_targets(book, audio, rules)
            plan = build_rebuild_plan(book, audio, pending_audio_targets(pending), rules,
                                      ('voice', .8, 0, 100), from_changes=True)
            self.assertEqual(dict(plan.blocked), {'001.txt': '原文 TXT 缺失'})
            self.assertEqual([entry.filename for entry in plan.entries], ['002.txt'])
            self.assertTrue(plan.entries[0].pending_update)
            self.assertEqual(pending['001.txt']['changes'], original['001.txt']['changes'])
            store.generated(book, audio, '002.txt', self.prepared(book, '002.txt', rules))
            self.assertEqual(set(store.pending(book, audio)), {'001.txt'})
            moved.rename(source)
            self.assertEqual(store.refresh_targets(book, audio, rules), {'001.txt': original['001.txt']})

    def test_missing_audio_and_corrupt_journal_are_not_marked_complete_or_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            Path(build_output_path(str(audio), ['001.txt'], 1)).unlink()
            with self.assertRaises(ValueError):
                store.generated(book, audio, '001.txt', 'test')
            store.path.write_text('broken')
            with self.assertRaises(ValueError):
                store.record_change(book, audio, [], [rule()])
            self.assertEqual(store.path.read_text(), 'broken')

    def test_pending_list_can_plan_reverting_a_deleted_last_rule(self):
        with tempfile.TemporaryDirectory() as folder:
            book, audio, store = self.fixture(folder)
            pending = store.record_change(book, audio, [rule()], [])
            plan = build_rebuild_plan(book, audio, [dict(source=name) for name in pending], [],
                                      ('voice', .8, 0, 100), from_changes=True)
            self.assertEqual(len(plan.entries), 2)
            self.assertTrue(plan.from_changes)

    def test_journal_failure_does_not_reclassify_successfully_written_audio_as_failed(self):
        directory = SimpleNamespace(path=Path('/tmp/example-dictionary.json'))
        generator = SimpleNamespace(pronunciation_store=directory)
        with patch('correction_updates.CorrectionUpdateStore.generated', side_effect=OSError('disk full')):
            GenerationMixin.record_generated_reading(generator, '/tmp/book', '/tmp/audio', '001.txt', '正文')
        self.assertIn('disk full', generator.audio_update_warnings[0])
