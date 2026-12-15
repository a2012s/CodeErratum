#!/usr/bin/env python3
"""高精度语音识别：分块 Silero VAD 去静音 + whisper.cpp 识别 + 原时间轴映射。

背景（whisper.cpp 1.9.6）：
1. 内置 `--vad` 对长音频会漏检中后段对白，且 VAD 拼接音频后时间映射在长静音处
   会把下一句的开始时间错映射到上一句结尾，导致单条字幕跨几分钟。
2. 直接关闭 VAD 虽然时间戳正常，但纯音乐/喘息等无人声片段会循环幻觉。

本脚本的流程：
- 每 120 秒音频用独立的 `whisper-vad-speech-segments` 检测人声段（重叠 2 秒，
  避免长音频状态粘滞），合并后得到全片真实说话区间。
- 只把这些说话区间拼接成一条“纯人声”音频（段间留 0.1 秒静音），交给
  whisper-cli（不再使用内置 --vad）一次性识别，避免静音/音乐幻觉。
- 读取 whisper 的输出时间轴（拼接后的时间），按说话区间映射回原始时间轴，
  每条字幕限制在对应的说话区间内，杜绝跨分钟字幕。

用法：
  asr_precise.py audio.wav out.srt model.bin vad_model.bin [lang] [chunk_sec]
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import wave

SR = 16000
MIN_OVERLAP = 0.02
ORIG_GAP_MERGE = 1.0       # 原时间轴上间隔 <= 1 秒的相邻语音段可视为同一句
MAX_CUE_SPAN = 20.0        # 单条字幕最长秒数（防止映射异常）
VAD_CHUNK_SEC = 120
VAD_CHUNK_OVERLAP = 2.0
VAD_PAD_SEC = 0.3
MIN_INTERVAL_SEC = 0.15


def eprint(*a):
    print(*a, file=sys.stderr, flush=True)


def read_wav(path):
    with wave.open(path, "rb") as w:
        if w.getnchannels() != 1 or w.getsampwidth() != 2 or w.getframerate() != SR:
            raise RuntimeError("需要 16kHz 单声道 16-bit WAV")
        pcm = w.readframes(w.getnframes())
    return bytearray(pcm)


def write_wav(path, pcm):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(bytes(pcm))


def detect_speech_intervals(pcm, vad_model, chunk_sec=VAD_CHUNK_SEC):
    """分块运行 whisper-vad-speech-segments，返回合并后的原时间轴说话区间。"""
    total_samples = len(pcm) // 2
    dur = total_samples / SR
    raw = []
    with tempfile.TemporaryDirectory(prefix="asr_vad.") as td:
        cw = os.path.join(td, "chunk.wav")
        for start in range(0, int(dur) + 1, chunk_sec):
            end = min(dur, start + chunk_sec + VAD_CHUNK_OVERLAP)
            if end - start < 0.3:
                break
            a = int(start * SR)
            b = min(total_samples, int(end * SR))
            write_wav(cw, pcm[a * 2:b * 2])
            res = subprocess.run(
                ["whisper-vad-speech-segments", "-f", cw, "-vm", vad_model, "-np", "-vo", "0"],
                capture_output=True, text=True,
            )
            if res.returncode != 0:
                raise RuntimeError("whisper-vad-speech-segments 失败：" + (res.stderr or "")[-300:])
            for m in re.finditer(r"Speech segment \d+: start = ([0-9.]+), end = ([0-9.]+)", res.stdout):
                s = start + float(m.group(1)) / 100.0
                e = start + float(m.group(2)) / 100.0
                raw.append((max(0.0, s - VAD_PAD_SEC), min(dur, e + VAD_PAD_SEC)))
    raw.sort()
    merged = []
    for s, e in raw:
        if merged and s - merged[-1][1] <= 0.25:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return [(round(s, 3), round(e, 3)) for s, e in merged if e - s >= MIN_INTERVAL_SEC]


def build_concat_audio(pcm, intervals, out_wav):
    """按说话区间拼接纯人声 WAV，返回 (processed_start, processed_end, orig_start, orig_end) 列表。"""
    total_samples = len(pcm) // 2
    gap = bytes(int(0.1 * SR) * 2)
    out = bytearray()
    mapping = []
    for s, e in intervals:
        a = int(s * SR)
        b = min(total_samples, int(e * SR))
        if b <= a:
            continue
        ps = len(out) / 2 / SR
        out.extend(pcm[a * 2:b * 2])
        pe = len(out) / 2 / SR
        mapping.append((ps, pe, s, e))
        out.extend(gap)
    write_wav(out_wav, out)
    return mapping


def map_cue(p0, p1, intervals):
    """把拼接音频上的 [p0, p1] 映射回原时间轴；无交集返回 None。"""
    ov = []
    for ps, pe, os_, oe in intervals:
        o = max(0.0, min(p1, pe) - max(p0, ps))
        if o > MIN_OVERLAP:
            ov.append((ps, pe, os_, oe, o))
    if not ov:
        return None
    # 按原时间轴上的间隔分组：间隔很小的连续语音可跨段保留，长间隔只取重叠最多的那组
    groups = []
    cur = [ov[0]]
    for it in ov[1:]:
        if it[2] - cur[-1][3] <= ORIG_GAP_MERGE:
            cur.append(it)
        else:
            groups.append(cur)
            cur = [it]
    groups.append(cur)
    group = max(groups, key=lambda g: sum(x[4] for x in g))
    first, last = group[0], group[-1]
    a = first[2] + min(max(0.0, p0 - first[0]), first[1] - first[0])
    b = last[2] + min(max(0.0, p1 - last[0]), last[1] - last[0])
    if b - a > MAX_CUE_SPAN:
        # 异常长跨度：只保留重叠最多的单个区间
        ps, pe, os_, oe, _ = max(group, key=lambda x: x[4])
        a = os_ + min(max(0.0, p0 - ps), pe - ps)
        b = os_ + min(max(0.0, p1 - ps), pe - ps)
    if b - a < 0.25:
        b = min(last[3], a + 0.25)
        if b - a < 0.25:
            a = max(first[2], b - 0.25)
    return round(a, 2), round(b, 2)


def fmt_time(t):
    if t < 0:
        t = 0.0
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t - h * 3600 - m * 60
    return f"{h:02d}:{m:02d}:{s:06.3f}"


def fmt_srt_time(t):
    return fmt_time(t).replace(".", ",")


SEG_RE = re.compile(r"^\[(\d+):(\d+):(\d+(?:\.\d+)?)\s*-->\s*(\d+):(\d+):(\d+(?:\.\d+)?)\]\s*(.*)$")


def parse_stdout_seg(line):
    m = SEG_RE.match(line.strip())
    if not m:
        return None
    h1, m1, s1, h2, m2, s2, text = m.groups()
    p0 = int(h1) * 3600 + int(m1) * 60 + float(s1)
    p1 = int(h2) * 3600 + int(m2) * 60 + float(s2)
    return p0, p1, text


def parse_srt(path):
    try:
        raw = open(path, encoding="utf-8", errors="ignore").read()
    except OSError:
        return []
    cues = []
    for block in re.split(r"\n\s*\n", raw.strip()):
        lines = block.split("\n")
        if len(lines) < 3:
            continue
        m = re.search(r"(\d+):(\d+):(\d+[,.]\d+)\s*-->\s*(\d+):(\d+):(\d+[,.]\d+)", lines[1])
        if not m:
            continue
        a = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3).replace(",", "."))
        b = int(m.group(4)) * 3600 + int(m.group(5)) * 60 + float(m.group(6).replace(",", "."))
        cues.append((a, b, " ".join(lines[2:])))
    return cues


def main():
    if len(sys.argv) < 6:
        eprint(__doc__)
        sys.exit(2)
    audio, out_srt, model, vad_model = sys.argv[1:5]
    lang = sys.argv[5] if len(sys.argv) > 5 else "auto"
    chunk_sec = int(sys.argv[6]) if len(sys.argv) > 6 else VAD_CHUNK_SEC

    for cmd in ("whisper-cli", "whisper-vad-speech-segments"):
        if shutil.which(cmd) is None:
            eprint(f"缺少命令: {cmd}（whisper.cpp 自带，请执行 brew reinstall whisper-cpp）")
            sys.exit(1)
    for path in (audio, model, vad_model):
        if not os.path.isfile(path) or os.path.getsize(path) == 0:
            eprint(f"文件不存在或为空: {path}")
            sys.exit(1)

    pcm = read_wav(audio)
    dur = len(pcm) / 2 / SR
    eprint(f"VAD 分块检测人声（每段 {chunk_sec}s）...")
    intervals = detect_speech_intervals(pcm, vad_model, chunk_sec)
    speech_dur = sum(e - s for s, e in intervals)
    eprint(f"检测到 {len(intervals)} 段人声，共 {speech_dur:.0f}s / {dur:.0f}s")

    # 全片都没有检测到人声：生成空字幕并返回错误
    if not intervals:
        eprint("未检测到人声，无法生成字幕")
        sys.exit(1)

    with tempfile.TemporaryDirectory(prefix="asr_run.") as td:
        concat_wav = os.path.join(td, "speech.wav")
        mapping = build_concat_audio(pcm, intervals, concat_wav)
        out_base = os.path.join(td, "asr")
        log_path = os.path.join(td, "whisper.log")
        cmd = [
            "whisper-cli", "-m", model, "-l", lang, "-np",
            "-mc", "0", "-sns",
            "-osrt", "-of", out_base, "-f", concat_wav,
        ]
        cues = []
        stderr_f = open(log_path, "w", encoding="utf-8")
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=stderr_f,
                                text=True, bufsize=1)
        assert proc.stdout is not None
        for line in proc.stdout:
            seg = parse_stdout_seg(line)
            if not seg:
                continue
            p0, p1, text = seg
            mapped = map_cue(p0, p1, mapping)
            if not mapped:
                continue
            a, b = mapped
            cues.append((a, b, text))
            # 实时输出映射回原时间轴的片段，供界面显示进度与日志
            print(f"[{fmt_time(a)} --> {fmt_time(b)}]  {text}", flush=True)
        proc.wait()
        stderr_f.close()
        if proc.returncode != 0:
            tail = ""
            try:
                tail = open(log_path, encoding="utf-8", errors="ignore").read()[-500:]
            except OSError:
                pass
            eprint(f"whisper-cli 识别失败（退出码 {proc.returncode}）：\n{tail}")
            sys.exit(1)

        # 兜底：如果 stdout 没抓到片段行，则从 SRT 读取并映射
        if not cues:
            for p0, p1, text in parse_srt(out_base + ".srt"):
                mapped = map_cue(p0, p1, mapping)
                if mapped:
                    cues.append((mapped[0], mapped[1], text))
                    print(f"[{fmt_time(mapped[0])} --> {fmt_time(mapped[1])}]  {text}", flush=True)

    if not cues:
        eprint("识别结果为空")
        sys.exit(1)

    cues.sort(key=lambda c: (c[0], c[1]))
    # 防止相邻字幕在修正后出现重叠或倒序
    cleaned = []
    for a, b, text in cues:
        if cleaned:
            prev_a, prev_b, _ = cleaned[-1]
            if a < prev_a:
                a = prev_a
            if a < prev_b:
                prev_b_new = max(a, min(prev_b, prev_a + 0.25))
                cleaned[-1] = (prev_a, prev_b_new, cleaned[-1][2])
                if a < cleaned[-1][1]:
                    a = cleaned[-1][1]
        if b <= a:
            b = a + 0.25
        cleaned.append((round(a, 2), round(b, 2), text))

    with open(out_srt, "w", encoding="utf-8") as f:
        for i, (a, b, text) in enumerate(cleaned, 1):
            f.write(f"{i}\n{fmt_srt_time(a)} --> {fmt_srt_time(b)}\n{text}\n\n")
    eprint(f"识别完成，共 {len(cleaned)} 条字幕")


if __name__ == "__main__":
    main()
