#!/usr/bin/env python3
"""日语/韩语高精度识别：Qwen3-ASR-1.7B（Apple Silicon MLX 本地推理）。

与 asr_precise.py（whisper.cpp）的区别：
- 模型换成通义 Qwen3-ASR-1.7B（Apache-2.0，非 Whisper 架构），对日语口语、
  同音词和低码率影视音轨的识别表现更好。
- 仍然用 Silero VAD（whisper-vad-speech-segments）过滤无对白/纯音乐片段。
- 每段人声按低能量点再切成 <=25 秒小块，逐块识别并用 Qwen3-ForcedAligner
  做词级对齐得到时间戳（整片直接对齐会触发 Metal 超时，分块后稳定且更快）。
- 输出 SRT 时把时间映射回原视频时间轴；每完成一块就落盘一次，避免中断丢结果。

用法：
  asr_qwen.py audio.wav out.srt [lang] [model_dir] [aligner_dir] [vad_model]
  asr_qwen.py --download [model_dir] [aligner_dir]

环境变量：
  QWEN_ASR_MODEL    默认 ~/.cache/qwen3-asr/Qwen3-ASR-1.7B-8bit
  QWEN_ASR_ALIGNER  默认 ~/.cache/qwen3-asr/Qwen3-ForcedAligner-0.6B
  QWEN_ASR_CHUNK    单块最长秒数，默认 25
"""

import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import asr_precise  # noqa: E402  （复用 VAD 分段与 WAV 读取）

SR = 16000

MODEL_REPO = "mlx-community/Qwen3-ASR-1.7B-8bit"
ALIGNER_REPO = "Qwen/Qwen3-ForcedAligner-0.6B"
DEFAULT_MODEL_DIR = os.path.expanduser(
    os.environ.get("QWEN_ASR_MODEL", "~/.cache/qwen3-asr/Qwen3-ASR-1.7B-8bit")
)
DEFAULT_ALIGNER_DIR = os.path.expanduser(
    os.environ.get("QWEN_ASR_ALIGNER", "~/.cache/qwen3-asr/Qwen3-ForcedAligner-0.6B")
)
DEFAULT_VAD_MODEL = os.path.expanduser(
    os.environ.get("SUB_VAD_MODEL", "~/.cache/whisper/ggml-silero-v5.1.2.bin")
)
MAX_CHUNK_SEC = float(os.environ.get("QWEN_ASR_CHUNK", "25"))

LANG_ALIASES = {
    "ja": "Japanese", "jp": "Japanese", "japanese": "Japanese",
    "ko": "Korean", "kr": "Korean", "korean": "Korean",
    "zh": "Chinese", "cn": "Chinese", "chinese": "Chinese",
    "en": "English", "english": "English",
    "auto": None, "": None,
}


def eprint(*a):
    print(*a, file=sys.stderr, flush=True)


def fmt_ts(t):
    if t < 0:
        t = 0.0
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def fmt_progress_ts(t):
    if t < 0:
        t = 0.0
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def model_ready(path, min_bytes=500_000_000):
    st = os.path.join(path, "model.safetensors")
    cfg = os.path.join(path, "config.json")
    return (os.path.isfile(st) and os.path.getsize(st) >= min_bytes and os.path.isfile(cfg)
            and os.path.getsize(cfg) > 200)


def download_repo(repo_id, dest, label):
    """从 ModelScope 拉取模型全部必需文件（国内速度快）。"""
    os.makedirs(dest, exist_ok=True)
    api = f"https://modelscope.cn/api/v1/models/{repo_id}/repo/files?Revision=master&Root="
    eprint(f"下载 {label}（{repo_id}）...")
    with urllib.request.urlopen(api, timeout=30) as r:
        data = json.load(r)
    files = [
        f for f in data.get("Data", {}).get("Files", [])
        if f.get("Type") != "tree" and not f.get("Path", "").endswith((".md", ".gitattributes"))
    ]
    total = sum(int(f.get("Size") or 0) for f in files)
    done_bytes = 0
    for f in files:
        rel = f["Path"]
        size = int(f.get("Size") or 0)
        out = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        if os.path.exists(out) and os.path.getsize(out) == size:
            done_bytes += size
            continue
        url = f"https://modelscope.cn/models/{repo_id}/resolve/master/{urllib.parse.quote(rel)}"
        eprint(f"  {rel}（{size / 1e6:.1f} MB）")
        rc = subprocess.run(
            ["curl", "-sSL", "--fail", "--retry", "5", "--retry-delay", "2", "-C", "-", "-o", out, url]
        ).returncode
        if rc != 0:
            raise RuntimeError(f"下载失败：{rel}（curl 退出码 {rc}）")
        done_bytes += size
    eprint(f"{label} 下载完成（约 {total / 1e9:.2f} GB）")


def ensure_models(model_dir, aligner_dir):
    if not model_ready(model_dir, 1_000_000_000):
        download_repo(MODEL_REPO, model_dir, "Qwen3-ASR-1.7B 模型")
    if not model_ready(aligner_dir, 1_000_000_000):
        download_repo(ALIGNER_REPO, aligner_dir, "Qwen3 强制对齐模型")
    if not model_ready(model_dir, 1_000_000_000):
        raise RuntimeError(f"模型文件不完整：{model_dir}")
    if not model_ready(aligner_dir, 1_000_000_000):
        raise RuntimeError(f"对齐模型文件不完整：{aligner_dir}")


def load_session(model_dir):
    from mlx_qwen3_asr import Session
    return Session(model=model_dir)


def transcribe_chunks(pcm, lang, model_dir, aligner_dir, vad_model, out_srt):
    import numpy as np
    from mlx_qwen3_asr.chunking import split_audio_into_chunks
    from mlx_qwen3_asr.forced_aligner import ForcedAligner
    from mlx_qwen3_asr.writers import group_subtitle_segments

    t0 = time.time()
    intervals = asr_precise.detect_speech_intervals(pcm, vad_model)
    if not intervals:
        raise RuntimeError("VAD 未检测到人声片段")
    total_speech = sum(e - s for s, e in intervals)
    eprint(f"VAD：{len(intervals)} 段人声，共 {total_speech:.1f} 秒（耗时 {time.time() - t0:.1f}s）")

    # 把所有说话区间按低能量点切成 <=MAX_CHUNK_SEC 的块，记录每块在原音频的起点
    chunks = []
    for s, e in intervals:
        a, b = int(s * SR), int(e * SR)
        if b - a < int(0.25 * SR):
            continue
        arr = np.frombuffer(bytes(pcm[a * 2:b * 2]), dtype=np.int16).astype(np.float32) / 32768.0
        for sub, off in split_audio_into_chunks(arr, sr=SR, max_chunk_sec=MAX_CHUNK_SEC):
            if len(sub) >= int(0.25 * SR):
                chunks.append((s + off, sub))
    eprint(f"分块识别：{len(chunks)} 块（每块最长 {MAX_CHUNK_SEC:.0f}s）")

    t_load = time.time()
    sess = load_session(model_dir)
    aligner = ForcedAligner(model_path=aligner_dir)
    eprint(f"模型加载完成（{time.time() - t_load:.1f}s）")

    cues = []
    done = 0
    t_start = time.time()
    for idx, (offset, arr) in enumerate(chunks):
        dur = len(arr) / SR
        r = sess.transcribe(
            arr, language=lang, return_timestamps=True, forced_aligner=aligner
        )
        local_cues = group_subtitle_segments(
            r.segments or [], language=r.language or "", text=r.text or ""
        ) if (r.segments and (r.text or "").strip()) else []

        # 对单个小块内的时间做边界约束并映射回原视频时间轴
        prev_end = offset
        new_cues = []
        for c in local_cues:
            text = (c.get("text") or "").strip()
            if not text:
                continue
            cs = offset + max(0.0, min(float(c["start"]), dur))
            ce = offset + max(0.0, min(float(c["end"]), dur))
            if cs < prev_end:
                cs = prev_end
            if ce <= cs:
                ce = min(offset + dur, cs + 0.3)
            if ce <= cs:
                continue
            new_cues.append([cs, ce, text])
            prev_end = ce

        # 与上一块衔接：若与前一条重叠则截断前一条结尾
        for nc in new_cues:
            if cues and nc[0] < cues[-1][1]:
                prev = cues[-1]
                if nc[0] - prev[0] > 0.3:
                    prev[1] = max(prev[0] + 0.3, nc[0] - 0.02)
                else:
                    nc[0] = max(nc[0], prev[1])
            if nc[1] > nc[0]:
                cues.append(nc)
                print(f"[{fmt_progress_ts(nc[0])} --> {fmt_progress_ts(nc[1])}]  {nc[2]}", flush=True)

        done += 1
        if done % 5 == 0 or done == len(chunks):
            elapsed = time.time() - t_start
            frac = done / len(chunks)
            eta = elapsed / frac - elapsed if frac > 0 else 0
            eprint(
                f"Qwen3-ASR 进度 {done}/{len(chunks)} 块，已输出 {len(cues)} 条，"
                f"用时 {elapsed:.0f}s，预计剩余 {eta:.0f}s"
            )
        if done % 5 == 0 or done == len(chunks):
            write_srt(out_srt, tidy_cues(merge_short_cues(cues)))

    cues = tidy_cues(merge_short_cues(cues))
    write_srt(out_srt, cues)
    return cues


def merge_short_cues(cues, min_dur=0.8, max_gap=0.5, max_span=6.0, max_chars=24):
    """把一闪而过的短语气词（如 0.3 秒的「うん。」）并入相邻字幕，减少闪屏。"""
    out = []
    for s, e, t in cues:
        if out:
            ps, pe, pt = out[-1]
            gap = s - pe
            short_prev = (pe - ps) < min_dur
            short_cur = (e - s) < min_dur
            if (short_prev or short_cur) and 0 <= gap <= max_gap \
                    and (e - ps) <= max_span and len(pt) + len(t) <= max_chars:
                out[-1] = [ps, e, pt + t]
                continue
        out.append([s, e, t])
    return out


def tidy_cues(cues):
    """给过短字幕补一点显示时长（不越过下一条开始时间）。"""
    for i, c in enumerate(cues):
        s, e = c[0], c[1]
        if e - s < 0.55:
            limit = cues[i + 1][0] - 0.02 if i + 1 < len(cues) else s + 0.8
            if limit > e:
                c[1] = max(e, min(s + 0.55, limit))
    return cues


def write_srt(path, cues):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for i, (s, e, text) in enumerate(cues, 1):
            f.write(f"{i}\n{fmt_ts(s)} --> {fmt_ts(e)}\n{text}\n\n")
    os.replace(tmp, path)


def main(argv):
    if len(argv) >= 2 and argv[1] == "--download":
        model_dir = argv[2] if len(argv) > 2 else DEFAULT_MODEL_DIR
        aligner_dir = argv[3] if len(argv) > 3 else DEFAULT_ALIGNER_DIR
        ensure_models(model_dir, aligner_dir)
        return 0

    if len(argv) < 3:
        eprint(__doc__)
        return 2
    wav, out_srt = argv[1], argv[2]
    lang_arg = argv[3] if len(argv) > 3 else "ja"
    model_dir = argv[4] if len(argv) > 4 else DEFAULT_MODEL_DIR
    aligner_dir = argv[5] if len(argv) > 5 else DEFAULT_ALIGNER_DIR
    vad_model = argv[6] if len(argv) > 6 else DEFAULT_VAD_MODEL

    lang = LANG_ALIASES.get(lang_arg.lower(), lang_arg if lang_arg.lower() != "auto" else None)
    if lang is None and lang_arg.lower() not in ("auto", ""):
        lang = lang_arg
    if not os.path.isfile(vad_model) or os.path.getsize(vad_model) < 500_000:
        raise RuntimeError(f"VAD 模型缺失：{vad_model}")
    ensure_models(model_dir, aligner_dir)
    pcm = asr_precise.read_wav(wav)
    cues = transcribe_chunks(pcm, lang, model_dir, aligner_dir, vad_model, out_srt)
    eprint(f"Qwen3-ASR 完成：共 {len(cues)} 条字幕")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except Exception as exc:  # noqa: BLE001
        eprint(f"错误：{exc}")
        sys.exit(1)
