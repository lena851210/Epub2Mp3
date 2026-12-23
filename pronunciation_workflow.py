"""纠音界面的读法、记录来源与章节审核状态。不会预测实际音频是否正确。"""
from pathlib import Path
from pypinyin import pinyin_dict
from pronunciation_choices import matches_at
from pronunciation_store import book_key, compile_rule_matcher, resolve_rules, rule_matches, text_hash
from pronunciation_memory import usage_key
from pronunciation_merge import merged_origins


def origin_for(item, directory, offset=None):
    return dict(book=book_key(directory), source=item['source'], line=item['line'],
                raw_hash=item['source_hash'], raw_offset=item['offset'] if offset is None else offset)


def origin_label(rule):
    origin = rule.get('origin')
    if origin:
        return f"{Path(origin['book']).name} · {Path(origin['source']).stem} · {origin['line']}行"
    position = rule.get('occurrence')
    if position:
        return f"{Path(rule['book']).name} · {Path(position['source']).stem} · {position.get('line', '?')}行"
    return '未记录'


def location_decisions(items, rules, directory, confirmed=()):
    return location_details(items, rules, directory, confirmed)[0]


def location_details(items, rules, directory, confirmed=()):
    """一次匹配给出每个位置的读法、核准状态与显示词语。"""
    decisions, terms = {}, {}
    for item, decision, record in iter_location_details(items, rules, directory, confirmed):
        identity = item['review_id']
        decisions[identity], terms[identity] = decision, record['term'] if record else item['term']
    return decisions, terms


def located_candidate(item, matches):
    """按实际记录定位自动候选，保留扫描编号以便在原列表中刷新。"""
    if not matches or item.get('selected_keyword') or item.get('category') == '手动定位':
        return item
    start = item['context_offset']
    end = start + len(item['term'])
    record = covering_match(item, matches)
    if record:
        a = next(a for a, _, rule in matches if rule is record)
    elif item.get('category') == '词典参考' and len(matches) == 1:
        a, b, record = matches[0]
        # 例如“站着”与“着装”交叉。重合部分必须包含词典候选的全部多音字，
        # 不能因相邻词或只处理了“重重”中的一个字就核准整个词。
        targets = [start+i for i, char in enumerate(item['term'])
                   if ',' in pinyin_dict.pinyin_dict.get(ord(char), '')]
        if not targets or not all(a <= i < b for i in targets) or (a >= start and b <= end):
            return item
    else:
        return item
    if record['term'] == item['term']:
        return item
    return dict(item, term=record['term'], context_offset=a, offset=item['offset'] + a-start,
                suggested_reading='', candidate_context='', candidate_method='', reference='')


def iter_location_details(items, rules, directory, confirmed):
    applicable = resolve_rules(rules, '', directory)
    matcher = compile_rule_matcher(applicable)
    book = book_key(directory)
    prior_origins = merged_origins(rules, book)
    prior_origins.update((r['id'], p['source'], p['raw_hash'], p['raw_offset'])
                         for r in applicable for p in r.get('confirmed_positions', ()))
    for item in items:
        matches = [(a, b, rule) for a, b, rule in matches_at(item, applicable, matcher=matcher) if rule['enabled']]
        item = located_candidate(item, matches)
        start, end = item['context_offset'], item['context_offset'] + len(item['term'])
        covered = all(any(a <= index < b for a, b, _ in matches) for index in range(start, end))
        corrected = any(not rule.get('use_original') for _, _, rule in matches)
        reviewed_spans = [(a, b) for a, b, rule in matches if rule.get('occurrence') or
            (rule['id'], item['source'], item.get('source_hash'), item['offset'] - start + a) in prior_origins or (
            rule.get('origin', {}).get('book') == book
            and rule['origin']['source'] == item['source']
            and rule['origin']['raw_hash'] == item['source_hash']
            and rule['origin']['raw_offset'] == item['offset'] - start + a)]
        explicit = all(any(a <= index < b for a, b in reviewed_spans) for index in range(start, end))
        status = ('已核准' if explicit else '遵循记录') if covered else (
            '已核准' if item['review_id'] in confirmed and not matches and not item.get('selected_keyword') else '未审核')
        record = covering_match(item, matches)
        if item.get('selected_keyword') and record and record['term'] != item['term']:
            record = None
        yield item, ('纠音' if corrected else '原音', status), record


def covering_match(item, matches):
    """自动候选按完整搭配展示。手动查找仍能定位到单独核准过的短词。"""
    start = item['context_offset']
    end = start + len(item['term'])
    automatic = item.get('category') not in (None, '手动定位')
    # 合成匹配已经排除了读法冲突。只有相容的原音记录可以同时覆盖一个位置。
    # 先比较覆盖长度，长度相同时仍优先“仅此处”，不改动记录本身的适用范围。
    return max((rule for a, b, rule in matches if rule['enabled'] and a <= start and b >= end),
               key=lambda rule: (len(rule['term']) if automatic else 0, bool(rule.get('occurrence'))),
               default=None)


def covering_record(item, applicable):
    """只有覆盖完整目标的有效记录才能接管编辑对象，部分命中不能缩短用户选词。"""
    return covering_match(item, matches_at(item, applicable))


def location_term(item, rules, directory):
    record = covering_record(item, resolve_rules(rules, '', directory))
    return record['term'] if record else item['term']


def chapter_review(groups, source, rules, directory, confirmed=(), extra=(), scanned=False, source_hash=None):
    """按当前章所有语境候选计算，不以最多三句的样本代替整章。"""
    candidates = [item for group in groups for item in group
             if item['source'] == source and item['category'] != '词典参考' and usage_key(item)]
    candidates.extend(item for item in extra if item['source'] == source)
    items = {(item['source'], item['offset'], item['term']): item for item in candidates}
    positions = {(item['offset'], item['term']): status for item, (_, status), _ in
                 iter_location_details(items.values(), rules, directory, confirmed)}
    pending = sum(status == '未审核' for status in positions.values())
    fresh = source_hash is not None and all(item['source_hash'] == source_hash for item in items.values())
    return dict(total=len(positions), pending=pending, ready=bool(scanned and fresh and not pending))


def pending_audio_targets(pending):
    return [dict(source=name, changes=item.get('changes', []), blocked=item.get('blocked', ''),
                 unverified=item.get('unverified', False), pending_update=True)
            for name, item in pending.items()]


def audio_targets(directory, output, pending, rules, current_source=None):
    """汇总待更新章、可首次生成的章节和用户正在查看的章节。"""
    from chapter_rebuild import validate_single_chapter_output, UnsupportedAudioLayout
    targets = {item['source']: item for item in pending_audio_targets(pending)}
    for path in sorted(Path(directory).glob('*.txt')):
        if path.name in targets or path.is_symlink():
            continue
        try:
            audio = validate_single_chapter_output(Path(output), path.name)
            if audio.exists():
                continue
            text = path.read_text(encoding='utf-8-sig')
        except (OSError, UnicodeError, UnsupportedAudioLayout):
            continue
        if any(rule['enabled'] for _, _, rule in rule_matches(text, rules, path.name, text_hash(text), coordinates='raw')):
            targets.setdefault(path.name, dict(source=path.name, changes=[]))
    if current_source:
        targets.setdefault(current_source, dict(source=current_source, changes=[]))
    return list(targets.values())
