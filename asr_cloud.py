#!/usr/bin/env python3
"""云端高精度语音识别：qwen-audio-3.0-asr-flash（DashScope generation 协议）。

与本地引擎（Qwen3-ASR / Whisper）的区别：
- 识别在云端完成，不占本机算力、无需下载语音模型；日语人名、同音词、
  专有名词识别明显更稳，断句也更自然。
- 音频会上传到你所配置的 API 服务商；请自行确认素材是否适合上传。
- 单次请求上限 5 分钟，故按 240 秒切段；用返回的字级时间戳 + 停顿切句
  还原 SRT，并把各段映射回整片时间轴。每段完成即落盘并输出进度，中断可重跑。

用法：
  asr_cloud.py audio.wav out.srt [lang]
  lang: ja | ko | zh | en | auto（默认 ja）

环境变量：
  LLM_API_KEY          API 密钥（复用「在线翻译」里填的 Key，必填）
  LLM_BASE_URL         在线 API Base URL，用于自动推导云端识别端点（可选）
  ASR_CLOUD_BASE_URL   云端识别端点，显式指定则优先（可选）
  ASR_CLOUD_MODEL      模型名，默认 qwen-audio-3.0-asr-flash
  ASR_CLOUD_SEG        每段秒数，默认 240（不要超过 300）
"""

import base64
import json
import os
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request
import wave
from urllib.parse import urlparse

GENERATION_PATH = "/api/v1/services/aigc/multimodal-generation/generation"
DEFAULT_ENDPOINT = "https://dashscope.aliyuncs.com" + GENERATION_PATH
DEFAULT_MODEL = "qwen-audio-3.0-asr-flash"
SEG_SEC = max(30, min(280, int(os.environ.get("ASR_CLOUD_SEG", "240"))))
GAP_MS = 320       # 超过该停顿即切一条字幕
MAX_LEN = 36       # 单条字幕字数上限
MAX_DUR_MS = 5500  # 单条字幕时长上限
MIN_SHOW_MS = 400  # 过短字幕补足显示时长

LANG_HINTS = {
    "ja": ["ja"], "jp": ["ja"], "japanese": ["ja"],
    "ko": ["ko"], "kr": ["ko"], "korean": ["ko"],
    "zh": ["zh"], "cn": ["zh"], "chinese": ["zh"],
    "en": ["en"], "english": ["en"],
    "auto": ["ja", "ko"], "": ["ja", "ko"],
}


def eprint(*a):
    print(*a, file=sys.stderr, flush=True)


def endpoint_url():
    explicit = os.environ.get("ASR_CLOUD_BASE_URL", "").strip()
    if explicit:
        return explicit
    base = os.environ.get("LLM_BASE_URL", "").strip()
    if base:
        p = urlparse(base)
        if p.scheme and p.netloc:
            return f"{p.scheme}://{p.netloc}{GENERATION_PATH}"
    return DEFAULT_ENDPOINT


def api_key():
    key = os.environ.get("ASR_CLOUD_API_KEY", "").strip() or os.environ.get("LLM_API_KEY", "").strip()
    return key


def fmt_ts(ms):
    ms = int(ms)
    if ms < 0:
        ms = 0
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def read_segments(wav_path):
    """读取 16kHz 单声道 wav，按固定秒数切成字节片段（不重编码）。"""
    with wave.open(wav_path, "rb") as w:
        nch, sw, fr, nframes = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        data = w.readframes(nframes)
    if nch != 1 or sw != 2 or fr != 16000:
        eprint(f"提示：期望 16kHz/单声道/16bit，实际 {fr}Hz/{nch}ch/{sw * 8}bit；将按实际采样率送云端。")
    rate = fr if fr > 0 else 16000
    chunk = SEG_SEC * rate * nch * sw
    segs = [data[i:i + chunk] for i in range(0, len(data), chunk)] if data else []
    return segs, (sw, nch, fr)


def write_wav(path, data, params):
    sw, nch, fr = params
    with wave.open(path, "wb") as w:
        w.setnchannels(nch)
        w.setsampwidth(sw)
        w.setframerate(fr)
        w.writeframes(data)


def call_api(endpoint, key, model, wav_path, hints):
    raw = open(wav_path, "rb").read()
    b64 = base64.b64encode(raw).decode("ascii")
    payload = {
        "model": model,
        "input": {"messages": [{"role": "user", "content": [
            {"type": "input_audio", "input_audio": {"data": "data:audio/wav;base64," + b64}}
        ]}]},
        "parameters": {"format": "wav", "sample_rate": 16000, "language_hints": hints},
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "X-DashScope-SSE": "disable",
        },
    )
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read().decode("utf-8"))


def extract_words(resp):
    sent = resp.get("sentence") or (resp.get("output") or {}).get("sentence") or {}
    words = sent.get("words") or []
    text = resp.get("text") or sent.get("text") or ""
    return words, text


def seg_by_gap(words, gap=GAP_MS):
    out, cur = [], []
    for w in words:
        if cur and (int(w["begin_time"]) - int(cur[-1]["end_time"])) > gap:
            out.append(cur)
            cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    return out


def words_to_cues(words, offset_ms):
    """字级时间戳 -> 字幕条目（绝对毫秒）。"""
    cues = []
    for seg in seg_by_gap(words):
        b = int(seg[0]["begin_time"])
        e = int(seg[-1]["end_time"])
        text = "".join(str(x.get("text", "")) for x in seg).strip()
        if not text:
            continue
        if len(text) <= MAX_LEN and (e - b) <= MAX_DUR_MS:
            cues.append([offset_ms + b, offset_ms + e, text])
            continue
        # 字数或时长超限：按词均匀分组，保持时间连续
        n = max(1, (len(text) + MAX_LEN - 1) // MAX_LEN, (e - b) // MAX_DUR_MS + 1)
        per = max(1, len(seg) // n)
        for k in range(0, len(seg), per):
            g = seg[k:k + per]
            t = "".join(str(x.get("text", "")) for x in g).strip()
            if t:
                cues.append([offset_ms + int(g[0]["begin_time"]), offset_ms + int(g[-1]["end_time"]), t])
    return cues


def clean_cues(allcues):
    """全局排序、消除重叠、补足过短显示时长。"""
    allcues.sort(key=lambda x: x[0])
    out = []
    for b, e, t in allcues:
        b, e = int(b), int(e)
        if e <= b:
            e = b + MIN_SHOW_MS
        if out and b < out[-1][1]:
            if out[-1][1] - out[-1][0] > 350:
                e2 = b - 15
                if e2 > out[-1][0]:
                    out[-1][1] = e2
                else:
                    b = out[-1][1]
            else:
                b = out[-1][1]
        if e <= b:
            e = b + MIN_SHOW_MS
        out.append([b, e, t])
    for i, c in enumerate(out):
        if c[1] - c[0] < MIN_SHOW_MS:
            limit = out[i + 1][0] - 20 if i + 1 < len(out) else c[0] + 800
            if limit > c[1]:
                c[1] = min(c[0] + MIN_SHOW_MS, limit)
    return out


def write_srt(path, cues):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for i, (b, e, t) in enumerate(cues, 1):
            f.write(f"{i}\n{fmt_ts(b)} --> {fmt_ts(e)}\n{t}\n\n")
    os.replace(tmp, path)


def main(argv):
    if len(argv) < 3:
        eprint(__doc__)
        return 2
    wav, out_srt = argv[1], argv[2]
    lang = (argv[3] if len(argv) > 3 else "ja").lower()
    key = api_key()
    if not key:
        raise RuntimeError("缺少 API 密钥：请在「在线翻译 / API 设置」里填写 API Key（或设置 ASR_CLOUD_API_KEY）")
    url = endpoint_url()
    model = os.environ.get("ASR_CLOUD_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL
    hints = LANG_HINTS.get(lang, [lang] if lang else ["ja", "ko"])

    segs, params = read_segments(wav)
    if not segs:
        raise RuntimeError("音频为空，无法识别")
    eprint(f"云端识别引擎：{model}（{url}）")
    eprint(f"音频切分为 {len(segs)} 段（每段 {SEG_SEC}s），语言提示：{','.join(hints)}")

    work = tempfile.mkdtemp(prefix="cloudasr_")
    resp_dir = os.path.join(work, "resp")
    os.makedirs(resp_dir, exist_ok=True)
    allcues = []
    t_start = time.time()
    try:
        for idx, blob in enumerate(segs):
            seg_path = os.path.join(work, f"seg_{idx:04d}.wav")
            resp_path = os.path.join(resp_dir, f"resp_{idx:04d}.json")
            write_wav(seg_path, blob, params)
            words, text = [], ""
            ok = False
            for att in range(1, 6):
                try:
                    resp = call_api(url, key, model, seg_path, hints)
                    words, text = extract_words(resp)
                    if not words and not text:
                        raise RuntimeError("云端返回空结果")
                    with open(resp_path, "w", encoding="utf-8") as f:
                        json.dump({"words": words, "text": text}, f, ensure_ascii=False)
                    ok = True
                    break
                except urllib.error.HTTPError as ex:
                    body = ""
                    try:
                        body = ex.read().decode("utf-8", "replace")[:160]
                    except Exception:
                        pass
                    eprint(f"第 {idx + 1}/{len(segs)} 段 HTTP {ex.code}，重试 {att}/5：{body}")
                    time.sleep(min(2 ** att, 20))
                except Exception as ex:
                    eprint(f"第 {idx + 1}/{len(segs)} 段异常，重试 {att}/5：{ex}")
                    time.sleep(min(2 ** att, 20))
            if not ok:
                eprint(f"第 {idx + 1}/{len(segs)} 段放弃（该段无字幕），继续下一段。")
                continue

            new = words_to_cues(words, idx * SEG_SEC * 1000)
            allcues.extend(new)
            write_srt(out_srt, clean_cues(allcues))
            for b, e, t in new:
                print(f"[{fmt_ts(b)} --> {fmt_ts(e)}]  {t}", flush=True)
            done = idx + 1
            elapsed = time.time() - t_start
            eta = elapsed / done * (len(segs) - done) if done else 0
            eprint(f"云端识别进度 {done}/{len(segs)} 段，已输出 {len(allcues)} 条，用时 {elapsed:.0f}s，预计剩余 {eta:.0f}s")
    finally:
        shutil.rmtree(work, ignore_errors=True)

    cues = clean_cues(allcues)
    write_srt(out_srt, cues)
    eprint(f"云端识别完成：共 {len(cues)} 条字幕")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except Exception as exc:  # noqa: BLE001
        eprint(f"错误：{exc}")
        sys.exit(1)
