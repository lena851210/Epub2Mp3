"""在原句上编辑多个纠音，并将单次修改绑定到确切章节和出现位置。"""
import re
from pathlib import Path

from audio_processor import prepare_reading_text
from pronunciation_store import apply_rules, rule_matches, text_hash, validate_synthesis_rules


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


def make_occurrence(directory, source, offset, term):
    if Path(source).name != source:
        raise ValueError('原句章节无效')
    raw = (Path(directory) / source).read_text(encoding='utf-8-sig')
    normalized, _, _, target = prepared_context(raw, offset, term)
    return dict(source=source, raw_hash=text_hash(raw), prepared_hash=text_hash(normalized),
                raw_offset=offset, prepared_offset=target, line=raw.count('\n', 0, offset)+1)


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
        matches = rule_matches(anchor, relevant, finding['source'], text_hash(normalized), base)
        output = apply_rules(anchor, relevant, finding['source'], text_hash(normalized), base)
    else:
        relevant = [rule for rule in rules if not rule.get('occurrence')]
        validate_synthesis_rules(relevant)
        anchor = plain(sample)
        matches = rule_matches(anchor, relevant)
        output = apply_rules(anchor, relevant)
    effects = [rule for _, _, rule in matches if rule['enabled'] and not rule.get('use_original')]
    if len(output) > 500:
        raise ValueError('整句超过 500 字，请缩短为完整词组的例句试听。')
    return anchor, output, effects
