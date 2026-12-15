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
import sys
import urllib.error
import urllib.request

BACKEND = os.environ.get("TRANSLATE_BACKEND", "ollama").strip().lower()
BATCH = int(os.environ.get("SUB_BATCH", "30"))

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


def build_prompt(batch, context):
    src = json.dumps([{"id": i, "text": t} for i, _, t in batch], ensure_ascii=False)
    ctx = ""
    if context:
        ctx = "参考上下文（已翻译的前几条，仅供理解，不要输出）：\n"
        ctx += "\n".join(f"{i} => {t}" for i, t in context[-5:]) + "\n\n"
    return f"""你是专业的日/韩语字幕翻译器。把下列字幕翻译成简体中文。

严格规则：
1. 只输出一个合法 JSON 对象，不要 Markdown，不要任何解释文字。
2. JSON 的 key 是字幕编号字符串，value 是翻译后的中文字符串。
3. 原文如果是多行，翻译后也保持同样行数，用 \\n 分隔。
4. 保留 <i>、<b>、<font> 等标签原样，不要翻译标签内容。
5. 口语化、简洁，符合中文字幕习惯；人名/专名用通行译法。
6. 保留语气（敬语、粗口、犹豫），不要额外添加解释。
7. 不要把“参考上下文”里的内容输出到结果中。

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


def translate(src_path, dst_path):
    items = parse_srt(src_path)
    if not items:
        print("输入 SRT 没有可翻译的字幕块", file=sys.stderr)
        sys.exit(1)

    backend_name = "OpenAI 兼容 API" if BACKEND == "openai" else "Ollama"
    model_name = LLM_MODEL if BACKEND == "openai" else OLLAMA_MODEL
    print(f"翻译后端：{backend_name}，模型：{model_name}", file=sys.stderr)

    translated = {}
    context = []
    total = len(items)
    for start in range(0, total, BATCH):
        batch = items[start:start + BATCH]
        end = min(start + BATCH, total)
        print(f"翻译 {start + 1}-{end}/{total} ...", file=sys.stderr, flush=True)
        try:
            raw = call_llm(build_prompt(batch, context))
        except urllib.error.HTTPError as e:
            print(f"翻译请求失败：{describe_http_error(e)}", file=sys.stderr)
            sys.exit(1)
        except Exception as e:
            print(f"翻译请求失败：{e}", file=sys.stderr)
            sys.exit(1)
        got = extract_json(raw)
        if not got:
            print("警告：模型未返回合法 JSON，本批保留原文", file=sys.stderr)
        for idx, timing, text in batch:
            val = got.get(idx)
            if isinstance(val, str) and val.strip():
                translated[idx] = val.strip()
                context.append((idx, val.strip()))
            else:
                translated[idx] = text
                context.append((idx, text))

    with open(dst_path, "w", encoding="utf-8") as f:
        for idx, timing, text in items:
            f.write(f"{idx}\n{timing}\n{translated.get(idx, text)}\n\n")
    print(f"已写出: {dst_path}", file=sys.stderr)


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
