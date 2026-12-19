"""离线读音疑点检查：规则覆盖有限，结果不是误读判定，不修改输入。"""
import re
from itertools import islice
from hashlib import sha256
from collections import Counter
from pronunciation_boundaries import crosses_known_word

HEAVY_ACTION_SUFFIX = r"地?(?:[踹打摔砸落赏撞磕捶谢]|关上|拍下)"

# 拼音表示词典本调；连读变调交给语音引擎。候选文字仅用于 A/B 实验。
RULES = (
    (r"重重(?=的?(?:难关|困难|阻碍|包围|考验|挑战|障碍|险阻))|(?<=困难|障碍|险阻|考验)重重", "chóng chóng", "多层或多道", ""),
    (rf"重重(?={HEAVY_ACTION_SUFFIX})", "zhòng zhòng", "动作力度", "众众"),
    (r"一行(?=人名|名单|文字|字|诗|代码|数字|[一二三四五六七八九十两几数]+个?字)", "yī háng", "文字的行列", ""),
    (r"一行(?=人(?!名)|[一二三四五六七八九十两几数来]+个?人)", "yī xíng", "同行的一伙人；不是一排文字", ""),
    (r"干一行爱一行", "gàn yī háng ài yī háng", "职业；一的实际发声有变调", ""),
    (r"好恶", "hào wù", "喜爱与厌恶", ""),
    (r"还价", "huán jià", "讨价还价", "环价"),
    (r"强留", "qiǎng liú", "勉强留下", ""),
    (r"单名", "dān míng", "单字名字，不是姓单", ""),
    (r"单调", "dān diào", "单一、不丰富", ""),
    (r"校尉", "xiào wèi", "采用大陆普通话口径；辞书存在异读", "孝尉"),
    (r"归降|投降", "xiáng（降）", "降服、投降", ""),
    (r"而降|不降", "", "仅凭片段不能区分下降和投降，需结合语境", ""),
    (r"数十载", "shù shí zǎi", "数十年", ""),
    (r"中伤", "zhòng shāng", "诬蔑他人", ""),
    (r"好财货", "hào cái huò", "喜爱财物", ""),
    (r"屏住", "bǐng zhù", "暂时抑制呼吸", "丙住"),
    (r"并州", "bīng zhōu", "古地名；规则建议，仍需核对", ""),
    (r"百夫长", "bǎi fū zhǎng", "职务称谓", ""),
    (r"一行", "", "搭配不足，需结合原句判断行列、同行或行业", ""),
    (r"重重", "", "需结合原句区分动作力度与多层含义", ""),
)
# 只作疑点召回，不猜所有读音，不声称覆盖全部中文多音字。
AMBIGUOUS = set("重行好恶干还强单校降数载中屏并长朝薄露藏着得传相抹率")
SOURCES = {
    "校尉": "https://www.zdic.net/hans/校尉",
}


def correct_verified_pronunciations(text, voice, enabled=True):
    """独立调用时应用同一套内置词条；App 另载入个人词库快照。"""
    if not enabled:
        return text
    from pronunciation_store import builtin_rules, resolve_rules, apply_rules
    return apply_rules(text, resolve_rules(builtin_rules(), voice))


def scan_text(text, source="", include_characters=True):
    findings = []
    occupied = set()
    for pattern, reading, reason, candidate in RULES:
        for match in re.finditer(pattern, text):
            start, end = match.span()
            if crosses_known_word(text, start, end):
                occupied.update(range(start, end))
                continue
            if any(i in occupied for i in range(start, end)):
                continue
            occupied.update(range(start, end))
            item = _finding(text, source, start, end, reading, reason, candidate)
            if not reading:
                item['category'] = '待判断'
            findings.append(item)
    for index, char in enumerate(text) if include_characters else ():
        if char in AMBIGUOUS and index not in occupied:
            findings.append(_finding(text, source, index, index + 1, "", "需结合上下文；可能本来就读对", ""))
    # 核对记录绑定章节内容与具体位置；原文修改后不沿用旧确认。
    return _attach_source(text, source, findings)


def literal_findings(text, query, source='', limit=None):
    """用户主动查找：只定位文字，不声称完成了分词或发现误读。"""
    if not query:
        return []
    matches = re.finditer(re.escape(query), text)
    if limit is not None:
        matches = islice(matches, limit)
    findings = [_finding(text, source, match.start(), match.end(), '', '用户查找的文字；不是误读判断', '') for match in matches]
    for item in findings:
        item['category'] = '手动定位'
    return _attach_source(text, source, findings)


def _attach_source(text, source, findings):
    digest = sha256(text.encode('utf-8')).hexdigest()
    for item in findings:
        item['source_hash'] = digest
        identity = f"{source}\0{digest}\0{item['offset']}\0{item['term']}"
        item['review_id'] = sha256(identity.encode('utf-8')).hexdigest()
    return sorted(findings, key=lambda item: item["offset"])


def _finding(text, source, start, end, reading, reason, candidate):
    # 上下文不越过空行；限制长度避免整章进入试听请求。
    left = max(max(text.rfind(mark, 0, start) for mark in "\n。！？") + 1, start - 80)
    right_break = text.find("\n", end)
    sentence_ends = [text.find(mark, end) for mark in "。！？"]
    sentence_ends = [position + 1 for position in sentence_ends if position >= 0]
    right = min([len(text) if right_break < 0 else right_break, end + 180] + sentence_ends)
    context = text[left:right]
    return {
        "source": source, "line": text.count("\n", 0, start) + 1,
        "offset": start, "context_offset": start - left, "term": text[start:end], "context": context,
        "suggested_reading": reading, "reason": reason,
        "category": "词组建议" if reading or len(text[start:end]) > 1 else "待判断",
        "candidate_context": context[:start-left] + candidate + context[end-left:] if candidate else "",
        "candidate_method": "同音字引导（未验证，可能影响语气）" if candidate else "",
        "status": "未试听，未确认误读", "reference": SOURCES.get(text[start:end], ""),
    }


def summarize(findings):
    return dict(Counter(item["category"] for item in findings))
