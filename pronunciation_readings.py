"""离线词组拼音；仅供核对，不代表 Edge TTS 的实际发声。"""
from functools import lru_cache
import re
from pypinyin import lazy_pinyin, Style

_AMBIGUOUS = {
    '重重': 'chóng chóng / zhòng zhòng',
    '一行': 'yī xíng / yī háng',
    '这一行': 'zhè yī xíng / zhè yī háng',
    '降': 'xiáng / jiàng',
    '能降': 'néng xiáng / néng jiàng',
    '不降': 'bù xiáng / bù jiàng',
}


@lru_cache(maxsize=512)
def display_pinyin(text):
    text = text.strip()
    if not text:
        return ''
    if text in _AMBIGUOUS:
        return _AMBIGUOUS[text]
    # 补充本项目已明确区分的动作语境，避免默认词组“重重”读法误导。
    if re.match(r'重重地?[踹打摔砸落赏]', text):
        return 'zhòng zhòng ' + ' '.join(lazy_pinyin(text[2:], style=Style.TONE))
    return ' '.join(lazy_pinyin(text, style=Style.TONE))


def contextual_pinyin(text, context, offset=None):
    """明确搭配优先；没有可定位的语境时保留候选，不猜实际发声。"""
    text = text.strip()
    if text in ('降', '能降', '不降'):
        return display_pinyin(text)
    if text not in _AMBIGUOUS or not context:
        return display_pinyin(text)
    from pronunciation_check import scan_text
    start = context.find(text) if offset is None else offset
    for finding in scan_text(context):
        if finding['term'] == text and finding['offset'] == start and finding['suggested_reading']:
            return finding['suggested_reading']
    return display_pinyin(text)


@lru_cache(maxsize=512)
def original_reference_pinyin(term, sample):
    """只有例句能唯一定位词语时才用该处的语境。"""
    return contextual_pinyin(term, sample if sample.count(term) == 1 else '')
