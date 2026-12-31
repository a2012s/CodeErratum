"""Architecture contracts must be decidable, enforced, and actionable."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_arch.py"
_spec = importlib.util.spec_from_file_location("check_arch", SCRIPT)
assert _spec is not None and _spec.loader is not None
check_arch = importlib.util.module_from_spec(_spec)
# dataclasses with postponed annotations resolve __module__ through sys.modules.
sys.modules["check_arch"] = check_arch
_spec.loader.exec_module(check_arch)


def _write_module(tmp_path: Path, rel: str, source: str) -> Path:
    path = tmp_path / "src" / "codeerratum" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


def test_repo_satisfies_all_contracts():
    assert check_arch.check(ROOT) == []


def test_foundation_cannot_import_entry_or_upper_layers(tmp_path: Path):
    _write_module(
        tmp_path,
        "models/leak.py",
        "from codeerratum.cli import app\nfrom ..web import server\n",
    )
    violations = check_arch.check(tmp_path)
    assert len(violations) == 2
    assert all(v.rule_id == "ARCH-001" for v in violations)
    assert {v.target for v in violations} == {"cli", "web"}
    assert "下沉" in violations[0].format()


def test_entry_points_cannot_import_each_other(tmp_path: Path):
    _write_module(tmp_path, "mcp/server.py", "from ..cli import app\n")
    violations = check_arch.check(tmp_path)
    assert len(violations) == 1
    assert violations[0].rule_id == "ARCH-004"
    assert violations[0].target == "cli"


def test_data_layer_cannot_import_entry_points(tmp_path: Path):
    _write_module(tmp_path, "store/sqlite.py", "from codeerratum.web import server\n")
    violations = check_arch.check(tmp_path)
    assert [v.rule_id for v in violations] == ["ARCH-002"]


def test_same_package_relative_import_is_allowed(tmp_path: Path):
    _write_module(tmp_path, "web/hub.py", "from . import server\nfrom .server import Hub\n")
    assert check_arch.check(tmp_path) == []


def test_missing_source_tree_fails_loudly(tmp_path: Path):
    with pytest.raises(ValueError, match="not a CodeErratum source tree"):
        check_arch.check(tmp_path)


def test_import_statement_and_bare_relative_forms_are_checked(tmp_path: Path):
    _write_module(
        tmp_path,
        "mcp/server.py",
        "import codeerratum.cli\n"
        "from codeerratum import cli as c\n"
        "from .. import cli\n"
        "from .. import web\n",
    )
    violations = check_arch.check(tmp_path)
    assert len(violations) == 4
    assert {v.rule_id for v in violations} == {"ARCH-004"}
    assert [v.target for v in violations] == ["cli", "cli", "cli", "web"]


def test_every_package_with_python_code_is_classified():
    src = ROOT / "src" / "codeerratum"
    for pkg in sorted(p for p in src.iterdir() if p.is_dir() and p.name != "__pycache__"):
        if any(pkg.rglob("*.py")):
            assert pkg.name in check_arch.CLASSIFIED, pkg.name
