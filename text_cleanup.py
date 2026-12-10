"""朗读内容净化：只移除明确推广话术及连续的联系信息，不按平台名删正文。"""
import re

# 只转换竖排字形，不做全字符 NFKC，避免改变公式、单位和正文用字。
_VERTICAL_PUNCTUATION = str.maketrans({
    '﹁': '“', '﹂': '”', '﹃': '‘', '﹄': '’',
    '︵': '（', '︶': '）', '︷': '｛', '︸': '｝',
    '︽': '《', '︾': '》', '︿': '〈', '﹀': '〉',
    '︱': '—', '︙': '…', '︰': '：',
    '︐': '，', '︑': '、', '︒': '。', '︓': '：', '︔': '；',
    '︕': '！', '︖': '？', '︗': '【', '︘': '】',
})
_SOURCE_WATERMARK = re.compile(r'^[《〈][^》〉\n]{1,80}[》〉]\s*(?:来源|來源)\s*[:：]\s*(?:https?://\S+)?$')
_READING_SITE_PROMPT = re.compile(
    r'^(?:[^。！？：“”「」\n]{1,20})?(?:提示您|提醒您)\s*[:：]\s*看[后後]求收藏'
    r'(?:[（(][^）)\n]{0,40}[）)])?\s*[，,]?\s*接[着著]再看更方便[。.!！]?$')
_ORNAMENT = re.compile(r'^[*＊#＃—\-_=＝·•●○◆◇※★☆✦~～]{3,}$')


def clean_epub_reading_text(text: str) -> str:
    """EPUB 提取后清理排版杂质；保留对白停顿、括注和原书缺字。"""
    text = text.translate(_VERTICAL_PUNCTUATION)
    text = re.sub(r'—{3,}', '——', text)
    text = re.sub(r'…{3,}', '……', text)
    lines = text.splitlines()
    marked = set()
    for index, line in enumerate(lines):
        value = line.strip()
        if _SOURCE_WATERMARK.fullmatch(value):
            marked.add(index)
        elif value in (':', '：') or _READING_SITE_PROMPT.fullmatch(value) or _ORNAMENT.fullmatch(re.sub(r'\s+', '', value)):
            marked.add(index)
    return '\n'.join(line for index, line in enumerate(lines) if index not in marked).strip()


def is_production_metadata_page(title: str, text: str) -> bool:
    """仅识别独立、短小且带多个制作字段的软件落款页。"""
    combined = (title + '\n' + text).strip()
    if len(combined) > 2500 or not re.search(r'(?:制作软件|製作軟體|排版软件|排版軟體)\s*[:：]', combined):
        return False
    if not any(re.match(r'^(?:制作软件|製作軟體|排版软件|排版軟體)\s*[:：]', line.strip())
               for line in (title, text.split('\n', 1)[0])):
        return False
    fields = re.findall(r'(?:制作日期|製作日期|制作时间|製作時間|字体信息|字型資訊|字型信息|連線位置|连线位置|软件版本|軟體版本)\s*[:：]', combined)
    return len(set(fields)) >= 2

# 从段/句开头识别推广，避免因正文提到平台或引用一句广告就整段删除。
_PROMOTION_PATTERNS = tuple(re.compile(pattern, re.I) for pattern in (
    r'^(?:更多|获取更多)(?:书单|好书|内容|资源|电子书).{0,40}(?:关注|搜索|公众号|微信|QQ)',
    r'^(?:(?:请|欢迎|敬请|扫码)(?:关注|搜索|订阅).{0,16}(?:微信公众号|公众号|QQ频道)|(?:关注|搜索|订阅)(?:微信公众号|公众号|QQ频道)\s*[:：]).{0,50}$',
    r'^(?:在|进入)?(?:本|该|此)?公众号(?:内|里|中)?回复.{0,40}(?:免费|领取|获取|得到|合集|电子书)',
    r'^(?:加|添加|联系).{0,16}(?:QQ|微信).{0,40}(?:读书|找书|免费|服务|资源)',
    r'^(?:免费|海量|全网).{0,16}(?:电子书|书籍|书单|资源).{0,25}(?:关注|公众号|添加|领取)',
))
_CONTACT = re.compile(
    r'^(?:(?:QQ(?:号|号码)?|微信(?:号)?|公众号(?:名称|名)?)\s*[:：]\s*[^。！？!?]{0,60}'
    r'|[0-9]{5,12}|或(?:者)?|https?://\S{1,150})[。；;]?$', re.I)


def remove_promotional_content(text: str) -> str:
    """保留原有段落；拆句处理同段广告，联系信息仅在连续推广块内移除。"""
    if not text:
        return text
    # 保留分隔符，使正常正文的格式不因扫描而变化。
    pieces = re.split(r'(\r\n|\n|\r)', text)
    units = []
    for piece in pieces:
        if piece in ('\r\n', '\n', '\r'):
            units.append(piece)
        else:
            units.extend(part for part in re.split(r'(?<=[。！？!?；;])', piece) if part)
    marked = set()
    anchors = []
    for index, unit in enumerate(units):
        stripped = unit.strip()
        if len(stripped) <= 180 and any(pattern.search(stripped) for pattern in _PROMOTION_PATTERNS):
            marked.add(index)
            anchors.append(index)
    for anchor in anchors:
        for direction in (-1, 1):
            index = anchor + direction
            while 0 <= index < len(units):
                value = units[index].strip()
                if not value:
                    index += direction
                    continue
                if index in marked or _CONTACT.fullmatch(value):
                    marked.add(index)
                    index += direction
                else:
                    break
    if not marked:
        return text
    result = ''.join(value for index, value in enumerate(units) if index not in marked)
    result = re.sub(r'\n[ \t]+\n', '\n\n', result)
    return re.sub(r'\n{3,}', '\n\n', result).strip()
