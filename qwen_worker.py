"""Subprocess for local MLX speech. Input arrives through stdin, never the command line."""
import json
from collections import deque
from contextlib import nullcontext
from functools import lru_cache
import os
import shutil
import subprocess
import sys
import tempfile
from time import perf_counter
import wave
from pathlib import Path

os.environ.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1')


def block_network(event, _args):
    if event in {'socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname', 'socket.sendto'}:
        raise RuntimeError('本地语音引擎不允许网络请求')


sys.addaudithook(block_network)

import mlx.core as mx
import numpy as np
from mlx_audio.tts.utils import load_model
from mlx_audio.utils import load_audio
from qwen_segments import MODEL_SEGMENT_LIMIT, has_spoken_content, split_qwen_text

MAX_GENERATED_TOKENS = 512
MAX_VOICE_DESIGN_TOKENS = 4096
MAX_SEGMENT_SPLIT_RETRIES = 2


class QwenRequestError(RuntimeError):
    """An error that can be shown directly in the app."""


@lru_cache(maxsize=1)
def load_reference(path, rate):
    return load_audio(path, sample_rate=rate)


def synthesize(request, model):
    if request.get('mode') == 'design' or not hasattr(model, 'extract_speaker_embedding'):
        return _synthesize(request, model)
    original = model.extract_speaker_embedding
    embedding = None

    def reuse_embedding(audio, *args, **kwargs):
        nonlocal embedding
        if embedding is None:
            embedding = original(audio, *args, **kwargs)
        return embedding

    model.extract_speaker_embedding = reuse_embedding
    try:
        return _synthesize(request, model)
    finally:
        del model.extract_speaker_embedding


def _synthesize(request, model):
    started = perf_counter()
    design = request.get('mode') == 'design'
    text = request['text']
    if design:
        if model.config.tts_model_type != 'voice_design':
            raise QwenRequestError('当前 Qwen 模型不支持设计声音。')
        segments = [text]
    else:
        try:
            from opencc import OpenCC
        except ImportError as error:
            raise QwenRequestError('Qwen 环境缺少简体转换组件，请安装 opencc-python-reimplemented==0.1.7。') from error
        converter = OpenCC('t2s')
        if model.config.tts_model_type != 'base' or not model.speech_tokenizer.has_encoder:
            raise QwenRequestError('当前 Qwen 模型不支持使用参考音频进行克隆。')
        reference = load_reference(request['reference'], model.sample_rate)
        segments = text if isinstance(text, list) else split_qwen_text(text, limit=MODEL_SEGMENT_LIMIT)
    max_tokens = MAX_VOICE_DESIGN_TOKENS if design else MAX_GENERATED_TOKENS
    rate = model.sample_rate
    generation_seconds = 0.0
    audio_tokens = 0
    segment_attempts = 0
    split_retries = 0
    workdir = request.get('workdir')
    with (nullcontext(workdir) if workdir else tempfile.TemporaryDirectory(prefix='qwen-speech-')) as folder:
        wav_path = Path(folder) / 'speech.wav'
        with wave.open(str(wav_path), 'wb') as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(rate)
            wrote_audio = False
            pending = deque((index, segment, 0) for index, segment in enumerate(segments, 1))
            while pending:
                index, segment, split_depth = pending.popleft()
                if not segment.strip() or (not design and not has_spoken_content(segment)):
                    continue
                mx.random.seed(request['seed'] if design else 1620)
                generation_started = perf_counter()
                if design:
                    results = list(model.generate_voice_design(
                        text=segment, instruct=request['description'], language='Chinese',
                        temperature=0.7, max_tokens=max_tokens))
                else:
                    results = list(model.generate(text=converter.convert(segment),
                                                  ref_audio=reference, ref_text=request['reference_text'],
                                                  lang_code='Chinese', temperature=0.7,
                                                  max_tokens=max_tokens))
                generation_seconds += perf_counter() - generation_started
                audio_tokens += sum(item.token_count for item in results)
                segment_attempts += 1
                if any(item.token_count >= max_tokens for item in results):
                    if design:
                        raise QwenRequestError('试听文字超过单次生成上限，请缩短后重试。')
                    if split_depth >= MAX_SEGMENT_SPLIT_RETRIES or len(segment.strip()) < 2:
                        raise QwenRequestError(f'本批次第 {index} 个朗读片段切短后仍超过生成上限。')
                    segment = segment.strip()
                    shorter_segments = split_qwen_text(segment, limit=(len(segment) + 1) // 2)
                    split_retries += 1
                    pending.extendleft((index, part, split_depth + 1) for part in reversed(shorter_segments))
                    continue
                if not results or any(item.sample_rate != rate for item in results):
                    raise QwenRequestError('本地语音结果无效。')
                audio = np.concatenate([np.asarray(item.audio, dtype=np.float32).reshape(-1) for item in results])
                if not audio.size or not np.isfinite(audio).all():
                    raise QwenRequestError('本地语音为空或无效。')
                active = np.flatnonzero(np.abs(audio) >= .0015)
                if not active.size:
                    raise QwenRequestError('本地语音没有声音。' if design else
                                           f'本批次第 {index} 个正文片段没有生成可听的语音。')
                guard = round(rate * .065)
                audio = audio[max(0, int(active[0])-guard):min(audio.size, int(active[-1])+guard+1)]
                wav.writeframes((np.clip(audio, -1, 1) * 32767).astype('<i2').tobytes())
                wav.writeframes(np.zeros(round(rate * .15), dtype='<i2').tobytes())
                wrote_audio = True
            if not wrote_audio:
                raise QwenRequestError('朗读文字为空。')
        if design:
            shutil.copyfile(wav_path, request['output'])
            return
        ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg:
            raise QwenRequestError('未找到 ffmpeg。')
        filters = []
        pitch_rate = round(rate * 2 ** (request.get('pitch', 0) / 12))
        if pitch_rate != rate:
            filters += [f'asetrate={pitch_rate}', f'aresample={rate}']
        tempo = request.get('speed', 1) * rate / pitch_rate
        # Keep each stage within 0.5–2× so FFmpeg does not skip samples at high rates.
        while tempo < 0.5:
            filters.append('atempo=0.5')
            tempo *= 2
        while tempo > 2:
            filters.append('atempo=2')
            tempo /= 2
        if tempo != 1:
            filters.append(f'atempo={tempo:.8f}')
        brightness = request.get('brightness', 0)
        if brightness:
            filters.append(f'treble=f=3000:g={brightness}')
            if brightness > 0:
                filters.append('alimiter=limit=0.95:level=0:latency=1')
        command = [ffmpeg, '-v', 'error', '-y', '-i', str(wav_path)]
        if filters:
            command += ['-af', ','.join(filters)]
        if Path(request['output']).suffix.lower() == '.wav':
            command += ['-c:a', 'pcm_s16le']
        else:
            command += ['-c:a', 'libmp3lame', '-b:a', '96k']
        command.append(request['output'])
        generated = perf_counter()
        subprocess.run(command, check=True)
        return {
            'speech_seconds': generated - started,
            'batch_export_seconds': perf_counter() - generated,
            'generation_seconds': generation_seconds,
            'audio_tokens': audio_tokens,
            'segment_attempts': segment_attempts,
            'split_retries': split_retries,
        }


def main():
    request = json.load(sys.stdin)
    synthesize(request, load_model(request['model']))


def serve():
    model = None
    model_path = None
    for line in sys.stdin:
        request = json.loads(line)
        error = None
        timing = {}
        try:
            started = perf_counter()
            if model_path != request['model']:
                model = load_model(request['model'])
                model_path = request['model']
            loaded = perf_counter() - started
            timing = synthesize(request, model) or {}
            timing['model_load_seconds'] = loaded
        except QwenRequestError as failure:
            error = str(failure)
        response = Path(request['workdir']) / 'response.json'
        temporary = response.with_suffix('.tmp')
        temporary.write_text(json.dumps({'error': error, 'timing': timing}), encoding='utf-8')
        temporary.replace(response)
        mx.clear_cache()


if __name__ == '__main__':
    try:
        serve() if '--serve' in sys.argv else main()
    except QwenRequestError as error:
        print(f'\nQWEN_REQUEST_ERROR: {error}', file=sys.stderr)
        sys.exit(1)
