"""Inspect and clean only this app's chapter resume files."""
import hashlib
import json
import os
import re
from contextlib import contextmanager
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


def scan_cache(cache_root, is_obsolete):
    """Return disposable groups, total bytes and unclassified legacy bytes."""
    disposable, total, unknown = {}, 0, 0
    if cache_root.is_symlink():
        raise OSError('续跑缓存目录是链接。')
    if not cache_root.is_dir():
        return disposable, total, unknown
    for group in cache_root.iterdir():
        if not _KEY.fullmatch(group.name) or group.is_symlink() or not group.is_dir():
            continue
        files = tuple(group.iterdir())
        segments = [path for path in files if _SEGMENT.fullmatch(path.name)
                    and not path.is_symlink() and path.is_file()]
        size = sum(path.stat().st_size for path in segments)
        total += size
        manifest = group / MANIFEST_NAME
        if any(path not in segments and path != manifest for path in files) or manifest.is_symlink():
            unknown += size
            continue
        if manifest.exists() and not manifest.is_file():
            unknown += size
            continue
        if not segments or all(path.suffix == '.mp3' for path in segments):
            disposable[group] = (files, size)
            continue
        try:
            details = json.loads(manifest.read_text(encoding='utf-8'))
        except (OSError, UnicodeError, ValueError):
            unknown += size
            continue
        obsolete = is_obsolete(details) if isinstance(details, dict) and details.get('version') == 1 else None
        if obsolete is None:
            unknown += size
        elif obsolete:
            disposable[group] = (files, size)
    return disposable, total, unknown
