"""Edge 推荐读法。相同的语境限制用于候选、试听和共享记录的实际匹配。"""
import re

from pronunciation_boundaries import crosses_known_word
from pronunciation_zhe import HAND_SUFFIXES

MARK = '\u2060'
# 整词命中后才引导。动词后的「手」「眼」可能属于另一个完整名词。
_HAND = '(?!' + '|'.join(map(re.escape, HAND_SUFFIXES)) + ')'
_EYE = r'(?!泪|眶|角|圈|皮|帘|神|光|色|前|里|珠|镜|药|罩|线|球|缝)'
# 「给」后有人也可能是发放物资。只认明确的婚配线索，不跨分句猜测。
_BRIDE = r'(?:(?<=[把将]她)|(?<=[把将]女儿)|(?<=许)(?<!允许))'
_PASSIVE = r'(?:(?<=她被)|(?<=她[会将]被)|(?<=她不肯被)|(?<=女儿被))'
_FAMILY = r'(?:(?<=她到底会被)|(?<=万一))配给(?=哪个(?:人家|年岁[^，。！？、；\s]{0,6}光棍))'
_NOT_SUPPLY = r'(?!了?(?:的|制|量|额|票|物资|粮食|食盐|标准|方案|计划|政策|供应|工作|任务|岗位|一[袋箱斤份套]))'
_MARRIAGE = rf'(?:(?:{_BRIDE}|{_PASSIVE})配给{_NOT_SUPPLY}|{_FAMILY})'

# 每项同时定义匹配条件和送给 Edge 的完整试读文字。MARK 不写入源 TXT。
_GUIDES = {
    '抹了抹': (r'抹了抹(?=脸|眼|泪|嘴|额|汗|鼻|唇|下巴|手)', '抹了' + MARK + '抹'),
    '握着笔': (r'握着笔(?=$|[，。！？；、,!?;\s])', '握着' + MARK + '笔'),
    '抱着手': (r'抱着手(?=站)', '抱着' + MARK + '手'),
    '揣着手': ('揣着手' + _HAND, '揣着' + MARK + '手'),
    # 尚未经过整组听感验证，仅在主动选中且词尾清楚时提供试读。
    '垂着手': (r'垂着手(?=$|[，。！？；：、,!?;:…\s])', '垂着' + MARK + '手'),
    '垂着眼': ('垂着眼' + _EYE, '垂着' + MARK + '眼'),
    '眯着眼': ('眯着眼' + _EYE, '眯着' + MARK + '眼'),
    '行了行了': (r'(?<![执进举通旅流实发步运履推施])行了行了(?=$|[，。！？；、,!?;…～”’」\s])', '行了' + MARK + '行了'),
    '许配给': (r'(?<!允)许配给' + _NOT_SUPPLY, '许配' + MARK + '给'),
    '配给': (_MARRIAGE, '配' + MARK + '给'),
    '一行人名': (r'一行人名(?!叫|为|曰|列|声|义|下|额|单)', '一航人名'),
    '干一行爱一行': (r'干一行爱一行(?!业|人|动|为|政)', '干一航爱一航'),
    '重重难关': ('重重难关', '崇崇难关'),
}
GUIDE_PATTERNS = {term: pattern for term, (pattern, _) in _GUIDES.items()}
GUIDE_READINGS = {term: value for term, (_, value) in _GUIDES.items()}
HOMOPHONES = frozenset(term for term, value in GUIDE_READINGS.items() if MARK not in value)
TRIAL_TERMS = frozenset({'垂着手', '抹了抹'})
# 同音字沿用「一行」「重重」已有的核对位置。手动试读不增加抽查。
_AUTO = re.compile('|'.join(pattern for term, pattern in GUIDE_PATTERNS.items()
                            if term != '眯着眼' and term not in TRIAL_TERMS and term not in HOMOPHONES))


def possible_guides(text):
    return _AUTO.finditer(text)


def suggested_reading(term, context, start, engine):
    if engine != 'Edge' or term not in GUIDE_PATTERNS or start < 0:
        return ''
    match = re.compile(GUIDE_PATTERNS[term]).match(context, start)
    if match and not crosses_known_word(context, start, match.end()):
        return GUIDE_READINGS[term]
    return ''


def display_reading(text):
    return text.replace(MARK, '') + '（分词引导）' if MARK in text else text


def split_readings(term):
    """从原词生成试读，用户只看分隔线，无需输入不可见的字符。"""
    if not re.fullmatch(r'[\u3400-\u9fff]{1,12}', term):
        return ()
    return tuple(term[:i] + MARK + term[i:] for i in range(len(term)))
