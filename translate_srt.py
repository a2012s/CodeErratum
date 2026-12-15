#!/usr/bin/env python3
"""把 SRT 字幕翻成简体中文，保留编号与时间轴。

翻译后端由 TRANSLATE_BACKEND 决定：
  - ollama（默认）：本机 Ollama /api/generate
  - openai：OpenAI 兼容 /chat/completions（可填 Base URL + API Key + 模型）

--test 模式只做一次极小请求，用于 GUI「测试连接」按钮。
"""
import json
import os
import re
import signal
import sys
import time
import urllib.error
import urllib.request

BACKEND = os.environ.get("TRANSLATE_BACKEND", "ollama").strip().lower()
BATCH = int(os.environ.get("SUB_BATCH", "30"))
RETRY_MAX = int(os.environ.get("LLM_RETRY", "4"))  # 含首次请求的总尝试次数
# 连续相同字幕达到此次数时视为 Whisper 重复幻觉，只保留第一条；设为 0 关闭
DEDUPE_MIN = int(os.environ.get("SUB_DEDUPE_MIN", "4"))

# Ollama
OLLAMA_API = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen3:14b")

# OpenAI 兼容
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "").strip().rstrip("/")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "").strip()
LLM_MODEL = os.environ.get("LLM_MODEL", "").strip()
LLM_TIMEOUT = int(os.environ.get("LLM_TIMEOUT", "120"))


def parse_srt(path):
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        raw = f.read().replace("\r\n", "\n").replace("\r", "\n")
    items = []
    for block in re.split(r"\n\s*\n", raw.strip()):
        lines = block.split("\n")
        if len(lines) < 3:
            continue
        idx = lines[0].strip()
        if not idx.isdigit():
            continue
        timing = lines[1].strip()
        text = "\n".join(lines[2:]).strip()
        if text:
            items.append((idx, timing, text))
    return items


def collapse_repeats(items, min_run):
    """把连续重复 >= min_run 次的相同字幕合并为 1 条，并重新编号。

    返回 (新条目列表, 被合并记录列表)。这是 VAD 之外的第二道防线：
    Whisper 在音乐/噪声片段上偶尔会循环输出同一句（如频道订阅提示）。
    """
    if min_run <= 1:
        return [(str(n), timing, text) for n, (_, timing, text) in enumerate(items, 1)], []
    out = []
    merged = []
    i = 0
    while i < len(items):
        norm = items[i][2].strip()
        j = i
        while j + 1 < len(items) and items[j + 1][2].strip() == norm:
            j += 1
        run = j - i + 1
        if run >= min_run:
            out.append((items[i][1], items[i][2]))
            merged.append((items[i][1], norm, run))
        else:
            out.extend((timing, text) for _, timing, text in items[i:j + 1])
        i = j + 1
    cleaned = [(str(n), timing, text) for n, (timing, text) in enumerate(out, 1)]
    return cleaned, merged


def build_prompt(batch, context):
    src = json.dumps([{"id": i, "text": t} for i, _, t in batch], ensure_ascii=False)
    ctx = ""
    if context:
        ctx = "参考上下文（已翻译的前几条，原文 => 译文，仅供理解，不要输出）：\n"
        ctx += "\n".join(f"{i} {s} => {t}" for i, s, t in context[-10:]) + "\n\n"
    return f"""你是专业的日/韩语字幕翻译器。把下列字幕翻译成简体中文。

重要背景：原文来自自动语音识别（ASR），可能存在同音字误识别、漏字、断句过碎等问题。请结合上下文和对话场景推测说话人的真实意思后再翻译，不要机械逐字直译；如果某条明显是上一句的残片，译文要自然衔接。人物称呼、专名在全片保持同一译法。

严格规则：
1. 只输出一个合法 JSON 对象，不要 Markdown，不要任何解释文字。
2. JSON 的 key 是字幕编号字符串，value 是翻译后的中文字符串。
3. 原文如果是多行，翻译后也保持同样行数，用 \\n 分隔。
4. 保留 <i>、<b>、<font> 等标签原样，不要翻译标签内容。
5. 口语化、简洁，符合中文字幕习惯，符合人物语气和关系。
6. 保留语气（敬语、粗口、犹豫），不要额外添加解释。
7. 如实翻译原意，不要因为内容敏感而自行删改、弱化或换成委婉说法。
8. 不要把“参考上下文”里的内容输出到结果中。

{ctx}待翻译字幕（JSON 数组）：
{src}

只输出 JSON 对象，例如 {{"1":"翻译一","2":"翻译二"}}："""


def chat_endpoint():
    if not LLM_BASE_URL:
        raise RuntimeError("未填写 API 地址（Base URL）")
    if LLM_BASE_URL.endswith("/chat/completions"):
        return LLM_BASE_URL
    return LLM_BASE_URL + "/chat/completions"


def call_ollama(prompt):
    payload = {
        "model": OLLAMA_MODEL,
        "prompt": prompt,
        "format": "json",
        "stream": False,
        "options": {"temperature": 0.2, "num_predict": 6000},
    }
    req = urllib.request.Request(
        OLLAMA_API + "/api/generate",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=900) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return body.get("response", "")


def call_openai(prompt):
    if not LLM_API_KEY:
        raise RuntimeError("未填写 API Key")
    if not LLM_MODEL:
        raise RuntimeError("未填写模型名称")
    payload = {
        "model": LLM_MODEL,
        "messages": [
            {"role": "system", "content": "你是字幕翻译助手，只输出合法 JSON，不要 Markdown。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.2,
        "stream": False,
    }
    req = urllib.request.Request(
        chat_endpoint(),
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + LLM_API_KEY,
        },
    )
    with urllib.request.urlopen(req, timeout=LLM_TIMEOUT) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    choices = body.get("choices") or []
    if not choices:
        raise RuntimeError("API 响应没有 choices")
    return (choices[0].get("message") or {}).get("content") or ""


def call_llm(prompt):
    if BACKEND == "openai":
        return call_openai(prompt)
    return call_ollama(prompt)


def is_retryable(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in (408, 409, 425, 429, 500, 502, 503, 504)
    if isinstance(exc, urllib.error.URLError):
        return True
    return isinstance(exc, (TimeoutError, ConnectionError))


def call_llm_with_retry(prompt):
    """对限流/超时/5xx 做指数退避重试，其余错误立即抛出。"""
    attempts = max(1, RETRY_MAX)
    for attempt in range(1, attempts + 1):
        try:
            return call_llm(prompt)
        except Exception as e:
            if attempt >= attempts or not is_retryable(e):
                raise
            wait = min(2 ** attempt, 20)
            reason = describe_http_error(e) if isinstance(e, urllib.error.HTTPError) else str(e)
            print(f"请求失败（{reason[:120]}），{wait} 秒后重试（{attempt}/{attempts - 1}）",
                  file=sys.stderr, flush=True)
            time.sleep(wait)


def extract_json(text):
    try:
        return json.loads(text)
    except Exception:
        pass
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except Exception:
            pass
    return {}


def describe_http_error(exc):
    detail = ""
    if hasattr(exc, "read"):
        try:
            detail = exc.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
    return f"HTTP {getattr(exc, 'code', '?')} {detail}".strip()


def test_connection():
    """返回 (ok, detail)，供 GUI 测试按钮使用。"""
    try:
        if BACKEND == "openai":
            if not LLM_BASE_URL:
                return False, "未填写 API 地址（Base URL）"
            if not LLM_API_KEY:
                return False, "未填写 API Key"
            if not LLM_MODEL:
                return False, "未填写模型名称"
            payload = {
                "model": LLM_MODEL,
                "messages": [{"role": "user", "content": "请只回复 pong 两个字母。"}],
                "temperature": 0,
                "max_tokens": 16,
                "stream": False,
            }
            req = urllib.request.Request(
                chat_endpoint(),
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + LLM_API_KEY,
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=min(LLM_TIMEOUT, 30)) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return False, describe_http_error(e)
            choices = body.get("choices") or []
            if not choices:
                return False, "响应没有 choices，请检查地址与模型名"
            reply = ((choices[0].get("message") or {}).get("content") or "").strip()
            return True, f"连接成功 · 模型 {body.get('model', LLM_MODEL)} · 回复：{reply[:40] or '(空)'}"
        else:
            req = urllib.request.Request(OLLAMA_API + "/api/tags")
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return False, describe_http_error(e)
            models = [m.get("name", "") for m in body.get("models", [])]
            if not models:
                return False, "Ollama 已连接但没有模型，请执行 ollama pull"
            has = OLLAMA_MODEL in models
            return has, (
                f"Ollama 已连接 · {len(models)} 个模型 · "
                + (f"检测到 {OLLAMA_MODEL}" if has else f"未检测到 {OLLAMA_MODEL}")
            )
    except Exception as e:
        return False, f"连接失败：{e}"


def write_output(dst_path, items, translated):
    """写出 SRT：已翻译的用译文，未翻完的暂留原文。原子替换，不留下半截文件。"""
    tmp_path = dst_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        for idx, timing, text in items:
            f.write(f"{idx}\n{timing}\n{translated.get(idx, text)}\n\n")
    os.replace(tmp_path, dst_path)


def translate(src_path, dst_path):
    items = parse_srt(src_path)
    if not items:
        print("输入 SRT 没有可翻译的字幕块", file=sys.stderr)
        sys.exit(1)

    items, merged = collapse_repeats(items, DEDUPE_MIN)
    for timing, text, run in merged:
        preview = text if len(text) <= 28 else text[:28] + "…"
        print(f"已合并疑似重复识别：{timing} 连续 {run} 条「{preview}」保留 1 条",
              file=sys.stderr, flush=True)

    backend_name = "OpenAI 兼容 API" if BACKEND == "openai" else "Ollama"
    model_name = LLM_MODEL if BACKEND == "openai" else OLLAMA_MODEL
    total = len(items)
    print(f"字幕条数：{total}，翻译后端：{backend_name}，模型：{model_name}",
          file=sys.stderr, flush=True)

    translated = {}
    context = []

    def _flat(text):
        return " / ".join(part.strip() for part in text.splitlines() if part.strip())

    def _on_term(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _on_term)

    try:
        for start in range(0, total, BATCH):
            batch = items[start:start + BATCH]
            end = min(start + BATCH, total)
            print(f"翻译 {start + 1}-{end}/{total} ...", file=sys.stderr, flush=True)
            try:
                raw = call_llm_with_retry(build_prompt(batch, context))
            except urllib.error.HTTPError as e:
                print(f"翻译请求失败：{describe_http_error(e)}", file=sys.stderr, flush=True)
                write_output(dst_path, items, translated)
                print(f"已保存已完成部分到 {dst_path}（未翻译条目为原文）", file=sys.stderr, flush=True)
                sys.exit(1)
            except Exception as e:
                print(f"翻译请求失败：{e}", file=sys.stderr, flush=True)
                write_output(dst_path, items, translated)
                print(f"已保存已完成部分到 {dst_path}（未翻译条目为原文）", file=sys.stderr, flush=True)
                sys.exit(1)
            got = extract_json(raw)
            if not got:
                print("警告：模型未返回合法 JSON，本批保留原文", file=sys.stderr, flush=True)
            batch_pairs = []
            for idx, timing, text in batch:
                val = got.get(idx)
                if isinstance(val, str) and val.strip():
                    translated[idx] = val.strip()
                    context.append((idx, text, val.strip()))
                    batch_pairs.append((idx, text, val.strip(), True))
                else:
                    translated[idx] = text
                    context.append((idx, text, text))
                    batch_pairs.append((idx, text, text, False))
            # 每批落盘一次：中途停止/失败也能拿到已完成的部分
            write_output(dst_path, items, translated)
            # 在本批完成后立刻把「原文 + 中文」写进运行日志，界面可实时看到
            print(f"译文 {start + 1}-{end}/{total}", file=sys.stderr, flush=True)
            for idx, text, val, ok in batch_pairs:
                print(f"#{idx} 原文：{_flat(text)}", file=sys.stderr, flush=True)
                if ok:
                    print(f"#{idx} 中文：{_flat(val)}", file=sys.stderr, flush=True)
                else:
                    print(f"#{idx} 中文：（模型未返回该条译文，暂保留原文）",
                          file=sys.stderr, flush=True)
    except KeyboardInterrupt:
        print("已中断，保存已完成部分...", file=sys.stderr, flush=True)
        write_output(dst_path, items, translated)
        print(f"已保存已完成部分到 {dst_path}", file=sys.stderr, flush=True)
        sys.exit(130)

    print(f"已写出: {dst_path}", file=sys.stderr, flush=True)


def main():
    if len(sys.argv) == 2 and sys.argv[1] == "--test":
        ok, detail = test_connection()
        print(json.dumps({"ok": ok, "detail": detail}, ensure_ascii=False))
        sys.exit(0 if ok else 1)
    if len(sys.argv) != 3:
        print("用法: translate_srt.py <输入.srt> <输出.srt> | translate_srt.py --test", file=sys.stderr)
        sys.exit(2)
    translate(sys.argv[1], sys.argv[2])


if __name__ == "__main__":
    main()
