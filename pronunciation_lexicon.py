"""本地词组读音参考：最长词组匹配，只生成核对线索，不建立纠音规则。"""
from functools import lru_cache
import re

from pypinyin import phrases_dict, pinyin_dict
from pypinyin.contrib.tone_convert import to_normal
from pronunciation_boundaries import crosses_known_word
from pronunciation_memory import CONTEXT_WORDS, usage_key
from pronunciation_usage import crosses_usage_boundary
from pronunciation_zhe import CHESS_READINGS, attire_usage, crosses_zhe_boundary, particle_phrase

_END = ''
# 常用虚词及连读变调不适合按单字本调差异召回。
_GRAMMATICAL = set('一不的地得了么吗吧啊呢子个为')
# 同一短词有多种常见语境，交给现有语境规则或用户选句处理。
_MEANINGFUL_TONES = set('好恶强重数中干差薄供')


@lru_cache(maxsize=1)
def phrase_trie():
    trie = {}
    for word, syllables in phrases_dict.phrases_dict.items():
        if not 2 <= len(word) <= 8 or not re.fullmatch(r'[\u3400-\u9fff]+', word):
            continue
        reading = None
        if word not in CONTEXT_WORDS and len(syllables) == len(word) and all(len(s) == 1 for s in syllables):
            choices = [s[0] for s in syllables]
            changed = any(char not in _GRAMMATICAL and ',' in pinyin_dict.pinyin_dict.get(ord(char), '')
                          and sound != pinyin_dict.pinyin_dict[ord(char)].split(',')[0]
                          and (to_normal(sound) != to_normal(pinyin_dict.pinyin_dict[ord(char)].split(',')[0])
                               or char in _MEANINGFUL_TONES)
                          for char, sound in zip(word, choices))
            if changed:
                reading = ' '.join(choices)
        node = trie
        for char in word:
            node = node.setdefault(char, {})
        node[_END] = reading
    for word, reading in CHESS_READINGS.items():
        node = trie
        for char in word:
            node = node.setdefault(char, {})
        node[_END] = reading
    return trie


def lexicon_findings(text, source='', occupied=(), cancel=None, *, keep_positions=False):
    from pronunciation_check import _finding, _attach_source
    trie = phrase_trie()
    blocked = set(occupied)
    findings, start = [], 0
    while start < len(text):
        if cancel is not None and cancel.is_set():
            return []
        node, end, longest = trie, start, None
        while end < len(text) and text[end] in node:
            node = node[text[end]]
            end += 1
            if _END in node:
                longest = end, node[_END]
        if longest is None:
            start += 1
            continue
        end, reading = longest
        if crosses_known_word(text, start, end):
            start += 1
            continue
        word = text[start:end]
        if word == '穿着' and attire_usage(text, start):
            reading = 'chuān zhuó'
        adjusted = particle_phrase(text, start, end)
        if adjusted:
            start, end, reading = adjusted
        elif (('着' in word and crosses_zhe_boundary(text, start, end))
              or crosses_usage_boundary(word, text, start)):
            if keep_positions and reading and not any(i in blocked for i in range(start, end)):
                # 保留旧版定位编号，供已有核准记录重新定位。无记录时不显示、不抽样。
                anchor = _finding(text, source, start, end, '', '', '')
                anchor.update(category='词典参考', record_only=True)
                findings.append(anchor)
            start += 1
            continue
        if reading and not any(index in blocked for index in range(start, end)):
            finding = _finding(text, source, start, end, reading, '本地词典的词组读音；需结合原句试听核对', '')
            finding['category'] = '词典参考'
            if word == '穿着':
                finding.update(category='词组建议', reason='衣着打扮', reference='原句中的衣着用法')
            elif adjusted or word in CHESS_READINGS:
                finding['reference'] = '本地搭配规则'
            else:
                finding['reference'] = 'pypinyin 0.55.0 本地词组数据'
            findings.append(finding)
        start = end
    return _attach_source(text, source, findings)


def review_findings(text, source='', cancel=None, corrected_phrases=(), *, keep_positions=False):
    from pronunciation_check import scan_text, literal_findings
    known = scan_text(text, source, include_characters=False)
    for item in known:
        if crosses_usage_boundary(item['term'], text, item['offset']):
            item['record_only'] = True
    if not keep_positions:
        known = [item for item in known if not item.get('record_only')]
    occupied = {index for item in known for index in range(item['offset'], item['offset']+len(item['term']))}
    extra = lexicon_findings(text, source, occupied, cancel, keep_positions=keep_positions)
    findings = known + extra
    if corrected_phrases:
        existing = {(item['offset'], item['term']) for item in findings}
        for term in corrected_phrases:
            if cancel is not None and cancel.is_set():
                return []
            if term not in text:
                continue
            for item in literal_findings(text, term, source):
                start = item['offset']
                end = start + len(term)
                if ((start, term) in existing or crosses_known_word(text, start, end)
                        or crosses_usage_boundary(term, text, start) or crosses_zhe_boundary(text, start, end)):
                    continue
                item.update(category='历史纠音', reason='曾在当前引擎纠正过这个搭配')
                findings.append(item)
    return sorted(findings, key=lambda item: item['offset'])


def representative_items(items, count=3):
    """优先取不同章节和不同例句，随后仍保留所有可定位位置。"""
    chosen, seen_sources, seen_contexts = [], set(), set()
    for different_source in (True, False):
        for item in items:
            if item in chosen or item['context'] in seen_contexts:
                continue
            if different_source and item['source'] in seen_sources:
                continue
            chosen.append(item)
            seen_sources.add(item['source'])
            seen_contexts.add(item['context'])
            if len(chosen) == count:
                break
        if len(chosen) == count:
            break
    ids = {item['review_id'] for item in chosen}
    return chosen + [item for item in items if item['review_id'] not in ids]


def audition_groups(groups, states, limit=30, memories=(), voice='', contextual_only=False, history=None):
    """按词和参考读法归类；默认语境抽查每组一条，其余位置仍可查看。"""
    from pronunciation_review import finding_is_clear
    from hashlib import sha256
    from pronunciation_memory import remembered_original
    history = history or {}
    buckets = {}
    covered = {}
    if contextual_only and history:
        # 曾经纠正过完整搭配时，不再为其中的短词重复抽样。
        for group in groups:
            for item in group:
                if not item.get('record_only') and history.get((item['term'], usage_key(item)), (0, 0))[1]:
                    length = len(item['term'])
                    for i in range(length):
                        pos = item['source'], item['offset'] + i
                        covered[pos] = max(covered.get(pos, (0, 0)), (length - i, length))
    for group in groups:
        for item in group:
            if item.get('record_only'):
                continue
            term, reading = item['term'], item['suggested_reading']
            if contextual_only:
                usage = usage_key(item)
                risk = history.get((term, usage), (0, 0))[1]
                if not risk and (not usage or item['category'] in ('词典参考', '历史纠音')):
                    continue
                remaining, length = covered.get((item['source'], item['offset']), (0, 0))
                if length > len(term) and remaining >= len(term):
                    continue
                key = (term, reading, usage)
            else:
                if finding_is_clear(item):
                    continue
                key = (term, reading)
            buckets.setdefault(key, []).append(item)
    rows = []
    for key, items in buckets.items():
        sample_limit = 1 if contextual_only else 3
        if contextual_only:
            originals, corrections = history.get((key[0], key[2]), (0, 0))
        # 用正文顺序固定代表句，核准后不再为同一用法递补其他句子。
        ordered = representative_items(items, count=sample_limit)
        count = min(sample_limit, len({item['context'] for item in items}))
        samples = []
        for item in ordered[:count]:
            target = item['context_offset']
            left, right = max(0, target-24), min(len(item['context']), target+len(item['term'])+40)
            sample = dict(item, context=item['context'][left:right], context_offset=target-left)
            if sample['candidate_context']:
                sample['candidate_context'] = sample['candidate_context'][left:right]
            samples.append(sample)
        done = all(states.get(item['review_id'], '未核对') != '未核对' for item in samples)
        remembered = bool(memories and samples) and all(remembered_original(item, memories, voice) for item in samples)
        word, reading = key[:2]
        if contextual_only:
            remembered = bool(reading and key[2] and originals >= 2 and not corrections)
            priority = (-corrections, bool(reading), -len(items), word, reading, key[2])
        else:
            # 较长搭配与多个非默认字音优先；不预测 TTS 的实际读法。
            differences = sum(to_normal(sound) != to_normal(pinyin_dict.pinyin_dict.get(ord(char), '').split(',')[0])
                              for char, sound in zip(word, reading.split()))
            explicit = any(item['category'] == '词组建议' for item in items)
            priority = (not explicit, -differences, -min(len(word), 4), -len(items), word, reading)
        rows.append(dict(id='word-'+sha256('\0'.join(key).encode()).hexdigest(), term=word, reading=reading,
                         usage=key[2] if contextual_only else '', items=ordered, samples=samples,
                         done=done, remembered=remembered, priority=priority))
    rows.sort(key=lambda row: (row['done'] or row['remembered'], row['priority']))
    return rows[:limit] if limit else rows
