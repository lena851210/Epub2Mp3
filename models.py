# -*- coding: utf-8 -*-
"""
模块1：配置管理、字数估算、TTS、文本处理工具
"""

import os
import re
import json
import threading
import unicodedata
import asyncio
import contextlib
import warnings
from enum import Enum
from typing import Dict, Any, List, Tuple

from bs4 import BeautifulSoup, Comment, NavigableString, Tag, XMLParsedAsHTMLWarning
import edge_tts
from text_cleanup import remove_promotional_content, clean_epub_reading_text

# ====== 常量定义 ======
BASE_WORDS_PER_MINUTE = 300
DEFAULT_VOICE_NAME = "zh-CN-YunjianNeural"
DEFAULT_SPEED = 0.8
DEFAULT_PITCH = 0
DEFAULT_VOLUME = 100
DEFAULT_WORDS_PER_MINUTE = int(BASE_WORDS_PER_MINUTE * DEFAULT_SPEED)


class TTSResult(str, Enum):
    """一次 TTS segment 的明确结果，避免把用户停止误判为失败。"""

    SUCCESS = "success"
    FAILED = "failed"
    STOPPED = "stopped"


class TTSRequestTimeout(TimeoutError):
    """单个 TTS segment 超过允许的总等待时间。"""


class TTSRequestStopped(Exception):
    """用户主动取消当前 TTS segment。"""

VOICE_MAPPING = {
    "晓晓(女)": "zh-CN-XiaoxiaoNeural",
    "晓伊(女)": "zh-CN-XiaoyiNeural",
    "云健(男)": "zh-CN-YunjianNeural",
    "云希(男)": "zh-CN-YunxiNeural",
    "云夏(男)": "zh-CN-YunxiaNeural",
    "云扬(男)": "zh-CN-YunyangNeural",
    "晓北(辽宁,女)": "zh-CN-liaoning-XiaobeiNeural",
    "晓妮(陕西,女)": "zh-CN-shaanxi-XiaoniNeural",
    "云皓(男)": "zh-CN-YunhaoNeural",
    "晓萱(女)": "zh-CN-XiaoxuanNeural",
    "云枫(男)": "zh-CN-YunfengNeural",
    "晓梦(女)": "zh-CN-XiaomengNeural"
}

# HTML 标签分类
HEADING_TAGS = ("h1","h2","h3","h4","h5","h6")
BLOCK_TAGS = HEADING_TAGS + ("p","li","dd","dt","blockquote","pre","article","section","div")
INLINE_UNWRAP = ("a","span","em","strong","b","i","u","font","mark","small","sub","sup","code","kbd","s")
REMOVE_TAGS = ("script","style","header","footer","nav","aside","figure","figcaption","table","svg","img","video","audio","noscript")
# ref/ref1 也用于人物小传和引文的排版，不能单凭类名判定为脚注。
NOISE_KEYWORDS = ("footnote","note","noteref","citation","cite","xref","header","footer","copyright","pagebreak","page-num","toc","index")


# ====== 【Class 1】配置管理器 ======
class ConfigManager:
    """管理程序配置文件"""
    def __init__(self, config_file: str):
        self.config_file = config_file
        self._lock = threading.RLock()           # 🟢 先初始化这个
        self._auto_save_timer = None
        self._dirty = False
        self.config = self._load()               # 🟢 再调用这个

    def _load(self) -> Dict[str, Any]:
        """加载配置文件"""
        default = {
            "edge": {
                "voice_name": DEFAULT_VOICE_NAME,
                "speed": DEFAULT_SPEED,
                "pitch": DEFAULT_PITCH,
                "volume": DEFAULT_VOLUME,
            },
            "last_txt_dir": "",
            "last_epub_path": "",
            "merge_audio": True,
            "target_duration": 40,
            "words_per_minute": DEFAULT_WORDS_PER_MINUTE
        }
        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                    # 纠音改由个人词库逐条控制，旧总开关不再影响转换。
                    cfg.pop('pronunciation_corrections', None)
                    for key in default:
                        if key not in cfg:
                            cfg[key] = default[key]
                    return cfg
            except Exception:
                return default
        else:
            self._save(default)
            return default

    def _save(self, cfg: Dict = None):
        """保存配置文件"""
        try:
            with self._lock:
                with open(self.config_file, "w", encoding="utf-8") as f:
                    json.dump(cfg or self.config, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"配置保存失败: {e}")

    def get(self, key: str, default=None):
        """获取配置值"""
        with self._lock:
            return self.config.get(key, default)

    def set(self, key: str, value: Any):
        """设置配置值"""
        with self._lock:
            self.config[key] = value
            self._dirty = True
        self._schedule_save()

    def _schedule_save(self):
        """延迟保存（2秒后）"""
        with self._lock:
            if self._auto_save_timer:
                try:
                    self._auto_save_timer.cancel()
                except Exception:
                    pass
            self._auto_save_timer = threading.Timer(2.0, self._flush)
            self._auto_save_timer.daemon = True
            self._auto_save_timer.start()

    def _flush(self):
        """立即保存"""
        with self._lock:
            if self._dirty:
                self._save()
                self._dirty = False

    def flush(self):
        """手动强制保存"""
        self._flush()


# ====== 【Class 2】字数估算器 ======
class DurationEstimator:
    """估算文本朗读时长"""
    def __init__(self, base_wpm: int = BASE_WORDS_PER_MINUTE):
        self.base_wpm = base_wpm
        self.cache = {}
        self._lock = threading.RLock()

    def count_chars(self, text: str) -> int:
        """计算文本字数（去除空白）"""
        return len(text.replace(" ", "").replace("\n", "").replace("\t", ""))

    def estimate_seconds(self, chars: int, wpm: int) -> int:
        """估算秒数"""
        effective_wpm = max(1, wpm)
        return int(round(chars / effective_wpm * 60))

    def cache_file_chars(self, file_path: str, text: str) -> int:
        """缓存文件字数"""
        chars = self.count_chars(text)
        with self._lock:
            self.cache[file_path] = chars
        return chars

    def get_cached_chars(self, file_path: str) -> int:
        """获取缓存的字数"""
        with self._lock:
            return self.cache.get(file_path, 0)

    def clear_cache(self):
        """清除缓存"""
        with self._lock:
            self.cache.clear()


# ====== 【Class 3】TTS 包装器 ======
class EdgeTTSWrapper:
    """Edge TTS 语音合成包装"""

    def __init__(self):
        # 启动时直接使用本地预设，避免网络波动阻塞整个界面。
        # 用户点击“刷新列表”时，再联网过滤当前真正可用的音色。
        self.voices = list(VOICE_MAPPING.keys())
        self.available_voice_codes = set()

    def _fetch_available_voice_codes(self) -> set:
        """获取 edge-tts 当前真实可用的 voice short name 集合"""
        loop = asyncio.new_event_loop()
        try:
            raw_voices = loop.run_until_complete(edge_tts.list_voices())

            voice_codes = set()
            for item in raw_voices:
                # edge-tts 返回的字段通常包含 ShortName
                short_name = item.get("ShortName")
                if short_name:
                    voice_codes.add(short_name)
            return voice_codes
        except Exception as e:
            print("获取真实可用声音列表失败:", e)
            return set()
        finally:
            loop.close()

    def _build_visible_voice_labels(self, available_codes: set) -> list:
        """
        根据真实可用的 voice code，过滤出 UI 中应显示的中文标签。
        如果获取失败，则退回到全部 VOICE_MAPPING（避免整个菜单为空）。
        """
        if not available_codes:
            return list(VOICE_MAPPING.keys())

        labels = []
        for label, code in VOICE_MAPPING.items():
            if code in available_codes:
                labels.append(label)

        # 如果交集为空，为避免 UI 完全空白，退回全部
        return labels if labels else list(VOICE_MAPPING.keys())

    def _load_voices_blocking(self):
        """同步加载声音列表"""
        try:
            self.available_voice_codes = self._fetch_available_voice_codes()
            self.voices = self._build_visible_voice_labels(self.available_voice_codes)
        except Exception as e:
            print("同步加载声音列表失败:", e)
            self.available_voice_codes = set()
            self.voices = list(VOICE_MAPPING.keys())

    def refresh_voices(self):
        """刷新声音列表"""
        self._load_voices_blocking()
        return self.voices

    def _resolve_voice_code(self, voice: str) -> str:
        """允许 voice 既可以是 UI 标签，也可以直接是 zh-CN-xxxNeural 代码"""
        if not voice:
            return DEFAULT_VOICE_NAME

        # 1) UI 标签（例如：晓晓(女)）
        if voice in VOICE_MAPPING:
            return VOICE_MAPPING[voice]

        # 2) 直接传入的 voice code（例如：zh-CN-XiaoxiaoNeural）
        if voice in VOICE_MAPPING.values():
            return voice
        if isinstance(voice, str) and re.match(r"^[a-z]{2}-[A-Z]{2}-", voice):
            return voice

        return DEFAULT_VOICE_NAME

    def text_to_speech(
        self,
        text: str,
        voice: str,
        speed: float,
        pitch: float,
        volume: float,
        output_file: str,
        total_timeout: float = 75.0,
        cancel_event: threading.Event = None,
    ):
        """文本转语音；支持单 segment 总超时和用户主动取消。"""
        edge_voice = self._resolve_voice_code(voice)


        async def _synth():
            communicate = edge_tts.Communicate(
                text,
                edge_voice,
                rate=f"{(speed - 1) * 100:+.0f}%",
                pitch=f"{pitch:+.0f}Hz",
                volume=f"{volume:+.0f}%"
            )
            save_task = asyncio.create_task(communicate.save(output_file))
            loop = asyncio.get_running_loop()
            deadline = loop.time() + max(0.01, float(total_timeout))

            try:
                while not save_task.done():
                    if cancel_event is not None and cancel_event.is_set():
                        save_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await save_task
                        raise TTSRequestStopped("用户已停止当前语音请求")

                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        save_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await save_task
                        raise TTSRequestTimeout(
                            f"单段语音请求超过 {float(total_timeout):.0f} 秒"
                        )

                    done, _pending = await asyncio.wait(
                        {save_task},
                        timeout=min(0.25, remaining),
                    )
                    if done:
                        await save_task
                        return
            finally:
                if not save_task.done():
                    save_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await save_task

        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(_synth())
        finally:
            loop.close()


# ====== 文本处理工具函数 ======

def normalize_whitespace(text: str) -> str:
    """规范化空白字符"""
    text = re.sub(r"[\u00AD\u200B-\u200F\u2028\u2029\uFEFF]", "", text)
    text = text.replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\r\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def safe_node_attrs(node: Any) -> str:
    """安全获取节点属性"""
    if not isinstance(node, Tag):
        return ""
    classes = node.get("class", []) or []
    if not isinstance(classes, (list, tuple)):
        classes = [str(classes)]
    id_attr = node.get("id", "") or ""
    epub_type = node.get("epub:type", "") or ""
    parts = []
    if classes:
        parts.append(" ".join([str(x) for x in classes if x]))
    if id_attr:
        parts.append(str(id_attr))
    if epub_type:
        parts.append(str(epub_type))
    return " ".join(parts).lower()


def looks_like_noise(node: Any) -> bool:
    """判断节点是否为噪音（脚注等）"""
    # 不少 EPUB 会给正文标题加上 sigil_toc_id_x 锚点。
    # 它们是“目录定位到正文”的标记，不是目录噪音。
    try:
        if getattr(node, "name", "") in HEADING_TAGS:
            return False
        if isinstance(node, Tag) and node.find_parent(HEADING_TAGS):
            return False
    except Exception:
        pass

    attrs = safe_node_attrs(node)
    # 匹配语义属性词，不能因 notebook / preference 等普通类名包含 note / ref 而删正文。
    return any(re.search(rf'(?:^|[\s_-]){re.escape(k)}s?(?:$|[\s_-]|\d)', attrs) for k in NOISE_KEYWORDS)


_FIGURE_LABEL_RE = re.compile(r"^图\s*([0-9]+(?:[-－–—.．][0-9]+)*)(?![0-9])")


def remove_image_only_captions(soup: BeautifulSoup):
    """只删除图片旁、结构明确的短图题，返回被移除的图号。"""
    removed_labels = set()
    candidates = []
    for image in list(soup.find_all("img")):
        parent = image.parent
        # 同一容器内（img 与 p 并列），或图片独占块的紧邻兄弟。
        for sibling in (image.find_previous_sibling(), image.find_next_sibling()):
            if isinstance(sibling, Tag) and sibling.name in ("p", "figcaption") and sibling.find("img") is None:
                candidates.append(sibling)
        image_block = parent if isinstance(parent, Tag) and parent.name not in ("body", "html") and not parent.get_text(strip=True) else image
        for sibling in (image_block.find_previous_sibling(), image_block.find_next_sibling()):
            if isinstance(sibling, Tag) and sibling.name in ("p", "div", "figcaption") and sibling.find("img") is None:
                candidates.append(sibling)

    seen = set()
    for caption in candidates:
        if id(caption) in seen or caption.parent is None:
            continue
        seen.add(id(caption))
        caption_text = text_of(caption).strip()
        label = _FIGURE_LABEL_RE.match(caption_text)
        # 不删包含完整解释句的长图注；也不把“图1-1说明了……”当图题。
        suffix = caption_text[label.end():] if label else ""
        numbered_title = bool(label and (not suffix or suffix[0].isspace() or suffix[0] in "：:"))
        if (numbered_title and len(caption_text) <= 120 and not re.search(r"[。！？!?]", caption_text)) or (caption_text.startswith(("▲", "△")) and len(caption_text) <= 80):
            if label:
                removed_labels.add(label.group(1))
            caption.decompose()
    return removed_labels


def remove_simple_figure_references(text: str, labels) -> str:
    """仅清理已删除图题的简单指引，不删除解释性正文或未知图号。"""
    for label in sorted(labels, key=len, reverse=True):
        number = re.escape(label)
        reference = rf"(?:参见|请见|见)图\s*{number}(?![0-9\-－–—.．][0-9]|[0-9])"
        shown = rf"如图\s*{number}(?![0-9\-－–—.．][0-9]|[0-9])所示"
        phrase = rf"(?:{reference}|{shown})"
        text = re.sub(rf"[（(]\s*{phrase}\s*[）)]", "", text)
        # 要求指引后是逗号、句末或换行，保护“见图1-1中的曲线”等句子。
        text = re.sub(rf"[，,、]?\s*{phrase}(?:[，,]|(?=[。；;！？!?\n]|$))", "", text)
    return text


def prepare_soup(html: str) -> BeautifulSoup:
    """清理 HTML 并准备 BeautifulSoup"""
    # EPUB 正文通常是 XHTML；按 HTML 宽容解析是有意为之，
    # 只屏蔽 BeautifulSoup 对这一已知场景的提示。
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", XMLParsedAsHTMLWarning)
        soup = BeautifulSoup(html, "lxml")
    
    # 图片本身会在下一步删除，先借助它与图注的位置关系过滤无意义朗读。
    removed_figure_labels = remove_image_only_captions(soup)

    # 删除不需要的标签
    for t in list(soup.find_all(REMOVE_TAGS)):
        try:
            t.decompose()
        except Exception:
            pass
    
    # 删除噪音节点
    for t in list(soup.find_all(True)):
        try:
            if looks_like_noise(t):
                t.decompose()
            elif t.get('role') in ['note', 'comment', 'footnote', 'doc-footnote', 'doc-endnote', 'doc-noteref']:
                t.decompose()
            elif any(keyword in (t.get('class') or []) for keyword in ['note', 'footnote', 'annotation', 'comment']):
                t.decompose()
        except Exception:
            continue
    
    # 只去掉结构明确的脚注链接；保留年份 (2024)、数学指数和正文中的数字列表。
    for anchor in list(soup.find_all('a', href=True)):
        if re.fullmatch(r'#(?:fn|footnotes?|notes?|endnotes?)[_.-]?\d+', anchor.get('href', ''), re.I):
            if re.fullmatch(r'[\[【（(]?\d{1,3}[\]】）)]?|[①-⑳†‡*]', anchor.get_text(strip=True)):
                anchor.decompose()

    # 展开内联标签
    for tagname in INLINE_UNWRAP:
        for t in list(soup.find_all(tagname)):
            try:
                t.unwrap()
            except Exception:
                pass
    
    soup.__dict__["_removed_figure_labels"] = removed_figure_labels
    return soup


def extract_title_from_soup(soup: BeautifulSoup) -> str:
    """从 BeautifulSoup 中提取标题"""
    for tag in HEADING_TAGS:
        el = soup.find(tag)
        if el:
            title_text = " ".join(el.stripped_strings)
            if title_text:
                title_text = re.sub(r'^\d+[.．、](?!\d)\s*', '', title_text).strip()
                if title_text:
                    return title_text
    
    title_el = soup.find("title")
    if title_el:
        title_text = " ".join(title_el.stripped_strings)
        if title_text:
            title_text = re.sub(r'^\d+[.．、](?!\d)\s*', '', title_text).strip()
            return title_text
    
    return ""


def text_of(el: Tag) -> str:
    """提取元素的文本"""
    try:
        return " ".join(s.strip() for s in el.stripped_strings)
    except Exception:
        try:
            return "".join([str(x) for x in el.stripped_strings])
        except Exception:
            return ""


def soup_to_paragraphs(soup: BeautifulSoup) -> str:
    """按正文顺序收集文本，保留块级标签之外的文字和显式换行。"""
    body = soup.body if soup.body else soup
    paras: List[str] = []
    buffer: List[str] = []
    current_owner = None

    def flush():
        # 源码缩进不等于正文换行；显式 br 在遍历时单独分段。
        value = re.sub(r'\s+', ' ', ''.join(buffer)).strip()
        if value:
            paras.append(value)
        buffer.clear()

    for node in body.descendants:
        if isinstance(node, Comment):
            continue
        if isinstance(node, Tag):
            if node.name == 'br' and node.find_parent(HEADING_TAGS):
                buffer.append(' ')
                continue
            if node.name in BLOCK_TAGS or node.name == 'br':
                flush()
            continue
        if not isinstance(node, NavigableString):
            continue
        # 非空字符串的块级归属改变时分段，外层直接文字也不会漏掉。
        parent = node.find_parent(BLOCK_TAGS)
        if parent is not current_owner:
            flush()
            current_owner = parent
        buffer.append(str(node))
    flush()
    return normalize_whitespace('\n\n'.join(paras))


def clean_text_from_html_bytes(html_bytes: bytes) -> Tuple[str, str]:
    """从 HTML 字节中清理文本"""
    html_str = html_bytes.decode("utf-8", errors="ignore")
    soup = prepare_soup(html_str)
    title = extract_title_from_soup(soup)
    text = soup_to_paragraphs(soup)
    text = remove_simple_figure_references(text, soup.__dict__.get("_removed_figure_labels", set()))
    text = remove_promotional_content(text)
    text = clean_epub_reading_text(text)
    text = merge_broken_short_lines(text)
    text = normalize_whitespace(text)
    return title, text


def merge_broken_short_lines(text: str) -> str:
    """合并断裂的短行"""
    lines = [ln.rstrip() for ln in text.splitlines()]
    merged = []
    buf = []
    for ln in lines:
        s = ln.strip()
        if not s:
            if buf:
                if len(buf) >= 3:
                    merged.append("".join(buf))
                else:
                    merged.extend(buf)
                buf = []
            merged.append("")
            continue
        short_line = len(s) <= 3
        if short_line:
            buf.append(s)
        else:
            if buf:
                if len(buf) >= 3:
                    merged.append("".join(buf))
                else:
                    merged.extend(buf)
                buf = []
            merged.append(s)
    if buf:
        if len(buf) >= 3:
            merged.append("".join(buf))
        else:
            merged.extend(buf)

    paragraphs = []
    para_buf = []
    for ln in merged:
        if not ln:
            if para_buf:
                paragraphs.append(" ".join(para_buf))
                para_buf = []
        else:
            para_buf.append(ln)
    if para_buf:
        paragraphs.append(" ".join(para_buf))

    result = "\n\n".join([normalize_whitespace(p) for p in paragraphs])
    return normalize_whitespace(result)


def sanitize_filename(name: str, max_len: int = 80) -> str:
    """清理文件名"""
    if not name:
        return "无标题章节"
    name = unicodedata.normalize("NFKC", str(name)).strip()
    name = re.sub(r'[\\/:*?"<>|\n\r\t]+', "", name)
    name = re.sub(r"\s+", " ", name)
    if len(name) > max_len:
        name = name[:max_len].rstrip()
    return name or "无标题章节"
