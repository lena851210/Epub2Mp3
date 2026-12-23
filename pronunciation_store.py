"""本地纠音词库：词组字面匹配、音色仅作试听记录、当前书优先，原子保存。"""
import json
import os
import re
import tempfile
from copy import deepcopy
from pathlib import Path
from uuid import uuid4
from hashlib import sha256
from pronunciation_boundaries import crosses_known_word
from pronunciation_guide import GUIDE_PATTERNS, GUIDE_READINGS, split_readings
from pronunciation_usage import CONTEXT_WORDS, USAGES, confirmable_usage, split_usage, usage_at


def text_hash(text):
    return sha256(text.encode('utf-8')).hexdigest()


def rule_key(rule):
    position = rule.get('occurrence')
    if not position and rule.get('match_usage'):
        return rule['term'], rule['book'], rule['match_usage']
    return (rule['term'], rule['book'], position['source'], position['raw_hash'], position['raw_offset']) if position else (rule['term'], rule['book'])


def is_single_hanzi(term):
    return len(term) == 1 and '\u4e00' <= term <= '\u9fff'


def validate_synthesis_rules(rules):
    for rule in rules:
        if rule['enabled'] and is_single_hanzi(rule['term']) and not rule.get('occurrence'):
            raise ValueError(f'“{rule["term"]}”是单字全书替换，请在词库改为“仅此处”或停用，避免误改其他读法。')


def book_key(directory):
    return str(Path(directory).expanduser().resolve()) if directory else ""


def book_rules(rules, directory):
    """纠音记录、建议和可选读法使用同一书籍边界。"""
    current = book_key(directory)
    return [rule for rule in rules if not rule['book'] or rule['book'] == current]


def builtin_rules():
    return [{"id": "hold-breath", "term": "屏住", "replacement": "丙住",
             "reading": "bǐng zhù", "voice": "zh-CN-YunjianNeural", "book": "",
             "enabled": True, "sample": "她屏住呼吸，静静地听着门外的动静。",
             "validation": "内置：五个上下文人工试听，2026-10-15"}]


def validate_position(position):
    if not isinstance(position, dict):
        raise ValueError('纠音位置无效')
    source = position.get('source')
    if not isinstance(source, str) or Path(source).name != source or not source.lower().endswith('.txt'):
        raise ValueError('纠音位置的章节无效')
    for name in ('raw_hash', 'prepared_hash'):
        if not isinstance(position.get(name), str) or not re.fullmatch('[0-9a-f]{64}', position[name]):
            raise ValueError('纠音位置的正文校验无效')
    for name in ('raw_offset', 'prepared_offset'):
        if type(position.get(name)) is not int or position[name] < 0:
            raise ValueError('纠音位置无效')


def validate_rule(rule):
    if 'engine' in rule and rule['engine'] not in ('Edge', 'Qwen'):
        raise ValueError('纠音记录的朗读引擎无效')
    for key in ("id", "term", "replacement", "reading", "voice", "book", "sample", "validation"):
        if not isinstance(rule.get(key), str):
            raise ValueError(f"词条字段不完整：{key}")
    if not rule["id"] or not rule["term"].strip() or not rule["replacement"].strip():
        raise ValueError("原词与朗读替代文字不能为空")
    if rule.get('edge_guide'):
        if rule.get('engine') != 'Edge' or rule['replacement'] != GUIDE_READINGS.get(rule['term']):
            raise ValueError('推荐读法仅用于 Edge 的完整词组。')
    if rule.get('edge_split'):
        if (rule.get('engine') != 'Edge' or rule.get('edge_guide')
                or rule['replacement'] not in split_readings(rule['term'])):
            raise ValueError('手动分词需要在 Edge 原词中选择一个切分位置。')
        if not rule.get('occurrence'):
            term = rule['term']
            if len(term) < 2 or (term in CONTEXT_WORDS and term not in USAGES):
                raise ValueError('单字或用法不明的词不能共享分词，请选择完整搭配。')
            if term in USAGES and not rule.get('match_usage'):
                raise ValueError('共享分词需要指定适用语境。')
    if 'match_usage' in rule:
        if (rule.get('engine') != 'Edge' or rule.get('occurrence')
                or not isinstance(rule['match_usage'], str)
                or rule['match_usage'] not in USAGES.get(rule['term'], ())):
            raise ValueError('共享记录的适用语境无效。')
    if 'confirmed_positions' in rule:
        positions = rule['confirmed_positions']
        if not rule.get('match_usage') or not isinstance(positions, list) or not positions:
            raise ValueError('手动确认的用法需要对应的共享记录。')
        for pos in positions:
            validate_position(pos)
            if (not isinstance(pos.get('book'), str) or not pos['book']
                    or (rule['book'] and pos['book'] != rule['book'])):
                raise ValueError('手动确认的用法与书籍不符。')
    if 'split_fallback_ids' in rule:
        ids = rule['split_fallback_ids']
        if (not (rule.get('edge_split') or rule.get('confirmed_positions')) or not rule.get('match_usage') or rule['book']
                or not isinstance(ids, list) or not all(isinstance(i, str) and i for i in ids)):
            raise ValueError('共享分词的原记录编号无效。')
    original = rule.get('use_original', False)
    if type(original) is not bool:
        raise ValueError('原文选择状态无效')
    if original and rule['replacement'] != rule['term']:
        raise ValueError('保留原文必须保留原文字词')
    if original and not rule.get('occurrence'):
        from pronunciation_memory import shared_phrase_error
        if not rule.get('match_usage') and shared_phrase_error(rule['term']):
            raise ValueError('保留原音的共享记录需要完整、读法明确的搭配')
    origin = rule.get('origin')
    if origin is not None:
        if (not isinstance(origin, dict) or not isinstance(origin.get('book'), str)
                or not isinstance(origin.get('source'), str) or Path(origin['source']).name != origin['source']
                or type(origin.get('line')) is not int or origin['line'] < 1
                or type(origin.get('raw_offset')) is not int or origin['raw_offset'] < 0
                or not isinstance(origin.get('raw_hash'), str)
                or not re.fullmatch('[0-9a-f]{64}', origin['raw_hash'])):
            raise ValueError('纠音记录出处无效')
    if 'alternative' in rule and (not isinstance(rule['alternative'], str) or len(rule['alternative']) > 160):
        raise ValueError('备用读法无效')
    if rule['term'] == rule['replacement'] and not original:
        raise ValueError("原词和替代文字相同，无需纠音")
    if len(rule['term']) > 80 or len(rule['replacement']) > 160 or len(rule['sample']) > 500:
        raise ValueError("词组或例句过长；例句最多 500 字")
    if not rule['voice'] or not rule['validation']:
        raise ValueError("词条的保存记录或试听音色信息缺失")
    if type(rule.get('enabled')) is not bool:
        raise ValueError("词条启用状态无效")
    if 'merged_into' in rule:
        target = rule['merged_into']
        if (not isinstance(target, dict) or not isinstance(target.get('id'), str) or not target['id']
                or not isinstance(target.get('term'), str) or not 2 <= len(target['term']) < len(rule['term'])
                or type(target.get('offset')) is not int or target['offset'] < 0
                or not rule['term'].startswith(target['term'], target['offset'])
                or rule['enabled'] or rule.get('occurrence') or not rule['book']):
            raise ValueError('已合并的纠音记录无效，请检查词库备份。')
    position = rule.get('occurrence')
    if position is not None:
        if not isinstance(position, dict) or not rule['book']:
            raise ValueError('仅此处纠音必须绑定本书的位置')
        validate_position(position)


class PronunciationStore:
    def __init__(self, path, engine='Edge'):
        self.path = Path(path)
        if engine not in ('Edge', 'Qwen'):
            raise ValueError('未知朗读引擎')
        self.engine = engine

    def load(self):
        return [r for r in self._load_all() if r.get('engine', self.engine) == self.engine]

    def _load_all(self):
        if not self.path.exists():
            return builtin_rules()
        data = json.loads(self.path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or data.get('version') not in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10) or not isinstance(data.get('rules'), list):
            raise ValueError('纠音词库格式无效，请保留文件并检查备份')
        rules = data['rules']
        for rule in rules:
            validate_rule(rule)
        if len({r['id'] for r in rules}) != len(rules):
            raise ValueError('纠音词库存在重复编号')
        # 旧版同一词组可能按音色重复保存；相同处理合并，有冲突则保留文件并报错。
        merged = {}
        for rule in rules:
            key = rule.get('engine'), rule_key(rule)
            previous = merged.get(key)
            if previous and (previous['replacement'], previous['enabled']) != (rule['replacement'], rule['enabled']):
                raise ValueError('旧词库存在同词不同音色的冲突规则，请先备份并整理：' + rule['term'])
            merged[key] = rule
        return list(merged.values())

    def save(self, rules):
        # 先加载以验证原文件，损坏时不静默覆盖。
        stored = self._load_all()
        rules = list(rules)
        for rule in rules:
            validate_rule(rule)
            if (rule.get('edge_guide') or rule.get('edge_split') or rule.get('match_usage')) and self.engine != 'Edge':
                raise ValueError('推荐读法仅可保存到 Edge。')
        # 旧记录继续共享。首次在某个引擎修改或删除时，另一边保留原有读法。
        other = 'Qwen' if self.engine == 'Edge' else 'Edge'
        previous = {r['id']: r for r in stored if 'engine' not in r}
        unchanged = {r['id'] for r in rules if r == previous.get(r['id'])}
        rules = [dict(r, engine=self.engine) if r['id'] not in unchanged else r
                 for r in rules]
        rules.extend(r for r in stored if r.get('engine') == other)
        rules.extend(dict(r, id=uuid4().hex, engine=other) for r in previous.values() if r['id'] not in unchanged)
        if len({r['id'] for r in rules}) != len(rules):
            raise ValueError('词条编号重复')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        version = 4 if any(rule.get('use_original') for rule in rules) else 3
        if any(rule.get('use_original') and not rule.get('occurrence') for rule in rules):
            version = 5
        if any('engine' in rule for rule in rules):
            version = 6
        # 旧程序无法识别按用法限定的共享范围，不能让它当普通的全词替换处理。
        if any(r.get('match_usage') or r.get('edge_split') or
               (r.get('edge_guide') and r['term'] == '抹了抹') for r in rules):
            version = 7
        if any(r.get('edge_split') and not r.get('occurrence') for r in rules):
            version = 8
        # 旧版会让停用的长词阻挡短词。只有用户明确合并后才升级并备份。
        if any(r.get('merged_into') for r in rules):
            version = 9
        if any(r.get('confirmed_positions') for r in rules):
            version = 10
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding='utf-8'))
            version = max(version, data['version'])
            if data['version'] < version:
                backup = self.path.with_name(self.path.name + f'.v{data["version"]}.bak')
                if backup.exists() and backup.read_bytes() != self.path.read_bytes():
                    backup = self.path.with_name(self.path.name + f'.v{data["version"]}.{uuid4().hex[:8]}.bak')
                if not backup.exists():
                    with backup.open('xb') as stream:
                        stream.write(self.path.read_bytes())
        fd, name = tempfile.mkstemp(prefix='.pronunciation-', dir=self.path.parent)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump({'version': version, 'rules': rules}, stream, ensure_ascii=False, indent=2)
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def upsert(self, rule, replacing=None, *, superseded=()):
        rule = deepcopy(rule)
        rule['id'] = rule.get('id') or uuid4().hex
        validate_rule(rule)
        validate_synthesis_rules([rule])
        rules = self.load()
        rule['engine'] = self.engine
        replaced = {rule['id'], replacing, *superseded}
        rules = [r for r in rules if r['id'] not in replaced]
        if any(rule_key(r) == rule_key(rule) for r in rules):
            raise ValueError('同一书籍范围已有此词，请编辑已有词条')
        rules.append(rule)
        self.save(rules)
        return rule['id']

    def delete(self, identity):
        rules = self.load()
        removed = next((rule for rule in rules if rule['id'] == identity), None)
        if removed is None:
            raise ValueError('词条已不存在，请刷新词库。')
        self.save([rule for rule in rules if rule['id'] != identity])
        return deepcopy(removed)

    def restore(self, rule):
        rules = self.load()
        if any(item['id'] == rule['id'] or rule_key(item) == rule_key(rule) for item in rules):
            raise ValueError('已有相同词条，未覆盖当前词库。')
        # 恢复原有记录，包括可读取但尚待收窄的旧单字规则；合成入口仍校验启用范围。
        self.save(rules + [dict(rule, engine=self.engine)])


def resolve_rules(rules, voice, directory=''):
    """本书同词覆盖通用规则；停用本书规则也可屏蔽通用规则。"""
    # voice 参数保留供旧调用兼容；词条中的 voice 仅记录试听音色。
    key = book_key(directory)
    selected = {}
    for scope in ('', key) if key else ('',):
        for rule in rules:
            if rule['book'] == scope:
                identity = rule_key(rule) if rule.get('occurrence') else (rule['term'], rule.get('match_usage'))
                if rule.get('merged_into'):
                    # 只在本书让位给短词，不能让原先被覆盖的跨书长词重新抢占位置。
                    selected.pop(identity, None)
                elif not (rule.get('use_original') and not rule['enabled']):
                    selected[identity] = rule
    result = deepcopy(sorted(selected.values(), key=lambda r: len(r['term']), reverse=True))
    for rule in result:
        # 共享的是用法和读法。即使另一书章名和正文完全相同，手动核准仍只属于原书。
        if positions := rule.pop('confirmed_positions', None):
            local = [p for p in positions if p['book'] == key]
            if local:
                rule['confirmed_positions'] = local
    return result


def compile_rule_matcher(rules):
    """同一批文本共享词组正则和按章索引的位置规则。"""
    rules = [rule for rule in rules if not rule.get('merged_into')]
    locations = {}
    confirmed = {}
    # 同为“仅此处”时，完整搭配优先，避免旧的单字原音挡住整词纠音。
    for rule in sorted(rules, key=lambda item: (-len(item['term']), not item.get('use_original', False))):
        if rule.get('use_original') and not rule['enabled']:
            continue  # 停用原文保护后，恢复本书／通用词条的正常匹配。
        if position := rule.get('occurrence'):
            locations.setdefault(position['source'], []).append((position, rule))
        if rule['enabled']:
            for position in rule.get('confirmed_positions', ()):
                confirmed.setdefault(position['source'], []).append((position, rule))
    mapping = {}
    for rule in rules:
        if not rule.get('occurrence') and not (rule.get('use_original') and not rule['enabled']):
            mapping.setdefault(rule['term'], []).append(rule)
    for choices in mapping.values():
        # 从本书扩大到所有书籍时，旧的整词决定仍处理其他用法。
        # 只让明确选过的分词优先于当时那条旧记录，其他书的决定照常优先。
        general = next((r['id'] for r in choices if r.get('book') and not r.get('match_usage') and r['enabled']), None)
        choices.sort(key=lambda r: (bool(r.get('book')) or (r['enabled'] and general in r.get('split_fallback_ids', ())),
                                    bool(r.get('match_usage'))), reverse=True)
    # 在匹配阶段判断语境，避免先吃掉「抱着手」再跳过，遮住原有的「手炉」等记录。
    # 语境不合的长词不能吞掉同位置或后续的短词。只对新增的语境记录另做筛选。
    patterns = [GUIDE_PATTERNS[term] if all(r.get('edge_guide') for r in mapping[term]) else re.escape(term)
                for term in sorted(mapping, key=len, reverse=True)]
    contextual = any((rule.get('match_usage') or rule.get('edge_split')) and not rule.get('occurrence')
                     for rule in rules)
    pattern = re.compile('|'.join(patterns)) if patterns else None

    def candidates(text):
        if not contextual:
            for m in pattern.finditer(text):
                yield m.start(), m.end(), mapping[m.group()][0]
            return
        cursor = 0
        while m := pattern.search(text, cursor):
            start = m.start()
            term = m.group()
            for word in prefixes[term]:
                choices = mapping[word]
                usage = usage_at(word, text, start) if any(r.get('match_usage') for r in choices) else ''
                selected = next((r for r in choices if (not r.get('match_usage') or r['match_usage'] == usage)
                                 and (not r.get('edge_split') or r.get('match_usage') or split_usage(word, text, start))
                                 and (not r.get('edge_guide') or re.compile(GUIDE_PATTERNS[word]).match(text, start))), None)
                if selected:
                    cursor = start + len(word)
                    yield start, cursor, selected
                    break
            else:
                cursor = start + 1

    if contextual:
        prefixes = {term: [term[:i] for i in range(len(term), 0, -1) if term[:i] in mapping] for term in mapping}

    def match_text(text, source='', source_hash=None, base_offset=0, coordinates='prepared'):
        selected = []
        for position, rule in locations.get(source, ()):
            if position[f'{coordinates}_hash'] != source_hash:
                continue
            start = position[f'{coordinates}_offset'] - base_offset
            end = start + len(rule['term'])
            if start >= 0 and text[start:end] == rule['term'] and not any(start < b and end > a for a, b, _ in selected):
                selected.append((start, end, rule))
        # 显式加入的位置跟随共享读法，仍让位于单独设置的例外。
        for position, rule in confirmed.get(source, ()):
            if position[f'{coordinates}_hash'] != source_hash:
                continue
            start = position[f'{coordinates}_offset'] - base_offset
            end = start + len(rule['term'])
            if (confirmable_usage(rule['term'], text, start)
                    and not any(start < b and end > a for a, b, _ in selected)):
                selected.append((start, end, rule))
        if pattern is not None:
            for start, end, rule in candidates(text):
                if crosses_known_word(text, start, end):
                    continue
                overlaps = [(a, b, prior) for a, b, prior in selected if start < b and end > a]
                # 相容的原音记录可共同覆盖完整搭配，同时保留较短的核准位置。
                if not overlaps or (rule.get('use_original') and all(
                        prior.get('occurrence') and prior.get('use_original') and start <= a and b <= end
                        for a, b, prior in overlaps)):
                    selected.append((start, end, rule))
        return sorted(selected, key=lambda item: item[0])
    return match_text


def rule_matches(text, rules, source='', source_hash=None, base_offset=0, coordinates='prepared'):
    """仅此处优先；普通词组最长优先。所有结果均定位于未替换的文本。"""
    return compile_rule_matcher(rules)(text, source, source_hash, base_offset, coordinates)


def apply_rules(text, rules, source='', source_hash=None, base_offset=0):
    return apply_matches(text, rule_matches(text, rules, source, source_hash, base_offset))


def apply_matches(text, matches):
    pieces, cursor = [], 0
    for start, end, rule in matches:
        if not rule['enabled'] or rule.get('use_original'):
            continue  # 原音匹配保护原文，不消耗游标，允许相容的保护范围重叠。
        pieces.extend((text[cursor:start], rule['replacement']))
        cursor = end
    return ''.join(pieces) + text[cursor:]


def count_rule_matches(directory, term, *, rules=None, target=None, uncertain=None):
    """本书字面匹配统计；不把命中数误称为最终替换数。"""
    if not term:
        return 0, 0
    chapters, hits, eligible = 0, 0, 0
    matcher = compile_rule_matcher(rules) if rules is not None else None
    classify = uncertain is not None and any(
        r['id'] == target and r.get('match_usage') and r['enabled'] for r in rules or ())
    pattern = re.compile(re.escape(term))
    for path in sorted(Path(directory).glob('*.txt')):
        if path.is_symlink():
            continue
        raw = path.read_text(encoding='utf-8-sig')
        count = raw.count(term)
        if count:
            chapters += 1
            hits += count
            if matcher:
                digest = text_hash(raw)
                matches = matcher(raw, path.name, digest, coordinates='raw')
                eligible += sum(r['id'] == target and r['enabled'] for _, _, r in matches)
                if classify:
                    # 旧整词记录可能仍在兜底。局部例外、已有其他搭配和明确不同的用法无需再问。
                    protected = set()
                    for a, b, r in matches:
                        if (r['id'] == target or r.get('occurrence') or r.get('match_usage')
                                or r['term'] != term or not r['enabled']):
                            protected.update(range(a, b))
                    for m in pattern.finditer(raw):
                        if (protected.isdisjoint(range(m.start(), m.end()))
                                and confirmable_usage(term, raw, m.start())):
                            uncertain.add((path.name, digest, m.start()))
    if matcher:
        return chapters, hits, eligible
    return chapters, hits
