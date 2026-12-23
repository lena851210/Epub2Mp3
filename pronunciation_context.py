"""在原句上编辑多个纠音，并将单次修改绑定到确切章节和出现位置。"""
import re
from pathlib import Path

from audio_processor import prepare_reading_text
from pronunciation_store import apply_matches, compile_rule_matcher, rule_matches, text_hash, validate_synthesis_rules
from qwen_segments import qwen_chapter_excerpt


def plain(text):
    return prepare_reading_text(text, '', False)


def spans(text, term):
    return [match.start() for match in re.finditer(re.escape(term), text)]


def prepared_context(raw, offset, term, bounds=None):
    """用完整句子和出现序号定位；无法一一对应时拒绝猜测。"""
    if raw[offset:offset+len(term)] != term:
        raise ValueError('所选文字与正文位置不一致，请重新选择原句中的文字。')
    left = max(raw.rfind(mark, 0, offset) for mark in '\n。！？') + 1
    endings = [position + 1 for mark in '\n。！？' if (position := raw.find(mark, offset+len(term))) >= 0]
    right = min(endings, default=len(raw))
    if bounds is not None:
        left, right = bounds
    context = raw[left:right]
    normalized, anchor = plain(raw), plain(context)
    old_anchors, new_anchors = spans(raw, context), spans(normalized, anchor) if anchor else []
    old_terms, new_terms = spans(context, term), spans(anchor, term)
    if len(old_anchors) != len(new_anchors) or left not in old_anchors or len(old_terms) != len(new_terms):
        raise ValueError('文本净化后无法唯一定位这一处，请使用更完整的词组。')
    local = offset-left
    if local not in old_terms:
        raise ValueError('无法定位原句中的所选位置。')
    start = new_anchors[old_anchors.index(left)]
    target = start + new_terms[old_terms.index(local)]
    return normalized, start, anchor, target


def validate_reading_target(raw, source, offset, rule, applicable):
    """写入前确认原文定位和整章朗读都会实际采用本次选择。"""
    term = rule['term']
    normalized, _, _, target = prepared_context(raw, offset, term)
    matcher = compile_rule_matcher(applicable)
    for text, start, coordinates in ((raw, offset, 'raw'), (normalized, target, 'prepared')):
        end = start + len(term)
        matches = matcher(text, source, text_hash(text), coordinates=coordinates)
        if any(a == start and b == end and r['id'] == rule['id'] for a, b, r in matches):
            continue
        blocker = next((r['term'] for a, b, r in matches if a < end and b > start), None)
        reason = f'此处优先使用“{blocker}”。' if blocker else '此处无法匹配所选词组。'
        action = '请选中完整词组。' if rule.get('occurrence') else '请选择“仅此处”或重新框选完整词组。'
        raise ValueError(reason + action)


def make_occurrence(directory, source, offset, term):
    if Path(source).name != source:
        raise ValueError('原句章节无效')
    raw = (Path(directory) / source).read_text(encoding='utf-8-sig')
    normalized, _, _, target = prepared_context(raw, offset, term)
    return dict(source=source, raw_hash=text_hash(raw), prepared_hash=text_hash(normalized),
                raw_offset=offset, prepared_offset=target, line=raw.count('\n', 0, offset)+1)


def qwen_production_preview(directory, finding, rules, *, require_correction=False) -> list[str]:
    """定位选中文字在实际整章朗读中的模型片段，保留正式切分边界。"""
    source = finding['source']
    if Path(source).name != source:
        raise ValueError('原句章节无效')
    raw = (Path(directory) / source).read_text(encoding='utf-8-sig')
    digest = text_hash(raw)
    if finding.get('source_hash') and finding['source_hash'] != digest:
        raise ValueError('原文已变化，请重新查找这一处。')
    term = finding['term']
    normalized, _, _, start = prepared_context(raw, finding['offset'], term)
    end = start + len(term)
    validate_synthesis_rules(rules)
    reading = prepare_reading_text(raw, '', True, rules, source=source) if rules else normalized
    # 转换会跳过已有有效替代项的旧位置记录；用同一批有效匹配计算偏移。
    current = [rule for rule in rules if not (position := rule.get('occurrence')) or position['raw_hash'] == digest]
    start_shift = end_shift = 0
    target_corrected = False
    for left, right, rule in rule_matches(normalized, current, source, text_hash(normalized)):
        if left >= end:
            break
        if not rule['enabled'] or rule.get('use_original'):
            continue
        length = len(rule['replacement'])
        if right <= start:
            start_shift += length - (right - left)
        else:
            target_corrected = True
            start_shift += min(0, left - start)
        # 目标与替换范围相交时，试听覆盖整个替换文字。
        end_shift += length - (min(right, end) - left)
    if require_correction and not target_corrected:
        raise ValueError('所选位置暂无生效的纠音，请先填写替代文字或检查匹配范围。')
    segments = qwen_chapter_excerpt(reading, start + start_shift, end + end_shift)
    if not segments:
        raise ValueError('所选文字不在可朗读的正文片段中。')
    return [segments] if isinstance(segments, str) else segments


def sentence_preview(sample, rules, directory='', finding=None):
    """试听应用本句所有有效规则，位置型规则使用正式合成相同坐标。"""
    if finding:
        raw = (Path(directory) / finding['source']).read_text(encoding='utf-8-sig')
        offset = finding['offset']
        start = offset - finding['context_offset']
        bounds = (start, start+len(sample)) if raw[start:start+len(sample)] == sample else None
        normalized, base, anchor, _ = prepared_context(raw, offset, finding['term'], bounds)
        # 以界面中的原句片段试听；同时保留整章坐标，确保位置规则一致。
        relevant = [rule for rule in rules if not rule.get('occurrence') or rule['occurrence']['source'] == finding['source']]
        validate_synthesis_rules(relevant)
        for rule in relevant:
            position = rule.get('occurrence')
            if rule['enabled'] and position and (position['raw_hash'] != text_hash(raw) or position['prepared_hash'] != text_hash(normalized)):
                raise ValueError('本句存在已失效的位置纠音，请重新定位或停用旧词条。')
        if any((rule.get('edge_guide') or rule.get('match_usage') or rule.get('edge_split'))
               and not rule.get('occurrence') for rule in relevant):
            # 删短试听片段不应改变词界，也不能丢失「把她配给」等左侧线索。
            matches = [(a-base, b-base, rule)
                       for a, b, rule in rule_matches(normalized, relevant, finding['source'], text_hash(normalized))
                       if base <= a and b <= base + len(anchor)]
        else:
            matches = rule_matches(anchor, relevant, finding['source'], text_hash(normalized), base)
    else:
        relevant = [rule for rule in rules if not rule.get('occurrence')]
        validate_synthesis_rules(relevant)
        anchor = plain(sample)
        matches = rule_matches(anchor, relevant)
    output = apply_matches(anchor, matches)
    effects = [rule for _, _, rule in matches if rule['enabled'] and not rule.get('use_original')]
    if len(output) > 500:
        raise ValueError('整句超过 500 字，请缩短为完整词组的例句试听。')
    return anchor, output, effects
