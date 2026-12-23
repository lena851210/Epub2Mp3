import os
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from audio_processor import build_output_path
from chapter_rebuild import (RebuildChaptersDialog, build_rebuild_plan, correction_report,
                             publish_rebuilt_chapter, read_planned_chapter)
from correction_updates import CorrectionUpdateStore, changed_positions
from generation_manager import GenerationMixin
from models import TTSResult
from pronunciation_locations import find_rule_locations
from pronunciation_store import PronunciationStore, book_key


def rule(term='屏住', replacement='丙住', **changes):
    item = dict(id='test', term=term, replacement=replacement, book='', enabled=True)
    item.update(changes)
    return item


def saved_rule(term, replacement):
    return rule(term, replacement, id=term, reading='', sample=term, voice='测试音色', validation='已试听')


def write_reading(**kwargs):
    # 用本次实际交给合成器的整章文字代替 MP3 内容，核对音频输入与 TXT 使用同一版本。
    Path(build_output_path(kwargs['out_dir'], kwargs['file_list'], 1)).write_text(kwargs['text'])
    return TTSResult.SUCCESS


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

    def test_manual_archive_with_no_replacements_explains_original_and_reuses_report(self):
        with tempfile.TemporaryDirectory() as folder:
            plan = self.sample(folder)
            entry = plan.entries[0]
            plan.backup_dir.mkdir()
            old = plan.backup_dir/'008 章节_纠音记录.txt'
            old.write_text(f'章节：{entry.filename}\n更新时间：2026-01-01 12:00:00\n')
            for rules in ([], [rule(replacement='屏住', use_original=True)]):
                stage = plan.out_dir/'stage.mp3'
                stage.write_bytes(b'manual')
                archived = publish_rebuilt_chapter(replace(plan, rules=rules), entry, stage)
                report = (plan.backup_dir/(archived.stem + '_纠音记录.txt')).read_text()
                self.assertIn(f'对应音频：{archived.name}', report)
                self.assertIn('本章按原音朗读', report)
                self.assertNotIn('（0 处）', report)
                self.assertNotIn('恢复原音', report)
            self.assertEqual(set(plan.backup_dir.iterdir()), {old, plan.backup_dir/entry.output.name})
            self.assertEqual(entry.output.read_bytes(), b'old-audio')

    def test_archive_conflict_never_overwrites_or_appends_number(self):
        for mp3, txt in ((False, '旧记录'), (True, None), (True, '章节：别的章节.txt\n更新时间：2026-01-01')):
            with self.subTest(mp3=mp3, txt=txt), tempfile.TemporaryDirectory() as folder:
                plan = self.sample(folder)
                entry = plan.entries[0]
                plan.backup_dir.mkdir()
                if mp3:
                    (plan.backup_dir/entry.output.name).write_bytes(b'unknown')
                if txt:
                    (plan.backup_dir/'008 章节_纠音记录.txt').write_text(txt)
                before = {p: p.read_bytes() for p in plan.backup_dir.iterdir()}
                staged = plan.out_dir/'stage.mp3'
                staged.write_bytes(b'new')
                with self.assertRaisesRegex(ValueError, '无法确认'):
                    publish_rebuilt_chapter(plan, entry, staged)
                self.assertEqual({p: p.read_bytes() for p in plan.backup_dir.iterdir()}, before)

    def test_archive_keeps_parentheses_and_digits_in_real_title(self):
        with tempfile.TemporaryDirectory() as folder:
            sample = self.sample(folder)
            source = '009 入府(一)（2）.txt'
            name = '009 入府(一)(2)'  # 正式 MP3 的文件名已规范为半角括号
            (sample.directory/source).write_text('屏住呼吸。')
            (sample.out_dir/(name+'.mp3')).write_bytes(b'original')
            plan = build_rebuild_plan(sample.directory, sample.out_dir, [dict(source=source)],
                                      sample.rules, sample.settings)
            for content in (b'first', b'latest'):
                staged = plan.out_dir/'stage.mp3'
                staged.write_bytes(content)
                audio = publish_rebuilt_chapter(plan, plan.entries[0], staged)
                self.assertEqual(audio.name, name+'.mp3')
                self.assertEqual(audio.read_bytes(), content)
                self.assertEqual({p.name for p in plan.backup_dir.iterdir()}, {name+'.mp3', name+'_纠音记录.txt'})

    def test_home_archive_of_restored_split_reports_prior_boundary(self):
        with tempfile.TemporaryDirectory() as folder:
            plan = replace(self.sample(folder), rules=[])
            generator = RebuildGeneration(plan)
            generator.audio_update_store = CorrectionUpdateStore(Path(folder)/'updates.json')
            generator.audio_update_store.record_change(plan.directory, plan.out_dir, [rule(replacement='屏\u2060住')], [])
            def write(**kwargs):
                Path(build_output_path(kwargs['out_dir'], kwargs['file_list'], 1)).write_bytes(b'new')
                return TTSResult.SUCCESS
            with patch('generation_manager._process_audio_chunk', side_effect=write):
                generator.generate_rebuilt_files(plan)
            report = (plan.backup_dir/'008 章节_纠音记录.txt').read_text()
            self.assertIn('本章按原音朗读', report)
            self.assertIn('屏｜住（分词引导） → 屏住（恢复原音）', report)
            self.assertNotIn('\u2060', report)

    def test_normalized_replacement_without_raw_line_is_not_reported_as_original(self):
        with tempfile.TemporaryDirectory() as folder:
            plan = replace(self.sample(folder), rules=[rule('十二章', '拾二章')])
            report = correction_report(plan, plan.entries[0], '第12章。')
            self.assertIn('当前生效的纠音（1 处）', report)
            self.assertIn('原文行号不确定｜十二章 → 拾二章', report)
            self.assertNotIn('按原音朗读', report)

    def test_repeated_update_replaces_pair_and_reports_restoration(self):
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

                self.assertEqual(len(list(original.backup_dir.iterdir())), 2)
                self.assertEqual((original.backup_dir / entry.output.name).read_bytes(), f'new-audio-{version}'.encode())
                report = (original.backup_dir / '008 章节_纠音记录.txt').read_text(encoding='utf-8')
                change = ('屏住 → 丙住', '呼吸 → 呼西', '呼西 → 呼吸')[version-1]
                self.assertEqual(report.count(f'第 2 行｜{change}'), 1)
                self.assertIn(f'当前生效的纠音（{len(after)} 处）', report)
                self.assertIn('第 2 行｜屏住 → 丙住', report)
                if version == 3:
                    self.assertIn(f'本次其他改动（1 处）\n第 2 行｜{change}', report)
                else:
                    self.assertIn(f'第 2 行｜{change}（本次新增）', report)
            self.assertEqual(entry.output.read_bytes(), b'old-audio')

    def test_archive_reuses_legacy_pair_without_deleting_numbered_history(self):
        with tempfile.TemporaryDirectory() as folder:
            plan = self.sample(folder)
            entry = plan.entries[0]
            plan.backup_dir.mkdir()
            legacy = f'章节：{entry.filename}\n更新时间：2026-01-01 12:00:00\n'
            for suffix in ('', '（2）'):
                (plan.backup_dir/f'008 章节{suffix}.mp3').write_bytes(b'old')
                (plan.backup_dir/f'008 章节{suffix}_纠音记录.txt').write_text(legacy)
            staged = plan.out_dir/'stage.mp3'
            staged.write_bytes(b'new')
            audio = publish_rebuilt_chapter(plan, entry, staged)
            self.assertEqual(audio, plan.backup_dir/entry.output.name)
            self.assertEqual(audio.read_bytes(), b'new')
            self.assertIn('屏住 → 丙住', (plan.backup_dir/'008 章节_纠音记录.txt').read_text())
            self.assertEqual((plan.backup_dir/'008 章节（2）.mp3').read_bytes(), b'old')
            self.assertEqual((plan.backup_dir/'008 章节（2）_纠音记录.txt').read_text(), legacy)
            self.assertEqual(len(list(plan.backup_dir.iterdir())), 4)

    def test_archive_uses_original_name_even_with_legacy_numbered_pair(self):
        for suffix in ('（2）', '（5）'):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as folder:
                plan = self.sample(folder)
                entry = plan.entries[0]
                plan.backup_dir.mkdir()
                audio = plan.backup_dir/f'008 章节{suffix}.mp3'
                record = plan.backup_dir/f'008 章节{suffix}_纠音记录.txt'
                audio.write_bytes(b'old')
                record.write_text(f'章节：{entry.filename}\n更新时间：2026-01-01 12:00:00\n')
                current = plan.backup_dir/entry.output.name
                report = plan.backup_dir/'008 章节_纠音记录.txt'
                for content in (b'new', b'newer'):
                    staged = plan.out_dir/'stage.mp3'
                    staged.write_bytes(content)
                    self.assertEqual(publish_rebuilt_chapter(plan, entry, staged), current)
                    self.assertEqual(set(plan.backup_dir.iterdir()), {audio, record, current, report})
                    self.assertEqual(audio.read_bytes(), b'old')
                    self.assertEqual(current.read_bytes(), content)
                    self.assertIn(f'对应音频：{current.name}', report.read_text())
                    self.assertIn('屏住 → 丙住', report.read_text())
                    self.assertEqual(entry.output.read_bytes(), b'old-audio')

    def test_archive_failure_or_cancel_preserves_both_old_files(self):
        with tempfile.TemporaryDirectory() as folder:
            plan = self.sample(folder)
            entry = plan.entries[0]
            staged = plan.out_dir/'stage.mp3'
            staged.write_bytes(b'first')
            audio = publish_rebuilt_chapter(plan, entry, staged)
            snapshot = {p: p.read_bytes() for p in plan.backup_dir.iterdir()}
            plan = replace(plan, rules=[])
            staged.write_bytes(b'second')
            original_replace = os.replace
            def fail_audio(src, dest):
                if dest == audio:
                    raise OSError('写入失败')
                original_replace(src, dest)
            with patch('chapter_rebuild.os.replace', side_effect=fail_audio), self.assertRaises(OSError):
                publish_rebuilt_chapter(plan, entry, staged)
            self.assertEqual({p: p.read_bytes() for p in plan.backup_dir.iterdir()}, snapshot)
            with self.assertRaises(InterruptedError):
                publish_rebuilt_chapter(plan, entry, staged, Mock(side_effect=[False, True]))
            self.assertEqual({p: p.read_bytes() for p in plan.backup_dir.iterdir()}, snapshot)
            self.assertEqual(entry.output.read_bytes(), b'old-audio')

            def fail_audio_and_rollback(src, dest):
                if Path(src).name != 'report.txt':
                    raise OSError('写入失败')
                original_replace(src, dest)
            with patch('chapter_rebuild.os.replace', side_effect=fail_audio_and_rollback), \
                    self.assertRaisesRegex(OSError, '原记录无法自动恢复') as failed:
                publish_rebuilt_chapter(plan, entry, staged)
            recovered, = plan.backup_dir.glob('.reading-report-*.txt')
            self.assertIn(str(recovered), str(failed.exception))
            self.assertEqual(recovered.read_bytes(), snapshot[plan.backup_dir/'008 章节_纠音记录.txt'])
            self.assertEqual(audio.read_bytes(), snapshot[audio])

    def test_archive_accumulates_one_plus_two_plus_one_from_saved_dictionary(self):
        self.check_accumulated_report(overwrite=False)

    def test_overwrite_accumulates_one_plus_two_plus_one_from_saved_dictionary(self):
        self.check_accumulated_report(overwrite=True)

    def check_accumulated_report(self, overwrite):
        with tempfile.TemporaryDirectory() as folder:
            sample = self.sample(folder)
            name = sample.entries[0].filename
            source = sample.directory/name
            raw = '她屏住呼吸，闯过重重难关，终于见到那一行人名。'
            source.write_text(raw)
            rules = [saved_rule('屏住', '丙住'), saved_rule('呼吸', '呼西'),
                     saved_rule('重重难关', '虫虫难关'), saved_rule('一行人名', '一航人名')]
            store = PronunciationStore(Path(folder)/'pronunciation_rules.json')
            updates = CorrectionUpdateStore(Path(folder)/'pronunciation_audio_updates.json')
            store.save([])
            old = []
            for total in (1, 3, 4):
                store.save(rules[:total])
                snapshot = store.path.read_bytes()
                latest = store.load()
                updates.record_change(sample.directory, sample.out_dir, old, latest)
                plan = build_rebuild_plan(sample.directory, sample.out_dir, [dict(source=name)], latest,
                                          sample.settings, replace_original=overwrite)
                generator = RebuildGeneration(plan)
                generator.pronunciation_store, generator.audio_update_store = store, updates
                with patch('generation_manager._process_audio_chunk', side_effect=write_reading):
                    generator.generate_rebuilt_files(plan)
                generator.set_error.assert_not_called()
                archive = updates.latest_correction_audio(plan.directory, plan.out_dir, name)
                report = plan.backup_dir/'008 章节_纠音记录.txt'
                self.assertEqual(set(plan.backup_dir.iterdir()), {report} if overwrite else {archive, report})
                if overwrite:
                    self.assertIsNone(archive)
                self.assertIn(f'当前生效的纠音（{total} 处）', report.read_text())
                expected = raw
                for item in latest:
                    expected = expected.replace(item['term'], item['replacement'])
                    self.assertIn(f"{item['term']} → {item['replacement']}", report.read_text())
                self.assertEqual((plan.entries[0].output if overwrite else archive).read_text(), expected)
                self.assertEqual(store.path.read_bytes(), snapshot)
                self.assertEqual(source.read_text(), raw)
                if not overwrite:
                    self.assertEqual(plan.entries[0].output.read_bytes(), b'old-audio')
                self.assertFalse(updates.pending(plan.directory, plan.out_dir))
                old = latest

    def test_mid_render_edits_freeze_only_current_chapter_and_report(self):
        for engine in ('Edge', 'Qwen'):
            for overwrite in (False, True):
                with self.subTest(engine=engine, overwrite=overwrite), tempfile.TemporaryDirectory() as folder:
                    sample = self.sample(folder)
                    book, out = sample.directory, sample.out_dir
                    names = ['008 章节.txt', '009 章节.txt', '010 章节.txt']
                    for name in names[1:]:
                        (book/name).write_text('她屏住呼吸。')
                        (out/Path(name).with_suffix('.mp3')).write_bytes(b'old-audio')
                    store = PronunciationStore(Path(folder)/'pronunciation_rules.json', engine)
                    updates = CorrectionUpdateStore(Path(folder)/'pronunciation_audio_updates.json', engine)
                    store.save([saved_rule('屏住', '丙住')])
                    plan = build_rebuild_plan(book, out, [dict(source=n) for n in names],
                                              store.load(), sample.settings, from_changes=True, replace_original=overwrite)
                    generator = RebuildGeneration(plan)
                    generator.pronunciation_store, generator.audio_update_store = store, updates
                    if engine == 'Qwen':
                        generator.task_qwen_options = ('测试音色', 1, 0, 0)
                        generator._qwen_cache_unavailable = True
                    def during(**kwargs):
                        name = kwargs['file_list'][0]
                        if name == names[0]:
                            store.save([saved_rule('屏住', '秉住')])
                            store.save([saved_rule('屏住', '饼住')])
                        elif name == names[1]:
                            store.save([])
                        return write_reading(**kwargs)
                    with patch('generation_manager._process_audio_chunk', side_effect=during):
                        generator.generate_rebuilt_files(plan)
                    generator.set_error.assert_not_called()
                    for entry, reading in zip(plan.entries, ('丙住', '饼住', '屏住')):
                        target = entry.output if overwrite else plan.backup_dir/entry.output.name
                        self.assertIn(reading, target.read_text())
                        report = (plan.backup_dir/(target.stem+'_纠音记录.txt')).read_text()
                        self.assertIn('本章按原音朗读' if reading == '屏住' else '屏住 → '+reading, report)
                        self.assertIn('音频位置：主音频目录' if overwrite else '音频位置：纠音备份', report)
                    pending = updates.pending(book, out)
                    self.assertEqual(set(pending), set(names[:2]))
                    self.assertEqual([pending[n]['changes'][0]['before'] for n in names[:2]], ['丙住', '饼住'])
                    self.assertEqual(store.load(), [])

    def test_failed_dictionary_read_does_not_generate_with_stale_rules_or_stop_queue(self):
        with tempfile.TemporaryDirectory() as folder:
            plan = self.sample(folder)
            names = ['009 章节.txt', '010 章节.txt']
            for name in names:
                (plan.directory/name).write_text('她屏住呼吸。')
            store = PronunciationStore(Path(folder)/'pronunciation_rules.json')
            store.save([saved_rule('屏住', '饼住')])
            latest = store.load()
            generator = RebuildGeneration(plan)
            generator.pronunciation_store = store
            generator.read_text_file = lambda path: Path(path).read_text()
            with patch.object(store, 'load', side_effect=[ValueError('词库不可用'), latest, latest]), \
                    patch('generation_manager._process_audio_chunk', side_effect=write_reading):
                generator.generate_plain_files(names, str(plan.directory), str(plan.out_dir))
            generator.set_error.assert_called_once()
            self.assertEqual(generator.set_error.call_args.args[0], names[0])
            self.assertFalse((plan.out_dir/'009 章节.mp3').exists())
            self.assertEqual((plan.out_dir/'010 章节.mp3').read_text(), '她饼住呼吸。')
            self.assertEqual(store.load(), latest)

    def test_replaced_archive_during_render_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            plan = self.sample(folder)
            generator = RebuildGeneration(plan)
            generator.audio_update_store = CorrectionUpdateStore(Path(folder)/'pronunciation_audio_updates.json')
            generator.pronunciation_store = PronunciationStore(Path(folder)/'pronunciation_rules.json')
            generator.pronunciation_store.save([saved_rule('屏住', '丙住')])
            with patch('generation_manager._process_audio_chunk', side_effect=write_reading):
                generator.generate_rebuilt_files(plan)
            audio = plan.backup_dir/plan.entries[0].output.name
            record = plan.backup_dir/'008 章节_纠音记录.txt'
            original = record.read_bytes()
            def external_change(**kwargs):
                audio.write_bytes(b'different audio')
                return write_reading(**kwargs)
            with patch('generation_manager._process_audio_chunk', side_effect=external_change):
                generator.generate_rebuilt_files(plan)
            generator.set_error.assert_called_once()
            self.assertEqual(audio.read_bytes(), b'different audio')
            self.assertEqual(record.read_bytes(), original)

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

    def test_overwrite_failure_preserves_old_file_and_success_writes_only_report(self):
        with tempfile.TemporaryDirectory() as folder:
            plan = replace(self.sample(folder), replace_original=True)
            entry = plan.entries[0]
            staged = plan.out_dir / 'stage.mp3'
            staged.write_bytes(b'new-audio')
            with patch('chapter_rebuild.os.replace', side_effect=OSError('disk error')), self.assertRaises(OSError):
                publish_rebuilt_chapter(plan, entry, staged)
            self.assertEqual(entry.output.read_bytes(), b'old-audio')
            self.assertFalse(list(plan.backup_dir.glob('*')))
            self.assertIsNone(publish_rebuilt_chapter(plan, entry, staged))
            self.assertEqual(entry.output.read_bytes(), b'new-audio')
            report = plan.backup_dir/'008 章节_纠音记录.txt'
            self.assertEqual(list(plan.backup_dir.iterdir()), [report])
            self.assertIn('第 2 行｜屏住 → 丙住', report.read_text())
            self.assertIn('音频位置：主音频目录', report.read_text())

    def test_overwrite_rolls_back_report_on_failed_publication_or_stop(self):
        with tempfile.TemporaryDirectory() as folder:
            plan = replace(self.sample(folder), replace_original=True)
            entry = plan.entries[0]
            plan.backup_dir.mkdir()
            report = plan.backup_dir/'008 章节_纠音记录.txt'
            old = f'章节：{entry.filename}\n更新时间：2026-01-01 12:00:00\n'.encode()
            report.write_bytes(old)
            staged = plan.out_dir/'stage.mp3'
            staged.write_bytes(b'new-audio')
            original_replace = os.replace
            for failure in (entry.output, report, None):
                def fail_write(src, dest):
                    if dest == failure:
                        raise OSError('写入失败')
                    original_replace(src, dest)
                with self.subTest(failure=failure), patch('chapter_rebuild.os.replace', side_effect=fail_write):
                    with self.assertRaises(InterruptedError if failure is None else OSError):
                        publish_rebuilt_chapter(plan, entry, staged, Mock(side_effect=[False, failure is None]))
                    self.assertEqual(entry.output.read_bytes(), b'old-audio')
                    self.assertEqual(report.read_bytes(), old)
                    self.assertEqual(list(plan.backup_dir.iterdir()), [report])

    def test_overwrite_protects_unrecognized_report_and_mid_render_changes(self):
        for during in (False, True):
            with self.subTest(during=during), tempfile.TemporaryDirectory() as folder:
                plan = replace(self.sample(folder), replace_original=True)
                entry = plan.entries[0]
                plan.backup_dir.mkdir()
                report = plan.backup_dir/'008 章节_纠音记录.txt'
                external = f'章节：{entry.filename}\n更新时间：外部修改\n' if during else '其他文件'
                if not during:
                    report.write_text(external)
                def render(**kwargs):
                    report.write_text(external)
                    return write_reading(**kwargs)
                worker = RebuildGeneration(plan)
                with patch('generation_manager._process_audio_chunk', side_effect=render) as process:
                    worker.generate_rebuilt_files(plan)
                self.assertEqual(process.call_count, int(during))
                worker.set_error.assert_called_once()
                self.assertEqual(report.read_text(), external)
                self.assertEqual(entry.output.read_bytes(), b'old-audio')
                self.assertEqual(list(plan.backup_dir.iterdir()), [report])

    def test_update_dialog_resolves_existing_audio_and_keeps_pending_when_skipped(self):
        with tempfile.TemporaryDirectory() as folder:
            original = self.sample(folder)
            old_name = original.entries[0].filename
            new_name = '009 下一章.txt'
            (original.directory / new_name).write_text('下一章正文。', encoding='utf-8')
            plan = build_rebuild_plan(original.directory, original.out_dir,
                                      [dict(source=old_name, pending_update=True), dict(source=new_name)],
                                      original.rules, original.settings, from_changes=True)
            for choice in (None, 'skip', 'overwrite', 'archive'):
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
                        expected = [new_name] if choice == 'skip' else [old_name, new_name]
                        self.assertEqual([entry.filename for entry in dialog.result.entries], expected)
                        self.assertEqual(dialog.result.replace_original, choice == 'overwrite')
                    self.assertEqual(dialog.selected, {old_name, new_name})
            with patch('chapter_rebuild.ask_existing_audio') as ask:
                dialog.result = None
                dialog.selected = {new_name}
                self.assertTrue(dialog.validate())
                ask.assert_not_called()
                self.assertEqual([entry.filename for entry in dialog.result.entries], [new_name])

    def test_batch_choice_applies_only_to_existing_audio_and_preserves_dictionary(self):
        for choice in ('archive', 'overwrite', 'skip', None):
            with self.subTest(choice=choice), tempfile.TemporaryDirectory() as folder:
                original = self.sample(folder)
                book, out = original.directory, original.out_dir
                names = ['008 章节.txt', '009 章节.txt', '010 章节.txt']
                for name in names[1:]:
                    (book / name).write_text('她屏住呼吸。', encoding='utf-8')
                (out / '009 章节.mp3').write_bytes(b'old-audio')
                store = PronunciationStore(Path(folder) / 'pronunciation_rules.json')
                store.save([rule(reading='bǐng zhù', voice='云健', sample='她屏住呼吸。', validation='已试听')])
                saved = store.path.read_bytes()
                updates = CorrectionUpdateStore(store.path.with_name('pronunciation_audio_updates.json'))
                pending = updates.record_change(book, out, [], store.load())
                self.assertEqual(set(pending), set(names[:2]))
                plan = build_rebuild_plan(book, out, [dict(source=n, pending_update=n in pending) for n in names],
                                          store.load(), original.settings, from_changes=True)
                dialog = object.__new__(RebuildChaptersDialog)
                dialog.plan, dialog.selected, dialog.grab_set = plan, set(names), Mock()
                dialog.result = None
                generator = RebuildGeneration(plan)
                generator.pronunciation_store = store

                def write(**kwargs):
                    Path(build_output_path(kwargs['out_dir'], kwargs['file_list'], 1)).write_bytes(b'new')
                    return TTSResult.SUCCESS

                with patch('chapter_rebuild.ask_existing_audio', return_value=choice) as ask, \
                     patch('generation_manager._process_audio_chunk', side_effect=write):
                    if dialog.validate():
                        generator.generate_rebuilt_files(dialog.result)
                    ask.assert_called_once_with(dialog, 2, 1)
                generator.set_error.assert_not_called()
                self.assertEqual(store.path.read_bytes(), saved)
                self.assertEqual(updates.pending(book, out), pending if choice in (None, 'skip') else {})
                self.assertEqual(plan.backup_dir.exists(), choice in ('archive', 'overwrite'))
                for entry in plan.entries[:2]:
                    self.assertEqual(entry.output.read_bytes(), b'new' if choice == 'overwrite' else b'old-audio')
                    if choice in ('archive', 'overwrite'):
                        report = plan.backup_dir / (entry.output.stem + '_纠音记录.txt')
                        self.assertIn('屏住 → 丙住', report.read_text())
                        self.assertEqual((plan.backup_dir / entry.output.name).exists(), choice == 'archive')
                    if choice == 'archive':
                        archive = updates.latest_correction_audio(book, out, entry.filename)
                        self.assertEqual(archive, plan.backup_dir / entry.output.name)
                        self.assertEqual(archive.read_bytes(), b'new')
                        self.assertTrue((plan.backup_dir / (archive.stem + '_纠音记录.txt')).is_file())
                new = plan.entries[2].output
                self.assertEqual(new.exists(), choice is not None)
                self.assertFalse((plan.backup_dir / new.name).exists())
                self.assertFalse((plan.backup_dir / (new.stem + '_纠音记录.txt')).exists())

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
