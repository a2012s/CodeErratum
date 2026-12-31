"""Accepted true positives -> regression cases; escaped defects -> honest miss-rate stats."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from codeerratum.cli import app
from codeerratum.models import Anchor, Finding, FindingCollection, Suggestion
from codeerratum.models.finding import DefectCategory, Lens, snippet_hash
from codeerratum.regress import (
    append_accepted_rules,
    append_cases,
    build_accepted_rules,
    render_case,
    render_pytest,
    skeleton_filename,
)
from codeerratum.store import ReviewStore


def _finding(fid: str, file: str, category: DefectCategory) -> Finding:
    snippet = "x = 1\n"
    return Finding(
        id=fid,
        unit_id="u",
        lens=Lens.CORRECTNESS,
        category=category,
        severity="P1",
        claim=f"claim {fid[:8]}",
        detail="d",
        anchors=[
            Anchor(
                file=file,
                start_line=1,
                end_line=1,
                snippet=snippet,
                snippet_hash=snippet_hash(snippet),
            )
        ],
        suggestion=Suggestion(explanation="fix", acceptance="pytest -q"),
    )


def _seed_accepted(store: ReviewStore) -> None:
    col = FindingCollection(
        run_id="r1",
        repo=".",
        commit="abc12345",
        model_id="m",
        spec_level="L1",
        findings=[
            _finding("a" * 16, "src/api/a.py", DefectCategory.BOUNDARY),
            _finding("b" * 16, "src/api/b.py", DefectCategory.BOUNDARY),
            _finding("c" * 16, "tests/t.py", DefectCategory.N_PLUS_ONE),
        ],
    )
    store.save_run(col, "2026-01-01T00:00:00+00:00")
    for fid in ("a" * 16, "b" * 16, "c" * 16):
        store.set_status(fid, "accepted", "已复现")
    store.set_status("c" * 16, "rejected", "误报")  # last verdict wins


def test_stats_escape_rate_and_closure(tmp_path: Path):
    store = ReviewStore(tmp_path / "feedback.db")
    _seed_accepted(store)  # 2 accepted, 1 rejected
    did = store.add_escaped_defect("线上空指针", "prod", file="src/api/a.py")

    s = store.stats()
    assert s["accepted"] == 2
    assert s["escaped_total"] == 1
    assert s["known_true_defects"] == 3
    assert abs(s["escape_rate"] - 1 / 3) < 0.001
    assert s["escape_ci95"] is not None
    assert s["escaped_unclosed"] == 1
    assert s["escaped_closed"] == 0

    assert store.link_escape_closure(did, regression="tests/test_regression_a.py")
    assert not store.link_escape_closure("missing-id", rule="r.md")
    s2 = store.stats()
    assert s2["escaped_closed"] == 1
    assert s2["escaped_unclosed"] == 0


def test_append_cases_is_append_only_and_idempotent(tmp_path: Path):
    path = tmp_path / "regressions.md"
    path.write_text("# 手写账本\n", encoding="utf-8")
    rows = [{"id": "a" * 16, "file": "src/a.py", "claim": "boom", "category": "boundary"}]
    assert append_cases(path, rows) == (1, 0)
    assert append_cases(path, rows) == (0, 1)
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# 手写账本\n")
    assert text.count("<!-- regress:") == 1


def test_pytest_skeleton_is_compilable_and_skipped(tmp_path: Path):
    row = {"id": "0123-abc/def", "file": "src/a.py", "claim": 'bad """quote"""', "category": "x"}
    src = render_pytest(row)
    compile(src, skeleton_filename(row), "exec")
    assert "pytest.skip(" in src
    assert "def test_regression_r_0123_abc_def():" in src
    assert "bad '''quote'''" in src


def test_pytest_skeleton_stays_valid_with_quotes_and_backslashes():
    rows = [
        {"id": "0123-abc", "file": 'src/a"b.py', "claim": "fine", "category": "x"},
        {"id": "0123-abc", "file": "src/a.py", "claim": "fine", "category": 'x"y'},
        {
            "id": "0123-abc",
            "file": "src/a.py",
            "claim": "bad \\N{not-a-name} and trailing \\",
            "category": "x",
        },
    ]
    for row in rows:
        src = render_pytest(row)
        compile(src, skeleton_filename(row), "exec")
        assert "pytest.skip(" in src


def test_escape_linked_to_accepted_finding_is_not_double_counted(tmp_path: Path):
    store = ReviewStore(tmp_path / "feedback.db")
    _seed_accepted(store)
    store.add_escaped_defect("同一缺陷", "prod", file="src/api/a.py", finding_id="a" * 16)
    s = store.stats()
    assert s["accepted"] == 2
    assert s["escaped_total"] == 1
    assert s["known_true_defects"] == 2
    assert abs(s["escape_rate"] - 0.5) < 0.001


def test_accepted_rules_do_not_drift_when_confirmation_count_grows(tmp_path: Path):
    path = tmp_path / "rules.md"
    two = [
        {"file": "src/api/a.py", "category": "boundary"},
        {"file": "src/api/b.py", "category": "boundary"},
    ]
    first = [r["rule"] for r in build_accepted_rules(two, 2)]
    assert append_accepted_rules(path, first) == (1, 0)

    three = two + [{"file": "src/api/c.py", "category": "boundary"}]
    second = [r["rule"] for r in build_accepted_rules(three, 2)]
    assert append_accepted_rules(path, second) == (0, 0)

    text = path.read_text(encoding="utf-8")
    assert text.count("已被人工多次确认真 bug") == 1
    assert "## regress 追加（已确认缺陷）" in text
    assert "suggest-rules" not in text


def test_cli_escape_ambiguous_prefix_refuses_to_guess(tmp_path: Path, monkeypatch):
    from codeerratum.pipeline import store_for

    monkeypatch.chdir(tmp_path)
    store = store_for(tmp_path)
    col = FindingCollection(
        run_id="r2",
        repo=".",
        commit="abc12345",
        model_id="m",
        spec_level="L1",
        findings=[
            _finding("d" * 8 + "1" * 8, "src/api/a.py", DefectCategory.BOUNDARY),
            _finding("d" * 8 + "2" * 8, "src/api/b.py", DefectCategory.BOUNDARY),
        ],
    )
    store.save_run(col, "2026-01-01T00:00:00+00:00")
    res = CliRunner().invoke(
        app, ["escape", "--repo", str(tmp_path), "--finding", "dddddddd", "--claim", "x"]
    )
    assert res.exit_code == 1
    assert "匹配到多条" in res.stdout
    assert store.escaped_defects() == []


def test_cli_regress_preview_then_write(tmp_path: Path, monkeypatch):
    from codeerratum.pipeline import store_for

    monkeypatch.chdir(tmp_path)
    _seed_accepted(store_for(tmp_path))
    runner = CliRunner()

    preview = runner.invoke(app, ["regress", "--repo", str(tmp_path)])
    assert preview.exit_code == 0, preview.stdout
    assert "claim aaaaaaaa" in preview.stdout
    assert not (tmp_path / ".codeerratum" / "regressions.md").exists()

    applied = runner.invoke(
        app,
        [
            "regress",
            "--repo",
            str(tmp_path),
            "--write",
            "--tests-dir",
            "tests/regressions",
            "--append-rules",
        ],
    )
    assert applied.exit_code == 0, applied.stdout
    cards = (tmp_path / ".codeerratum" / "regressions.md").read_text(encoding="utf-8")
    assert cards.count("<!-- regress:") == 2
    skeletons = sorted((tmp_path / "tests" / "regressions").glob("test_regression_*.py"))
    assert len(skeletons) == 2
    assert all("pytest.skip(" in p.read_text(encoding="utf-8") for p in skeletons)
    rules = (tmp_path / ".codeerratum" / "rules.md").read_text(encoding="utf-8")
    assert "src/api/" in rules and "boundary" in rules
    assert "n_plus_one" not in rules  # one confirmed case is not a pattern

    again = runner.invoke(
        app,
        [
            "regress",
            "--repo",
            str(tmp_path),
            "--write",
            "--tests-dir",
            "tests/regressions",
            "--append-rules",
        ],
    )
    assert again.exit_code == 0, again.stdout
    assert "新增 0 条" in again.stdout
    assert "未覆盖 2 个" in again.stdout
    assert (tmp_path / ".codeerratum" / "regressions.md").read_text(encoding="utf-8") == cards


def test_cli_regress_empty_store(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["regress", "--repo", str(tmp_path), "--write"])
    assert result.exit_code == 0
    assert "暂无已采纳 finding" in result.stdout


def test_cli_escape_and_escape_close(tmp_path: Path, monkeypatch):
    from codeerratum.pipeline import store_for

    monkeypatch.chdir(tmp_path)
    store = store_for(tmp_path)
    _seed_accepted(store)
    runner = CliRunner()

    reg = runner.invoke(app, ["escape", "--finding", "aaaa", "--source", "test"])
    assert reg.exit_code == 0, reg.stdout
    assert "已登记逃逸缺陷" in reg.stdout
    defect_id = next(
        w for w in reg.stdout.split() if len(w) == 12 and all(c in "0123456789abcdef" for c in w)
    )
    assert store.escaped_defects()[0]["finding_id"] == "a" * 16

    stats = runner.invoke(app, ["stats"])
    assert stats.exit_code == 0, stats.stdout
    assert "逃逸缺陷率" in stats.stdout
    assert "1 条逃逸缺陷尚未关联" in stats.stdout
    assert "按来源" in stats.stdout and "test 1" in stats.stdout

    closed = runner.invoke(
        app, ["escape-close", defect_id, "--regression", "tests/test_regression_aaaa.py"]
    )
    assert closed.exit_code == 0, closed.stdout
    assert store.stats()["escaped_unclosed"] == 0


def test_cli_escape_rejects_bad_input(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    assert runner.invoke(app, ["escape", "--claim", "x", "--source", "dev"]).exit_code == 1
    assert runner.invoke(app, ["escape"]).exit_code == 1
    assert runner.invoke(app, ["escape-close", "nonexistent", "--rule", "r.md"]).exit_code == 1
    assert runner.invoke(app, ["escape-close", "nonexistent"]).exit_code == 1


def test_cli_regress_rejects_bad_min_and_ignores_blank_tests_dir(tmp_path: Path, monkeypatch):
    from codeerratum.pipeline import store_for

    monkeypatch.chdir(tmp_path)
    _seed_accepted(store_for(tmp_path))
    runner = CliRunner()

    bad = runner.invoke(app, ["regress", "--repo", str(tmp_path), "--min", "0", "--write"])
    assert bad.exit_code != 0
    assert not (tmp_path / ".codeerratum" / "regressions.md").exists()

    res = runner.invoke(
        app, ["regress", "--repo", str(tmp_path), "--tests-dir", "   ", "--append-rules"]
    )
    assert res.exit_code == 0, res.stdout
    assert not list(tmp_path.glob("test_regression_*.py"))
    assert not list(tmp_path.glob("**/test_regression_*.py"))


def test_cli_escape_source_is_case_insensitive(tmp_path: Path, monkeypatch):
    from codeerratum.pipeline import store_for

    monkeypatch.chdir(tmp_path)
    res = CliRunner().invoke(
        app, ["escape", "--repo", str(tmp_path), "--claim", "线上空指针", "--source", " PROD "]
    )
    assert res.exit_code == 0, res.stdout
    assert store_for(tmp_path).escaped_defects()[0]["source"] == "prod"


def test_escape_record_is_idempotent_and_blank_closure_does_not_count(tmp_path: Path):
    store = ReviewStore(tmp_path / "feedback.db")
    first = store.add_escaped_defect("dup", "prod", file="src/a.py", rule="  ")
    second = store.add_escaped_defect("dup", "prod", file="src/a.py")
    assert first == second
    assert len(store.escaped_defects()) == 1
    assert store.stats()["escaped_unclosed"] == 1

    # Blank closure paths must not flip the defect to closed.
    assert store.link_escape_closure(first, rule="   ", regression="")
    s = store.stats()
    assert s["escaped_closed"] == 0 and s["escaped_unclosed"] == 1

    assert store.link_escape_closure(first, rule="rules.md")
    s = store.stats()
    assert s["escaped_closed"] == 1 and s["escaped_unclosed"] == 0


def test_render_case_contains_traceable_fields():
    card = render_case(
        {
            "id": "f" * 16,
            "file": "src/a.py",
            "category": "boundary",
            "severity": "P1",
            "claim": "boom",
            "rejection_reason": "已复现",
        }
    )
    assert "<!-- regress:" in card
    assert "src/a.py" in card
    assert "已复现" in card
