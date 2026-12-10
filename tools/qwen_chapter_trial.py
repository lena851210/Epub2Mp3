"""Generate one local Qwen chapter trial in a new output directory."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from qwen_segments import split_qwen_text

parser = argparse.ArgumentParser()
parser.add_argument('text', type=Path)
parser.add_argument('output', type=Path)
parser.add_argument('--model', type=Path, required=True)
args = parser.parse_args()
source = args.text.read_text(encoding='utf-8-sig')
segments = split_qwen_text(source)
if not source.strip():
    raise SystemExit('文本为空')
args.output.mkdir(parents=True, exist_ok=False)
os.environ.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1')

def no_network(event, _args):
    if event in {'socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname', 'socket.sendto'}:
        raise RuntimeError('离线试验禁止网络请求')

sys.addaudithook(no_network)
import mlx.core as mx
from mlx_audio.tts.utils import load_model
import numpy as np

start = time.monotonic()
model = load_model(str(args.model.resolve()))
load_time = time.monotonic() - start
style = '用平稳、自然的普通话朗读有声书旁白。语速均匀，语调起伏小，重音克制，按标点自然停顿。'
measurements = []
rate = None
with wave.open(str(args.output / 'work.wav'), 'wb') as wav:
    wav.setnchannels(1)
    wav.setsampwidth(2)
    for index, segment in enumerate(segments, 1):
        if not segment.strip():
            continue
        mx.random.seed(1620)
        started = time.monotonic()
        results = list(model.generate_custom_voice(text=segment, speaker='Serena', language='Chinese', instruct=style, temperature=0.7))
        if not results or any(item.sample_rate != results[0].sample_rate for item in results):
            raise RuntimeError('合成结果无效')
        if rate is None:
            rate = results[0].sample_rate
            wav.setframerate(rate)
        if results[0].sample_rate != rate:
            raise RuntimeError('音频采样率不一致')
        audio = np.concatenate([np.asarray(item.audio, dtype=np.float32).reshape(-1) for item in results])
        if not audio.size or not np.isfinite(audio).all():
            raise RuntimeError('音频为空或无效')
        active = np.flatnonzero(np.abs(audio) >= 0.0015)
        if not active.size:
            raise RuntimeError('音频没有可检测的声音')
        guard = round(rate * .065)
        audio = audio[max(0, int(active[0]) - guard):min(audio.size, int(active[-1]) + guard + 1)]
        wav.writeframes((np.clip(audio, -1, 1) * 32767).astype('<i2').tobytes())
        wav.writeframes(np.zeros(round(rate * .15), dtype='<i2').tobytes())
        measurements.append({'index': index, 'text': segment, 'seconds': round(time.monotonic()-started, 2), 'audio_seconds': round(len(audio)/rate, 2)})
        print(f'合成 {index}/{len(segments)} · {measurements[-1]["seconds"]} 秒', flush=True)
if not measurements:
    raise RuntimeError('未生成音频')
subprocess.run(['ffmpeg', '-v', 'error', '-n', '-i', str(args.output / 'work.wav'), '-c:a', 'libmp3lame', '-b:a', '96k', str(args.output / 'chapter.mp3')], check=True)
(args.output / 'report.json').write_text(json.dumps({'load_seconds': round(load_time, 2), 'segments': measurements}, ensure_ascii=False, indent=2), encoding='utf-8')
print(f'完成：{args.output}', flush=True)
