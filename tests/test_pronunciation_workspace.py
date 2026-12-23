"""读音建议、独立关键词和 Edge 试读的边界。"""
import json
import tempfile
import unittest
from pathlib import Path

from audio_processor import prepare_reading_text
from chapter_rebuild import change_description
from correction_updates import changed_positions
from pronunciation_check import literal_findings
from pronunciation_choices import original_choice_rule
from pronunciation_context import sentence_preview
from pronunciation_guide import MARK, suggested_reading
from pronunciation_keywords import KeywordStore
from pronunciation_manual import find_book_text
from pronunciation_memory import review_history
from pronunciation_preflight import pending_auditions, pending_samples
from pronunciation_scan_dialog import scan_book_groups, sample_review
from pronunciation_store import PronunciationStore, book_key, count_rule_matches, resolve_rules
from pronunciation_workflow import location_decisions


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.book = self.base/'book'
        self.book.mkdir()
        self.rules = PronunciationStore(self.base/'rules.json')
        self.rules.save([])

    def chapter(self, name, text):
        (self.book/name).write_text(text, encoding='utf-8')
        return text

    def test_sample_never_advances_to_the_next_unreviewed_occurrence(self):
        a = self.chapter('110.txt', '他穿着很体面。')
        self.chapter('112.txt', '她穿着整齐。')
        first = literal_findings(a, '穿着', '110.txt')[0]
        choice = original_choice_rule(self.book, first, [], voice='晓晓(女)')
        choice.update(use_original=False, replacement='穿浊', review_engine='Edge')
        self.rules.upsert(choice)
        rules = self.rules.load()
        history = review_history(rules, 'Edge', directory=self.book)
        groups = scan_book_groups(self.book, history=history)
        review = sample_review(groups, rules, self.book, (), history)
        sample = next(row for row in review.samples if row['term']=='穿着')
        self.assertEqual(sample['samples'][0]['source'], '110.txt')
        self.assertTrue(sample['done'])
        self.assertNotIn('穿着', [row['term'] for row in pending_auditions(groups,rules,self.book,(),history)])
        self.assertEqual([review.decisions[it['review_id']][1] for it in sample['items']], ['已核准','未审核'])

    def test_no_hidden_queue_beyond_thirty(self):
        rows = [dict(done=False, remembered=False, id=i) for i in range(36)]
        self.assertEqual(pending_samples(rows), rows)
        rows[1]['done'] = True
        self.assertEqual(len(pending_samples(rows)), 35)

    def test_reselecting_the_first_keyword_keeps_the_same_sample_after_reopen(self):
        self.chapter('110.txt', '他穿着很体面。')
        self.chapter('112.txt', '她穿着整齐。')
        groups = scan_book_groups(self.book)
        first = next(g[0] for g in groups if g[0]['term'] == '穿着')
        path = self.base / 'positions.json'
        KeywordStore(path, self.book, 'Edge').save(first, 1, '穿着很体面')
        keywords = KeywordStore(path, self.book, 'Edge')
        selected = keywords.restore(first)
        choice = original_choice_rule(self.book, selected, [])
        self.rules.upsert(choice)
        review = sample_review(groups, self.rules.load(), self.book, (), {}, keywords=keywords)
        self.assertEqual(review.terms[first['review_id']], '穿着很体面')
        self.assertEqual(review.decisions[first['review_id']], ('原音', '已核准'))
        self.assertFalse([row for row in pending_auditions(
            groups, self.rules.load(), self.book, (), keywords=keywords) if row['term'] == '穿着'])

    def test_position_is_private_and_independent_of_review(self):
        raw = self.chapter('a.txt','她擦着眼泪。她着眼未来。')
        a, b = literal_findings(raw,'着眼','a.txt')
        path = self.base/'positions.json'
        old = self.rules.path.read_bytes()
        KeywordStore(path,self.book,'Edge').save(a,1,'擦着眼泪')
        store = KeywordStore(path,self.book,'Edge')
        restored = store.restore(a)
        self.assertEqual((restored['term'], restored['offset']),('擦着眼泪',1))
        self.assertEqual(store.restore(b), b)
        self.assertEqual(location_decisions([restored],[],self.book)[a['review_id']], ('原音','未审核'))
        self.assertEqual(KeywordStore(path,self.book,'Qwen').restore(a),a)
        self.assertEqual(KeywordStore(path,self.base,'Edge').restore(a),a)
        changed = literal_findings('又'+raw,'着眼','a.txt')[0]
        self.assertEqual(store.restore(changed),changed)
        self.assertNotIn('擦着眼泪',str(json.loads(path.read_text())))
        self.assertEqual(self.rules.path.read_bytes(),old)
        self.assertEqual((self.book/'a.txt').read_text(),raw)

    def test_pending_keyword_only_commits_the_last_selection(self):
        raw = self.chapter('a.txt', '她擦着眼泪。她着眼未来。')
        first, other = literal_findings(raw, '着眼', 'a.txt')
        path = self.base / 'positions.json'
        store = KeywordStore(path, self.book, 'Edge')
        store.save(other, other['offset'], '着眼未来')
        original = path.read_bytes()
        store.stage(first, 1, '擦着')
        store.stage(first, 1, '擦着眼泪')
        self.assertEqual(store.restore(first)['term'], '擦着眼泪')
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(KeywordStore(path, self.book, 'Edge').restore(first), first)
        store.commit()
        reopened = KeywordStore(path, self.book, 'Edge')
        self.assertEqual(reopened.restore(first)['term'], '擦着眼泪')
        self.assertEqual(reopened.restore(other)['term'], '着眼未来')
        self.assertIsNone(store.pending)

    def test_invalid_keyword_file_is_not_overwritten_on_leave(self):
        raw = self.chapter('a.txt', '她擦着眼泪。')
        item, = literal_findings(raw, '着眼', 'a.txt')
        path = self.base / 'positions.json'
        store = KeywordStore(path, self.book, 'Edge')
        store.stage(item, 1, '擦着眼泪')
        path.write_bytes(b'{')
        with self.assertRaises(ValueError):
            store.validate()
        with self.assertRaises(ValueError):
            store.commit()
        self.assertEqual(path.read_bytes(), b'{')
        self.assertEqual(store.restore(item)['term'], '擦着眼泪')

    def test_count_matches_search_even_with_chapter_selection(self):
        for name in ('a.txt','b.txt','c.txt'):
            self.chapter(name,'他握着笔。她握着笔杆。')
        self.assertEqual(count_rule_matches(self.book,'握着笔'),(3,6))
        selected, _=find_book_text(self.book,'握着笔',frozenset(('a.txt','c.txt')))
        self.assertEqual(len(selected),4)
        self.assertEqual(len(find_book_text(self.book,'握着笔',limit=None)[0]),6)

    def test_guide_requires_edge_and_a_supported_context(self):
        for text,term in [('抱着手站起来。','抱着手'),('握着笔，','握着笔')]:
            self.assertEqual(suggested_reading(term,text,0,'Edge'),term.replace('着','着'+MARK))
            self.assertFalse(suggested_reading(term,text,0,'Qwen'))
        for text in ('握着笔杆','握着笔管','抱着手炉','抱着手臂','背着手站在门外','站着装死','擦着眼泪','着手办理'):
            self.assertFalse(suggested_reading(text[:3],text,0,'Edge'))
        sources=[('a.txt','他抱着手站在门口。她握着笔，想了想。')]
        for engine in ('Edge','Qwen'):
            groups=scan_book_groups('', texts=sources, engine=engine)
            terms={r['term'] for r in sample_review(groups,[],self.book,(),{}).samples}
            self.assertEqual(terms & {'抱着手','握着笔'}, {'抱着手','握着笔'} if engine=='Edge' else set())

    def test_guide_respects_legacy_local_exceptions_and_engine(self):
        raw=self.chapter('a.txt','他抱着手站在门外。她抱着手炉。他抱着手站在楼下。')
        first, _, last=literal_findings(raw,'抱着手','a.txt')
        protected=original_choice_rule(self.book,last,[])
        protected['id']='legacy'
        self.rules.path.write_text(json.dumps(dict(version=4,rules=[protected])))
        qwen=PronunciationStore(self.rules.path,'Qwen')
        before=qwen.load()
        text=suggested_reading('抱着手',raw,first['offset'],'Edge')
        guide=dict(id='g',term='抱着手',replacement=text,engine='Edge',edge_guide=True,enabled=True,
                   book=book_key(self.book),voice='晓晓(女)',reading='',validation='测试',sample=raw)
        previous = self.rules.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'Edge'):
            qwen.save([guide])
        self.assertEqual(self.rules.path.read_bytes(), previous)
        self.rules.upsert(guide)
        self.assertEqual(qwen.load(),before)
        self.assertIn(protected,self.rules.load())
        rules=resolve_rules(self.rules.load(),'',self.book)
        self.assertEqual(prepare_reading_text(raw,'',True,rules,source='a.txt'),raw.replace('抱着手',text,1))
        self.assertEqual(sentence_preview(first['context'],rules,self.book,first)[1],first['context'].replace('抱着手',text))
        changes=changed_positions(raw,[],rules,'a.txt')
        self.assertEqual(len(changes),1)
        self.assertEqual(change_description(changes[0]),'抱着手 → 抱着｜手（分词引导）')
        self.assertEqual((self.book/'a.txt').read_text(),raw)
        self.assertEqual(prepare_reading_text(raw,'',True,qwen.load(),source='a.txt'),raw)
        # 不符合「抱着手站…」的地方，原有的相邻词组仍能单独匹配。
        older = dict(id='other', term='手炉', replacement='手庐', enabled=True, book='')
        self.assertIn('抱着手庐', prepare_reading_text(raw, '', True, rules + [older], source='a.txt'))
