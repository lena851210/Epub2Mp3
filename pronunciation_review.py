"""检查优先级与词库覆盖：只描述文字和规则，不判定实际音频正确。"""
from pronunciation_store import compile_rule_matcher, resolve_rules
from pronunciation_check import AMBIGUOUS

# 常见明确搭配降级展示；仍可在“全部”里试听。
_COMMON_CLEAR_TERMS = {'单调', '百夫长', '中伤', '数十载', '还价', '归降', '投降'}


def finding_is_clear(item):
    if item['term'] == '一行':
        return item['reason'] in ('文字的行列', '同行的一伙人；不是一排文字')
    return item['term'] in _COMMON_CLEAR_TERMS and bool(item['suggested_reading'])


def review_tasks(groups, rules, directory, confirmed=()):
    """逐处区分人工确认、已有纠音、明确搭配和仍需核对的位置。"""
    applicable = resolve_rules(rules, '', directory)
    matcher = compile_rule_matcher(applicable)
    rows = []
    for index, items in enumerate(groups):
        states = {}
        corrections = {}
        for item in items:
            start = item['context_offset']
            end = start + len(item['term'])
            matches = matcher(item['context'], item['source'], item.get('source_hash'),
                              item['offset']-start, coordinates='raw')
            targets = {index for index in range(start, end) if item['context'][index] in AMBIGUOUS} or set(range(start, end))
            enabled = [(a, b, rule) for a, b, rule in matches if rule['enabled'] and not rule.get('use_original') and a < end and b > start]
            covered = {index for a, b, _ in enabled for index in range(max(a, start), min(b, end))}
            covering = next((rule for a, b, rule in matches if a <= start and b >= end), None)
            if targets <= covered:
                covering = enabled[0][2]
            if covering and covering['enabled'] and covering.get('use_original'):
                state = '原文正确'
            elif covering and covering['enabled']:
                state = '已有纠音'
                corrections[item['review_id']] = covering
            elif item['review_id'] in confirmed:
                state = '原文正确'
            elif covering:  # 停用规则不能使检查项自动完成。
                state = '待核对'
            elif finding_is_clear(item):
                state = '常见搭配'
            else:
                state = '待核对'
            states[item['review_id']] = state
        pending = [item for item in items if states[item['review_id']] == '待核对']
        handled = [item for item in items if states[item['review_id']] in ('已有纠音', '原文正确')]
        clear = len(items) - len(pending) - len(handled)
        rows.append(dict(index=index, items=items, states=states, corrections=corrections,
                         pending=pending, handled=handled, clear=clear))
    return sorted(rows, key=lambda row: (not bool(row['pending']), -len(row['pending']), -len(row['items']), row['items'][0]['term']))
