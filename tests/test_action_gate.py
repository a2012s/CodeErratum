"""The composite Action must be able to enforce the blocking gate, not just comment."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import typer

from codeerratum.cli import app

ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / "action.yml"


def _run_script() -> str:
    """Extract the shell block of the review step (8-space indent under `run: |`)."""
    lines = ACTION.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "run: |")
    block: list[str] = []
    for line in lines[start + 1 :]:
        if line.strip() and not line.startswith("        "):
            break
        block.append(line[8:] if line.startswith("        ") else line)
    return "\n".join(block)


def _invoke_action(tmp_path: Path, inputs: dict[str, str]) -> list[str]:
    script = _run_script()
    for key, value in inputs.items():
        script = script.replace(f"${{{{ inputs.{key} }}}}", value)
    assert "${{ inputs." not in script

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    args_file = tmp_path / "args.txt"
    fake_cli = bin_dir / "codeerratum"
    fake_cli.write_text(
        '#!/bin/sh\nprintf \'%s\\n\' "$@" > "$CODEERRATUM_ARGS_FILE"\n',
        encoding="utf-8",
    )
    fake_cli.chmod(0o755)

    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["CODEERRATUM_ARGS_FILE"] = str(args_file)
    env["CODEERRATUM_MODELS"] = "[]"
    env["CODEERRATUM_MODE"] = "dual"
    env["GITHUB_TOKEN"] = "probe"
    env["CODEERRATUM_FAIL_ON_BLOCKING"] = inputs["fail-on-blocking"]
    result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return args_file.read_text(encoding="utf-8").splitlines()


def test_action_exposes_gate_input_defaulting_to_false():
    text = ACTION.read_text(encoding="utf-8")
    assert re.search(r"^  fail-on-blocking:\n", text, re.MULTILINE)
    assert re.search(r'^    default: "false"\n', text, re.MULTILINE)
    assert "CODEERRATUM_FAIL_ON_BLOCKING: ${{ inputs.fail-on-blocking }}" in text


def test_action_comment_only_by_default(tmp_path: Path):
    args = _invoke_action(
        tmp_path,
        {"max-inline": "5", "max-units": "", "paths": "", "rules": "", "fail-on-blocking": "false"},
    )
    assert "--post" in args
    assert "--max-inline" in args
    assert "--fail-on-blocking" not in args


def test_action_enforces_gate_when_enabled(tmp_path: Path):
    args = _invoke_action(
        tmp_path,
        {"max-inline": "5", "max-units": "", "paths": "", "rules": "", "fail-on-blocking": "true"},
    )
    assert "--post" in args
    assert "--fail-on-blocking" in args


def test_pr_command_accepts_the_gate_flag():
    """Ask click's param table, not rich-rendered help (CI width trap, see AGENTS.md)."""
    params = {p.name for p in typer.main.get_command(app).commands["pr"].params}
    assert "fail_on_blocking" in params
