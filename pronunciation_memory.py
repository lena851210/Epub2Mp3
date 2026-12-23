"""读音核准经验只影响建议试听，不参与朗读替换。"""
import json
import os
import re
import tempfile
from datetime import date
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from models import VOICE_MAPPING
from pronunciation_readings import contextual_pinyin
from pronunciation_boundaries import crosses_known_word
from pronunciation_store import book_key, book_rules, text_hash
from pronunciation_guide import split_readings
from pronunciation_usage import CONTEXT_WORDS, USAGE_LABELS, USAGES, split_usage, usage_at
from pronunciation_zhe import attire_usage, crosses_zhe_boundary


def shared_phrase_error(term):
    if re.fullmatch(r'[\u3400-\u9fff]', term):
        return '单字请只修改当前位置，或选中读法明确的完整搭配。'
    if term in CONTEXT_WORDS:
        return '这个词有不同读法，请选更完整的搭配，或只修改当前这一处。'
    return ''


def voice_key(voice):
    return VOICE_MAPPING.get(voice, voice)


def review_settings(app):
    """仅在界面线程读取引擎和旧记录可识别的本地音色。"""
    engine = getattr(app, 'engine_var', None)
    return ('Qwen' if engine and engine.get() == 'Qwen（本地）' else 'Edge',
            frozenset(getattr(app, '_qwen_voices', ())))


def guide_usage(term):
    if term in ('配给', '许配给'):
        return '婚配'
    if term in ('握着笔', '抱着手', '垂着眼', '揣着手', '眯着眼', '垂着手'):
        return '助词用法'
    return ''


@lru_cache(maxsize=32)
def _source_text(path, modified, size):
    raw = path.read_text(encoding='utf-8-sig')
    return raw, text_hash(raw)


def learned_reading(rules, directory, term, usage, source, offset):
    """只从本书独立核准的同用法替换学习。共享命中、原音和当前处都不投票。"""
    if not usage:
        return ''
    book = book_key(directory)
    votes = {}
    for rule in rules:
        pos = rule.get('occurrence')
        if (not pos or rule['book'] != book or rule['term'] != term or not rule['enabled']
                or rule.get('use_original') or rule.get('edge_guide')
                or rule.get('engine', 'Edge') != 'Edge' or rule.get('review_engine', 'Edge') != 'Edge'):
            continue
        if not rule.get('engine') and not rule.get('review_engine') and voice_key(rule['voice']) not in VOICE_MAPPING.values():
            continue
        location = pos['source'], pos['raw_offset']
        if location == (source, offset):
            continue
        # 用原章确认位置和用法，删短过的试听句不能作为共享依据。
        path = Path(book) / pos['source']
        try:
            if path.name != pos['source'] or path.is_symlink():
                continue
            stat = path.stat()
            raw, digest = _source_text(path, stat.st_mtime_ns, stat.st_size)
        except (OSError, UnicodeError):
            continue
        if digest != pos['raw_hash'] or split_usage(term, raw, pos['raw_offset']) != usage:
            continue
        value = rule['replacement']
        if rule.get('edge_split') and value in split_readings(term):
            votes[location] = (value, '')
        elif re.fullmatch(r'[\u3400-\u9fff]+', value) and rule.get('reading'):
            votes[location] = (value, rule['reading'])
    if len(votes) >= 2 and len(set(votes.values())) == 1:
        value, reading = next(iter(votes.values()))
        # 字面匹配的词只学习切分点，避免把同音替换也扩展到未知用法。
        if not reading or term in USAGES:
            return value
    return ''


def usage_key(item):
    if item.get('category') == '词组建议' and (usage := guide_usage(item['term'])):
        return usage
    if item['term'] == '穿着':
        return attire_usage(item['context'], item['context_offset'])
    if item['term'] in USAGES and item['term'] not in CONTEXT_WORDS:
        return USAGE_LABELS.get(usage_at(item['term'], item['context'], item['context_offset']), '')
    if item['term'] not in CONTEXT_WORDS:
        return ''
    return item['reason'].split('；', 1)[0] if item['suggested_reading'] else '需看原句'


def _sample_usage(term, sample, offset):
    from pronunciation_check import scan_text
    if term == '穿着':
        return attire_usage(sample, offset)
    if term in USAGES and term not in CONTEXT_WORDS:
        return USAGE_LABELS.get(usage_at(term, sample, offset))
    if '着' in term and crosses_zhe_boundary(sample, offset, offset+len(term)):
        return None
    if term not in CONTEXT_WORDS:
        return ''
    for item in scan_text(sample, include_characters=False):
        if item['offset'] == offset and item['term'] == term:
            return usage_key(item)
        if term == '一行' and item['term'] == '干一行爱一行' and offset - item['offset'] in (1, 4):
            return '职业'
    return None


def review_history(rules, engine, qwen_voices=(), *, directory):
    """按有效记录的真实出处去重；不把一条共享记录的自动匹配算成多次核准。"""
    evidence = {}
    for rule in book_rules(rules, directory):
        position = rule.get('occurrence') or rule.get('origin')
        term = rule['term']
        if not rule['enabled'] or not position or not re.fullmatch(r'[\u3400-\u9fff]{2,20}', term):
            continue
        if rule.get('engine', engine) != engine:
            continue
        # 旧记录拆分后仍保留当初实际试听的引擎。
        recorded = rule.get('review_engine')
        if not recorded:
            voice = rule['voice']
            edge = voice_key(voice) in VOICE_MAPPING.values()
            if edge == (voice in qwen_voices):
                continue  # 旧音色未知或重名，不能推断。
            recorded = 'Edge' if edge else 'Qwen'
        if recorded != engine:
            continue
        sample = rule['sample']
        offset = rule.get('sample_offset')
        if offset is None and sample.count(term) == 1:
            offset = sample.index(term)
        if type(offset) is not int or offset < 0 or not sample.startswith(term, offset):
            continue
        if crosses_known_word(sample, offset, offset + len(term)):
            continue
        # 有语境限制的推荐不能把物资「配给」、手帕等也当作曾纠正过的用法。
        usage = guide_usage(term) if rule.get('edge_guide') else _sample_usage(term, sample, offset)
        if usage is None:
            continue
        location = (position.get('book', rule['book']), position['source'], position['raw_offset'])
        originals, corrections = evidence.setdefault((term, usage), (set(), set()))
        (originals if rule.get('use_original') else corrections).add(location)
    return {key: (len(originals), len(corrections)) for key, (originals, corrections) in evidence.items()}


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
