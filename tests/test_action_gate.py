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


ENV_NAMES = {
    "max-inline": "CODEERRATUM_MAX_INLINE",
    "max-units": "CODEERRATUM_MAX_UNITS",
    "paths": "CODEERRATUM_PATHS",
    "rules": "CODEERRATUM_RULES",
    "fail-on-blocking": "CODEERRATUM_FAIL_ON_BLOCKING",
}


def _invoke_action(tmp_path: Path, inputs: dict[str, str]) -> list[str]:
    script = _run_script()
    assert "${{" not in script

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
    for key, env_name in ENV_NAMES.items():
        env[env_name] = inputs.get(key, "")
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


def test_action_passes_every_input_through_env_not_shell_source():
    text = ACTION.read_text(encoding="utf-8")
    assert "${{ inputs." not in _run_script()
    assert 'run: pip install "${{ inputs.pip-spec }}"' not in text
    assert "CODEERRATUM_PIP_SPEC: ${{ inputs.pip-spec }}" in text
    for env_name in (
        "CODEERRATUM_MAX_INLINE",
        "CODEERRATUM_MAX_UNITS",
        "CODEERRATUM_PATHS",
        "CODEERRATUM_RULES",
        "CODEERRATUM_FAIL_ON_BLOCKING",
    ):
        assert f"{env_name}: ${{{{ inputs." in text


def test_action_keeps_quotes_and_shell_metacharacters_as_data(tmp_path: Path):
    args = _invoke_action(
        tmp_path,
        {
            "max-inline": "5",
            "max-units": "3",
            "paths": "src/a b; $(echo x)",
            "rules": 'my "rules".md',
            "fail-on-blocking": "false",
        },
    )
    assert args[args.index("--max-units") + 1] == "3"
    assert args[args.index("--path") + 1] == "src/a b; $(echo x)"
    assert args[args.index("--rules") + 1] == 'my "rules".md'
