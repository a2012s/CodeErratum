"""Context builder — enclose the changed symbol with the code the model needs.

Second-phase feature: the single biggest quality lever. A model given only a diff
cannot know the caller's invariant or the surrounding function's full body.
"""

from __future__ import annotations

import ast
import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path

from ..models import ReviewUnit

# jedi parses the whole project on first use; cache per (file, content stamp, symbol)
# so a dual-model run does not pay that cost once per model. The stamp is the mtime
# for the working tree and a content hash for a blob, so two revisions of the same
# file cannot collide in the cache.
_CALLER_CACHE: dict[tuple[str, str, str], list[str]] = {}
_CACHE_LIMIT = 512

# Five call sites is enough to show the shape of the contract without turning a
# review unit into a project-wide read. Two lines of padding catches the common
# multi-line call (opening paren, arguments on the next line).
CALLER_PAD = 2
MAX_CALLER_SNIPPETS = 5
MAX_CALLER_LINE_CHARS = 240
_SNIPPET_CACHE: dict[tuple[str, str, int, int], str | None] = {}


def _find_definition(source: str, symbol: str) -> tuple[int, int] | None:
    """Locate the (line, column) of the symbol's own name token — 1-based line."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    name = symbol.split(".")[-1]
    want_method = "." in symbol
    lines = source.splitlines()
    fallback: tuple[int, int] | None = None
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if node.name != name:
            continue
        line_text = lines[node.lineno - 1] if node.lineno <= len(lines) else ""
        col = line_text.find(name)
        position = (node.lineno, col if col >= 0 else node.col_offset)
        is_function = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        if want_method and is_function:
            return position
        if fallback is None:
            fallback = position
    return fallback


def enclosing_range(unit: ReviewUnit, source: str) -> tuple[int, int] | None:
    """Return the (start_line, end_line) of the enclosing def/class, 1-based."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    target = unit.symbol.split(".")[0]
    if target in ("<module>", "<config>") or target.startswith("<"):
        return (1, len(source.splitlines()))
    for node in ast.walk(tree):
        if getattr(node, "name", None) != target:
            continue
        end = getattr(node, "end_lineno", None)
        if end:
            return (node.lineno, end)
    return None


def enclosing_source(unit: ReviewUnit, source: str) -> str:
    """Return the full text of the enclosing function/class for the changed symbol."""
    span = enclosing_range(unit, source)
    if span is None:
        return ""
    lines = source.splitlines()
    return "\n".join(lines[span[0] - 1 : span[1]])


def callers_of(
    unit: ReviewUnit, repo_root: Path, sources: dict[str, str] | None = None
) -> list[str]:
    """Find direct callers using jedi (in-process, no LSP subprocess).

    The reference search must start at the symbol's own name token. Querying the
    hunk's first line at column 0 resolves to nothing and silently returns no
    callers at all.

    ``sources`` supplies the file text of the diff revision; without it the working
    tree is used. The cache key carries a content hash in that case, so a review of
    another revision cannot be answered from the working tree's cache entry.
    """
    if not unit.symbol or unit.symbol.startswith("<"):
        return []
    source_path = repo_root / unit.primary_file
    blob = (sources or {}).get(unit.primary_file)
    if blob is None and not source_path.exists():
        return []
    if blob is not None:
        stamp = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]
    else:
        try:
            stamp = str(source_path.stat().st_mtime_ns)
        except OSError:
            return []
    key = (str(source_path), stamp, unit.symbol)
    cached = _CALLER_CACHE.get(key)
    if cached is not None:
        return list(cached)

    try:
        import jedi

        source = (
            blob if blob is not None else source_path.read_text(encoding="utf-8", errors="replace")
        )
        position = _find_definition(source, unit.symbol)
        if position is None:
            _remember(key, [])
            return []
        script = jedi.Script(
            code=source,
            path=str(source_path),
            # Scope the project to this repo: without it jedi resolves same-named
            # modules from whatever directory it saw first in the process.
            project=jedi.Project(str(repo_root)),
        )
        refs = script.get_references(line=position[0], column=position[1])
        callers: set[str] = set()
        for ref in refs:
            if ref.is_definition() or not ref.module_path:
                continue
            try:
                rel = Path(ref.module_path).relative_to(repo_root)
            except ValueError:
                continue
            callers.add(f"{rel}:{ref.line}")
        result = sorted(callers)[:10]
        _remember(key, result)
        return result
    except Exception:  # noqa: BLE001 - jedi is best-effort enrichment
        return []


def _line_window(text: str, line_no: int, pad: int) -> tuple[int, int, str] | None:
    lines = text.splitlines()
    if not 1 <= line_no <= len(lines):
        return None
    start = max(1, line_no - pad)
    end = min(len(lines), line_no + pad)
    body = "\n".join(
        f"{i:4d} | {lines[i - 1].rstrip()[:MAX_CALLER_LINE_CHARS]}" for i in range(start, end + 1)
    )
    return start, end, body


def caller_snippets(
    callers: list[str],
    repo_root: Path,
    sources: dict[str, str] | None = None,
    pad: int = CALLER_PAD,
    limit: int = MAX_CALLER_SNIPPETS,
) -> list[dict]:
    """Read the call expression at each caller coordinate, not just its address.

    A coordinate tells the model that a symbol is used; it does not show *how*.
    The highest-value bug class this review catches is a signature or return-value
    change whose caller was not updated, and that is invisible from ``app.py:5``.

    Best-effort by design: a caller outside the working tree, a binary file, or a
    line number that the revision moved drops that one snippet instead of failing
    the review.
    """
    out: list[dict] = []
    for coord in callers[:limit]:
        file, sep, line_text = coord.rpartition(":")
        if not sep:
            continue
        file = file.replace("\\", "/")
        try:
            line_no = int(line_text)
        except ValueError:
            continue
        blob = (sources or {}).get(file)
        path = repo_root / file
        if blob is not None:
            stamp = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]
        else:
            try:
                stamp = str(path.stat().st_mtime_ns)
            except OSError:
                continue
        key = (str(path), stamp, line_no, pad)
        if key in _SNIPPET_CACHE:
            window = _SNIPPET_CACHE[key]
        else:
            text = blob
            if text is None:
                try:
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    text = None
            window = _line_window(text, line_no, pad) if text is not None else None
            if len(_SNIPPET_CACHE) > _CACHE_LIMIT:
                _SNIPPET_CACHE.clear()
            _SNIPPET_CACHE[key] = window
        if window is None:
            continue
        start, end, body = window
        out.append(
            {
                "file": file,
                "line": line_no,
                "start_line": start,
                "end_line": end,
                "snippet": body,
            }
        )
    return out


def _remember(key: tuple[str, str, str], value: list[str]) -> None:
    if len(_CALLER_CACHE) > _CACHE_LIMIT:
        _CALLER_CACHE.clear()
    _CALLER_CACHE[key] = list(value)


def build_context(unit: ReviewUnit, repo_root: Path, sources: dict[str, str] | None = None) -> dict:
    """Assemble the enrichment block used by the review prompt."""
    source_path = repo_root / unit.primary_file
    blob = (sources or {}).get(unit.primary_file)
    if blob is not None:
        source = blob
    else:
        source = (
            source_path.read_text(encoding="utf-8", errors="replace")
            if source_path.exists()
            else ""
        )
    span = enclosing_range(unit, source) if source else None
    callers = callers_of(unit, repo_root, sources)
    return {
        "enclosing": enclosing_source(unit, source) if source else "",
        "enclosing_range": span,
        "callers": callers,
        "caller_snippets": caller_snippets(callers, repo_root, sources),
        "symbol": unit.symbol,
        "risk_tags": unit.risk_tags,
    }


# ── expanded context: related definitions and site window ───────────────────
#
# The review prompt only gets the enclosing symbol and its callers. A falsifier
# asked to refute a claim about callers often answers "insufficient_context"
# because the functions the claim names are never shown. When that happens the
# orchestrator retries once with this larger context: the definitions of the
# symbols mentioned in the claim or called in the enclosing code, plus (when
# there is no enclosing symbol at all, e.g. HTML/JS) a window around the anchor.

_LOOKUP_SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "env",
        "dist",
        "build",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".codeerratum",
        ".tox",
        ".next",
        "coverage",
        "site-packages",
    }
)
_LOOKUP_SUFFIXES = frozenset(
    {".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".html", ".htm", ".vue", ".svelte"}
)
_LOOKUP_FILE_CAP = 4000
_LOOKUP_FILE_BYTES = 400_000
DEF_MAX_LINES = 45
MAX_DEFINITIONS = 8
MAX_LOOKUP_NAMES = 12
SITE_WINDOW_PAD = 35
SITE_WINDOW_CAP = 90

_JS_FUNC_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\("
)
_JS_CLASS_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)"
)
_JS_ASSIGN_RE = re.compile(
    r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?"
    r"(?:function\b|\([^()]*\)\s*=>|[A-Za-z_$][\w$]*\s*=>)"
)
_JS_METHOD_RE = re.compile(r"^\s*(?:static\s+)?(?:async\s+)?([A-Za-z_$][\w$]*)\s*\([^()]*\)\s*\{")
_JS_KEYWORDS = frozenset(
    {"if", "for", "while", "switch", "catch", "function", "return", "with", "else", "do"}
)
_JS_STRINGS_RE = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`(?:\\.|[^`\\])*`')
_CALL_RE = re.compile(r"(?<![.\w$])([A-Za-z_$][\w$]{2,})\s*\(")
_CODE_WORD_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]{3,}")
_NOT_A_SYMBOL = frozenset(
    {
        "none",
        "true",
        "false",
        "null",
        "self",
        "this",
        "return",
        "print",
        "len",
        "str",
        "int",
        "float",
        "bool",
        "list",
        "dict",
        "set",
        "tuple",
        "range",
        "open",
        "super",
        "isinstance",
        "typeerror",
        "valueerror",
        "keyerror",
        "attributeerror",
        "oserror",
        "assert",
        "raise",
        "await",
        "async",
        "function",
        "const",
    }
)


@dataclass(frozen=True)
class Definition:
    name: str
    file: str
    line: int  # 1-based, inclusive
    end: int  # 1-based, inclusive


_DEF_INDEX: dict[str, tuple[tuple[int, int, int], dict[str, list[Definition]]]] = {}


def _js_block_end(lines: list[str], start_index: int) -> int:
    """Brace-matched end line for a JS declaration starting at ``start_index``."""
    depth = 0
    seen = False
    budget = min(len(lines), start_index + DEF_MAX_LINES * 4)
    for index in range(start_index, budget):
        text = _JS_STRINGS_RE.sub("", lines[index])
        cut = text.find("//")
        if cut >= 0:
            text = text[:cut]
        for ch in text:
            if ch == "{":
                depth += 1
                seen = True
            elif ch == "}":
                depth -= 1
        if seen and depth <= 0:
            return index + 1
    return min(len(lines), start_index + DEF_MAX_LINES)


def _js_definitions(rel: str, text: str) -> list[Definition]:
    lines = text.splitlines()
    out: list[Definition] = []
    for index, line in enumerate(lines):
        name = ""
        for pattern in (_JS_FUNC_RE, _JS_CLASS_RE, _JS_ASSIGN_RE, _JS_METHOD_RE):
            match = pattern.match(line)
            if match:
                candidate = match.group(1)
                if pattern is _JS_METHOD_RE and candidate in _JS_KEYWORDS:
                    continue
                name = candidate
                break
        if name:
            out.append(Definition(name, rel, index + 1, _js_block_end(lines, index)))
    return out


def _python_definitions(rel: str, text: str) -> list[Definition]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    out: list[Definition] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            end = getattr(node, "end_lineno", None) or node.lineno
            out.append(Definition(node.name, rel, node.lineno, int(end)))
    return out


def _definitions_in(rel: str, text: str) -> list[Definition]:
    if rel.endswith(".py"):
        return _python_definitions(rel, text)
    # JS/TS, and the scripts embedded in HTML/Vue/Svelte files: the line
    # patterns ignore markup tags.
    return _js_definitions(rel, text)


def _repo_files(repo_root: Path) -> list[tuple[str, Path, int]]:
    files: list[tuple[str, Path, int]] = []
    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = sorted(
            d for d in dirnames if d not in _LOOKUP_SKIP_DIRS and not d.endswith(".egg-info")
        )
        for name in sorted(filenames):
            if Path(name).suffix.lower() not in _LOOKUP_SUFFIXES:
                continue
            full = Path(dirpath) / name
            try:
                stat_info = full.stat()
            except OSError:
                continue
            if stat_info.st_size > _LOOKUP_FILE_BYTES:
                continue
            files.append((full.relative_to(repo_root).as_posix(), full, stat_info.st_size))
            if len(files) >= _LOOKUP_FILE_CAP:
                return files
    return files


def _repo_index(repo_root: Path) -> dict[str, list[Definition]]:
    """Definition index for one repo, rebuilt when any candidate file changed."""
    root = str(Path(repo_root).resolve())
    try:
        files = _repo_files(repo_root)
    except OSError:
        return {}
    # mtime and total size participate so an edit that keeps the file list
    # intact still invalidates the cached parse.
    newest = 0
    for _rel, path, _size in files:
        try:
            newest = max(newest, path.stat().st_mtime_ns)
        except OSError:
            continue
    stamp = (len(files), sum(size for _rel, _p, size in files), newest)
    cached = _DEF_INDEX.get(root)
    if cached is not None and cached[0] == stamp:
        return cached[1]

    index: dict[str, list[Definition]] = {}
    for rel, path, _size in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for site in _definitions_in(rel, text):
            index.setdefault(site.name, []).append(site)
    _DEF_INDEX[root] = (stamp, index)
    return index


def lookup_names(claim_text: str, code_text: str) -> list[str]:
    """Symbols worth looking up: those named in the claim, then callees in code.

    Claims often name the missing implementation directly (``doSwitchRepo``);
    identifiers there are picked by shape (CamelCase or snake_case) so ordinary
    prose words do not trigger lookups. Call expressions in the cited code add
    the rest in source order.
    """
    names: list[str] = []
    seen: set[str] = set()

    def add(word: str) -> None:
        key = word.lower()
        if key in seen or key in _NOT_A_SYMBOL or len(word) < 3:
            return
        seen.add(key)
        names.append(word)

    for match in _CODE_WORD_RE.finditer(claim_text or ""):
        word = match.group(0)
        if "_" in word or any(ch.isupper() for ch in word[1:]):
            add(word)
    for match in _CALL_RE.finditer(code_text or ""):
        add(match.group(1))
    return names[:MAX_LOOKUP_NAMES]


def related_definitions_block(
    names: list[str],
    repo_root: Path,
    sources: dict[str, str] | None = None,
    limit: int = MAX_DEFINITIONS,
    max_chars: int = 8000,
) -> str:
    """Render the source of the first definition found for each name.

    Bounded by count and by total characters: this block rides on one retry
    call, not on a whole new review, so a few hot files must not turn it into a
    second prompt.
    """
    if not names:
        return ""
    index = _repo_index(repo_root)
    blocks: list[str] = []
    used: set[tuple[str, int]] = set()
    total_chars = 0
    for name in names:
        sites = index.get(name)
        if not sites:
            continue
        site = sites[0]
        if (site.file, site.line) in used:
            continue
        used.add((site.file, site.line))
        text = (sources or {}).get(site.file)
        if text is None:
            try:
                text = (Path(repo_root) / site.file).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
        lines = text.splitlines()
        start = max(1, site.line)
        end = min(len(lines), site.end, start + DEF_MAX_LINES - 1)
        if end < start:
            continue
        body = "\n".join(lines[start - 1 : end])
        if site.end > end:
            body += "\n... (truncated)"
        block = f"### {name} — {site.file}:{start}\n```\n{body}\n```"
        if blocks and total_chars + len(block) > max_chars:
            break
        if not blocks and len(block) > max_chars:
            block = block[:max_chars] + "\n... (truncated)"
        blocks.append(block)
        total_chars += len(block)
        if len(blocks) >= limit:
            break
    return "\n\n".join(blocks)


def anchor_window(
    unit: ReviewUnit,
    start_line: int,
    end_line: int,
    repo_root: Path,
    sources: dict[str, str] | None = None,
    pad: int = SITE_WINDOW_PAD,
    cap: int = SITE_WINDOW_CAP,
) -> str:
    """Numbered excerpt around the anchor for files with no parsed enclosing symbol.

    HTML/JS review units never get an enclosing range (``ast.parse`` only knows
    Python), so without this the falsifier receives a one-line snippet and
    abstains on nearly every JS claim.
    """
    blob = (sources or {}).get(unit.primary_file)
    if blob is None:
        path = Path(repo_root) / unit.primary_file
        try:
            blob = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
    lines = blob.splitlines()
    if not lines:
        return ""
    first = max(1, min(start_line, end_line) - pad)
    last = min(len(lines), max(start_line, end_line) + pad)
    if last - first + 1 > cap:
        last = first + cap - 1
    body = "\n".join(f"{i:5d} | {lines[i - 1]}" for i in range(first, last + 1))
    return f"### {unit.primary_file}:{first}-{last}\n```\n{body}\n```"
