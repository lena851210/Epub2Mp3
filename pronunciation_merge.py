"""本书内的关键词合并。仅在短词已存在且整本书朗读结果不变时允许合并。"""
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from audio_processor import prepare_reading_text
from pronunciation_choices import matches_at, validate_finding
from pronunciation_memory import shared_phrase_error
from pronunciation_store import apply_matches, book_key, compile_rule_matcher, resolve_rules, text_hash


def same_reading(long, short, offset):
    """比较送给引擎的文字，包含分词符和短词两侧保留的原字。"""
    end = offset + len(short['term'])
    return (long['term'][offset:end] == short['term']
            and bool(long.get('use_original')) == bool(short.get('use_original'))
            and long['replacement'] == long['term'][:offset] + short['replacement'] + long['term'][end:])


def merge_candidate(item, rules, directory):
    """根据当前真实生效的长词找短词。只读，不能通过改选词语隐式合并。"""
    if not item or not item.get('selected_keyword') or len(item['term']) < 2:
        return None, ''
    term = item['term']
    book = book_key(directory)
    short_rules = [r for r in rules if r['term'] == term and r['book'] == book
                   and r['enabled'] and not r.get('occurrence')]
    if not short_rules:
        return None, ''
    start = item['context_offset']
    hits = matches_at(item, resolve_rules(rules, '', directory))
    for a, b, long in hits:
        if (a > start or b < start + len(term) or long['term'] == term or not long['enabled']
                or long.get('occurrence') or long['book'] != book):
            continue
        if len(short_rules) != 1 or (shared_phrase_error(term) and not short_rules[0].get('match_usage')):
            return None, '短词有多种用法，保留两条记录。'
        short = short_rules[0]
        if not same_reading(long, short, start - a):
            return None, '两条记录的读法不同，已分别保留。'
        proposed = resolve_rules(merged_rules(rules, long, short, start - a), '', directory)
        if not any(left == start and r['id'] == short['id'] for left, _, r in matches_at(item, proposed)):
            return None, '短词记录不适用于此处，已分别保留。'
        return (long, short, start - a), ''
    return None, ''


def merged_origins(rules, book):
    """保留原长词的核准出处。短词读法变化后不沿用旧核准。"""
    if not any(r.get('merged_into') and r['book'] == book for r in rules):
        return set()
    targets = {r['id']: r for r in rules if r['book'] == book and not r.get('occurrence')}
    origins = set()
    for old in rules:
        link, origin = old.get('merged_into'), old.get('origin')
        if not link or not origin or old['book'] != book or origin['book'] != book:
            continue
        # 连续缩短时逐段核对，每一步都必须是更短且读法相同的词。
        offset = origin['raw_offset']
        while link:
            target = targets.get(link['id'])
            if (not target or target['term'] != link['term'] or len(target['term']) >= len(old['term'])
                    or not same_reading(old, target, link['offset'])):
                break
            offset += link['offset']
            if target['enabled']:
                origins.add((target['id'], origin['source'], origin['raw_hash'], offset))
                break
            old, link = target, target.get('merged_into')
    return origins


def book_snapshot(directory):
    entries = {}
    for path in sorted(Path(directory).glob('*.txt')):
        if path.is_symlink():
            raise ValueError('书中有链接文件，无法核对全书。')
        stat = path.stat()
        entries[path.name] = (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    return entries


@dataclass(frozen=True)
class MergePreview:
    rules: list
    long: dict
    short: dict
    offset: int
    snapshot: dict
    count: int
    chapters: int
    total: int


def merged_rules(rules, long, short, offset):
    link = dict(id=short['id'], term=short['term'], offset=offset)
    return [dict(rule, enabled=False, merged_into=link) if rule == long else rule for rule in rules]


def preview_merge(directory, rules, item, cancelled):
    rules = deepcopy(rules)
    pair, reason = merge_candidate(item, rules, directory)
    if not pair:
        raise ValueError(reason or '当前记录不适合合并。')
    long, short, offset = pair
    snapshot = book_snapshot(directory)
    validate_finding(directory, item)
    before = compile_rule_matcher(resolve_rules(rules, '', directory))
    after = compile_rule_matcher(resolve_rules(merged_rules(rules, *pair), '', directory))
    count = chapters = total = 0
    current = False
    for name in snapshot:
        if cancelled.is_set():
            return None
        raw = (Path(directory) / name).read_text(encoding='utf-8-sig')
        prepared = prepare_reading_text(raw, '', False)
        for text, coordinates in ((raw, 'raw'), (prepared, 'prepared')):
            if short['term'] not in text:
                continue
            digest = text_hash(text)
            old = before(text, name, digest, coordinates=coordinates)
            new = after(text, name, digest, coordinates=coordinates)
            # 只接受长词原位换为短词。连带释放相邻词、遮挡例外或改变语境都要阻止。
            moved = [a + offset for a, b, rule in old if rule['id'] == long['id']]
            expected = {(a, b, r['id']) for a, b, r in old if r['id'] != long['id']}
            expected.update((a, a + len(short['term']), short['id']) for a in moved)
            if (expected != {(a, b, r['id']) for a, b, r in new}
                    or apply_matches(text, old) != apply_matches(text, new)):
                raise ValueError(f'「{Path(name).stem}」有其他用法或重叠记录，无法安全合并。')
            if coordinates == 'raw':
                count += len(moved)
                chapters += bool(moved)
                total += sum(r['id'] == short['id'] for _, _, r in new)
                if name == item['source'] and item['offset'] in moved:
                    current = True
    if not current:
        raise ValueError('当前位置没有匹配到可合并的本书记录。')
    return MergePreview(rules, long, short, offset, snapshot, count, chapters, total)


def apply_merge(store, directory, preview):
    if (book_key(directory) != preview.long['book'] or store.load() != preview.rules
            or book_snapshot(directory) != preview.snapshot):
        raise ValueError('词库或章节已变化，请重新检查后再合并。')
    store.save(merged_rules(preview.rules, preview.long, preview.short, preview.offset))
