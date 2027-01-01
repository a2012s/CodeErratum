"""Context builder — enclose the changed symbol with the code the model needs.

Second-phase feature: the single biggest quality lever. A model given only a diff
cannot know the caller's invariant or the surrounding function's full body.
"""

from __future__ import annotations

import ast
import hashlib
import os
import posixpath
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


def build_context(
    unit: ReviewUnit,
    repo_root: Path,
    sources: dict[str, str] | None = None,
    depth: str = "off",
) -> dict:
    """Assemble the enrichment block used by the review prompt.

    ``depth`` (``off | callees | signatures | full``) adds the repository-level context
    block. It defaults to off so existing callers (falsifier retry, tests)
    pay nothing for a feature that only the review prompt opts into.
    """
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
    enclosing = enclosing_source(unit, source) if source else ""
    repo_context = ""
    if depth and depth != "off":
        # The enclosing symbol is what the model already sees; for files with
        # no parsed enclosing symbol (C/Go/Java/...) the prompt shows the hunk
        # excerpt, so the callees of the changed lines are the relevant ones.
        if enclosing and len(enclosing) <= 20000:
            code_text = enclosing
            exclude = (unit.primary_file, span[0], span[1]) if span else None
        else:
            code_text = "\n".join(h.content for h in unit.hunks)
            exclude = None
        repo_context = repo_context_block(
            unit,
            code_text,
            repo_root,
            sources,
            depth=depth,
            exclude_span=exclude,
        )
    return {
        "enclosing": enclosing,
        "enclosing_range": span,
        "callers": callers,
        "caller_snippets": caller_snippets(callers, repo_root, sources),
        "repo_context": repo_context,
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
    {
        ".py",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".ts",
        ".tsx",
        ".mts",
        ".cts",
        ".html",
        ".htm",
        ".vue",
        ".svelte",
        ".go",
        ".java",
        ".cs",
        ".c",
        ".cc",
        ".cpp",
        ".cxx",
        ".h",
        ".hh",
        ".hpp",
        ".hxx",
        ".php",
        ".phtml",
        ".rs",
    }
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


# ── multi-language definition extraction (regex, zero dependencies) ──────────
#
# The falsifier-retry lookup only knew Python and JS/TS, so a repo-level bug in
# Go/Java/C#/C++/PHP/Rust had no cross-file context at all. These patterns only
# need to recognise a declaration line and its brace-matched end; they are
# deliberately conservative (a line that looks like a call must not register as
# a definition), because the cost of a false positive is a confusing block in
# the prompt, while the cost of a miss is simply no context.
_DEF_KEYWORDS = frozenset(
    {
        "if",
        "else",
        "for",
        "foreach",
        "while",
        "do",
        "switch",
        "case",
        "default",
        "try",
        "catch",
        "finally",
        "return",
        "throw",
        "new",
        "delete",
        "sizeof",
        "typeof",
        "instanceof",
        "using",
        "lock",
        "fixed",
        "when",
        "goto",
        "break",
        "continue",
        "yield",
        "await",
        "super",
        "this",
        "base",
        "assert",
        "synchronized",
    }
)
_GO_PATTERNS = (
    re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?(?P<name>[A-Za-z_]\w*)\s*(?:\[[^\]]*\])?\s*\("),
    re.compile(r"^\s*type\s+(?P<name>[A-Za-z_]\w*)\s+(?:struct|interface)\b"),
)
_JAVA_PATTERNS = (
    re.compile(
        r"^\s*(?:(?:public|protected|private|static|final|abstract|sealed|non-sealed|"
        r"strictfp)\s+)*(?:class|interface|enum|record|@interface)\s+(?P<name>[A-Za-z_$][\w$]*)"
    ),
    re.compile(
        r"^\s*(?:(?:public|protected|private|static|final|abstract|synchronized|native|"
        r"default|strictfp)\s+)*(?:<[^>{};]+>\s+)?(?:[\w$<>\[\],.?\s]+?\s+)?"
        r"(?P<name>[A-Za-z_$][\w$]*)\s*\([^;{}]*\)\s*(?:throws\s+[\w.,\s]+)?\{"
    ),
)
_CS_PATTERNS = (
    re.compile(
        r"^\s*(?:(?:public|protected|private|internal|static|abstract|sealed|partial|"
        r"readonly|ref|unsafe|new)\s+)*(?:class|interface|struct|enum|record)\s+"
        r"(?P<name>[A-Za-z_]\w*)"
    ),
    re.compile(
        r"^\s*(?:(?:public|protected|private|internal|static|async|virtual|override|"
        r"sealed|extern|unsafe|new|partial|abstract|readonly)\s+)*(?:[\w<>\[\],.?\s]+?\s+)?"
        r"(?P<name>[A-Za-z_]\w*)\s*(?:<[^<>()]*>)?\s*\([^;{}]*\)\s*"
        r"(?:where\s+[^{]+)?\{?\s*$"
    ),
)
_CPP_PATTERNS = (
    re.compile(
        r"^\s*(?:template\s*<[^>]*>\s*)?(?:(?:static|inline|extern|virtual|constexpr|"
        r"explicit|friend|const|unsigned|signed|struct|enum|class|typename|auto|volatile)"
        r"\s+)*(?:[\w:<>,*&~]+\s+)+(?P<name>[A-Za-z_~]\w*)\s*\([^;{}]*\)\s*"
        r"(?:const\s*)?(?:noexcept\s*)?(?:override\s*)?(?:\{|$)"
    ),
    re.compile(
        r"^\s*(?:[\w:<>,*&~\s]+?\s+)?[A-Za-z_]\w*::(?P<name>[A-Za-z_~]\w*)\s*"
        r"\([^;{}]*\)\s*(?:const\s*)?(?:\{|$)"
    ),
    re.compile(
        r"^\s*(?:typedef\s+)?(?:class|struct|enum(?:\s+class)?|union)\s+(?P<name>[A-Za-z_]\w*)"
    ),
)
_PHP_PATTERNS = (
    re.compile(
        r"^\s*(?:(?:public|protected|private|static|final|abstract)\s+)*function\s+"
        r"&?\s*(?P<name>[A-Za-z_]\w*)\s*\("
    ),
    re.compile(
        r"^\s*(?:(?:abstract|final|readonly)\s+)*(?:class|interface|trait|enum)\s+"
        r"(?P<name>[A-Za-z_]\w*)"
    ),
)
_RUST_PATTERNS = (
    re.compile(
        r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:default\s+)?(?:const\s+)?(?:async\s+)?"
        r"(?:unsafe\s+)?(?:extern\s+\"[^\"]*\"\s+)?fn\s+(?P<name>[A-Za-z_]\w*)"
    ),
    re.compile(
        r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|union|type)\s+"
        r"(?P<name>[A-Za-z_]\w*)"
    ),
    re.compile(r"^\s*impl(?:<[^>]*>)?\s+(?:[\w:<>\s]+\s+for\s+)?(?P<name>[A-Za-z_]\w*)"),
)
_PATTERN_DISPATCH = (
    ((".go",), _GO_PATTERNS),
    ((".java",), _JAVA_PATTERNS),
    ((".cs",), _CS_PATTERNS),
    ((".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx"), _CPP_PATTERNS),
    ((".php", ".phtml"), _PHP_PATTERNS),
    ((".rs",), _RUST_PATTERNS),
)
_JS_SUFFIXES = frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"})


def _pattern_definitions(rel: str, text: str, patterns) -> list[Definition]:
    lines = text.splitlines()
    out: list[Definition] = []
    for index, line in enumerate(lines):
        for pattern in patterns:
            match = pattern.match(line)
            if not match:
                continue
            name = match.group("name")
            if name in _DEF_KEYWORDS:
                break
            out.append(Definition(name, rel, index + 1, _js_block_end(lines, index)))
            break
    return out


def _definitions_in(rel: str, text: str) -> list[Definition]:
    suffix = Path(rel).suffix.lower()
    if suffix == ".py":
        return _python_definitions(rel, text)
    if suffix in _JS_SUFFIXES:
        return _js_definitions(rel, text)
    for suffixes, patterns in _PATTERN_DISPATCH:
        if suffix in suffixes:
            return _pattern_definitions(rel, text, patterns)
    # HTML/Vue/Svelte embed scripts: the line patterns ignore markup tags.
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


# ── review-stage repository context (context_depth = off | callees | signatures | full) ──
#
# Full checkout alone did nothing for recall because the review prompt only
# showed the enclosing symbol and its callers. This block adds the definitions
# of the callees the changed code calls, found with a bounded, deterministic
# search: same directory first, then files reached via imports/includes, then
# files whose name matches the callee (class-per-file languages), then the same
# top-level tree, then the rest of the repo, up to _DEF_SCAN_FILE_CAP files.
# At most REPO_CONTEXT_MAX_DEFS definitions of DEF_MAX_LINES lines and
# REPO_CONTEXT_MAX_CHARS characters are added — enough for an invariant, never
# enough to drown the diff.

CONTEXT_DEPTHS = ("off", "callees", "signatures", "full")
REPO_CONTEXT_MAX_DEFS = 3
# ``signatures`` trades body lines for breadth: ~6 lines per definition but up
# to twice as many definitions, at a fraction of the token cost of ``callees``.
# The 3x3 paired run (2026-12-31) showed full bodies dilute attention — the
# hypothesis under test is that a symbol map without bodies does not.
REPO_CONTEXT_MAX_DEFS_SIGNATURES = 6
SIG_MAX_LINES = 6
REPO_CONTEXT_MAX_CHARS = 8000
REPO_CONTEXT_MAX_CODE_CHARS = 20000
MAX_CALLEE_NAMES = 24
_DEF_SCAN_FILE_CAP = 700
_SOURCE_FILE_CAP = 40000
_CONTEXT_SKIP_DIRS = _LOOKUP_SKIP_DIRS | frozenset(
    {
        "testdata",
        "test-data",
        "fixtures",
        "fixture",
        "__snapshots__",
        "__mocks__",
        "vendor",
        "third_party",
        "third-party",
    }
)
_TEST_DIRS = frozenset({"test", "tests", "__tests__", "spec", "specs", "testing", "e2e"})

_CALL_SIMPLE_RE = re.compile(r"(?<![.\w$:])([A-Za-z_$][\w$]{2,})\s*(?:<[^<>()\n]{0,80}>)?\s*\(")
_CALL_MEMBER_RE = re.compile(r"(?:\.|->|::)\s*([A-Za-z_$][\w$]{2,})\s*\(")
# A declaration line (`func helper(`, `fn parse(`, `function foo(`) also matches
# the call shape; skip it so a unit does not look up its own definition name.
_DEF_PREFIX_WORDS = frozenset(
    {"func", "fn", "def", "function", "class", "struct", "interface", "enum", "trait", "impl"}
)
_CALL_KEYWORDS = _NOT_A_SYMBOL | frozenset(
    {
        "if",
        "else",
        "for",
        "foreach",
        "while",
        "do",
        "switch",
        "case",
        "default",
        "try",
        "catch",
        "finally",
        "throw",
        "new",
        "delete",
        "sizeof",
        "typeof",
        "instanceof",
        "using",
        "lock",
        "when",
        "return",
        "yield",
        "await",
        "super",
        "this",
        "base",
        "assert",
        "func",
        "fn",
        "def",
        "lambda",
        "trait",
        "impl",
        "struct",
        "enum",
        "interface",
        "class",
        "operator",
        "nameof",
        "void",
        "null",
        "nil",
        "none",
        "true",
        "false",
        "main",
    }
)


def normalize_context_depth(value: str | None) -> str:
    """Validate ``off | callees | signatures | full``; empty means off."""
    depth = (value or "").strip().lower() or "off"
    if depth not in CONTEXT_DEPTHS:
        raise ValueError(
            f"Invalid context_depth={value!r}; choose from off, callees, signatures, full"
        )
    return depth


def callee_names(code_text: str, limit: int = MAX_CALLEE_NAMES) -> list[str]:
    """Function/method names called in ``code_text``, in source order.

    Handles free calls (``helper(``) and member/qualified calls
    (``obj.Method(``, ``pkg.Func(``, ``self::run(``). Dotted receivers are
    resolved by the last segment — the lookup matches declaration names, so
    ``pkg.Func`` must search for ``Func``.
    """
    text = code_text or ""
    matches = [(match, False) for match in _CALL_SIMPLE_RE.finditer(text)]
    matches += [(match, True) for match in _CALL_MEMBER_RE.finditer(text)]
    matches.sort(key=lambda item: item[0].start())
    names: list[str] = []
    seen: set[str] = set()
    for match, member in matches:
        word = match.group(1)
        key = word.lower()
        if key in seen or word in _CALL_KEYWORDS:
            continue
        if not member:
            line_start = text.rfind("\n", 0, match.start()) + 1
            before = text[line_start : match.start()].rstrip()
            previous = before.rsplit(None, 1)[-1] if before else ""
            if previous in _DEF_PREFIX_WORDS:
                continue
        seen.add(key)
        names.append(word)
        if len(names) >= limit:
            break
    return names


def _language_family(rel: str) -> str:
    suffix = Path(rel).suffix.lower()
    if suffix == ".py":
        return "py"
    if suffix in _JS_SUFFIXES or suffix in (".html", ".htm", ".vue", ".svelte"):
        return "js"
    if suffix == ".go":
        return "go"
    if suffix == ".java":
        return "java"
    if suffix == ".cs":
        return "cs"
    if suffix in (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx"):
        return "cpp"
    if suffix in (".php", ".phtml"):
        return "php"
    if suffix == ".rs":
        return "rs"
    return suffix


def _is_test_path(rel: str) -> bool:
    """Test/fixture path heuristic (case-sensitive suffixes for Java/C# style)."""
    parts = rel.split("/")
    lowered = [part.lower() for part in parts]
    if any(part in _TEST_DIRS for part in lowered[:-1]):
        return True
    name = parts[-1]
    low = name.lower()
    if low.startswith("test_") or low.endswith(("_test.go", "_test.py", "_test.rs")):
        return True
    if ".test." in low or ".spec." in low:
        return True
    stem = name.split(".")[0]
    return stem.endswith(("Test", "Tests", "Spec"))


def _source_files(repo_root: Path) -> list[tuple[str, Path, int]]:
    """Every source file in the repo (build/vendor/testdata dirs skipped)."""
    files: list[tuple[str, Path, int]] = []
    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = sorted(
            d for d in dirnames if d not in _CONTEXT_SKIP_DIRS and not d.endswith(".egg-info")
        )
        for name in sorted(filenames):
            if Path(name).suffix.lower() not in _LOOKUP_SUFFIXES:
                continue
            full = Path(dirpath) / name
            try:
                size = full.stat().st_size
            except OSError:
                continue
            if size > _LOOKUP_FILE_BYTES:
                continue
            files.append((full.relative_to(repo_root).as_posix(), full, size))
            if len(files) >= _SOURCE_FILE_CAP:
                return files
    return files


def _python_import_rels(primary: str, source: str, rel_set: set[str]) -> set[str]:
    out: set[str] = set()
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return out
    base = posixpath.dirname(primary)

    def add_module(prefix: str) -> None:
        if not prefix:
            return
        for cand in (f"{prefix}.py", f"{prefix}/__init__.py"):
            if cand in rel_set:
                out.add(cand)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                add_module(alias.name.replace(".", "/"))
        elif isinstance(node, ast.ImportFrom):
            mod = (node.module or "").replace(".", "/")
            if node.level:
                parts = base.split("/") if base else []
                up = node.level - 1
                parts = parts[: max(0, len(parts) - up)]
                prefix = "/".join(part for part in [*parts, mod] if part)
            else:
                prefix = mod
            add_module(prefix)
            for alias in node.names:
                if alias.name == "*":
                    continue
                cand = f"{prefix}/{alias.name}.py" if prefix else f"{alias.name}.py"
                if cand in rel_set:
                    out.add(cand)
    return out


_JS_IMPORT_RE = re.compile(r"""(?:\bfrom\s+|\brequire\(\s*|\bimport\s+)['"]([^'"]+)['"]""")
_JS_RESOLVE_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")


def _js_import_rels(primary: str, source: str, rel_set: set[str]) -> set[str]:
    out: set[str] = set()
    base = posixpath.dirname(primary)
    for match in _JS_IMPORT_RE.finditer(source):
        spec = match.group(1)
        if not spec.startswith("."):
            continue
        target = posixpath.normpath(posixpath.join(base, spec))
        if target.startswith(".."):
            continue
        if target in rel_set:
            out.add(target)
        for suffix in _JS_RESOLVE_SUFFIXES:
            cand = target + suffix
            if cand in rel_set:
                out.add(cand)
            index_cand = f"{target}/index{suffix}"
            if index_cand in rel_set:
                out.add(index_cand)
    return out


_GO_IMPORT_RE = re.compile(r'^\s*(?:[A-Za-z_]\w*\s+)?"([^"]+)"\s*$')


def _go_import_rels(primary: str, source: str, rel_set: set[str], repo_root: Path) -> set[str]:
    # Locate the module root: nearest ancestor with a go.mod (workspace modules
    # keep their own go.mod, so the immediate one is the right prefix).
    directory = posixpath.dirname(primary)
    module_root = ""
    module_path = ""
    for _ in range(6):
        go_mod = f"{directory}/go.mod" if directory else "go.mod"
        if go_mod in rel_set:
            module_root = directory
            try:
                text = (repo_root / go_mod).read_text(encoding="utf-8", errors="replace")
            except OSError:
                return set()
            for line in text.splitlines():
                if line.strip().startswith("module "):
                    module_path = line.split(None, 1)[1].strip()
                    break
            break
        if not directory:
            break
        directory = posixpath.dirname(directory)
    if not module_path:
        return set()
    dirs: set[str] = set()
    for line in source.splitlines():
        match = _GO_IMPORT_RE.match(line)
        if not match:
            continue
        spec = match.group(1)
        if spec == module_path:
            rel_dir = module_root
        elif spec.startswith(module_path + "/"):
            tail = spec[len(module_path) + 1 :]
            rel_dir = f"{module_root}/{tail}" if module_root else tail
        else:
            continue
        dirs.add(rel_dir)
    return {rel for rel in rel_set if posixpath.dirname(rel) in dirs}


_CPP_INCLUDE_RE = re.compile(r'^\s*#\s*include\s*["<]([^">]+)[">]')


def _cpp_import_rels(primary: str, source: str, rel_set: set[str]) -> set[str]:
    out: set[str] = set()
    base = posixpath.dirname(primary)
    for match in _CPP_INCLUDE_RE.finditer(source):
        inc = match.group(1).replace("\\", "/")
        if inc.startswith("/") or ".." in inc.split("/"):
            continue
        for cand in (posixpath.normpath(posixpath.join(base, inc)), inc):
            if cand in rel_set:
                out.add(cand)
        suffix = "/" + inc
        out.update(rel for rel in rel_set if rel.endswith(suffix))
    return out


_RUST_MOD_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+([A-Za-z_]\w*)\s*;", re.M)
_RUST_USE_RE = re.compile(r"^\s*(?:pub\s+)?use\s+(?:::)?([A-Za-z_]\w*)(?:::+([\w:{}*, ]+))?", re.M)


def _rust_import_rels(primary: str, source: str, rel_set: set[str]) -> set[str]:
    out: set[str] = set()
    base = posixpath.dirname(primary)
    root = base
    probe = base
    for _ in range(8):
        marker = f"{probe}/lib.rs" if probe else "lib.rs"
        main_marker = f"{probe}/main.rs" if probe else "main.rs"
        if marker in rel_set or main_marker in rel_set:
            root = probe
            break
        if not probe or probe == "src":
            root = probe
            break
        probe = posixpath.dirname(probe)

    def add_path(dir_path: str, tail: str) -> None:
        parts = [part for part in tail.replace("::", "/").replace("{", "").split("/") if part]
        for idx in range(len(parts)):
            stem = (
                "/".join([dir_path, *parts[: idx + 1]]) if dir_path else "/".join(parts[: idx + 1])
            )
            for cand in (f"{stem}.rs", f"{stem}/mod.rs"):
                if cand in rel_set:
                    out.add(cand)

    for match in _RUST_MOD_RE.finditer(source):
        name = match.group(1)
        for cand in (
            f"{base}/{name}.rs" if base else f"{name}.rs",
            f"{base}/{name}/mod.rs" if base else f"{name}/mod.rs",
        ):
            if cand in rel_set:
                out.add(cand)
    for match in _RUST_USE_RE.finditer(source):
        head = match.group(1)
        rest = match.group(2) or ""
        if head == "crate":
            add_path(root, rest)
        elif head == "self":
            add_path(base, rest)
        elif head == "super":
            add_path(posixpath.dirname(base), rest)
        else:
            # External crate in the same workspace: linera_core -> linera-core/src
            crate_dir = ""
            for rel in rel_set:
                top = rel.split("/")[0]
                if top.replace("-", "_") == head:
                    candidate = f"{top}/src"
                    if any(r.startswith(candidate + "/") for r in rel_set):
                        crate_dir = candidate
                        break
            if crate_dir:
                add_path(crate_dir, rest)
    return out


_JAVA_IMPORT_RE = re.compile(r"^\s*import\s+(?:static\s+)?([\w.*]+)\s*;", re.M)


def _java_import_rels(source: str, rel_set: set[str]) -> set[str]:
    out: set[str] = set()
    for match in _JAVA_IMPORT_RE.finditer(source):
        name = match.group(1)
        if name.endswith(".*"):
            dir_suffix = name[:-2].replace(".", "/") + "/"
            out.update(
                rel for rel in rel_set if rel.startswith(dir_suffix) or f"/{dir_suffix}" in rel
            )
        else:
            file_suffix = name.replace(".", "/") + ".java"
            out.update(
                rel for rel in rel_set if rel.endswith("/" + file_suffix) or rel == file_suffix
            )
    return out


_PHP_USE_RE = re.compile(r"^\s*use\s+([\w\\]+)\s*;", re.M)
_PHP_INCLUDE_RE = re.compile(r"""(?:require|include)(?:_once)?\s*\(?\s*['"]([^'"]+)['"]""")


def _php_import_rels(primary: str, source: str, rel_set: set[str]) -> set[str]:
    out: set[str] = set()
    base = posixpath.dirname(primary)
    for match in _PHP_USE_RE.finditer(source):
        file_suffix = match.group(1).replace("\\", "/") + ".php"
        out.update(rel for rel in rel_set if rel.endswith("/" + file_suffix) or rel == file_suffix)
    for match in _PHP_INCLUDE_RE.finditer(source):
        spec = match.group(1).replace("\\", "/")
        for cand in (posixpath.normpath(posixpath.join(base, spec)), spec.lstrip("/")):
            if cand in rel_set:
                out.add(cand)
    return out


def _import_candidate_rels(primary: str, source: str, rels: list[str], repo_root: Path) -> set[str]:
    rel_set = set(rels)
    suffix = Path(primary).suffix.lower()
    if suffix == ".py":
        return _python_import_rels(primary, source, rel_set)
    if suffix in _JS_SUFFIXES:
        return _js_import_rels(primary, source, rel_set)
    if suffix == ".go":
        return _go_import_rels(primary, source, rel_set, repo_root)
    if suffix in (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx"):
        return _cpp_import_rels(primary, source, rel_set)
    if suffix == ".rs":
        return _rust_import_rels(primary, source, rel_set)
    if suffix == ".java":
        return _java_import_rels(source, rel_set)
    if suffix in (".php", ".phtml"):
        return _php_import_rels(primary, source, rel_set)
    return set()


def _ordered_candidates(
    files: list[tuple[str, Path, int]],
    primary: str,
    source: str,
    names: list[str],
    repo_root: Path,
) -> list[tuple[str, Path, int]]:
    """Same-language files ordered by how likely they define a callee."""
    family = _language_family(primary)
    peers = [item for item in files if _language_family(item[0]) == family]
    rels = [rel for rel, _full, _size in peers]
    import_rels = _import_candidate_rels(primary, source, rels, repo_root)
    primary_dir = posixpath.dirname(primary)
    top = primary.split("/")[0] if "/" in primary else ""
    stems = {name.lower() for name in names}
    buckets: tuple[list[tuple[str, Path, int]], ...] = ([], [], [], [], [], [])
    primary_is_test = _is_test_path(primary)
    for item in peers:
        rel = item[0]
        if not primary_is_test and _is_test_path(rel):
            buckets[5].append(item)
            continue
        directory = posixpath.dirname(rel)
        if directory == primary_dir:
            buckets[0].append(item)
        elif rel in import_rels:
            buckets[1].append(item)
        elif Path(rel).stem.lower() in stems:
            buckets[2].append(item)
        elif top and (rel == top or rel.startswith(top + "/")):
            buckets[3].append(item)
        else:
            buckets[4].append(item)
    return [item for bucket in buckets for item in bucket]


def find_definition_sites(
    names: list[str],
    repo_root: Path,
    sources: dict[str, str] | None = None,
    unit_file: str = "",
    source_text: str = "",
    limit: int = REPO_CONTEXT_MAX_DEFS,
    exclude_span: tuple[str, int, int] | None = None,
    file_cap: int = _DEF_SCAN_FILE_CAP,
) -> list[tuple[str, Definition]]:
    """Locate the first definition of each name, stopping after ``limit`` hits."""
    wanted = [name for name in dict.fromkeys(names) if name]
    if not wanted or limit <= 0:
        return []
    try:
        files = _source_files(repo_root)
    except OSError:
        return []
    primary = unit_file.replace("\\", "/")
    ordered = _ordered_candidates(files, primary, source_text, wanted, repo_root)
    wanted_set = set(wanted)
    found: dict[str, Definition] = {}
    scanned = 0
    for rel, full, _size in ordered:
        if scanned >= file_cap:
            break
        text = (sources or {}).get(rel)
        if text is None:
            try:
                text = full.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
        scanned += 1
        for site in _definitions_in(rel, text):
            if site.name not in wanted_set or site.name in found:
                continue
            if (
                exclude_span
                and rel == exclude_span[0]
                and site.line <= exclude_span[2]
                and site.end >= exclude_span[1]
            ):
                continue
            found[site.name] = site
        if len(found) >= limit:
            break
    order = {name: index for index, name in enumerate(wanted)}
    return sorted(found.items(), key=lambda item: order.get(item[0], 1 << 30))[:limit]


def _safe_fence(text: str) -> str:
    longest = max((len(m.group(0)) for m in re.finditer(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


def _fence_lang(path: str) -> str:
    return {
        ".py": "python",
        ".go": "go",
        ".java": "java",
        ".cs": "csharp",
        ".c": "c",
        ".h": "c",
        ".cc": "cpp",
        ".cpp": "cpp",
        ".cxx": "cpp",
        ".hpp": "cpp",
        ".php": "php",
        ".rs": "rust",
        ".ts": "ts",
        ".tsx": "tsx",
        ".js": "js",
        ".jsx": "jsx",
    }.get(Path(path).suffix.lower(), "")


def _render_definition(
    name: str,
    site: Definition,
    repo_root: Path,
    sources: dict[str, str] | None,
    max_lines: int = DEF_MAX_LINES,
) -> str | None:
    text = (sources or {}).get(site.file)
    if text is None:
        try:
            text = (Path(repo_root) / site.file).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
    lines = text.splitlines()
    start = max(1, site.line)
    end = min(len(lines), site.end, start + max_lines - 1)
    if end < start:
        return None
    body = "\n".join(lines[start - 1 : end])
    if site.end > end:
        body += "\n... (truncated)"
    fence = _safe_fence(body)
    lang = _fence_lang(site.file)
    return f"### {name} — {site.file}:{start}\n{fence}{lang}\n{body}\n{fence}"


def _related_test_block(
    unit: ReviewUnit, repo_root: Path, sources: dict[str, str] | None = None, limit: int = 2
) -> str:
    """First lines of test files that reference the changed symbol (depth=full)."""
    symbol = unit.symbol.split(".")[-1]
    if not symbol or symbol.startswith("<"):
        return ""
    family = _language_family(unit.primary_file)
    blocks: list[str] = []
    try:
        files = _source_files(repo_root)
    except OSError:
        return ""
    for rel, full, _size in files:
        if _language_family(rel) != family or not _is_test_path(rel):
            continue
        text = (sources or {}).get(rel)
        if text is None:
            try:
                text = full.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
        index = text.find(symbol)
        if index < 0:
            continue
        line_no = text.count("\n", 0, index) + 1
        window = _line_window(text, line_no, 8)
        if window is None:
            continue
        start, end, body = window
        fence = _safe_fence(body)
        blocks.append(f"### {rel}:{start}-{end}\n{fence}\n{body}\n{fence}")
        if len(blocks) >= limit:
            break
    return "\n\n".join(blocks)


def repo_context_block(
    unit: ReviewUnit,
    code_text: str,
    repo_root: Path,
    sources: dict[str, str] | None = None,
    depth: str = "callees",
    limit: int = REPO_CONTEXT_MAX_DEFS,
    max_chars: int = REPO_CONTEXT_MAX_CHARS,
    exclude_span: tuple[str, int, int] | None = None,
) -> str:
    """Render the review-stage repository context block (non-citable).

    ``callees`` adds the definitions of functions/methods called by the changed
    code; ``signatures`` adds the same definitions truncated to their first
    lines (shape, not body) and doubles the definition budget; ``full``
    additionally adds snippets of test files that reference the changed symbol.
    Always bounded by count and total characters.
    """
    depth = normalize_context_depth(depth)
    if depth == "off" or not (code_text or "").strip():
        return ""
    names = callee_names(code_text)
    if not names:
        return ""
    limit = REPO_CONTEXT_MAX_DEFS_SIGNATURES if depth == "signatures" else limit
    sites = find_definition_sites(
        names,
        repo_root,
        sources,
        unit_file=unit.primary_file,
        source_text=code_text,
        limit=limit,
        exclude_span=exclude_span,
    )
    blocks: list[str] = []
    used = 0
    max_lines = SIG_MAX_LINES if depth == "signatures" else DEF_MAX_LINES
    for name, site in sites:
        block = _render_definition(name, site, repo_root, sources, max_lines=max_lines)
        if block is None:
            continue
        if blocks and used + len(block) > max_chars:
            break
        if not blocks and len(block) > max_chars:
            block = block[:max_chars] + "\n... (truncated)"
        blocks.append(block)
        used += len(block)
    header = (
        "# Repository context (signatures) — reference only, not citable\n\n"
        "Signatures only — the shape of the called code, not its body. Do not "
        "cite these files or lines; anchor every finding in the reviewed file."
        if depth == "signatures"
        else "# Repository context (callees) — reference only, not citable\n\n"
        "Definitions called by the reviewed code. Do not cite these files or "
        "lines; anchor every finding in the reviewed file."
    )
    parts: list[str] = []
    if blocks:
        parts.append(header + "\n\n" + "\n\n".join(blocks))
    if depth == "full":
        tests = _related_test_block(unit, repo_root, sources)
        if tests:
            parts.append("# Related test files — reference only, not citable\n\n" + tests)
    return "\n\n".join(parts)
