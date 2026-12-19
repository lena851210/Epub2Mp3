"""Inspect and clean only this app's chapter resume files."""
import hashlib
import json
import logging
import os
import re
from contextlib import contextmanager
from functools import cache
from pathlib import Path

try:
    import fcntl
except ImportError:
    fcntl = None

CACHE_NAME = '.qwen-resume'
MANIFEST_NAME = 'chapter.json'
_KEY = re.compile(r'[0-9a-f]{64}')
_SEGMENT = re.compile(r'[1-9][0-9]*\.(wav|mp3)')


@contextmanager
def cache_lock(cache_root):
    """Serialize cache writes and cleanup across local conversion jobs."""
    if fcntl is None or cache_root.is_symlink():
        raise OSError('无法锁定续跑缓存目录。')
    cache_root.mkdir(exist_ok=True)
    fd = os.open(cache_root / '.lock', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise OSError('续跑缓存正在使用，请等转换完成后再清理。') from error
        yield


def write_manifest(directory, filename, reading_hash, identity):
    if not isinstance(identity, (list, tuple)) or len(identity) != 2:
        return
    profile, assets = identity
    if not isinstance(profile, (list, tuple)) or len(profile) != 4 or not isinstance(profile[0], str):
        return
    manifest = directory / MANIFEST_NAME
    if os.path.lexists(manifest):
        return
    details = dict(version=1, source=filename, reading_hash=reading_hash,
                   voice=profile[0], assets_hash=asset_hash(assets))
    with manifest.open('x', encoding='utf-8') as stream:
        json.dump(details, stream, ensure_ascii=False)


def asset_hash(assets):
    if assets is None:
        return None
    return hashlib.sha256(json.dumps(assets, ensure_ascii=False).encode('utf-8')).hexdigest()


def prune_cache(cache_root, source_dir, prepare_reading, voice_assets, should_stop):
    """Remove confirmed obsolete groups while the conversion holds the book cache lock."""
    if cache_root.is_symlink():
        raise OSError('续跑缓存目录是链接。')
    # The older manifest identifies a chapter by filename. Both source names can share an output directory.
    book_name = source_dir.name.removesuffix('_txt')
    alternate_name = book_name if source_dir.name.endswith('_txt') else book_name + '_txt'
    if (source_dir.is_symlink() or cache_root.parent.is_symlink() or not source_dir.is_dir()
            or (source_dir.parent / alternate_name).is_dir()):
        return

    @cache
    def reading_hashes(filename):
        path = source_dir / filename
        if path.is_symlink() or not path.is_file():
            return None
        data = path.read_bytes()
        plain = data.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')
        # Older normal exports hashed stripped text, and correction rebuilds hashed the unstripped text.
        normal = prepare_reading(plain, source=filename).strip()
        rebuilt = prepare_reading(data.decode('utf-8-sig'), source=filename)
        return {hashlib.sha256(text.encode('utf-8')).hexdigest() for text in (normal, rebuilt)}

    @cache
    def current_assets(voice):
        return asset_hash(voice_assets(voice))

    for group in cache_root.iterdir():
        if should_stop():
            break
        try:
            if not _KEY.fullmatch(group.name) or group.is_symlink() or not group.is_dir():
                continue
            files = tuple(group.iterdir())
            if any(path.is_symlink() or not path.is_file()
                   or (path.name != MANIFEST_NAME and not _SEGMENT.fullmatch(path.name)) for path in files):
                continue
            if any(path.suffix == '.wav' for path in files):
                if not _obsolete_wav_group(group, reading_hashes, current_assets):
                    continue
            for path in files:
                path.unlink()
            group.rmdir()
        except (OSError, ValueError) as error:
            logging.getLogger(__name__).debug('Skipping cache group %s: %s', group, error)


def _obsolete_wav_group(group, reading_hashes, current_assets):
    details = json.loads((group / MANIFEST_NAME).read_text(encoding='utf-8'))
    if not isinstance(details, dict) or details.get('version') != 1:
        return False
    filename, digest = details.get('source'), details.get('reading_hash')
    voice, assets = details.get('voice'), details.get('assets_hash')
    if (not isinstance(filename, str) or Path(filename).name != filename or not filename.lower().endswith('.txt')
            or not isinstance(voice, str) or not isinstance(assets, str) or not _KEY.fullmatch(assets)
            or not isinstance(digest, str) or not _KEY.fullmatch(digest)):
        return False
    hashes = reading_hashes(filename)
    current = current_assets(voice)
    return hashes is not None and current is not None and (current != assets or digest not in hashes)
