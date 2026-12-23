"""Edge 晓晓三轮试听的输入回归，测试不发出网络请求。"""
import json
import tempfile
import unittest
from pathlib import Path

from audio_processor import prepare_reading_text
from correction_updates import changed_positions
from pronunciation_check import literal_findings
from pronunciation_choices import original_choice_rule
from pronunciation_context import sentence_preview
from pronunciation_guide import GUIDE_READINGS, MARK, suggested_reading
from pronunciation_memory import review_history
from pronunciation_scan_dialog import sample_review, scan_book_groups
from pronunciation_store import PronunciationStore, apply_rules, book_key, resolve_rules, validate_rule


# “|” 表示试读的切分位置。「垂着手」是新增的手动试读，尚未验证听感。
CASES = {
    '抹了抹': ('抹了|抹', '他用力抹了抹脸。'),
    '握着笔': ('握着|笔', '他握着笔，迟迟没有动。'),
    '抱着手': ('抱着|手', '她抱着手站在一旁。'),
    '揣着手': ('揣着|手', '他揣着手，站在廊下等人。', '老李揣着手往屋里走。', '天冷了，他就这么揣着手。'),
    '垂着手': ('垂着|手', '她垂着手，低声说。', '他垂着手。'),
    '垂着眼': ('垂着|眼', '小姑娘垂着眼，一声不吭。', '她垂着眼小声答应了。', '他还是垂着眼。'),
    '眯着眼': ('眯着|眼', '她眯着眼，朝窗外望去。', '她眯着眼看了好一会儿。', '他只好眯着眼睛。'),
    '行了行了': ('行了|行了', '行了行了，别再说了。', '行了行了！这事就到这儿吧。', '哎呀，行了行了，我自己来。', '他说：“行了行了。”'),
    '配给': ('配|给', '你打算把她配给谁？', '她到底会被配给哪个人家呢？',
           '媒人想把她配给邻村的木匠。', '她不肯被配给一个素未谋面的人。'),
    '许配给': ('许配|给', '父亲早已把她许配给了城里的书生。'),
    '一行人名': ('一航人名', '纸上只写了一行人名。'),
    '干一行爱一行': ('干一航爱一航', '师父常说，干一行爱一行。'),
    '重重难关': ('崇崇难关', '他们一起闯过了重重难关。'),
}


def guide(term):
    return dict(id=term, term=term, replacement=CASES[term][0].replace('|', MARK),
                engine='Edge', edge_guide=True, enabled=True, book='', reading='',
                voice='晓晓(女)', sample=CASES[term][1], validation='测试')


class GuideTests(unittest.TestCase):
    def test_edge_only_explicit_recommendations(self):
        self.assertEqual(set(CASES), set(GUIDE_READINGS))
        for term, (expected, *examples) in CASES.items():
            rule = guide(term)
            validate_rule(rule)
            for text in examples:
                with self.subTest(text=text):
                    offset = text.index(term)
                    self.assertEqual(suggested_reading(term, text, offset, 'Edge'), expected.replace('|', MARK))
                    self.assertFalse(suggested_reading(term, text, offset, 'Qwen'))
                    self.assertEqual(apply_rules(text, []), text)
                    self.assertEqual(apply_rules(text, [rule]), text.replace(term, rule['replacement']))
            with self.assertRaises(ValueError):
                validate_rule(dict(rule, replacement='任意文字'))
            with self.assertRaises(ValueError):
                validate_rule(dict(rule, engine='Qwen'))

    def test_counterexamples_unchanged_in_whole_book(self):
        text = ('抱着手炉，握着笔杆，握着笔管，握着手电筒，揣着手帕，揣着手机。'
                '垂着眼皮，眯着眼皮，擦着眼泪，背着手站在门口，站着装死。垂着手臂。垂着手腕。'
                '战时实行物资配给制度。粮食实行配给制。食盐实行定量配给。'
                '把物资配给某个人。粮食被配给哪个人家？分配给谁？给她配给粮食。'
                '她被配给了一袋米。允许配给居民。把她配给的物资送走。眯着眼缝。'
                '一行人走来。李某一行人名叫小张。干一行。爱一行。困难重重。重重地摔倒。重重叹气。')
        self.assertEqual(apply_rules(text, [guide(t) for t in CASES]), text)
        for term in CASES:
            if term in text:
                self.assertFalse(suggested_reading(term, text, text.index(term), 'Edge'), term)

    def test_shared_guide_preview_and_audio_updates_use_full_context(self):
        raw = '打算把她配给谁？食盐实行定量配给。她被配给邻村的木匠。'
        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp)
            source = '001.txt'
            path = book/source
            path.write_text(raw, encoding='utf-8')
            first, supply, last = literal_findings(raw, '配给', source)
            protected = original_choice_rule(book, last, [])
            protected['id'] = 'legacy'
            store = PronunciationStore(book/'rules.json')
            store.path.write_text(json.dumps(dict(version=4, rules=[protected])))
            qwen = PronunciationStore(store.path, 'Qwen')
            before = qwen.load()
            store.upsert(dict(guide('配给'), book=book_key(book)))
            rules = resolve_rules(store.load(), '', book)
            self.assertIn(protected, rules)
            self.assertEqual(qwen.load(), before)
            output = prepare_reading_text(raw, '', True, rules, source=source)
            self.assertEqual(output, raw.replace('配给', '配'+MARK+'给', 1))
            self.assertEqual(len(changed_positions(raw, before, rules, source)), 1)
            for item, expected in [(first, '配'+MARK+'给'), (supply, '配给'), (last, '配给')]:
                trimmed = dict(item, context='配给', context_offset=0)
                self.assertEqual(sentence_preview('配给', rules, book, trimmed)[1], expected)
            self.assertEqual(path.read_text(encoding='utf-8'), raw)

    def test_full_phrase_without_losing_manual_or_previous_targets(self):
        text = '她眯着眼睛。她垂着手，低声说。写了一行人名。干一行爱一行。重重难关。'
        raw = [('001.txt', text)]
        groups = scan_book_groups('', texts=raw)
        review = sample_review(groups, [], '', (), {})
        self.assertEqual([i['term'] for i in review.items], ['一行人名', '干一行爱一行', '重重难关'])
        self.assertEqual(len(literal_findings(text, '一行')), 3)
        qwen = sample_review(scan_book_groups('', texts=raw, engine='Qwen'), [], '', (), {})
        self.assertEqual([i['term'] for i in qwen.items], ['一行']*3 + ['重重'])
        older = dict(id='old', term='干一行', replacement='干一航', enabled=True, book='')
        review = sample_review(groups, [older], '', (), {})
        self.assertEqual([i['term'] for i in review.items], ['一行人名', '干一行', '一行', '重重难关'])
        self.assertEqual(review.decisions[review.items[2]['review_id']][1], '未审核')

    def test_marriage_history_does_not_flag_rationing(self):
        rule = dict(guide('配给'), review_engine='Edge',
                    origin=dict(book='other', source='001.txt', raw_hash='0'*64, raw_offset=4))
        history = review_history([rule], 'Edge', directory='')
        texts = [('a.txt', '物资配给制度。把她配给谁？')]
        groups = scan_book_groups('', texts=texts, history=history)
        rows = sample_review(groups, [rule], '', (), history).samples
        self.assertEqual([(r['usage'], r['samples'][0]['context'], r['done']) for r in rows],
                         [('婚配', '把她配给谁？', True)])
