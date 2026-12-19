import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from audio_processor import build_output_path
from chapter_rebuild import RebuildChaptersDialog, build_rebuild_plan, publish_rebuilt_chapter, read_planned_chapter
from correction_updates import changed_positions
from generation_manager import GenerationMixin
from models import TTSResult
from pronunciation_locations import find_rule_locations
from pronunciation_store import book_key


def rule(term='屏住', replacement='丙住', **changes):
    item = dict(id='test', term=term, replacement=replacement, book='', enabled=True)
    item.update(changes)
    return item


class Value:
    def __init__(self, value):
        self.value = value
    def get(self):
        return self.value


class RebuildGeneration(GenerationMixin):
    def __init__(self, plan):
        self.stop_flag = False
        self.tts_cancel_event = threading.Event()
        self.edge = Mock()
        self.voice_var, self.speed_var, self.pitch_var, self.volume_var = [Value(value) for value in plan.settings]
        self.task_reading_options = ('zh-CN-YunjianNeural', True, plan.rules)
        self.set_file_status, self.set_file_progress, self.set_error = Mock(), Mock(), Mock()
        self.get_mp3_duration_str = Mock(return_value='00:01')
        self.seconds_to_str = Mock(return_value='00:01')
        self.current_cover_path = None
        self.current_book_metadata = {}


class ChapterRebuildTests(unittest.TestCase):
    def sample(self, folder):
        book, out = Path(folder) / 'book', Path(folder) / 'audio'
        book.mkdir(); out.mkdir()
        (book / '008 章节.txt').write_text('第一句。\n她屏住呼吸。', encoding='utf-8')
        (out / '008 章节.mp3').write_bytes(b'old-audio')
        rules = [rule()]
        locations = find_rule_locations(book, rules, 'test')
        plan = build_rebuild_plan(book, out, locations, rules, ('云健(男)', .8, 0, 100))
        return plan

    def test_positions_include_all_chapters_lines_and_manual_phrase(self):
        with tempfile.TemporaryDirectory() as folder:
            book = Path(folder)
            (book / '001.txt').write_text('第一句。\n这招能降住他。她也能降住。', encoding='utf-8')
            (book / '002.txt').write_text('也能降住。', encoding='utf-8')
            items = find_rule_locations(book, [rule('能降', '能祥')], 'test')
            self.assertEqual(len(items), 3)
            self.assertEqual([item['line'] for item in items], [2, 2, 1])
            self.assertEqual(len({item['source'] for item in items}), 2)
            for item in items:
                start = item['context_offset']
                self.assertEqual(item['context'][start:start+2], '能降')

    def test_locations_respect_longest_disabled_and_book_override(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, '001.txt').write_text('屏住呼吸。屏住气息。')
            rules = [rule(), rule('屏住呼吸', '丙住呼吸', id='long', enabled=False)]
            self.assertEqual(len(find_rule_locations(folder, rules, 'test')), 1)
            self.assertFalse(find_rule_locations(folder, rules, 'long'))
            rules.append(rule(id='book', book=book_key(folder)))
            self.assertFalse(find_rule_locations(folder, rules, 'test'))
            self.assertEqual(len(find_rule_locations(folder, rules, 'book')), 1)

    @patch('generation_manager._process_audio_chunk')
    def test_success_preserves_original_and_archives_corrected_audio(self, process):
        with tempfile.TemporaryDirectory() as folder:
            plan = self.sample(folder)
            entry = plan.entries[0]
            def write(**kwargs):
                self.assertEqual(entry.output.read_bytes(), b'old-audio')
                self.assertEqual(kwargs['text'], '第一句。\n她丙住呼吸。')
                self.assertEqual(kwargs['track_number'], 8)
                Path(build_output_path(kwargs['out_dir'], kwargs['file_list'], 1)).write_bytes(b'new-audio')
                kwargs['set_file_status'](entry.filename, '已完成', spinning=False)
                return TTSResult.SUCCESS
            process.side_effect = write
            generator = RebuildGeneration(plan)
            generator.generate_rebuilt_files(plan)
            self.assertEqual(entry.output.read_bytes(), b'old-audio')
            self.assertEqual((plan.backup_dir / entry.output.name).read_bytes(), b'new-audio')
            self.assertEqual(plan.backup_dir, plan.out_dir / '纠音备份')
            record = plan.backup_dir / '008 章节_纠音记录.txt'
            self.assertIn('当前生效的纠音', record.read_text(encoding='utf-8'))
            self.assertIn('第 2 行｜屏住 → 丙住', record.read_text(encoding='utf-8'))
            self.assertIn('纠音版已存入纠音备份', generator.set_file_status.call_args.args[1])
            self.assertFalse(list(plan.out_dir.glob('.reading-update-*')))

    def test_repeated_update_preserves_pairs_and_records_incremental_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            original = self.sample(folder)
            entry = original.entries[0]
            raw = read_planned_chapter(original, entry)
            first_rules = original.rules
            second_rules = [*first_rules, rule('呼吸', '呼西', id='second')]
            for version, before, after in (
                (1, [], first_rules),
                (2, first_rules, second_rules),
                (3, second_rules, first_rules),
            ):
                changes = changed_positions(raw, before, after, entry.filename)
                plan = build_rebuild_plan(original.directory, original.out_dir,
                    [dict(source=entry.filename, changes=changes)], after, original.settings, from_changes=True)
                staged = plan.out_dir / 'stage.mp3'
                staged.write_bytes(f'new-audio-{version}'.encode())
                publish_rebuilt_chapter(plan, plan.entries[0], staged)

            expected = {
                '008 章节': (b'new-audio-1', '屏住 → 丙住'),
                '008 章节（2）': (b'new-audio-2', '呼吸 → 呼西'),
                '008 章节（3）': (b'new-audio-3', '呼西 → 呼吸'),
            }
            self.assertEqual(len(list(original.backup_dir.iterdir())), 6)
            for stem, (audio, change) in expected.items():
                self.assertEqual((original.backup_dir / f'{stem}.mp3').read_bytes(), audio)
                report = (original.backup_dir / f'{stem}_纠音记录.txt').read_text(encoding='utf-8')
                self.assertEqual(report.count(f'第 2 行｜{change}'), 1)
                if '（3）' in stem:
                    self.assertIn(f'本次其他改动（1 处）\n第 2 行｜{change}', report)
                else:
                    self.assertIn(f'第 2 行｜{change}（本次新增）', report)
            cumulative = (original.backup_dir / '008 章节（2）_纠音记录.txt').read_text(encoding='utf-8')
            self.assertIn('当前生效的纠音（2 处）', cumulative)
            self.assertIn('第 2 行｜屏住 → 丙住', cumulative)
            self.assertEqual(entry.output.read_bytes(), b'old-audio')

    def test_failed_or_stopped_synthesis_keeps_old_audio_and_cleans_stage(self):
        for result in (TTSResult.FAILED, TTSResult.STOPPED):
            with self.subTest(result=result), tempfile.TemporaryDirectory() as folder:
                plan = self.sample(folder)
                def partial(**kwargs):
                    Path(build_output_path(kwargs['out_dir'], kwargs['file_list'], 1)).write_bytes(b'partial')
                    return result
                with patch('generation_manager._process_audio_chunk', side_effect=partial):
                    RebuildGeneration(plan).generate_rebuilt_files(plan)
                self.assertEqual(plan.entries[0].output.read_bytes(), b'old-audio')
                self.assertFalse(plan.backup_dir.exists())
                self.assertFalse(list(plan.out_dir.glob('.reading-update-*')))

    def test_changed_source_or_old_audio_blocks_publication(self):
        for changed in ('source', 'audio'):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as folder:
                plan = self.sample(folder)
                entry = plan.entries[0]
                target = plan.directory / entry.filename if changed == 'source' else entry.output
                target.write_bytes(b'changed-outside-app')
                staged = plan.out_dir / 'stage.mp3'
                staged.write_bytes(b'new-audio')
                with self.assertRaises(ValueError):
                    publish_rebuilt_chapter(plan, entry, staged)
                self.assertEqual(target.read_bytes(), b'changed-outside-app')
                self.assertFalse(plan.backup_dir.exists())

    def test_overwrite_failure_preserves_old_file_and_success_creates_no_backup(self):
        with tempfile.TemporaryDirectory() as folder:
            plan = replace(self.sample(folder), replace_original=True)
            entry = plan.entries[0]
            staged = plan.out_dir / 'stage.mp3'
            staged.write_bytes(b'new-audio')
            with patch('chapter_rebuild.os.replace', side_effect=OSError('disk error')), self.assertRaises(OSError):
                publish_rebuilt_chapter(plan, entry, staged)
            self.assertEqual(entry.output.read_bytes(), b'old-audio')
            self.assertFalse(plan.backup_dir.exists())
            self.assertIsNone(publish_rebuilt_chapter(plan, entry, staged))
            self.assertEqual(entry.output.read_bytes(), b'new-audio')
            self.assertFalse(plan.backup_dir.exists())

    def test_update_dialog_resolves_existing_audio_and_keeps_pending_when_skipped(self):
        with tempfile.TemporaryDirectory() as folder:
            original = self.sample(folder)
            old_name = original.entries[0].filename
            new_name = '009 下一章.txt'
            (original.directory / new_name).write_text('下一章正文。', encoding='utf-8')
            plan = build_rebuild_plan(original.directory, original.out_dir,
                                      [dict(source=old_name, pending_update=True), dict(source=new_name)],
                                      original.rules, original.settings, from_changes=True)
            for choice in (None, False, True):
                with self.subTest(choice=choice), patch('chapter_rebuild.ask_existing_audio', return_value=choice) as ask:
                    dialog = object.__new__(RebuildChaptersDialog)
                    dialog.plan, dialog.selected = plan, {old_name, new_name}
                    dialog.grab_set, dialog.message = Mock(), Mock()
                    dialog.result = None
                    self.assertEqual(dialog.validate(), choice is not None)
                    ask.assert_called_once_with(dialog, 1, 1)
                    dialog.grab_set.assert_called_once_with()
                    if choice is None:
                        self.assertIsNone(dialog.result)
                    else:
                        expected = [old_name, new_name] if choice else [new_name]
                        self.assertEqual([entry.filename for entry in dialog.result.entries], expected)
                        self.assertEqual(dialog.result.replace_original, choice)
                    self.assertEqual(dialog.selected, {old_name, new_name})
            with patch('chapter_rebuild.ask_existing_audio', return_value=False):
                dialog.result = None
                dialog.selected = {old_name}
                self.assertFalse(dialog.validate())
                self.assertIsNone(dialog.result)
                self.assertIn('已选章节都有音频', dialog.message.set.call_args.args[0])

    def test_stop_before_commit_keeps_old_file(self):
        with tempfile.TemporaryDirectory() as folder:
            plan = self.sample(folder)
            entry = plan.entries[0]
            staged = plan.out_dir / 'stage.mp3'; staged.write_bytes(b'new-audio')
            with self.assertRaises(InterruptedError):
                publish_rebuilt_chapter(plan, entry, staged, stop_check=Mock(side_effect=[False, True]))
            self.assertEqual(entry.output.read_bytes(), b'old-audio')
            self.assertFalse(list(plan.backup_dir.iterdir()))

    def test_missing_audio_is_created_and_empty_new_audio_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            plan = self.sample(folder)
            entry = plan.entries[0]
            entry.output.unlink()
            locations = find_rule_locations(plan.directory, plan.rules, 'test')
            plan = build_rebuild_plan(plan.directory, plan.out_dir, locations, plan.rules, plan.settings)
            entry = plan.entries[0]
            staged = plan.out_dir / 'stage.mp3'; staged.touch()
            with self.assertRaises(ValueError):
                publish_rebuilt_chapter(plan, entry, staged)
            staged.write_bytes(b'new-audio')
            self.assertIsNone(publish_rebuilt_chapter(plan, entry, staged))
            self.assertEqual(entry.output.read_bytes(), b'new-audio')
            self.assertFalse(plan.backup_dir.exists())

    def test_split_or_merged_audio_is_not_replaced_as_a_single_chapter(self):
        for old_name in ('008-1 章节.mp3', '001-010 开头_到_结尾.mp3'):
            with self.subTest(old_name=old_name), tempfile.TemporaryDirectory() as folder:
                plan = self.sample(folder)
                plan.entries[0].output.unlink()
                (plan.out_dir / old_name).write_bytes(b'existing')
                with self.assertRaises(ValueError):
                    build_rebuild_plan(plan.directory, plan.out_dir,
                                       find_rule_locations(plan.directory, plan.rules, 'test'), plan.rules, plan.settings)

    def test_all_unsupported_outputs_make_viewable_but_not_executable_update_list(self):
        with tempfile.TemporaryDirectory() as folder:
            original = self.sample(folder)
            original.entries[0].output.unlink()
            (original.out_dir/'008-1 章节.mp3').write_bytes(b'split original')
            plan = build_rebuild_plan(original.directory, original.out_dir,
                [dict(source='008 章节.txt')], original.rules, original.settings, from_changes=True)
            self.assertFalse(plan.entries)
            self.assertEqual(plan.blocked[0][0], '008 章节.txt')
            self.assertFalse(plan.select(['008 章节.txt']).entries)

    def test_unreadable_new_audio_does_not_replace_old(self):
        with tempfile.TemporaryDirectory() as folder:
            plan = self.sample(folder)
            generator = RebuildGeneration(plan)
            generator.get_mp3_duration_str.return_value = None
            def bad_audio(**kwargs):
                Path(build_output_path(kwargs['out_dir'], kwargs['file_list'], 1)).write_bytes(b'invalid')
                return TTSResult.SUCCESS
            with patch('generation_manager._process_audio_chunk', side_effect=bad_audio):
                generator.generate_rebuilt_files(plan)
            self.assertEqual(plan.entries[0].output.read_bytes(), b'old-audio')
            self.assertFalse(plan.backup_dir.exists())
            self.assertTrue(generator.set_error.called)

    def test_plan_can_select_one_chapter_and_rules_are_frozen(self):
        with tempfile.TemporaryDirectory() as folder:
            plan = self.sample(folder)
            (plan.directory / '009 另一章.txt').write_text('屏住气息。')
            rules = [rule()]
            plan = build_rebuild_plan(plan.directory, plan.out_dir,
                                      find_rule_locations(plan.directory, rules, 'test'), rules, plan.settings)
            rules[0]['replacement'] = '不该使用'
            selected = plan.select(['009 另一章.txt'])
            self.assertEqual(len(selected.entries), 1)
            self.assertEqual(selected.rules[0]['replacement'], '丙住')
            self.assertEqual(read_planned_chapter(selected, selected.entries[0]), '屏住气息。')
