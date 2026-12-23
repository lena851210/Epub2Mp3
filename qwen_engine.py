"""Isolated local Qwen process with cancellation."""
import json
from contextlib import contextmanager
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
from typing import NamedTuple
from uuid import uuid4

from models import TTSRequestStopped

ROOT = Path(__file__).resolve().parent
LOCAL = ROOT / 'outputs' / 'pronunciation-context-benchmark' / '.qwen-local'
DESIGN_TEXT = '雨渐渐停了。她把书合上，走到窗前。街道上已有几个行人，远处的树叶还挂着水珠。'
QWEN_VOICE = 'Serena · 平稳旁白'
QWEN_MALE_VOICE = 'Uncle_Fu · 平稳旁白'
QWEN_AUDIO_DEFAULTS = {QWEN_VOICE: (1.0, 0.0, 0.0), QWEN_MALE_VOICE: (1.06, 0.0, 2.0)}
QWEN_AUDIO_LIMITS = ((0.50, 3.00), (-5.0, 5.0), (-10.0, 10.0))
REFERENCE_TEXT = (
    '天刚蒙蒙亮，山间的雾还没有散。了如和尚带着一行人沿石阶慢慢走下去。'
    '昨夜下过雨，路面有些湿滑。走到山脚，他们看见远处升起炊烟，便在路旁停下来歇了一会儿。'
)

class VoiceReference(NamedTuple):
    filename: str
    transcript: str
    output_suffix: str


QWEN_VOICES = {
    QWEN_VOICE: VoiceReference('qwen-local-1.7b-serena-calm.mp3', REFERENCE_TEXT, '_Qwen_Base'),
    QWEN_MALE_VOICE: VoiceReference(
        'qwen-local-1.7b-uncle-fu-narrator.wav',
        '清晨，雨渐渐停了。她把书合上，走到窗前。街道上已有几个行人，远处的树叶还挂着水珠。',
        '_Qwen_Base_Uncle_Fu',
    ),
}

def load_voice_references(directory, preset_names=None):
    preset_names = preset_names or {}
    voices = {preset_names.get(name, name): reference for name, reference in QWEN_VOICES.items()
              if preset_names.get(name, name)}
    for entry in sorted(Path(directory).glob('*/voice.json')):
        identity = entry.parent.name
        if not re.fullmatch(r'[0-9a-f]{32}', identity):
            continue
        try:
            data = json.loads(entry.read_text(encoding='utf-8'))
            name, transcript = data['name'], data['transcript']
            filename = data.get('reference', 'reference.wav')
            if not isinstance(filename, str) or not re.fullmatch(r'reference(?:-[0-9a-f]{32})?\.wav', filename):
                continue
            audio = entry.with_name(filename)
            if isinstance(name, str) and name.strip() and name not in voices and isinstance(transcript, str) and transcript.strip() and audio.is_file():
                voices[name] = _custom_reference(audio, transcript)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return voices or dict(QWEN_VOICES)


def _custom_reference(audio, transcript):
    suffix = f'_Qwen_Base_{audio.parent.name[:12]}'
    if audio.name != 'reference.wav':
        suffix += f'_{audio.stem.removeprefix("reference-")[:12]}'
    return VoiceReference(str(audio.resolve()), transcript, suffix)


def _validate_voice_name(name, existing_names):
    name = name.strip()
    if not name or len(name) > 32 or not name.isprintable():
        raise ValueError('请输入 1 到 32 个字符的音色名称。')
    if name in existing_names:
        raise ValueError('这个音色名称已经存在，请换一个名称。')
    return name


def save_voice_reference(directory, name, description, sample, existing_names, *, transcript):
    name = _validate_voice_name(name, existing_names)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    identity = uuid4().hex
    destination = directory / identity
    with tempfile.TemporaryDirectory(prefix='.draft-', dir=directory) as staging:
        draft = Path(staging) / identity
        draft.mkdir()
        shutil.copyfile(sample, draft / 'reference.wav')
        (draft / 'voice.json').write_text(json.dumps(
            {'name': name, 'description': description, 'transcript': transcript},
            ensure_ascii=False, indent=2), encoding='utf-8')
        draft.rename(destination)
    return _custom_reference(destination / 'reference.wav', transcript)


def read_voice_description(reference):
    metadata = Path(reference.filename).with_name('voice.json')
    return json.loads(metadata.read_text(encoding='utf-8'))['description']


def update_voice_reference(reference, name, description, sample, existing_names, *, transcript):
    name = _validate_voice_name(name, existing_names)
    current = Path(reference.filename)
    audio = current
    with tempfile.TemporaryDirectory(prefix='.edit-', dir=current.parent) as folder:
        staged = Path(folder)
        if Path(sample) != current:
            audio = current.with_name(f'reference-{uuid4().hex}.wav')
            shutil.copyfile(sample, staged / audio.name)
            (staged / audio.name).rename(audio)
        else:
            transcript = reference.transcript
        metadata = staged / 'voice.json'
        metadata.write_text(json.dumps(
            {'name': name, 'description': description, 'transcript': transcript, 'reference': audio.name},
            ensure_ascii=False, indent=2), encoding='utf-8')
        metadata.replace(current.with_name('voice.json'))
    return _custom_reference(audio, transcript)


def archive_voice_reference(reference):
    directory = Path(reference.filename).parent
    directory.rename(directory.with_name(f'.removed-{directory.name}'))


class QwenEngine:
    def __init__(self, python=None, model=None, reference=None, voices=None, design_model=None):
        self.python = Path(python or LOCAL / 'venv' / 'bin' / 'python')
        self.model = Path(model or LOCAL / 'model-1.7b-base')
        self.design_model = Path(design_model or LOCAL / 'model-1.7b-voice-design')
        self.voices = QWEN_VOICES if voices is None else voices
        self.reference = Path(reference or LOCAL.parent / QWEN_VOICES[QWEN_VOICE].filename)
        self._batch = SimpleNamespace()
        self._timing = threading.local()
        self._request_lock = threading.Lock()

    @contextmanager
    def batch(self):
        """转换和试听共用一个本地模型，每次只交给它一段。"""
        with tempfile.TemporaryFile() as errors:
            with self._request_lock:
                if hasattr(self._batch, 'errors'):
                    raise RuntimeError('已有本地转换正在进行。')
                self._batch.errors = errors
                self._batch.process = None
            try:
                yield
            finally:
                with self._request_lock:
                    self._close_batch_worker()
                    del self._batch.errors

    def _close_batch_worker(self):
        process = self._batch.process
        self._batch.process = None
        if process is not None:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            process.wait()
            process.stdin.close()

    def _run_batch_request(self, request, output_file, cancel_event):
        self._timing.value = {}
        with tempfile.TemporaryDirectory(prefix='qwen-speech-') as workdir:
            process = self._batch.process
            if process is None:
                self._batch.errors.seek(0)
                self._batch.errors.truncate()
                process = subprocess.Popen(
                    [str(self.python), str(ROOT / 'qwen_worker.py'), '--serve'],
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=self._batch.errors,
                    start_new_session=True)
                self._batch.process = process
            response = Path(workdir) / 'response.json'
            try:
                payload = {**request, 'workdir': workdir, 'output': str(Path(output_file).resolve())}
                process.stdin.write((json.dumps(payload, ensure_ascii=False) + '\n').encode('utf-8'))
                process.stdin.flush()
                while not response.is_file():
                    if process.poll() is not None:
                        raise BrokenPipeError()
                    if cancel_event is None:
                        time.sleep(.05)
                    elif cancel_event.wait(.05):
                        raise TTSRequestStopped('用户已停止')
            except TTSRequestStopped:
                self._close_batch_worker()
                raise
            except (BrokenPipeError, OSError):
                self._close_batch_worker()
                self._batch.errors.seek(0)
                diagnostics = self._batch.errors.read().decode('utf-8', 'replace')
                logging.getLogger(__name__).error('Qwen batch worker failed: %s', diagnostics[-3000:])
                raise RuntimeError('本地语音生成失败，请重试。') from None
            result = json.loads(response.read_text(encoding='utf-8'))
            if result['error']:
                raise RuntimeError(result['error'])
            self._timing.value = result['timing']
            if not Path(output_file).is_file() or not Path(output_file).stat().st_size:
                raise RuntimeError('本地语音未生成音频')

    def batch_timing(self):
        return getattr(self._timing, 'value', {})

    def reference_path(self, voice):
        if voice not in self.voices:
            raise ValueError('请选择可用的 Qwen 参考音色。')
        if self.voices[voice] == QWEN_VOICES[QWEN_VOICE]:
            return self.reference
        return LOCAL.parent / self.voices[voice].filename

    def check(self, voice=QWEN_VOICE):
        if not self.python.is_file() or not (self.model / 'model.safetensors').is_file():
            raise RuntimeError('未找到 Qwen Base 模型或本地运行环境。')
        if not self.reference_path(voice).is_file():
            raise RuntimeError(f'未找到「{voice}」的参考音频。')

    def synthesize(self, text, output_file, cancel_event=None, *, voice=QWEN_VOICE,
                   speed=1.0, pitch=0.0, brightness=0.0):
        self.check(voice)
        if not all(low <= value <= high for value, (low, high) in
                   zip((speed, pitch, brightness), QWEN_AUDIO_LIMITS)):
            raise ValueError('Qwen 语速、音高或明亮度超出范围。')
        self._run_request({
            'text': text, 'reference': str(self.reference_path(voice).resolve()),
            'reference_text': self.voices[voice].transcript, 'speed': speed,
            'pitch': pitch, 'brightness': brightness, 'model': str(self.model.resolve()),
        }, output_file, cancel_event)

    def check_design(self):
        if not self.python.is_file() or not (self.design_model / 'model.safetensors').is_file():
            raise RuntimeError('未找到本地 Qwen VoiceDesign 模型，安装后即可离线创建旁白。')

    def design(self, description, output_file, cancel_event=None, *, transcript=DESIGN_TEXT):
        self.check_design()
        if not description.strip() or len(description) > 500:
            raise ValueError('请输入 1 到 500 字的声音描述。')
        transcript = transcript.strip()
        if not transcript:
            raise ValueError('请输入试听文字。')
        self._run_request({
            'mode': 'design', 'text': transcript, 'description': description,
            'seed': secrets.randbits(31), 'model': str(self.design_model.resolve()),
        }, output_file, cancel_event)

    def _run_request(self, request, output_file, cancel_event):
        # 等候试听时可随时取消，不能把正在生成章节的进程一起停掉。
        while not self._request_lock.acquire(timeout=.05):
            if cancel_event and cancel_event.is_set():
                raise TTSRequestStopped('用户已停止')
        try:
            return self._run_exclusive(request, output_file, cancel_event)
        finally:
            self._request_lock.release()

    def _run_exclusive(self, request, output_file, cancel_event):
        if cancel_event and cancel_event.is_set():
            raise TTSRequestStopped('用户已停止')
        if hasattr(self._batch, 'errors') and request.get('mode') != 'design':
            return self._run_batch_request(request, output_file, cancel_event)
        with tempfile.TemporaryDirectory(prefix='qwen-speech-') as workdir, tempfile.TemporaryFile() as errors:
            payload = json.dumps({**request, 'workdir': workdir,
                                  'output': str(Path(output_file).resolve())}, ensure_ascii=False)
            process = subprocess.Popen([str(self.python), str(ROOT / 'qwen_worker.py')], stdin=subprocess.PIPE,
                                       stdout=subprocess.DEVNULL, stderr=errors, start_new_session=True)
            try:
                process.stdin.write(payload.encode('utf-8'))
                process.stdin.close()
                while process.poll() is None:
                    if cancel_event and cancel_event.wait(.15):
                        try:
                            os.killpg(process.pid, signal.SIGTERM)
                        except ProcessLookupError:
                            pass
                        try:
                            process.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            try:
                                os.killpg(process.pid, signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                            process.wait()
                        raise TTSRequestStopped('用户已停止')
                    if cancel_event is None:
                        time.sleep(.15)
                if process.returncode:
                    errors.seek(0)
                    diagnostics = errors.read().decode('utf-8', 'replace')
                    prefix = 'QWEN_REQUEST_ERROR: '
                    for line in reversed(diagnostics.splitlines()):
                        if line.startswith(prefix):
                            raise RuntimeError(line.removeprefix(prefix))
                    logging.getLogger(__name__).error('Qwen worker exited with %s: %s',
                                                      process.returncode, diagnostics[-3000:])
                    raise RuntimeError('本地语音生成失败，请重试。')
                if not Path(output_file).is_file() or not Path(output_file).stat().st_size:
                    raise RuntimeError('本地语音未生成音频')
            finally:
                if process.poll() is None:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait()
