"""试听片段可删减，正文和规则仍绑定原始坐标。"""
def excerpt_ranges(original, excerpt, target=None, length=0):
    """先支持删去前后文，定位仍取完整正文；歧义对齐拒绝猜测。"""
    if original == excerpt:
        return [(0, len(original))]
    if not excerpt:
        return []
    starts, start = [], 0
    while (start := original.find(excerpt, start)) >= 0:
        if target is None or start <= target and target+length <= start+len(excerpt):
            starts.append(start)
        start += 1
    if len(starts) == 1:
        return [(starts[0], starts[0]+len(excerpt))]
    if len(starts) > 1:
        raise ValueError('删减片段与原句多处相同，请保留一点前后文以确定位置。')
    raise ValueError('试听稿可删去前后文，请保留含关键词的连续片段；可点“恢复原句”。')


def excerpt_span(original, excerpt, start, length):
    """原句目标在删减稿中的位置；目标须完整保留。"""
    cursor = 0
    for left, right in excerpt_ranges(original, excerpt, start, length):
        if left <= start and start+length <= right:
            return cursor+start-left
        cursor += right-left
    raise ValueError('试听稿中已删去目标词，请恢复原句后再确认或纠音。')


def source_span(original, excerpt, start, length, target=None, target_length=0):
    cursor = 0
    for left, right in excerpt_ranges(original, excerpt, target, target_length):
        if cursor <= start and start+length <= cursor+right-left:
            return left+start-cursor
        cursor += right-left
    raise ValueError('所选片段跨过了删去的文字，请恢复原句后选择完整搭配。')


def excerpt_finding(item, excerpt, term=None, offset=None):
    """只支持带完整目标的连续试听窗，位置保留绝对正文坐标。"""
    term = item['term'] if term is None else term
    offset = item['offset'] if offset is None else offset
    original = item['context']
    base = item['offset']-item['context_offset']
    local = offset-base
    ranges = excerpt_ranges(original, excerpt, local, len(term))
    relative = excerpt_span(original, excerpt, local, len(term))
    if not ranges:
        raise ValueError('请保留要试听的关键词，或点“恢复原句”。')
    return dict(item, term=term, offset=offset, context=excerpt, context_offset=relative)
