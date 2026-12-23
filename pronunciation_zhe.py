"""候选扫描专用的「着」词界线索。不会改动正文、手动搜索或朗读规则。"""
import re


# 右侧可独立成词、左侧也支持助词用法时才过滤。不能只凭「动词 + 着」判断。
_LOOK = '看盯望瞧瞅瞥凝注视对向朝冲指'
_HOLD = '拿握提捏攥举持执抓捧托拎夹抱挟扶揣挥摇摆扛擎带递拨捂搂压按摊转'
_OBJECT_VERBS = _LOOK + _HOLD + '等追跟沿靠守隔绕陪拖拽推拉藏放'
HAND_SUFFIXES = ('指', '臂', '腕', '掌', '心', '背', '肘', '势', '头', '中', '上', '边', '里',
                  '炉', '帕', '绢', '巾', '袋', '电', '杖', '机', '表', '套', '镯', '链', '下', '段', '稿',
                  '艺', '枪', '册', '环', '柄', '球', '雷', '鼓', '术室', '术刀',
                  '提箱', '提包', '提袋', '提电脑')
_OBJECTS = {
    '着眼': (_LOOK + '说听含流淌噙红肿瞪抹拭擦揉蘸顺撩垂眨巴蒙遮使觉握忍掀转撑翻闪乜',
           ('泪', '睛', '眶', '角', '圈', '皮', '帘', '神', '光', '色', '前', '里', '珠', '熟', '生', '馋', '镜')),
    '着手': (_OBJECT_VERBS + '忙扳掰搓洗绞拧伸颤抖牵挽扯垂顺拍摸逼掐嘬扭觉说仗吃戴套', HAND_SUFFIXES),
    '着笔': (_OBJECT_VERBS + '翻抄', ('管', '杆', '尖', '记', '墨', '迹', '筒', '帽', '芯', '画', '头', '锋')),
    '着火': (_OBJECT_VERBS + '冒借映烤烘围燃烧憋忍趁顺飘沾透发',
           ('车', '把', '光', '炬', '焰', '苗', '星', '柴', '炉', '盆', '钳', '堆', '腿', '气', '候',
            '球', '箭', '炮', '枪', '药', '种', '棍', '舌', '花', '山', '塘', '锅', '龙')),
    '着落': (_LOOK + '听伴随迎', ('花', '叶', '日', '雪', '霞', '雨', '水', '泪')),
    '着重': (_HOLD + '背负载肩担挑拖藏身', ('物', '礼', '担', '任', '伤', '量', '金', '病', '甲')),
    '着装': ('站坐躺笑躲撑忙急赶帮', ('傻', '死', '睡', '病', '哭', '箱', '车', '货', '订', '修', '扮')),
    '着想': ('笑走坐躺站说听看望想睡', ('着', '起', '到', '了想', '走', '叫', '要')),
    '着墨': (_HOLD + '蘸沾染穿', ('水', '汁', '迹', '绿', '色', '镜')),
    '着风': (_LOOK + '随迎吹冒顶趁顺带透扇听闻乘', ('景', '光', '向', '声', '雪', '雨', '沙', '吹', '飘', '铃', '笛')),
}

# 少数动作本身就足以确定搭配，宾语可以不带后缀，如「搓着手走来」。
_ACTIONS = {
    '着眼': '眯睁闭眨瞪斜揉擦拭垂乜',
    '着手': '搓绞抖颤牵挥摆拉垂',
    '着笔': '握捏攥提拿执转',
}


def particle_phrase(text, start, end):
    """保留旧版已能定位的动作搭配。"""
    if start and text[start-1:end+1] == '站着装死':
        return start-1, end-1, 'zhàn zhe'
    if start and text[start-1:end] == '揣着手' and not text.startswith(HAND_SUFFIXES, end):
        return start-1, end, 'chuāi zhe shǒu'


def crosses_zhe_boundary(text, start, end):
    word = text[start:end]
    if word == '执着':
        return text.startswith(('壶', '酒壶', '茶壶'), end)
    if word == '沉着':
        return text.startswith(('脸', '一张脸', '嗓子', '声音', '声道'), end)
    if word in ('有着', '无着'):
        # 让扫描器从「着」再试一次，避免漏掉「终于有着落了」。
        return text.startswith('落', end) and not text.startswith(('落叶', '落花', '落日', '落差'), end)
    if not start or word not in _OBJECTS:
        return False
    if word == '着眼' and text.endswith('眯缝', 0, start):
        return True
    previous = text[start-1]
    if word == '着手' and previous == '逼' and (end == len(text) or text[end] in '，。；！？、,.!?;\n'):
        return True
    if particle_phrase(text, start, end):
        return True
    left, right = _OBJECTS[word]
    return previous in _ACTIONS.get(word, '') or (previous in left and text.startswith(right, end))


_ATTIRE = re.compile(r'(?:很|十分|比较|非常|相当|一向|颇为)?'
                     r'(?:朴素|整齐|整洁|得体|体面|讲究|随意|考究|时髦|华丽|寒酸|大方|简朴|打扮)'
                     r'(?!的?(?:衣|服|外套|衬|裙|裤|鞋|大衣|长袍|西装|制服))')


def attire_usage(text, start):
    """仅识别衣着、装束的明确线索。日常动作用法不逐处推荐。"""
    if _ATTIRE.match(text, start+2) or (start and text[start-1] == '的' and
            (start+2 == len(text) or text[start+2] in '，。；！？、,.!?;\n')):
        return '衣着打扮'
    return ''


CHESS_READINGS = {
    '一着好棋': 'yī zhāo hǎo qí',
    '一着妙棋': 'yī zhāo miào qí',
    '一着不慎': 'yī zhāo bù shèn',
}
