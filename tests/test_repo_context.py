"""Review-stage repository context: callee definitions behind ``context_depth``.

Full checkout alone did not change what the model saw, because the review
prompt only carried the enclosing symbol and its callers. These tests pin the
opt-in block that reads callee definitions from the working tree: multi-language
declaration extraction, callee-name discovery, the budget caps, the non-citable
marking, and the config round trip.
"""

from __future__ import annotations

import json

import pytest

from codeerratum import config_store
from codeerratum.config import Config
from codeerratum.context import (
    build_context,
    callee_names,
    find_definition_sites,
    normalize_context_depth,
    repo_context_block,
)
from codeerratum.models import Hunk, ReviewUnit
from codeerratum.providers.base import Completion, Usage
from codeerratum.review.executor import build_messages, review_unit
from codeerratum.review.schema import LLMReview


def _unit(file: str, symbol: str = "<module>", content: str = "+x") -> ReviewUnit:
    return ReviewUnit(
        unit_id="u1",
        primary_file=file,
        symbol=symbol,
        kind="module",
        hunks=[Hunk(old_start=1, old_lines=1, new_start=1, new_lines=1, content=content)],
        changed_lines=1,
    )


class _CaptureProvider:
    family = "stub"

    def __init__(self) -> None:
        self.messages: list[list[dict[str, str]]] = []

    async def complete(self, model_id, messages, schema, temperature=0.0, max_tokens=2048):
        self.messages.append(messages)
        review = LLMReview(summary="ok", findings=[])
        return Completion(
            text=json.dumps(review.model_dump(mode="json")),
            parsed=review,
            usage=Usage(),
            raw_request_hash="stub",
            latency_ms=1,
        )


def test_normalize_context_depth():
    assert normalize_context_depth("") == "off"
    assert normalize_context_depth(None) == "off"
    assert normalize_context_depth("CALLEES") == "callees"
    assert normalize_context_depth("full") == "full"
    with pytest.raises(ValueError, match="context_depth"):
        normalize_context_depth("deep")


def test_callee_names_handles_member_calls_and_skips_keywords():
    names = callee_names(
        "func run() {\n"
        "  obj.Method(x)\n"
        "  pkg.Func(y)\n"
        "  if cond { return }\n"
        '  fmt.Sprintf("a")\n'
        "}\n"
    )
    assert names == ["Method", "Func", "Sprintf"]
    assert "run" not in names  # the declaration's own name, not a call


def test_definition_extraction_covers_go_java_csharp_cpp_php_rust(tmp_path):
    files = {
        "go/a.go": "package pkg\n\nfunc helperGo(x int) int {\n\treturn x + 1\n}\n",
        "java/A.java": (
            "public class A {\n"
            "    public static int helperJava(int x) {\n"
            "        return x;\n"
            "    }\n"
            "}\n"
        ),
        "cs/B.cs": (
            "public class B {\n"
            "    private static string HelperCs(string s) {\n"
            "        return s;\n"
            "    }\n"
            "}\n"
        ),
        "cpp/c.cpp": "static int helper_cpp(int x) {\n    return x;\n}\n",
        "php/d.php": "<?php\nfunction helper_php($x) {\n    return $x;\n}\n",
        "rs/e.rs": "pub fn helper_rs() -> i32 {\n    0\n}\n",
    }
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    cases = [
        ("go/main.go", "helperGo", "go/a.go"),
        ("java/Main.java", "helperJava", "java/A.java"),
        ("cs/Main.cs", "HelperCs", "cs/B.cs"),
        ("cpp/main.cpp", "helper_cpp", "cpp/c.cpp"),
        ("php/main.php", "helper_php", "php/d.php"),
        ("rs/main.rs", "helper_rs", "rs/e.rs"),
    ]
    for unit_file, name, expected in cases:
        sites = find_definition_sites([name], tmp_path, unit_file=unit_file)
        assert [site.file for _name, site in sites] == [expected], (unit_file, name)


def test_repo_context_block_is_empty_when_off(tmp_path):
    unit = _unit("pkg/main.go")
    assert repo_context_block(unit, "helperGo(1)", tmp_path, depth="off") == ""
    with pytest.raises(ValueError, match="context_depth"):
        repo_context_block(unit, "helperGo(1)", tmp_path, depth="deep")


def _go_repo(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "helper.go").write_text(
        "package pkg\n\nfunc helperGo(x int) int {\n\treturn x + 1\n}\n",
        encoding="utf-8",
    )
    (tmp_path / "pkg" / "helper_test.go").write_text(
        "package pkg\n\nfunc TestHelperGo(t *testing.T) {\n\tgot := helperGo(1)\n}\n",
        encoding="utf-8",
    )


def test_repo_context_block_renders_callee_definition_and_marks_it_non_citable(tmp_path):
    _go_repo(tmp_path)
    unit = _unit("pkg/main.go", symbol="helperGo")
    block = repo_context_block(unit, "helperGo(1)\n", tmp_path, depth="callees")
    assert block.startswith("# Repository context (callees) — reference only, not citable")
    assert "### helperGo — pkg/helper.go:3" in block
    assert "return x + 1" in block
    # The callee block never pulls in test files; that is depth=full.
    assert "Related test files" not in block

    full = repo_context_block(unit, "helperGo(1)\n", tmp_path, depth="full")
    assert "Related test files" in full
    assert "pkg/helper_test.go" in full


def test_repo_context_block_is_bounded_by_definition_count(tmp_path):
    (tmp_path / "pkg").mkdir()
    helpers = "\n".join(
        f"func helper{name}(x int) int {{\n\treturn x + {index}\n}}"
        for index, name in enumerate("ABCD")
    )
    (tmp_path / "pkg" / "helpers.go").write_text(f"package pkg\n\n{helpers}\n", encoding="utf-8")
    unit = _unit("pkg/main.go")
    block = repo_context_block(
        unit, "helperA(1)\nhelperB(2)\nhelperC(3)\nhelperD(4)\n", tmp_path, depth="callees"
    )
    assert block.count("### helper") == 3


def test_build_context_passes_callees_and_skips_the_shown_symbol(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text(
        "def helper(x):\n    return x + 1\n\n\ndef run(n):\n    return helper(n)\n",
        encoding="utf-8",
    )
    unit = _unit("app/main.py", symbol="run", content="+    return helper(n)")
    ctx = build_context(unit, tmp_path, depth="callees")
    assert "### helper — app/main.py:1" in ctx["repo_context"]
    assert "return x + 1" in ctx["repo_context"]
    # The enclosing function is already in the excerpt; do not repeat it.
    assert "### run —" not in ctx["repo_context"]
    assert build_context(unit, tmp_path)["repo_context"] == ""


def test_build_messages_includes_related_context_marked_context_only(tmp_path):
    unit = _unit("a.py")
    source = ["def f():\n", "    return helper()\n"]
    messages = build_messages(
        unit,
        source,
        related_context="# Repository context (callees) — reference only, not citable\n\nx",
    )
    user = messages[1]["content"]
    assert "Repository context (callees)" in user
    assert "not a citable location" in user

    plain = build_messages(unit, source)
    assert "Repository context (callees)" not in plain[1]["content"]


@pytest.mark.asyncio
async def test_review_unit_threads_context_depth(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text(
        "def helper(x):\n    return x + 1\n\n\ndef run(n):\n    return helper(n)\n",
        encoding="utf-8",
    )
    unit = _unit("app/main.py", symbol="run", content="+    return helper(n)")

    on = _CaptureProvider()
    await review_unit(on, "stub", unit, tmp_path, "run-1", context_depth="callees")
    assert "### helper — app/main.py:1" in on.messages[0][1]["content"]

    off = _CaptureProvider()
    await review_unit(off, "stub", unit, tmp_path, "run-1")
    assert "Repository context (callees)" not in off.messages[0][1]["content"]


def test_context_depth_env_and_config_roundtrip(tmp_path, monkeypatch):
    monkeypatch.delenv("CODEERRATUM_MODELS", raising=False)
    monkeypatch.setenv("CODEERRATUM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("CODEERRATUM_MODEL", "deepseek-v4.1")
    monkeypatch.setenv("CODEERRATUM_CONTEXT_DEPTH", "callees")
    assert Config.from_env().context_depth == "callees"

    monkeypatch.setenv("CODEERRATUM_CONTEXT_DEPTH", "deep")
    with pytest.raises(ValueError, match="CONTEXT_DEPTH"):
        Config.from_env()

    first = tmp_path / "first"
    first.mkdir()
    payload = {
        "mode": "quick",
        "context_depth": "callees",
        "models": [
            {
                "model_id": "deepseek-v4.1",
                "base_url": "https://api.example.com/v1",
                "family": "deepseek",
            }
        ],
    }
    info = config_store.save(first, payload)
    assert info["context_depth"] == "callees"
    config, _source = config_store.effective(first)
    assert config is not None and config.context_depth == "callees"

    # Omitting the field on a later save keeps the stored depth.
    config_store.save(first, {"mode": "quick", "models": payload["models"]})
    config, _source = config_store.effective(first)
    assert config is not None and config.context_depth == "callees"

    bad = dict(payload, context_depth="deep")
    with pytest.raises(ValueError, match="context_depth"):
        config_store.save(first, bad)


def test_signatures_depth_truncates_bodies_and_doubles_the_budget(tmp_path):
    (tmp_path / "pkg").mkdir()
    # One 30-line definition: callees shows up to 45 lines, signatures stops at 6.
    body = "\n".join(f"\tstep = step + {n} // touch" for n in range(1, 31))
    (tmp_path / "pkg" / "helper.go").write_text(
        "package pkg\n\nfunc helperGo(x int) int {\n" + body + "\n\treturn x\n}\n",
        encoding="utf-8",
    )
    unit = _unit("pkg/main.go", symbol="helperGo")
    callees = repo_context_block(unit, "helperGo(1)\n", tmp_path, depth="callees")
    sigs = repo_context_block(unit, "helperGo(1)\n", tmp_path, depth="signatures")
    assert sigs.startswith("# Repository context (signatures) — reference only, not citable")
    assert "shape of the called code" in sigs
    # Body truncation: the signature view shows 6 lines, not the 30-step body.
    assert sigs.count("// touch") <= 5
    assert callees.count("// touch") >= 29


def test_signatures_depth_keeps_six_definitions(tmp_path):
    (tmp_path / "pkg").mkdir()
    helpers = "\n".join(
        f"func helper{name}(x int) int {{\n\treturn x + {index}\n}}"
        for index, name in enumerate("ABCDEF")
    )
    (tmp_path / "pkg" / "helpers.go").write_text(f"package pkg\n\n{helpers}\n", encoding="utf-8")
    unit = _unit("pkg/main.go")
    block = repo_context_block(
        unit,
        "helperA(1)\nhelperB(2)\nhelperC(3)\nhelperD(4)\nhelperE(5)\nhelperF(6)\n",
        tmp_path,
        depth="signatures",
    )
    assert block.count("### helper") == 6


def test_normalize_context_depth_accepts_signatures():
    from codeerratum.context.builder import normalize_context_depth

    assert normalize_context_depth("signatures") == "signatures"
    assert normalize_context_depth(" SIGNATURES ") == "signatures"
    with pytest.raises(ValueError, match="signatures"):
        normalize_context_depth("bodies")
