"""本书逐处核对记录，与可复用纠音词库分开保存。"""
import json
import os
import tempfile
from hashlib import sha256
from pathlib import Path

from pronunciation_store import book_key


class ReviewStore:
    def __init__(self, path):
        self.path = Path(path)

    def load(self):
        if not self.path.exists():
            return {}
        data = json.loads(self.path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('books'), dict):
            raise ValueError('核对记录格式无效，请保留文件并检查备份')
        books = data['books']
        if any(not isinstance(key, str) or not isinstance(ids, list) or
               any(not isinstance(value, str) for value in ids) for key, ids in books.items()):
            raise ValueError('核对记录内容无效，请保留文件并检查备份')
        return books

    @staticmethod
    def key(directory):
        return sha256(book_key(directory).encode('utf-8')).hexdigest()

    def confirmed(self, directory):
        return set(self.load().get(self.key(directory), []))

    def set_confirmed(self, directory, ids, correct=True):
        books = self.load()  # 原文件损坏时不覆盖。
        key = self.key(directory)
        current = set(books.get(key, []))
        current.update(ids) if correct else current.difference_update(ids)
        books[key] = sorted(current)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix='.pronunciation-review-', dir=self.path.parent)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump({'version': 1, 'books': books}, stream, ensure_ascii=False, indent=2)
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)
        return current
