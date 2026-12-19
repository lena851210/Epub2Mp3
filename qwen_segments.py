"""Text boundaries shared by chapter synthesis and Qwen previews."""
import re
import unicodedata

MODEL_SEGMENT_LIMIT = 40


def split_qwen_text(text, limit=70):
    if limit < 1:
        raise ValueError('limit must be positive')
    chunks = []
    remaining = text
    while len(remaining) > limit:
        candidate = remaining[:limit]
        endings = list(re.finditer(r'[。！？!?；;][”’」』）)]*', candidate))
        if not endings:
            endings = list(re.finditer(r'[，、,:：\n]', candidate))
        cut = endings[-1].end() if endings else limit
        chunks.append(remaining[:cut])
        remaining = remaining[cut:]
    if remaining:
        chunks.append(remaining)
    assert ''.join(chunks) == text
    return chunks


CHAPTER_CHUNK_LIMIT = 500


def has_spoken_content(text):
    return any(unicodedata.category(char)[0] not in 'PZC' for char in text)


def qwen_chapter_chunks(text):
    """Group prepared chapter text into worker requests without changing its offsets."""
    return [chunk for chunk in split_qwen_text(text.strip(), limit=CHAPTER_CHUNK_LIMIT) if has_spoken_content(chunk)]


def qwen_chapter_excerpt(text, start=None, end=None):
    """Get the exact model segment(s) used at the selected chapter position."""
    offset = len(text) - len(text.lstrip())
    selected = []
    for chunk in split_qwen_text(text.strip(), limit=CHAPTER_CHUNK_LIMIT):
        chunk_end = offset + len(chunk)
        if end is not None and offset >= end:
            break
        if has_spoken_content(chunk) and (start is None or chunk_end > start):
            for segment in split_qwen_text(chunk, limit=MODEL_SEGMENT_LIMIT):
                boundary = offset + len(segment)
                if end is not None and offset >= end:
                    break
                if has_spoken_content(segment) and (start is None or start < boundary):
                    selected.append(segment)
                    if end is None or end <= boundary:
                        return selected[0] if len(selected) == 1 else selected
                offset = boundary
        offset = chunk_end
    return selected[0] if len(selected) == 1 else selected
