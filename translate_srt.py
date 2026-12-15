#!/usr/bin/env python3
"""用本机 Ollama 把 SRT 字幕翻成简体中文，保留编号与时间轴。"""
import json
import os
import re
import sys
import urllib.request

API = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
MODEL = os.environ.get("OLLAMA_MODEL", "qwen3:14b")
BATCH = int(os.environ.get("SUB_BATCH", "30"))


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


def call_ollama(prompt):
    payload = {
        "model": MODEL,
        "prompt": prompt,
        "format": "json",
        "stream": False,
        "options": {"temperature": 0.2, "num_predict": 6000},
    }
    req = urllib.request.Request(
        API + "/api/generate",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=900) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return body.get("response", "")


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


def main():
    if len(sys.argv) != 3:
        print("用法: translate_srt.py <输入.srt> <输出.srt>", file=sys.stderr)
        sys.exit(2)
    src_path, dst_path = sys.argv[1], sys.argv[2]
    items = parse_srt(src_path)
    if not items:
        print("输入 SRT 没有可翻译的字幕块", file=sys.stderr)
        sys.exit(1)

    translated = {}
    context = []
    total = len(items)
    for start in range(0, total, BATCH):
        batch = items[start:start + BATCH]
        end = min(start + BATCH, total)
        print(f"翻译 {start + 1}-{end}/{total} ...", file=sys.stderr, flush=True)
        raw = call_ollama(build_prompt(batch, context))
        got = extract_json(raw)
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


if __name__ == "__main__":
    main()
