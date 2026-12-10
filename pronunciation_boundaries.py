"""保守的词界保护；不把跨越已知词语的短片段当成独立多音词。"""

# 这是有限词界校验，不是完整分词或语义模型。明确的完整搭配另行优先处理。
_GUARDS = {
    '一行': (
        ('统一', '唯一', '单一'),
        ('行为', '行动', '行业', '行政', '行星', '行程', '行驶', '行使', '行走',
         '行刑', '行医', '行事', '行囊', '行李', '行文', '行进', '行列', '行会'),
    ),
    '重重': (('尊重', '体重', '举重'), ('重视', '重任', '重量', '重心')),
    '好恶': (('爱好',), ('恶作剧', '恶劣', '恶意')),
    '单名': (('名单',), ('名额', '名单')),
    '中伤': (('命中', '病中'), ('伤心', '伤感', '伤亡')),
    '并州': (('合并',), ()),
    '归降': (('回归',), ('降温', '降价', '降级', '降雨', '降落')),
}


def crosses_known_word(text, start, end):
    for term, (left_words, right_words) in _GUARDS.items():
        position = text.find(term, start, end)
        while position >= 0:
            for split in range(1, len(term)):
                for word in left_words:
                    word_end = position+split
                    word_start = word_end-len(word)
                    if word_start < start and word_start >= 0 and word.endswith(term[:split]) and text[word_start:word_end] == word:
                        return True
                for word in right_words:
                    word_start = position+split
                    if word_start+len(word) > end and word.startswith(term[split:]) and text.startswith(word, word_start):
                        # “一行文字／一行文本”不按“行文”切开。
                        if term == '一行' and word == '行文' and text.startswith(('一行文字', '一行文本'), position):
                            continue
                        return True
            if term == '一行' and position == start and start and text[start-1] in '零一二三四五六七八九十百千万亿两0123456789':
                return True
            position = text.find(term, position+1, end)
    return False
