"""Enforce the layered dependency contracts of ``src/codeerratum``.

Rules are deliberately small and decidable, so CI catches "syntactically valid
but structurally misplaced" imports introduced by an AI agent before a human
ever reads the diff. Each violation prints a rule ID and how to fix it.

Run: ``python scripts/check_arch.py [repo_root]`` (zero third-party deps).
"""

from __future__ import annotations

import ast
import sys
from dataclasses import dataclass
from pathlib import Path

FOUNDATION = frozenset(
    {"models", "config", "spec", "i18n", "repo_ignore", "config_store", "model_check"}
)
DATA = frozenset({"store", "ingest", "evidence", "context", "providers"})
DOMAIN = frozenset(
    {
        "review",
        "pipeline",
        "delegation",
        "docs",
        "report",
        "suggest",
        "eval",
        "aacr",
        "resume",
        "ci",
    }
)
ENTRY = frozenset({"cli", "mcp", "web"})


@dataclass(frozen=True)
class Contract:
    rule_id: str
    sources: frozenset[str]
    forbidden: frozenset[str]
    hint: str


CONTRACTS = (
    Contract(
        "ARCH-001",
        FOUNDATION,
        ENTRY | DATA | DOMAIN,
        "基础层只能被上层依赖；把共享逻辑下沉到基础层，或把编排移到领域层/入口层",
    ),
    Contract(
        "ARCH-002",
        DATA,
        ENTRY,
        "数据/采集层不能反向依赖入口层；需要 CLI/GitHub 交互时由入口层调用本层",
    ),
    Contract(
        "ARCH-003",
        DOMAIN,
        ENTRY,
        "领域层不能反向依赖入口层；把要复用的入口逻辑移到领域层",
    ),
    Contract(
        "ARCH-004",
        ENTRY,
        ENTRY,
        "入口层之间不得互相导入；共享逻辑下沉到领域层，各入口只编排",
    ),
)


@dataclass(frozen=True)
class Violation:
    rule_id: str
    path: str
    lineno: int
    source: str
    target: str
    hint: str

    def format(self) -> str:
        return (
            f"{self.rule_id} {self.path}:{self.lineno}: "
            f"{self.source} -> {self.target} — {self.hint}"
        )


def _imports(tree: ast.Module, package_parts: tuple[str, ...]) -> list[tuple[str, int]]:
    """Return (top_level_package, lineno) for every internal import in a module."""
    found: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        if node.module and node.module.startswith("codeerratum."):
            found.append((node.module.split(".")[1], node.lineno))
        elif node.level and node.module:
            # For `src/codeerratum/pkg/file.py`, base = ("pkg",).
            # level=1 stays in pkg; level=2 steps out one directory, etc.
            up = package_parts[: len(package_parts) - (node.level - 1)]
            found.append(((list(up) + node.module.split("."))[0], node.lineno))
        elif node.level >= 2:
            up = package_parts[: len(package_parts) - (node.level - 1)]
            found.append((up[0] if up else "_root", node.lineno))
    return found


def check(root: Path) -> list[Violation]:
    src = root / "src" / "codeerratum"
    if not src.is_dir():
        raise ValueError(f"not a CodeErratum source tree: {src}")
    violations: list[Violation] = []
    for path in sorted(src.rglob("*.py")):
        rel = path.relative_to(src)
        if len(rel.parts) == 1:
            continue  # top-level modules are shared root, not a package
        package_parts = rel.parts[:-1]
        source = package_parts[0]
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for target, lineno in _imports(tree, package_parts):
            for contract in CONTRACTS:
                if source in contract.sources and target in contract.forbidden and target != source:
                    violations.append(
                        Violation(
                            contract.rule_id,
                            str(path),
                            lineno,
                            source,
                            target,
                            contract.hint,
                        )
                    )
    return violations


def main(argv: list[str]) -> int:
    root = Path(argv[1]).resolve() if len(argv) > 1 else Path(__file__).resolve().parents[1]
    violations = check(root)
    if violations:
        for v in violations:
            print(v.format(), file=sys.stderr)
        print(
            f"架构契约未通过：{len(violations)} 个违例（{len(CONTRACTS)} 条规则）",
            file=sys.stderr,
        )
        return 1
    print(f"架构契约通过：{len(CONTRACTS)} 条规则，0 违例")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
