"""位置级版本选择：界面、试听与合成共享有效规则，不以核对标记代替实际读法。"""
from datetime import date
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from pronunciation_context import make_occurrence
from pronunciation_store import book_key, compile_rule_matcher, resolve_rules, rule_key, rule_matches, text_hash


def matches_at(item, applicable, matcher=None):
    start = item['context_offset']
    end = start + len(item['term'])
    if matcher is None:
        matcher = compile_rule_matcher(applicable)
    return [(a, b, rule) for a, b, rule in matcher(
        item['context'], item['source'], item.get('source_hash'),
        item['offset']-start, coordinates='raw') if a < end and b > start]


def location_states(items, rules, directory, confirmed=()):
    applicable = resolve_rules(rules, '', directory)
    matcher = compile_rule_matcher(applicable)
    states = {}
    for item in items:
        matches = matches_at(item, applicable, matcher=matcher)
        if any(rule['enabled'] and not rule.get('use_original') for _, _, rule in matches):
            state = '已设纠音'
        elif item['review_id'] in confirmed or any(rule['enabled'] and rule.get('use_original') for _, _, rule in matches):
            state = '保留原文'
        else:
            state = '未核对'
        states[item['review_id']] = state
    return states


def validate_finding(directory, item):
    source = item['source']
    if Path(source).name != source:
        raise ValueError('章节位置无效，请重新查找。')
    path = Path(directory) / source
    if path.is_symlink():
        raise ValueError('章节是链接文件，请改用实际文件。')
    raw = path.read_text(encoding='utf-8-sig')
    if text_hash(raw) != item.get('source_hash'):
        raise ValueError('原文已变化，请重新查找这一处。')
    return raw


def crosses_selection(start, end, left, right):
    """两段文字共用部分字，且各自都有选区外的字，例如“站着”和“着装”。"""
    return left < start < right < end or start < left < end < right


def original_choice_rule(directory, item, rules, term=None, offset=None, voice='preview', *, reselect=False):
    raw = validate_finding(directory, item)
    term = item['term'] if term is None else term
    offset = item['offset'] if offset is None else offset
    if not term or len(term) > 80 or type(offset) is not int or offset < 0 or raw[offset:offset+len(term)] != term:
        raise ValueError('请选择原句中要保留的完整字词。')
    applicable = resolve_rules(rules, '', directory)
    matches = rule_matches(raw, applicable, item['source'], text_hash(raw), coordinates='raw')
    hits = [(a, b, rule) for a, b, rule in matches
            if rule['enabled'] and not rule.get('use_original') and a < offset+len(term) and b > offset]
    if reselect:
        # 编辑器会单独检查交叉记录并确认替换，不把旧词组的替换文字拼入新词。
        hits = [(a, b, rule) for a, b, rule in hits if not crosses_selection(offset, offset+len(term), a, b)]
    if any(a < offset or b > offset+len(term) for a, b, _ in hits):
        raise ValueError('此处使用了完整词组纠音，请选中完整词组后再保留原文。')
    pieces, cursor = [], offset
    for a, b, rule in hits:
        pieces.extend((raw[cursor:a], rule['replacement']))
        cursor = b
    alternative = ''.join(pieces) + raw[cursor:offset+len(term)] if hits else ''
    position = make_occurrence(directory, item['source'], offset, term)
    if position['raw_hash'] != text_hash(raw):
        raise ValueError('原文已变化，请重新查找这一处。')
    draft = dict(id='', term=term, replacement=term, book=book_key(directory), occurrence=position,
                 use_original=True, enabled=True, reading='', voice=voice, sample=item['context'][:500],
                 validation=f'明确选择原文，{date.today().isoformat()}')
    existing = next((rule for rule in rules if rule_key(rule) == rule_key(draft)), None)
    if existing:
        draft['id'] = existing['id']
    # 再次保留原音或变更范围时，沿用这个位置同一完整词组的备用读法。
    # 其他位置、内含的短词以及本处没有生效的共享规则都不能提供备用值。
    previous = next((rule for a, _, rule in matches if a == offset and rule['term'] == term
                     and rule.get('use_original')), None)
    draft['alternative'] = alternative or (previous or existing or {}).get('alternative', '')
    return draft


def original_batch(directory, items, rules):
    """先校验整批位置，调用方再一次原子保存；保留可安全撤销的逐条记录。"""
    updated, changes = deepcopy(rules), []
    for item in items:
        draft = original_choice_rule(directory, item, updated)
        previous = next((rule for rule in updated if rule['id'] == draft['id']), None)
        draft['id'] = draft['id'] or uuid4().hex
        updated = [rule for rule in updated if rule['id'] != draft['id']] + [draft]
        changes.append(dict(review_id=item['review_id'], before=previous, after=deepcopy(draft)))
    return updated, changes


def undo_original_batch(rules, changes, identities):
    updated = deepcopy(rules)
    for change in changes:
        if change['review_id'] not in identities:
            continue
        saved = change['after']
        current = next((rule for rule in updated if rule['id'] == saved['id']), None)
        # 保存时追加的引擎标识不属于用户对该条目的后续修改。
        if current and 'engine' in current and 'engine' not in saved:
            saved = dict(saved, engine=current['engine'])
        if current != saved:
            continue  # 不覆盖批量确认之后单独编辑、停用或删除的词条。
        updated = [rule for rule in updated if rule['id'] != saved['id']]
        if change['before'] is not None:
            updated.append(deepcopy(change['before']))
    return updated
