#!/usr/bin/env python3
"""subtitle_asr —— 唯一接触 faster-whisper 的层,作为子进程入口(方案见 docs/subtitle-tool.md)。

为什么要独立子进程:主 CLI 不能 import ctranslate2/模型权重(会拖慢启动、占内存),
且 ASR 崩溃/OOM 不该牵连会话。主进程经 `_run.py subtitle_asr ...` 起本模块,拿 JSON。

**不依赖 ffmpeg/av**:用 stdlib `wave` 读 wav → numpy 线性重采样到 16k → **数组直接喂**
`transcribe`(数组输入跳过 av 解码,绕开 av 19 删了 `metadata_errors` 的坑)。

退出码(见 `_contract`):
  0 成功(stdout=JSON)
  2 环境异常(缺 numpy/faster_whisper、wav 读不了、模型不可用)

用法:
  python3 -m wchat_py.subtitle_asr <wav> [model] [lang] [model_dir]
stdout: {"duration":float, "words":[{start,end,word}], "segments":[{start,end,text}]}
"""

from __future__ import annotations

import json
import sys

from . import _contract

_TARGET_SR = 16000


def load_wav_16k(path):
    """读 wav(任意采样率/声道/8/16/24/32-bit PCM)→ 单声道 16k float32 数组。不依赖 ffmpeg。"""
    import wave
    import numpy as np
    with wave.open(path, "rb") as w:
        if (w.getcomptype() or "").upper() != "NONE":
            raise ValueError("仅支持未压缩 PCM WAV(收到压缩格式 %s)" % w.getcomptype())
        sr = w.getframerate()
        ch = max(1, w.getnchannels())
        width = w.getsampwidth()
        n = w.getnframes()
        raw = w.readframes(n)
    if width == 1:
        pcm = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif width == 2:
        pcm = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif width == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        v = np.where(v >= (1 << 23), v - (1 << 24), v).astype(np.float32)
        pcm = v / 8388608.0
    elif width == 4:
        pcm = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise ValueError("不支持的 WAV 位深: %d 字节采样(仅支持 8/16/24/32-bit PCM)" % width)
    if ch > 1:
        # 防止截断导致 reshape 失败:按完整帧数取整
        use = (len(pcm) // ch) * ch
        pcm = pcm[:use].reshape(-1, ch).mean(axis=1)
    if sr != _TARGET_SR and len(pcm) > 0:
        new_len = int(round(len(pcm) * _TARGET_SR / sr))
        x_old = np.linspace(0.0, 1.0, len(pcm), endpoint=False)
        x_new = np.linspace(0.0, 1.0, new_len, endpoint=False)
        pcm = np.interp(x_new, x_old, pcm).astype(np.float32)
    dur = (float(n) / float(sr)) if sr else 0.0
    return pcm.astype(np.float32), dur


def transcribe(path, model_size, lang, model_dir):
    """返回 {duration, words, segments}。重依赖全在这里 import。"""
    try:
        from faster_whisper import WhisperModel
    except Exception as e:                    # noqa: BLE001
        raise RuntimeError("faster_whisper 不可用: %s" % e)

    audio, dur = load_wav_16k(path)
    kwargs = {"device": "cpu", "compute_type": "int8"}
    if model_dir:
        kwargs["download_root"] = model_dir
    model = WhisperModel(model_size, **kwargs)

    language = None if (lang or "").lower() in ("auto", "") else lang
    segments_iter, info = model.transcribe(
        audio, language=language, beam_size=5, word_timestamps=True, vad_filter=False)

    words, segs = [], []
    for seg in segments_iter:
        segs.append({"start": round(float(seg.start), 3),
                     "end": round(float(seg.end), 3),
                     "text": (seg.text or "").strip()})
        for w in (seg.words or []):
            words.append({"start": round(float(w.start), 3),
                          "end": round(float(w.end), 3),
                          "word": w.word})
    return {"duration": round(float(getattr(info, "duration", dur) or dur), 3),
            "words": words, "segments": segs}


def main(argv):
    if not argv:
        sys.stderr.write("subtitle_asr: 缺 wav 路径\n")
        return _contract.EXIT_ENV
    path = argv[0]
    model_size = argv[1] if len(argv) > 1 and argv[1] else "small"
    lang = argv[2] if len(argv) > 2 and argv[2] else "zh"
    model_dir = argv[3] if len(argv) > 3 else ""
    try:
        out = transcribe(path, model_size, lang, model_dir)
    except Exception as e:                    # noqa: BLE001 —— 全都归一成环境异常
        sys.stderr.write("subtitle_asr: %s\n" % e)
        return _contract.EXIT_ENV
    _contract.write_text(json.dumps(out, ensure_ascii=False))
    return _contract.EXIT_OK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

