"""成对检查错误词界与合法词组。只测试候选，不以参考拼音推断引擎误读。"""
import unittest

from pronunciation_check import literal_findings
from pronunciation_lexicon import review_findings
from pronunciation_memory import review_history
from pronunciation_scan_dialog import scan_book_groups, sample_review
from pronunciation_workflow import chapter_review, origin_for


# 每组的短词在左列语境中横跨两个词。相同的短词也必须能在其他语境中保留。
CROSSED = {
    '着眼': '擦着眼泪 眨巴着眼睛 揉着眼睛 拭着眼角 含着眼泪 流着眼泪 瞪着眼睛 '
          '眯着眼 闭着眼睛 睁着眼望着他 盯着眼前的人 听着听着眼圈红了 '
          '她说着眼眶就红了 斜着眼看人 红着眼眶 使着眼色 瞧着眼熟 垂着眼帘',
    '着手': '拿着手电筒 扶着手杖 摇着手帕 捧着手炉 盯着手表 看着手心 挥着手告别 '
          '攥着手绢 摆着手说 拉着手走 颤着手指向门口 抖着手去接 牵着手往前走 '
          '抱着手臂 绞着手指 揣着手 逼着手，垂着头 他搓着手走来 忙着手里的活 她垂着手，低声说',
    '着笔': '握着笔管 攥着笔不放 捏着笔杆 拿着笔记本 她提着笔写信 他握着笔，想了想',
    '着火': '看着火车进站 举着火把 望着火光 盯着火焰 拿着火钳 憋着火气 烤着火炉 借着火光读书',
    '着装': '他站着装死 她笑着装傻 他忙着装箱',
    '着落': '看着落叶 对着落花 望着落日',
    '着重': '背着重物 带着重礼',
    '执着': '他执着酒壶倒酒 她执着茶壶添水',
    '沉着': '沉着脸不说话 他阴沉着一张脸 她低沉着嗓子说话',
}

GENUINE = {
    '着眼': '着眼未来 着眼当下 要着眼全局 我们应着眼长远 把握着眼前的机会，仍要着眼未来',
    '着手': '着手办理 立即着手调查 从这里着手 决定着手解决 我们正着手准备 我开始着手处理',
    '着笔': '从细处着笔 从何处着笔 在此着笔 文章从这里着笔',
    '着火': '厨房着火了 仓库着火了 看见房子着火 他跑进着火的屋子 当心着火',
    '着装': '着装整齐 注意着装 她着装得体',
    '着落': '有了着落 总算有着落了 尚无着落',
    '着重': '着重介绍 应当着重说明 讨论时着重分析',
    '执着': '他十分执着 她对音乐很执着 这种执着令人感动',
    '沉着': '沉着冷静 保持沉着 他沉着应对',
    '着想': '为他着想 替孩子着想',
    '睡着': '宝宝睡着了 她已睡着 千万别睡着',
    '找着': '终于找着了 他找着钥匙了',
    '着凉': '小心着凉 别着凉了',
    '着急': '不要着急 他也着急了',
    '着陆': '飞机着陆 安全着陆',
    '着数': '还有什么着数 他的着数很多',
    '棋高一着': '还是他棋高一着',
}


# 第二轮在独立句子里发现的漏判，保留真实句式和同形词对照。
ADDITIONAL = {
    '着眼': (['他眯缝着眼打量我', '小姑娘噙着眼泪跑开', '她看着眼镜发愣'], ['政策应着眼全局']),
    '着手': (['她用力搂着手里的玩具', '他捂着手腕不敢动', '他靠着手艺挣钱', '我看着手机上的时间'],
           ['张师傅开始着手制定计划']),
    '着火': (['人们围着火堆跳舞', '大家等着火车开过来', '士兵们扛着火枪列队'], ['他们发现草垛着火了']),
    '着笔': (['桌上摊着笔记', '他转着笔发呆'], ['从哪里着笔才好']),
    '着落': (['她望着落霞出神'], ['这次总该有个着落了']),
    '着重': (['他背着重担下山'], ['办事必须着重考虑安全']),
    '着装': (['她忙着装货'], ['他很在意自己的着装']),
    '着风': (['听着风声入眠'], []),
    '穿着': (['刚才她穿着一双靴子'], ['她一直很在意自己的穿着。']),
    '沉着': ([], ['不管出了什么事都要沉着']),
    '着想': ([], ['你还要为自己着想']),
    '睡着': ([], ['他怎么还没睡着']),
    '着凉': ([], ['衣领别敞开，容易着凉']),
    '妙着': ([], ['老将也有如此妙着']),
    '着陆': ([], ['他在等最后一架飞机着陆']),
    '一着妙棋': ([], ['他刚才真是下了一着妙棋']),
}


class ZheBoundaryTests(unittest.TestCase):
    def test_particle_is_not_the_beginning_of_a_dictionary_word(self):
        for term, sentences in CROSSED.items():
            for text in sentences.split():
                with self.subTest(text=text):
                    self.assertNotIn(term, [it['term'] for it in review_findings(text, corrected_phrases=[term])])
                    self.assertEqual(len(literal_findings(text, term)), 1)

    def test_real_words_are_still_found_at_the_right_offset(self):
        for term, sentences in GENUINE.items():
            for text in sentences.split():
                with self.subTest(text=text):
                    self.assertEqual([it['offset'] for it in review_findings(text) if it['term'] == term],
                                     [text.rindex(term)])

    def test_visible_candidates_on_additional_sentences(self):
        for term, (excluded, included) in ADDITIONAL.items():
            for sentence in excluded + included:
                with self.subTest(text=sentence):
                    groups = scan_book_groups('', texts=[('a.txt', sentence)])
                    rev = sample_review(groups, [], '', [], {})
                    self.assertEqual(any(it['term'] == term for it in rev.items), sentence in included)

    def test_four_readings_have_references_not_automatic_replacements(self):
        text = '他揣着手等候。着手调查。她睡着了。真是一着好棋！一着妙棋。一着不慎。'
        items = {it['term']: it for it in review_findings(text)}
        for term, reading in [('揣着手', 'zhe'), ('着手', 'zhuó'), ('睡着', 'zháo'),
                              ('一着好棋', 'zhāo'), ('一着妙棋', 'zhāo'), ('一着不慎', 'zhāo')]:
            with self.subTest(term=term):
                it = items[term]
                self.assertEqual(it['suggested_reading'].split()[term.index('着')], reading)
                self.assertFalse(it['candidate_context'])
                self.assertEqual(it['offset'], text.rindex(term))
        self.assertNotIn('揣着手', [it['term'] for it in review_findings('揣着手帕')])

    def test_filter_cannot_hide_real_position_or_resurrect_false_word_from_history(self):
        text = '他拿着手电筒，准备着手检查。他戴着手套。'
        history = {('着手', ''): (0, 1)}
        groups = scan_book_groups('', texts=[('a.txt', text)], history=history)
        rev = sample_review(groups, [], '', [], history)
        positions = [i['offset'] for i in rev.items if i['term'] == '着手']
        self.assertEqual(positions, [text.index('着手检查')])
        self.assertEqual([r['samples'][0]['offset'] for r in rev.samples], positions)
        self.assertEqual(len(literal_findings(text, '着手')), 3)
        self.assertEqual(len(literal_findings(text, '着')), 3)

    def test_position_survives_only_while_the_full_rule_applies(self):
        text = '他握着笔管。次日又握着笔管。'
        groups = scan_book_groups('', texts=[('a.txt', text)])
        first = literal_findings(text, '握着笔管', 'a.txt')[0]
        rule = dict(id='rule', term='握着笔管', replacement='握着笔管', book='', enabled=True,
                    use_original=True, origin=origin_for(first, ''), voice='test')
        for records in ([], [rule], [dict(rule, enabled=False)], []):
            rev = sample_review(groups, records, '', [], {})
            expected = [('握着笔管', '已核准'), ('握着笔管', '遵循记录')] if records == [rule] else []
            self.assertEqual([(it['term'], rev.decisions[it['review_id']][1]) for it in rev.items], expected)
            self.assertFalse(rev.samples)

    def test_reviewed_short_crossing_does_not_teach_the_other_meaning(self):
        text = '他握着笔管。'
        item = literal_findings(text, '着笔', 'a.txt')[0]
        rule = dict(id='rule', term='着笔', replacement='这笔', book='', enabled=True,
                    sample=text, origin=origin_for(item, ''), review_engine='Edge')
        self.assertFalse(review_history([rule], 'Edge', directory=''))

    def test_attire_has_one_sample_and_never_counts_clothing_actions(self):
        text = '她穿着一件外套。他穿着朴素的衣裳。她的穿着很得体。他穿着整齐。'
        groups = scan_book_groups('', texts=[('a.txt', text)])
        rev = sample_review(groups, [], '', [], {})
        self.assertEqual([r['usage'] for r in rev.samples], ['衣着打扮'])
        row = rev.samples[0]
        self.assertEqual(row['reading'], 'chuān zhuó')
        self.assertEqual(len(row['samples']), 1)
        self.assertEqual([i['offset'] for i in row['items']], [text.index('穿着很'), text.index('穿着整')])
        self.assertEqual(chapter_review(groups, 'a.txt', [], '')['pending'], 2)
        rules = [dict(id=str(i), term='穿着', replacement='穿着', use_original=True, book='', enabled=True,
                      origin=origin_for(item, ''), sample=item['context'], review_engine='Edge')
                 for i, item in enumerate(row['items'])]
        history = review_history(rules, 'Edge', directory='')
        self.assertEqual(history, {('穿着', '衣着打扮'): (2, 0)})
        self.assertTrue(sample_review(groups, [], '', [], history).samples[0]['remembered'])
        self.assertFalse(review_history(rules, 'Qwen', directory=''))
