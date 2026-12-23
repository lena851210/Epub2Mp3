"""只保留用户圈定的位置。原文、核准状态和朗读规则由各自的模块负责。"""
import json
import os
import tempfile
from pathlib import Path

from pronunciation_store import book_key, text_hash


class KeywordStore:
    def __init__(self, path, directory, engine):
        self.path = Path(path)
        self.key = text_hash(engine + '\0' + book_key(directory))
        self.positions = self._read().get(self.key, {})
        self.pending = None

    def _read(self):
        if not self.path.exists():
            return {}
        data = json.loads(self.path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('books'), dict):
            raise ValueError('关键词位置文件格式无效。')
        for entries in data['books'].values():
            if not isinstance(entries, dict) or any(
                    not isinstance(pair, list) or len(pair) != 2
                    or any(type(n) is not int for n in pair) or pair[0] < 0 or not 1 <= pair[1] <= 80
                    for pair in entries.values()):
                raise ValueError('关键词位置无效。')
        return data['books']

    def stage(self, item, offset, term):
        # review_id 已包含章节名、正文摘要、原始位置和原候选。正文变化后不沿用。
        local = offset - item['offset'] + item['context_offset']
        if not 1 <= len(term) <= 80 or local < 0 or not item['context'].startswith(term, local):
            raise ValueError('请选择原句中的连续文字。')
        self.pending = (item['review_id'], [offset, len(term)])

    def save(self, item, offset, term):
        self.stage(item, offset, term)
        self.commit()

    def validate(self):
        # 先验证已有位置文件，避免发现文件损坏时已经改写读音记录。
        self._read()

    def commit(self):
        if not self.pending:
            return
        identity, position = self.pending
        books = self._read()
        entries = books.setdefault(self.key, {})
        entries[identity] = position
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix='.pronunciation-keywords-', dir=self.path.parent)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump({'version': 1, 'books': books}, stream)
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)
        self.positions = entries
        self.pending = None

    def restore(self, item):
        position = self.positions.get(item['review_id'])
        if self.pending and self.pending[0] == item['review_id']:
            position = self.pending[1]
        if not position:
            return item
        offset, size = position
        start = offset - item['offset'] + item['context_offset']
        if start < 0 or start + size > len(item['context']):
            return item
        return dict(item, term=item['context'][start:start+size], offset=offset,
                    context_offset=start, selected_keyword=True, record_only=False,
                    suggested_reading='', reference='', candidate_context='', candidate_method='')
