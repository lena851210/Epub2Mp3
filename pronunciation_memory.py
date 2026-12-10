"""原声确认经验：只减少重复提示，不参与朗读替换。"""
import json
import os
import re
import tempfile
from datetime import date
from hashlib import sha256
from pathlib import Path

from models import VOICE_MAPPING
from pronunciation_readings import contextual_pinyin
from pronunciation_boundaries import crosses_known_word


# 这些短词的读法依赖含义；不能从一次确认扩成跨书经验。
CONTEXT_WORDS = frozenset({'一行', '重重', '单名', '长大', '大都', '还好', '还要',
                           '好好', '不降', '能降', '而降', '好', '行', '重', '降'})


def shared_phrase_error(term):
    if re.fullmatch(r'[\u3400-\u9fff]', term):
        return '单字请只修改当前位置，或选中读法明确的完整搭配。'
    if term in CONTEXT_WORDS:
        return '这个词有不同读法，请选更完整的搭配，或只修改当前这一处。'
    return ''


def voice_key(voice):
    return VOICE_MAPPING.get(voice, voice)


def original_memory_candidate(item, voice, term=None, offset=None):
    term = item['term'] if term is None else term
    offset = item['offset'] if offset is None else offset
    if not re.fullmatch(r'[\u3400-\u9fff]{2,20}', term) or shared_phrase_error(term):
        return None
    local = offset - (item['offset'] - item['context_offset'])
    if local < 0 or item['context'][local:local+len(term)] != term:
        return None
    if crosses_known_word(item['context'], local, local+len(term)):
        return None
    reading = contextual_pinyin(term, item['context'], local)
    if not reading or '/' in reading or '（' in reading or '(' in reading:
        return None
    identity = sha256('\0'.join((term, reading, voice_key(voice))).encode()).hexdigest()
    return dict(id=identity, term=term, reading=reading, voice=voice_key(voice), enabled=True,
                sample=item['context'][:500], source=item.get('source', ''), confirmed_on=date.today().isoformat())


def remembered_original(item, records, voice):
    candidate = original_memory_candidate(item, voice)
    return bool(candidate and any(record['id'] == candidate['id'] and record['enabled'] for record in records))


class PronunciationMemoryStore:
    def __init__(self, path):
        self.path = Path(path)

    def load(self):
        if not self.path.exists():
            return []
        data = json.loads(self.path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('records'), list):
            raise ValueError('原声确认记录格式无效，请保留文件并检查备份。')
        records = data['records']
        required = ('id', 'term', 'reading', 'voice', 'sample', 'source', 'confirmed_on')
        if any(not isinstance(record, dict) or any(not isinstance(record.get(key), str) for key in required)
               or type(record.get('enabled')) is not bool for record in records):
            raise ValueError('原声确认记录内容无效，请保留文件并检查备份。')
        if len({record['id'] for record in records}) != len(records):
            raise ValueError('原声确认记录重复，请保留文件并检查备份。')
        return records

    def save(self, records):
        self.load()  # 损坏时不静默覆盖。
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix='.pronunciation-memory-', dir=self.path.parent)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(dict(version=1, records=records), stream, ensure_ascii=False, indent=2)
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def remember(self, record):
        records = self.load()
        self.save([old for old in records if old['id'] != record['id']] + [record])

    def set_enabled(self, identity, enabled):
        records = self.load()
        target = next((record for record in records if record['id'] == identity), None)
        if target is None:
            raise ValueError('没有找到这条原声确认记录。')
        target['enabled'] = enabled
        self.save(records)

    def delete(self, identity):
        records = self.load()
        target = next((record for record in records if record['id'] == identity), None)
        if target is None:
            raise ValueError('没有找到这条原声确认记录。')
        self.save([record for record in records if record['id'] != identity])
        return target
