"""记录纠音变动涉及的单章音频；保存规则与更新音频分开。"""
import json
import os
import re
import tempfile
import threading
from copy import deepcopy
from pathlib import Path

from audio_processor import prepare_reading_text
from chapter_rebuild import fingerprint, read_chapter_source, validate_single_chapter_output, UnsupportedAudioLayout
from pronunciation_store import book_key, resolve_rules, rule_matches, text_hash


_LOCK = threading.RLock()


def _key(directory, out_dir):
    return text_hash(book_key(directory) + '\0' + book_key(out_dir))


def _chapter(name):
    return isinstance(name, str) and Path(name).name == name and name.lower().endswith('.txt')


def _digest(value):
    return value is None or isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value)


def _reading_hash(raw, rules, source):
    try:
        return text_hash(prepare_reading_text(raw, '', True, rules, source=source).strip())
    except ValueError:
        return None  # 失效的位置规则不能冒充可合成的正文。


def _output_state(out_dir, source):
    try:
        return fingerprint(validate_single_chapter_output(Path(out_dir), source)), ''
    except UnsupportedAudioLayout as error:
        return None, str(error)


def _receipt_matches_file(receipt, out_dir, primary_stamp):
    archive_name = receipt.get('archive')
    stamp = primary_stamp
    if archive_name:
        if not isinstance(archive_name, str) or Path(archive_name).name != archive_name or not archive_name.endswith('.mp3'):
            return False
        folder = Path(out_dir) / '纠音备份'
        try:
            stamp = None if folder.is_symlink() else fingerprint(folder / archive_name)
        except (OSError, ValueError):
            return False
    return stamp is not None and receipt['file'] == list(stamp)


def changed_positions(raw, before, after, source):
    """只记录有效替换发生变化的位置，不把命中过的所有词条冒充本次修改。"""
    digest = text_hash(raw)
    normalized = prepare_reading_text(raw, '', False)
    mapped = {}
    def effects(rules):
        matches = rule_matches(raw, rules, source, digest, coordinates='raw')
        if raw == normalized:
            return {(start, end): rule for start, end, rule in matches if rule['enabled']}
        # 图注／推广净化和数字规范化后，原文命中不一定真的送入 TTS。
        # 位置无法对应时保留章节级待更新信息，不编造可跳转的修改明细。
        from pronunciation_context import prepared_context
        actual = {(start, end): rule['id'] for start, end, rule in
                  rule_matches(normalized, rules, source, text_hash(normalized)) if rule['enabled']}
        output = {}
        for start, end, rule in matches:
            if not rule['enabled']:
                continue
            key = start, end
            if key not in mapped:
                try:
                    mapped[key] = prepared_context(raw, start, raw[start:end])[3]
                except ValueError:
                    mapped[key] = None
            target = mapped[key]
            if target is not None and actual.get((target, target+end-start)) == rule['id']:
                output[key] = rule
        return output
    old, new = effects(before), effects(after)
    details = []
    for start, end in sorted(old.keys() | new.keys()):
        term = raw[start:end]
        previous = old.get((start, end), {}).get('replacement', term)
        current = new.get((start, end), {}).get('replacement', term)
        if previous != current:
            details.append(dict(offset=start, line=raw.count('\n', 0, start)+1,
                                raw_hash=digest, term=term, before=previous, after=current))
    return details


def merge_changes(previous, changes):
    merged = {(item['raw_hash'], item['offset'], item['term']): deepcopy(item) for item in previous}
    for item in changes:
        key = item['raw_hash'], item['offset'], item['term']
        original = merged.get(key, item)['before']
        merged[key] = dict(item, before=original)
        if original == item['after']:
            del merged[key]
    return list(merged.values())


def affected_chapters(before, after):
    """共享读法变化可能影响全书。仅位置词条变化时可限定章节。"""
    if [rule for rule in before if not rule.get('occurrence')] != [rule for rule in after if not rule.get('occurrence')]:
        return None
    def by_source(rules):
        chapters = {}
        for rule in rules:
            if position := rule.get('occurrence'):
                chapters.setdefault(position['source'], []).append(rule)
        return chapters
    old, new = by_source(before), by_source(after)
    return {name for name in old.keys() | new.keys() if old.get(name) != new.get(name)}


class CorrectionUpdateStore:
    def __init__(self, path, engine='Edge'):
        if engine not in ('Edge', 'Qwen'):
            raise ValueError('未知的朗读引擎')
        self.pending_key = 'pending_qwen' if engine == 'Qwen' else 'pending'
        self.path = Path(path)

    def _load(self):
        if not self.path.exists():
            return dict(version=1, books={})
        data = json.loads(self.path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('books'), dict):
            raise ValueError('音频更新记录格式无效，已保留原文件。')
        for identity, book in data['books'].items():
            if not isinstance(book, dict) or not all(isinstance(book.get(key), str) for key in ('source_dir', 'audio_dir')):
                raise ValueError('音频更新记录缺少书籍目录。')
            if identity != _key(book['source_dir'], book['audio_dir']):
                raise ValueError('音频更新记录的书籍标识不一致。')
            # 旧任务沿用原有共享范围，新任务分别记录。两个引擎共用实际输出文件。
            if 'pending_qwen' not in book:
                book['pending_qwen'] = deepcopy(book.get('pending'))
            for kind in ('pending', 'pending_qwen', 'rendered'):
                if not isinstance(book.get(kind), dict):
                    raise ValueError('音频更新记录缺少章节列表。')
                for name, item in book[kind].items():
                    if not _chapter(name) or not isinstance(item, dict):
                        raise ValueError('音频更新记录的章节无效。')
                    if kind != 'rendered':
                        valid = _digest(item.get('baseline')) and _digest(item.get('current')) and 'baseline' in item and 'current' in item
                    else:
                        valid = bool(item.get('text')) and _digest(item['text']) and isinstance(item.get('file'), list) and len(item['file']) == 5 and all(type(n) is int for n in item['file'])
                    if not valid:
                        raise ValueError('音频更新记录的校验信息无效。')
                    if kind != 'rendered':
                        if not isinstance(item.get('blocked', ''), str) or not isinstance(item.get('changes', []), list):
                            raise ValueError('音频更新记录的修改明细无效。')
                        for change in item.get('changes', []):
                            if (not isinstance(change, dict) or
                                not all(isinstance(change.get(key), str) for key in ('term', 'before', 'after', 'raw_hash')) or
                                not change['raw_hash'] or not _digest(change['raw_hash']) or
                                type(change.get('offset')) is not int or change['offset'] < 0 or
                                type(change.get('line')) is not int or change['line'] < 1):
                                raise ValueError('音频更新记录的位置明细无效。')
        return data

    def _save(self, data):
        self._load()  # 损坏的旧记录不得静默覆盖。
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix='.correction-update-', dir=self.path.parent)
        try:
            with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2)
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    @staticmethod
    def _book(data, directory, out_dir):
        return data['books'].setdefault(_key(directory, out_dir), dict(
            source_dir=book_key(directory), audio_dir=book_key(out_dir), pending={}, pending_qwen={}, rendered={}))

    def pending(self, directory, out_dir):
        with _LOCK:
            book = self._load()['books'].get(_key(directory, out_dir), {})
            return deepcopy(book.get(self.pending_key, {}))

    def latest_book_voice_profile(self, directory, out_dir):
        """Restore the last successful settings independently of later MP3 file changes."""
        with _LOCK:
            book = self._load()['books'].get(_key(directory, out_dir), {})
            receipts = sorted(book.get('rendered', {}).values(), key=lambda item: item['file'][3], reverse=True)
            for receipt in receipts:
                profile = receipt.get('voice_profile')
                if (not isinstance(profile, list) or len(profile) != 6 or profile[0] not in ('Edge', 'Qwen')
                        or not all(isinstance(value, str) for value in profile[:3])
                        or not all(type(value) in (int, float) for value in profile[3:])):
                    continue
                return profile
            return None

    def latest_correction_audio(self, directory, out_dir, filename):
        """Return the recorded correction audio if the file still matches."""
        audio, _ = self.correction_audio_status(directory, out_dir, filename)
        return audio

    def correction_audio_status(self, directory, out_dir, filename):
        """Read the playable correction version and its pending status together."""
        with _LOCK:
            book = self._load()['books'].get(_key(directory, out_dir), {})
            receipt = book.get('rendered', {}).get(filename, {})
            pending = filename in book.get(self.pending_key, {})
            if receipt.get('archive') and _receipt_matches_file(receipt, out_dir, None):
                return Path(out_dir) / '纠音备份' / receipt['archive'], pending
            return None, pending

    def record_change(self, directory, out_dir, before, after):
        """逐章比较实际朗读正文；同章多次变动合并，停用和删除也计入。"""
        before = resolve_rules(before, '', directory)
        after = resolve_rules(after, '', directory)
        sources = affected_chapters(before, after)
        paths = (Path(directory).glob('*.txt') if sources is None
                 else (Path(directory) / name for name in sources if _chapter(name)))
        changes = {}
        for path in sorted(paths):
            if path.is_symlink() or not path.is_file():
                continue
            raw = path.read_text(encoding='utf-8-sig')
            old, new = _reading_hash(raw, before, path.name), _reading_hash(raw, after, path.name)
            if old == new:
                continue
            stamp, blocked = _output_state(out_dir, path.name)
            if stamp is not None or blocked:
                changes[path.name] = old, new, changed_positions(raw, before, after, path.name)
        with _LOCK:
            data = self._load()
            if not changes:
                return self.pending(directory, out_dir)
            book = self._book(data, directory, out_dir)
            for name, (old, new, positions) in changes.items():
                current_stamp, blocked = _output_state(out_dir, name)
                receipt = book['rendered'].get(name)
                baseline = book[self.pending_key].get(name, {}).get('baseline', old)
                # 两个引擎共用同一份音频，另一引擎可能已在此期间重新生成。
                if not blocked and receipt and _receipt_matches_file(receipt, out_dir, current_stamp):
                    baseline = receipt['text']
                if new == baseline:
                    book[self.pending_key].pop(name, None)
                else:
                    details = merge_changes(book[self.pending_key].get(name, {}).get('changes', []), positions)
                    book[self.pending_key][name] = dict(baseline=baseline, current=new, changes=details, blocked=blocked)
            self._save(data)
            return deepcopy(book[self.pending_key])

    def refresh_targets(self, directory, out_dir, rules):
        """准备更新前重新核对正文；外部修改 TXT 后不沿用旧的目标摘要。"""
        snapshot = self.pending(directory, out_dir)
        applicable = resolve_rules(rules, '', directory)
        checked = {}
        for name in snapshot:
            try:
                raw = read_chapter_source(Path(directory) / name).decode('utf-8-sig')
                digest = _reading_hash(raw, applicable, name)
                checked[name] = (digest, '' if digest is not None else '局部纠音已失效，请重新定位')
            except UnicodeError:
                checked[name] = (None, '原文 TXT 编码无法读取')
            except ValueError as error:
                checked[name] = (None, str(error))
        with _LOCK:
            data = self._load()
            book = data['books'].get(_key(directory, out_dir))
            if not book:
                return {}
            for name, (digest, source_error) in checked.items():
                if book[self.pending_key].get(name) == snapshot[name]:
                    if source_error:
                        book[self.pending_key][name]['blocked'] = source_error
                        continue
                    receipt = book['rendered'].get(name)
                    try:
                        stamp, blocked = _output_state(out_dir, name)
                    except (OSError, ValueError) as error:
                        stamp, blocked = None, str(error)
                    if (not blocked and receipt and receipt['text'] == digest
                            and _receipt_matches_file(receipt, out_dir, stamp)):
                        book[self.pending_key].pop(name)
                    else:
                        book[self.pending_key][name]['current'] = digest
                        book[self.pending_key][name]['blocked'] = blocked
            self._save(data)
            return deepcopy(book[self.pending_key])

    def generated(self, directory, out_dir, filename, prepared_text, *, voice_profile=None, archive=None):
        """只在完整 MP3 成功发布后调用；旧任务不能清除后来的纠音变动。"""
        if not _chapter(filename):
            raise ValueError('生成记录的章节名无效。')
        output = validate_single_chapter_output(Path(out_dir), filename)
        if archive is not None:
            output = Path(archive)
            folder = Path(out_dir) / '纠音备份'
            if output.parent != folder or folder.is_symlink():
                raise ValueError('纠音音频不在备份目录内。')
        stamp = fingerprint(output)
        if stamp is None:
            raise ValueError('完整音频尚未生成，不能标记为已更新。')
        digest = text_hash(prepared_text.strip())
        with _LOCK:
            data = self._load()
            book = self._book(data, directory, out_dir)
            book['rendered'][filename] = dict(text=digest, file=list(stamp))
            if archive is not None:
                book['rendered'][filename]['archive'] = output.name
            if voice_profile is not None:
                book['rendered'][filename]['voice_profile'] = voice_profile
            pending = book[self.pending_key].get(filename)
            if pending and pending['current'] == digest:
                book[self.pending_key].pop(filename)
            self._save(data)
