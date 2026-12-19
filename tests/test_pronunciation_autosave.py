import json
import tempfile
import unittest
from pathlib import Path

from audio_processor import build_output_path, prepare_reading_text
from pronunciation_check import literal_findings
from pronunciation_choices import original_choice_rule
from pronunciation_readings import contextual_pinyin
from pronunciation_scan_dialog import scan_book_groups, sample_review
from pronunciation_store import PronunciationStore, book_key, resolve_rules, text_hash
from pronunciation_workflow import audio_targets, chapter_review, location_decisions, origin_for, origin_label, location_term, covering_record


class RememberedChoicesTests(unittest.TestCase):
    def test_nested_original_keeps_full_candidate_when_scope_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            text = '她擦着眼泪走了。着眼长远。'
            for name in ('001.txt', '034.txt'):
                Path(folder, name).write_text(text)
            groups = scan_book_groups(folder)
            short = literal_findings(text, '着眼', '001.txt')[0]
            phrase = literal_findings(text, '擦着眼泪', '001.txt')[0]
            local = dict(original_choice_rule(folder, short, []), id='short')
            full = dict(original_choice_rule(folder, phrase, []), id='full', origin=origin_for(phrase, folder))
            for scope in ('here', 'book', 'all'):
                rule = dict(full)
                if scope != 'here':
                    rule.pop('occurrence')
                if scope == 'all':
                    rule['book'] = ''
                for rules in ([local, rule], [rule, local]):
                    with self.subTest(scope=scope, first=rules[0]['id']):
                        review = sample_review(groups, rules, folder, [], {})
                        rows = [(item['source'], item['offset'], item['term'], review.decisions[item['review_id']])
                                for item in review.items if '着' in item['term']]
                        self.assertEqual(rows[0], ('001.txt', 1, '擦着眼泪', ('原音', '已核准')))
                        self.assertEqual(rows[1], ('001.txt', text.rindex('着眼'), '着眼', ('原音', '未审核')))
                        if scope != 'here':
                            self.assertEqual(rows[2], ('034.txt', 1, '擦着眼泪', ('原音', '遵循记录')))
                            applicable = resolve_rules(rules, '', folder)
                            candidate = dict(short, category='词典参考')
                            self.assertEqual(covering_record(candidate, applicable)['id'], 'full')
                            self.assertEqual(covering_record(short, applicable)['id'], 'short')
                        self.assertEqual(prepare_reading_text(text, '', True, resolve_rules(rules, '', folder),
                                                             source='001.txt'), text)

    def test_reselected_dictionary_word_keeps_offset_and_real_repetitions(self):
        with tempfile.TemporaryDirectory() as folder:
            text = '他站着装死，她站着装死，旁人着装整齐。'
            Path(folder, '001.txt').write_text(text)
            old = [dict(item, category='词典参考') for item in literal_findings(text, '着装', '001.txt')]
            selected = [dict(item, category='历史纠音') for item in literal_findings(text, '站着', '001.txt')]
            shared = dict(original_choice_rule(folder, selected[1], []), id='shared',
                          origin=origin_for(selected[1], folder))
            shared.pop('occurrence')
            for original in (True, False):
                rule = dict(shared, use_original=original, replacement='站着' if original else '站这')
                for groups in ([old], [old, selected], [selected, old]):
                    review = sample_review(groups, [rule], folder, [], {})
                    self.assertEqual([(item['term'], item['offset']) for item in review.items],
                                     [('站着', text.index('站着')), ('站着', text.rindex('站着')),
                                      ('着装', text.rindex('着装'))])
                    self.assertEqual([review.decisions[item['review_id']][1] for item in review.items],
                                     ['遵循记录', '已核准', '未审核'])
                    for item in review.items:
                        self.assertTrue(item['context'].startswith(item['term'], item['context_offset']))
                self.assertEqual(old[0]['term'], '着装')
                literal = literal_findings(text, '着装', '001.txt')
                self.assertEqual(location_term(literal[0], [rule], folder), '着装')

    def test_dictionary_and_history_merge_only_at_the_same_position(self):
        with tempfile.TemporaryDirectory() as folder:
            text = '他揣着手，她揣着手。'
            Path(folder, '001.txt').write_text(text)
            short = [dict(item, category='词典参考') for item in literal_findings(text, '着手', '001.txt')]
            long = [dict(item, category='历史纠音') for item in literal_findings(text, '揣着手', '001.txt')]
            rule = dict(original_choice_rule(folder, long[0], []), id='book', origin=origin_for(long[0], folder),
                        use_original=False, replacement='揣这手')
            rule.pop('occurrence')
            review = sample_review([short, long], [rule], folder, [], {})
            self.assertEqual([(it['term'], it['offset']) for it in review.items], [('揣着手', 1), ('揣着手', 6)])
            self.assertEqual(len(review.states), 4)
            self.assertEqual([review.decisions[it['review_id']][1] for it in review.items], ['已核准', '遵循记录'])

    def test_shared_original_and_shorter_local_original_can_cover_same_phrase(self):
        with tempfile.TemporaryDirectory() as folder:
            text = '我得重重赏你。'
            chapters = ('033.txt', '159.txt', '348.txt')
            for chapter in chapters:
                Path(folder, chapter).write_text(text, encoding='utf-8')
            items = [literal_findings(text, '重重赏', chapter)[0] for chapter in chapters]
            short = literal_findings(text, '重重', chapters[0])[0]
            local = dict(original_choice_rule(folder, short, []), id='local')
            shared = dict(original_choice_rule(folder, items[2], []), id='shared',
                          origin=origin_for(items[2], folder), book='')
            shared.pop('occurrence')
            rules = [local, shared]
            decisions = location_decisions(items + [short], rules, folder)
            self.assertEqual([decisions[item['review_id']][1] for item in items + [short]],
                             ['遵循记录', '遵循记录', '已核准', '已核准'])
            applicable = resolve_rules(rules, '', folder)
            self.assertEqual(covering_record(items[0], applicable)['id'], 'shared')
            self.assertEqual(covering_record(short, applicable)['id'], 'local')
            self.assertTrue(chapter_review(scan_book_groups(folder), chapters[0], rules, folder,
                                           extra=items, scanned=True, source_hash=text_hash(text))['ready'])
            self.assertEqual(prepare_reading_text(text, '', True, applicable, source=chapters[0]), text)
            self.assertEqual(contextual_pinyin('重重赏', text), 'zhòng zhòng shǎng')
            # 较短词条确实替换朗读文字时，仍然优先于共享的原音。
            rules[0] = dict(local, use_original=False, replacement='众众')
            spoken = prepare_reading_text(text, '', True, resolve_rules(rules, '', folder), source=chapters[0])
            self.assertEqual(spoken, '我得众众赏你。')

    def test_display_uses_covering_record_but_keeps_longer_search_target(self):
        with tempfile.TemporaryDirectory() as folder:
            text = '一行人走来。她重重摔倒。'
            Path(folder, '001.txt').write_text(text)
            rules = []
            for term in ('一行人', '重重'):
                item = literal_findings(text, term, '001.txt')[0]
                rules.append(dict(original_choice_rule(folder, item, []), id=term))
            short = literal_findings(text, '一行', '001.txt')[0]
            long = literal_findings(text, '重重摔倒', '001.txt')[0]
            self.assertEqual(location_term(short, rules, folder), '一行人')
            self.assertEqual(location_term(long, rules, folder), '重重摔倒')
            self.assertIsNone(covering_record(long, resolve_rules(rules, '', folder)))

    def test_original_scope_is_inherited_and_position_can_override_it(self):
        with tempfile.TemporaryDirectory() as folder:
            text = '她屏住呼吸。他屏住呼吸。'
            Path(folder, '001.txt').write_text(text)
            items = literal_findings(text, '屏住', '001.txt')
            store = PronunciationStore(Path(folder, 'rules.json')); store.save([])
            rule = original_choice_rule(folder, items[0], [])
            rule['origin'] = origin_for(items[0], folder)
            rule.pop('occurrence'); rule['book'] = ''
            store.path.write_text(json.dumps(dict(version=3, rules=[])))
            original_bytes = store.path.read_bytes()
            identity = store.upsert(rule)
            self.assertEqual(json.loads(store.path.read_text())['version'], 6)
            self.assertEqual(store.path.with_name('rules.json.v3.bak').read_bytes(), original_bytes)
            rules = PronunciationStore(store.path).load()
            states = location_decisions(items, rules, folder)
            self.assertEqual(states[items[0]['review_id']], ('原音', '已核准'))
            self.assertEqual(states[items[1]['review_id']], ('原音', '遵循记录'))
            self.assertIn('001 · 1行', origin_label(rules[0]))
            local = original_choice_rule(folder, items[1], rules)
            local.update(use_original=False, replacement='丙住')
            store.upsert(local)
            spoken = prepare_reading_text(text, '', True, resolve_rules(store.load(), '', folder), source='001.txt')
            self.assertEqual(spoken, '她屏住呼吸。他丙住呼吸。')
            rule.update(id=identity, enabled=False); store.upsert(rule)
            self.assertEqual(location_decisions(items, store.load(), folder)[items[0]['review_id']], ('原音', '未审核'))
            self.assertEqual(Path(folder, '001.txt').read_text(), text)

    def test_scope_promotion_merges_identical_record_without_leaving_local_shadow(self):
        with tempfile.TemporaryDirectory() as folder:
            text = '屏住呼吸。'
            Path(folder, '001.txt').write_text(text)
            item = literal_findings(text, '屏住', '001.txt')[0]
            store = PronunciationStore(Path(folder, 'rules.json')); store.save([])
            local = original_choice_rule(folder, item, [])
            local_id = store.upsert(local)
            shared = dict(local, id='shared'); shared.pop('occurrence')
            store.upsert(shared)
            store.upsert(shared, replacing=local_id)
            self.assertEqual([rule['id'] for rule in store.load()], ['shared'])

    def test_seven_edits_accumulate_across_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            text = '她重重地摔倒了。'*7
            Path(folder, '001.txt').write_text(text)
            items = literal_findings(text, '重重', '001.txt')
            store = PronunciationStore(Path(folder, 'rules.json')); store.save([])
            for item in items[:4]:
                local = original_choice_rule(folder, item, store.load())
                store.upsert(dict(local, use_original=False, replacement='众众'))
            store = PronunciationStore(store.path)
            for item in items[4:]:
                local = original_choice_rule(folder, item, store.load())
                store.upsert(dict(local, use_original=False, replacement='众众'))
            spoken = prepare_reading_text(text, '', True, resolve_rules(store.load(), '', folder), source='001.txt')
            self.assertEqual(spoken, '她众众地摔倒了。'*7)
            self.assertEqual(len(store.load()), 7)

    def test_blue_chapter_counts_all_positions_not_three_samples(self):
        with tempfile.TemporaryDirectory() as folder:
            text = '她重重地摔倒了。'*4
            Path(folder, '001.txt').write_text(text)
            groups = scan_book_groups(folder)
            items = next(group for group in groups if group[0]['term'] == '重重')
            rules = [dict(original_choice_rule(folder, item, []), id=str(i)) for i, item in enumerate(items[:3])]
            review = lambda: chapter_review(groups, '001.txt', rules, folder, scanned=True, source_hash=text_hash(text))
            self.assertEqual(review(), dict(total=4, pending=1, ready=False))
            rules.append(dict(original_choice_rule(folder, items[3], rules), id='last'))
            self.assertEqual(review(), dict(total=4, pending=0, ready=True))
            self.assertFalse(chapter_review(groups, '001.txt', rules, folder, scanned=True, source_hash=text_hash(text+'改文'))['ready'])

    def test_part_of_candidate_is_not_a_complete_confirmation(self):
        with tempfile.TemporaryDirectory() as folder:
            text = '她重重地摔倒了。'
            Path(folder, '001.txt').write_text(text)
            groups = scan_book_groups(folder)
            item = groups[0][0]
            rule = dict(original_choice_rule(folder, item, [], term='重', offset=1), id='single')
            partial = dict(item, term='重')
            result = chapter_review(groups, '001.txt', [rule], folder, scanned=True,
                                    extra=[partial], source_hash=text_hash(text))
            self.assertFalse(result['ready'])
            self.assertEqual(result['pending'], 1)

    def test_fixed_names_and_phrases_do_not_block_blue_state(self):
        with tempfile.TemporaryDirectory() as folder:
            text = '柏拉图的模样令人发人深省。'
            Path(folder, '001.txt').write_text(text)
            groups = scan_book_groups(folder)
            self.assertTrue(chapter_review(groups, '001.txt', [], folder, scanned=True, source_hash=text_hash(text))['ready'])
            self.assertFalse(chapter_review(groups, '001.txt', [], folder, scanned=False, source_hash=text_hash(text))['ready'])

    def test_audio_targets_include_saved_missing_chapters_but_not_unchanged_audio(self):
        with tempfile.TemporaryDirectory() as folder:
            book = Path(folder, 'book'); book.mkdir()
            output = Path(folder, 'audio'); output.mkdir()
            for name in ('001.txt', '002.txt', '003.txt', '004.txt'):
                (book/name).write_text('她屏住呼吸。')
            Path(build_output_path(str(output), ['001.txt'], 1)).write_bytes(b'existing')
            Path(build_output_path(str(output), ['003.txt'], 1)).write_bytes(b'unchanged')
            item = literal_findings('她屏住呼吸。', '屏住', '001.txt')[0]
            rule = dict(original_choice_rule(book, item, []), id='shared', use_original=False, replacement='丙住')
            rule.pop('occurrence')
            rules = resolve_rules([rule], '', book)
            pending = {'001.txt': {'changes': [{'line': 1, 'before': '屏住', 'after': '丙住'}]}}
            targets = audio_targets(book, output, pending, rules, '002.txt')
            self.assertEqual({item['source'] for item in targets}, {'001.txt', '002.txt', '004.txt'})
            self.assertEqual(targets[0]['changes'], pending['001.txt']['changes'])
            self.assertTrue(targets[0]['pending_update'])
            self.assertEqual(audio_targets(book, output, {}, [], '003.txt'), [dict(source='003.txt', changes=[])])
            self.assertEqual(audio_targets(book, output, {}, [], '002.txt'), [dict(source='002.txt', changes=[])])


if __name__ == '__main__': unittest.main()
