"""Expanded context for a falsifier retry after ``insufficient_context``.

The falsifier only sees the enclosing symbol and its callers. These tests pin
down the larger context assembled on retry: symbol definitions looked up by
name, and the anchor's own window when no enclosing symbol exists (HTML/JS).
"""

from __future__ import annotations

import pytest

from codeerratum.context import anchor_window, lookup_names, related_definitions_block
from codeerratum.models import Anchor, Finding, Hunk, ReviewUnit
from codeerratum.models.finding import DefectCategory, Lens, Suggestion, snippet_hash
from codeerratum.providers.base import Completion, Usage
from codeerratum.review.falsification import LLMFalsify, falsify_finding
from codeerratum.review.orchestrator import _expanded_context_for


def _finding(claim: str, detail: str = "", file: str = "web/index.html", line: int = 70) -> Finding:
    snippet = "  showDropMatches(found.name, found.matches || []);\n"
    return Finding(
        id="f" * 16,
        unit_id="u1",
        lens=Lens.CORRECTNESS,
        category=DefectCategory.NULL_DEREF,
        severity="P1",
        claim=claim,
        detail=detail,
        anchors=[
            Anchor(
                file=file,
                start_line=line,
                end_line=line,
                snippet=snippet,
                snippet_hash=snippet_hash(snippet),
            )
        ],
        suggestion=Suggestion(explanation="补判空", acceptance="pytest -q"),
    )


def _unit(file: str = "web/index.html", symbol: str = "<module>") -> ReviewUnit:
    return ReviewUnit(
        unit_id="u1",
        primary_file=file,
        symbol=symbol,
        kind="module",
        hunks=[Hunk(old_start=1, old_lines=1, new_start=1, new_lines=1, content="+x")],
        changed_lines=1,
    )


def test_lookup_names_puts_claim_symbols_before_callees():
    names = lookup_names(
        "拖拽命中唯一仓库时 doSwitchRepo 空引用崩溃",
        "showDropMatches(found.name); if (btn) { btn.disabled = true; }",
    )
    assert names[0] == "doSwitchRepo"
    assert "showDropMatches" in names
    assert "disabled" not in names  # property access, not a call
    assert "if" not in names


def test_related_definitions_finds_python_and_js(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "helper.py").write_text(
        "def do_switch_repo(target):\n    return target\n", encoding="utf-8"
    )
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "index.html").write_text(
        "<script>\n"
        "function doSwitchRepo(id) {\n"
        '  const btn = $("repoSwitch");\n'
        "  btn.disabled = true;\n"
        "}\n"
        "</script>\n",
        encoding="utf-8",
    )
    block = related_definitions_block(["doSwitchRepo", "do_switch_repo"], tmp_path)
    assert "web/index.html:2" in block
    assert "btn.disabled = true" in block
    assert "pkg/helper.py:1" in block
    assert "return target" in block


def test_expanded_context_gives_html_anchor_window_and_related_defs(tmp_path):
    lines = ["<html>", "<script>"]
    lines += ["// filler"] * 20
    lines += ["function doSwitchRepo(id) {", "  const btn = $('repoSwitch');", "}"]
    lines += ["// filler"] * 20
    lines += ["showDropMatches(found.name, found.matches || []);"]  # line 47
    lines += ["// tail"] * 30
    lines += ["</script>", "</html>"]
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "index.html").write_text("\n".join(lines) + "\n", encoding="utf-8")
    anchor_line = next(i for i, line in enumerate(lines, 1) if "showDropMatches" in line)

    finding = _finding("doSwitchRepo 空引用崩溃", file="web/index.html", line=anchor_line)
    expanded = _expanded_context_for(finding, _unit(), tmp_path)

    # No enclosing symbol is parsed for HTML, so the retry carries a window
    # around the cited line instead of a one-line snippet.
    assert "web/index.html:" in expanded
    assert "showDropMatches(found.name" in expanded
    # And the definition the claim names, read from the same file.
    assert "function doSwitchRepo" in expanded
    assert "相关符号定义" in expanded


def test_anchor_window_is_numbered_and_bounded(tmp_path):
    (tmp_path / "big.html").write_text(
        "".join(f"line {i}\n" for i in range(1, 401)), encoding="utf-8"
    )
    window = anchor_window(_unit("big.html"), 200, 200, tmp_path)
    assert "  200 | line 200" in window
    assert "line 166" in window and "line 234" in window
    assert "line 164" not in window
    assert len(window.splitlines()) < 100


class _RetryProvider:
    family = "stub"
    model_id = "falsifier"

    def __init__(self, first: str = "insufficient_context", second: str = "confirmed"):
        self.first = first
        self.second = second
        self.prompts: list[str] = []

    async def complete(self, model_id, messages, schema, temperature=0.0, max_tokens=2048):
        self.prompts.append(messages[0]["content"])
        verdict = self.first if len(self.prompts) == 1 else self.second
        reason = "缺少 compute 的实现" if verdict == "insufficient_context" else "看完实现无法反驳"
        parsed = LLMFalsify(verdict=verdict, reason=reason)
        return Completion(
            text=parsed.model_dump_json(),
            parsed=parsed,
            usage=Usage(input_tokens=10, output_tokens=5),
            raw_request_hash=f"h{len(self.prompts)}",
            latency_ms=3,
        )


@pytest.mark.asyncio
async def test_falsify_retries_once_after_abstain_with_expanded_context():
    provider = _RetryProvider()
    finding = _finding("compute 空引用崩溃")
    building = {"calls": 0}

    async def expand() -> str:
        building["calls"] += 1
        return "context\n\ndef compute(x):\n    return x[0]"

    verdict, completion = await falsify_finding(
        provider, "falsifier", finding, "context", "", expand_context=expand
    )
    assert verdict.verdict == "confirmed"
    assert building["calls"] == 1
    assert len(provider.prompts) == 2
    assert "def compute" not in provider.prompts[0]
    assert "def compute" in provider.prompts[1]
    assert "Retry with more context" in provider.prompts[1]
    # Both calls' cost is reported once, and only the retry's verdict is kept.
    assert completion.usage.input_tokens == 20
    assert completion.latency_ms == 6
    assert [v.role for v in finding.verdicts] == ["confirm"]


@pytest.mark.asyncio
async def test_falsify_does_not_retry_when_context_adds_nothing():
    provider = _RetryProvider()
    finding = _finding("compute 空引用崩溃")
    calls = {"n": 0}

    async def expand() -> str:
        calls["n"] += 1
        return "context"

    verdict, _completion = await falsify_finding(
        provider, "falsifier", finding, "context", "", expand_context=expand
    )
    assert verdict.verdict == "insufficient_context"
    assert calls["n"] == 1
    assert len(provider.prompts) == 1  # identical context is not worth paying for again


@pytest.mark.asyncio
async def test_falsify_does_not_expand_when_verdict_is_decisive():
    provider = _RetryProvider(first="confirmed", second="refuted")
    finding = _finding("compute 空引用崩溃")
    calls = {"n": 0}

    async def expand() -> str:
        calls["n"] += 1
        return "other"

    verdict, _completion = await falsify_finding(
        provider, "falsifier", finding, "context", "", expand_context=expand
    )
    assert verdict.verdict == "confirmed"
    assert calls["n"] == 0
    assert len(provider.prompts) == 1
