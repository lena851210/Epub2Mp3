"""从当前正文定位词库命中，不依赖有限的多音字候选扫描。"""
from hashlib import sha256
from pathlib import Path

from pronunciation_store import resolve_rules, rule_matches


def find_rule_locations(directory, rules, rule_id, include_disabled=False):
    if include_disabled:
        rules = [dict(rule, enabled=True) if rule['id'] == rule_id and rule.get('use_original') else rule
                 for rule in rules]  # 仅供定位停用记录，不改变持久化数据。
    applicable = resolve_rules(rules, '', directory)
    if not any(rule['id'] == rule_id and (rule['enabled'] or include_disabled) for rule in applicable):
        return []
    locations = []
    for path in sorted(Path(directory).glob('*.txt')):
        text = path.read_text(encoding='utf-8-sig')
        digest = sha256(text.encode('utf-8')).hexdigest()
        for start, end, rule in rule_matches(text, applicable, path.name, digest, coordinates='raw'):
            if rule['id'] != rule_id or (not rule['enabled'] and not include_disabled):
                continue
            left = max(max(text.rfind(mark, 0, start) for mark in '\n。！？') + 1, start - 80)
            breaks = [position + 1 for mark in '。！？' if (position := text.find(mark, end)) >= 0]
            newline = text.find('\n', end)
            right = min([len(text), end + 180] + breaks + ([newline] if newline >= 0 else []))
            locations.append(dict(source=path.name, line=text.count('\n', 0, start) + 1,
                                  offset=start, context_offset=start-left, term=rule['term'],
                                  context=text[left:right], suggested_reading='', rule_id=rule_id, source_hash=digest,
                                  review_id=sha256(f'{path.name}:{digest}:{start}:{rule_id}'.encode()).hexdigest()))
    return locations
