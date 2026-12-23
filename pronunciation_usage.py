"""Edge 新建共享记录的用法边界。未识别的用法留给用户单独选择。"""
import re

from pronunciation_boundaries import crosses_known_word
from pronunciation_guide import GUIDE_PATTERNS, suggested_reading
from pronunciation_zhe import attire_usage, crosses_zhe_boundary


CONTEXT_WORDS = frozenset({'一行', '重重', '单名', '长大', '大都', '还好', '还要',
                           '好好', '不降', '能降', '而降', '好', '行', '重', '降'})

# 这些值随新记录保存，不能随界面文案变化。旧记录没有 match_usage。
USAGES = {
    '还给': {'also', 'return'}, '重重': {'layers', 'force'},
    '一行': {'group', 'row', 'trade'}, '好色': {'lust'},
    '配给': {'marriage', 'ration'}, '着想': {'consider'},
    '着手': {'begin'}, '着眼': {'focus'}, '着笔': {'write'},
    '执着': {'persist', 'hold'}, '抹了抹': {'wipe'},
}
_BREAK = re.compile(r'[，。！？；、：“”\n,.!?;:]')
USAGE_LABELS = {
    'also': '另给', 'return': '归还', 'layers': '多层', 'force': '力度',
    'group': '同行', 'row': '行列', 'trade': '行业', 'lust': '贪恋美色',
    'marriage': '婚配', 'ration': '物资', 'consider': '考虑', 'begin': '开始',
    'focus': '关注', 'write': '下笔', 'persist': '坚持', 'hold': '拿着', 'wipe': '擦拭',
}
_RETURN = re.compile(r'借|欠|捡到|拾到|拿走|收走|扣下|押金|用完|看完|归还|全额|如数|原样|余下|其余|剩下|退房|多收|退还')
_ACTION = re.compile(r'(?:[你我他她它您]们?|大家|大伙儿?|人家|自己|街坊|邻居|孩子们?|父亲|母亲|奶奶|弟弟|妹妹|哥哥|姐姐|客人|老人)'
                     r'(?:买|捎|倒|留|寄|缝|洗|煮|讲|做|唱|抄|添|写|送|点|换|修|梳|画|打扫|准备|读|开|带|拍|起|找|织|剪|量).')
_LAYERS = re.compile(r'(?:心事|顾虑|困难|障碍|阻碍|疑虑|疑点|矛盾|考验|危险|难关|险阻|危机|迷雾|漏洞|谜团|忧虑|戒备|山峦|树影|关卡|外患|一)$')
_FORCE = re.compile(r'地?(?:踹|打|摔|砸|落|撞|磕|捶|谢|关上|拍|点|叹|喘|踢|敲|推|压|跌|跺|按|咳|罚|赏|责罚|处罚|有赏|发落|惩处|一[拳脚掌击震推])')


def crosses_usage_boundary(term, text, start):
    """仅过滤建议和新共享用法，不追溯改写旧记录的匹配语义。"""
    end = start + len(term)
    if term == '重重':
        return text.startswith(('重新', '重复', '重启', '重建', '重申', '重来', '重做', '重考',
                                '重置', '重整', '重读', '重返', '重写', '重组', '重演', '重审', '重视'), end-1)
    if term == '好色':
        return (bool(start and text[start-1] in '选挑调配对校上涂染印画弄填')
                or text.startswith(('号', '温', '卡', '彩', '差', '调', '泽', '素', '板', '样'), end))
    return False


def confirmable_usage(term, text, start):
    """允许人判断未识别的用法，但不能把跨词片段加入共享记录。"""
    if term not in USAGES or start < 0 or not text.startswith(term, start):
        return False
    end = start + len(term)
    if (crosses_known_word(text, start, end) or crosses_usage_boundary(term, text, start)
            or crosses_zhe_boundary(text, start, end)):
        return False
    if term == '好色' and start and text[start-1] == '爱':
        return False
    if term == '抹了抹' and text.startswith(('药', '膏', '油', '粉', '布', '霜'), end):
        return False
    return not usage_at(term, text, start)


def usage_at(term, text, start):
    """只用有界的原句上下文，避免长章扫描及裁短试听导致不同结果。"""
    if term not in USAGES or start < 0 or not text.startswith(term, start):
        return ''
    end = start + len(term)
    if crosses_known_word(text, start, end) or crosses_usage_boundary(term, text, start):
        return ''
    before = re.split(r'[。！？；\n]', text[max(0, start-24):start])[-1]
    left = _BREAK.split(before)[-1]
    right = _BREAK.split(text[end:end+24], 1)[0]
    if term == '还给':
        if re.search(r'(?:把|将).{1,12}$|(?:归|退|交|奉|偿|如数|原样|连本带利|钥匙|原物|银子)$', left):
            return 'return'
        if (_RETURN.search(before) or re.search(r'(?:请|先|快|再|赶紧|记得|务必|就|应该|要|得|都)$', left)
                or re.search(r'再|之后|以后|备用|一会儿|用$|了(?:就|才|吧|吗|呢)', right)):
            return ''
        if re.search(r'不仅|不但|不光|另外|除了|除此之外', before) and len(right) >= 3:
            return 'also'
        if not right.startswith(('了', '过')) and re.match(r'^.{2,7}[了过].', right):
            return 'also'
        if re.match(r'(?:过?[你我他她](?:没脸|磕头|磕了|磕个)|自己挣|添了?|抬了|.{1,3}捎.{1,8}来)', right):
            return 'also'
        if not left or not re.search(r'(?:他|她|我|你|们|今天|昨天|平常|又|也|常常|居然|竟然|另外|曾经)$', left):
            return ''
        return 'also' if _ACTION.match(right) else ''
    if term == '重重':
        if _LAYERS.search(left) or re.match('叠叠|的?(?:山|大山|阻|障|困|难|迷|防线|疑|关卡|关隘|包围|追兵|封锁|考验|压力|机关|挑战|险阻)', right):
            return 'layers'
        if _FORCE.match(right):
            return 'force'
        if right and re.search('(?:穿过|越过|冲破|突破|透过|跨过|翻过|布下|面对|掀开|只见)了?$', left):
            return 'layers'
    if term == '一行':
        if re.match('人名(?!叫|为|曰|列|声|义|下|额|单)|名单|文字|字|诗|代码|数字|柳树|白鹭', right):
            return 'row'
        if re.match('人(?!名)|[一二三四五六七八九十两几数来]+个?人', right):
            return 'group'
        if left.endswith(('干', '爱', '做', '这', '那')):
            return 'trade'
    if term == '好色':
        if left.endswith('爱') or right.startswith('胆'):
            return ''
        if left.endswith(('风流', '贪财', '生性', '个', '很', '极', '甚', '不', '虽', '又', '真', '是', '太')) or right.startswith(('之徒', '如命', '的', '成性', '吗')):
            return 'lust'
    if term == '配给':
        if left.endswith(('物资', '定量', '实行', '统一', '按月', '粮食')) or right.startswith(('制', '额', '票', '标准', '政策')):
            return 'ration'
        if suggested_reading(term, text, start, 'Edge'):
            return 'marriage'
    if term == '抹了抹' and re.match('脸|眼|泪|嘴|额|汗|鼻|唇|下巴|手', right):
        return 'wipe'
    if term == '执着':
        if right.startswith(('壶', '茶壶', '酒壶', '火把', '笔', '剑', '彩绘')):
            return 'hold'
        if left.endswith(('很', '太', '过', '的', '那份', '十分')) or right.startswith(('于', '的', '地')):
            return 'persist'
    if term in ('着想', '着眼', '着手', '着笔') and not crosses_zhe_boundary(text, start, end):
        if term == '着想' and re.search(r'[为替].{1,7}$', left) and not right.startswith(('着', '走', '到', '叫', '要')):
            return 'consider'
        if term == '着眼' and right.startswith(('于', '未来', '全局', '长远', '大局')):
            return 'focus'
        if term == '着手' and right.startswith(('准备', '处理', '办理', '调查', '解决', '安排', '实施', '研究')):
            return 'begin'
        if term == '着笔' and (left.endswith(('如何', '从何处', '无从', '开始')) or right.startswith(('于', '描写'))):
            return 'write'
    return ''


def split_usage(term, text, start):
    """手动切分、历史建议和合成共用词界。空值只允许本处试读。"""
    if term in USAGES:
        return usage_at(term, text, start)
    if len(term) < 2 or term in CONTEXT_WORDS or start < 0 or not text.startswith(term, start):
        return ''
    if term in GUIDE_PATTERNS:
        return 'guide' if suggested_reading(term, text, start, 'Edge') else ''
    if term == '穿着':
        return 'attire' if attire_usage(text, start) else ''
    end = start + len(term)
    if crosses_known_word(text, start, end) or crosses_zhe_boundary(text, start, end):
        return ''
    return 'literal'
