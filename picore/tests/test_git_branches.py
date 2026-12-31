"""git 分支切换 + 提交历史（``/api/git/branches|log|checkout``）。

钉住的行为契约：
1. 切分支 / 新建分支后 current 跟着变，返回最新分支列表；
2. 工作区有未提交改动（含未跟踪文件）时 checkout **拒绝**（GIT_WORKTREE_DIRTY），
   且当前分支不变、改动不丢；
3. 分支名非法 / 不存在 / 重复新建都给 BAD_REQUEST，不把参数拼进 git 选项；
4. 提交历史按时间倒序、受 limit 限制；空仓库（无任何提交）返回空列表；
5. 只读模式下 checkout 被服务端拒绝（READ_ONLY_MODE）。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from conftest import TOKEN, run_git
from picore.api.http import create_app
from picore.app import Engine
from picore.config import Settings


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def _init_repo(path: Path) -> None:
    run_git(path, "init", "-q")
    run_git(path, "config", "user.name", "PiMac Test")
    run_git(path, "config", "user.email", "test@example.com")
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    run_git(path, "add", "README.md")
    run_git(path, "commit", "-q", "-m", "init")


def _commit_file(path: Path, name: str, content: str, message: str) -> None:
    (path / name).write_text(content, encoding="utf-8")
    run_git(path, "add", name)
    run_git(path, "commit", "-q", "-m", message)


def _register(engine: Engine, path: Path):
    project = engine.workspace.register(path)
    engine.supervisor.register(project.path)
    return project


def test_branches_log_and_checkout_flow(client: TestClient, auth_headers: dict[str, str], engine: Engine, env: dict[str, Path]) -> None:
    project_path = env["project"]
    _init_repo(project_path)
    _commit_file(project_path, "b.txt", "second\n", "second commit")
    project = _register(engine, project_path)
    initial = _git(project_path, "symbolic-ref", "--short", "HEAD").strip()

    response = client.get("/api/git/branches", params={"projectId": project.project_id}, headers=auth_headers)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["current"] == initial
    assert payload["detached"] is False
    assert [item["name"] for item in payload["branches"]] == [initial]
    assert payload["branches"][0]["current"] is True
    assert payload["head"]

    # 新建并切换
    created = client.post(
        "/api/git/checkout",
        json={"projectId": project.project_id, "branch": "feature/x", "create": True},
        headers=auth_headers,
    )
    assert created.status_code == 200, created.text
    created_payload = created.json()
    assert created_payload["current"] == "feature/x"
    assert created_payload["previous"] == initial
    assert created_payload["created"] is True
    assert {item["name"] for item in created_payload["branches"]} == {initial, "feature/x"}
    assert next(item for item in created_payload["branches"] if item["name"] == "feature/x")["current"] is True

    # 脏工作区（未跟踪文件）拒绝切回
    (project_path / "wip.txt").write_text("draft\n", encoding="utf-8")
    refused = client.post(
        "/api/git/checkout",
        json={"projectId": project.project_id, "branch": initial},
        headers=auth_headers,
    )
    assert refused.status_code == 409, refused.text
    error = refused.json()["error"]
    assert error["code"] == "GIT_WORKTREE_DIRTY"
    assert error["details"]["branch"] == initial
    assert error["details"]["count"] == 1
    assert error["details"]["paths"] == ["wip.txt"]
    assert _git(project_path, "symbolic-ref", "--short", "HEAD").strip() == "feature/x"
    assert (project_path / "wip.txt").exists()

    # 已跟踪文件被改同样拒绝
    (project_path / "wip.txt").unlink()
    (project_path / "README.md").write_text("dirty\n", encoding="utf-8")
    refused_modified = client.post(
        "/api/git/checkout",
        json={"projectId": project.project_id, "branch": initial},
        headers=auth_headers,
    )
    assert refused_modified.status_code == 409
    assert refused_modified.json()["error"]["code"] == "GIT_WORKTREE_DIRTY"
    assert refused_modified.json()["error"]["details"]["paths"] == ["README.md"]
    run_git(project_path, "checkout", "--", "README.md")

    # 提交后再切：成功，且 feature/x 上多出的提交在日志里
    _commit_file(project_path, "feature.txt", "f\n", "feature work")
    switched = client.post(
        "/api/git/checkout",
        json={"projectId": project.project_id, "branch": initial},
        headers=auth_headers,
    )
    assert switched.status_code == 200, switched.text
    assert switched.json()["current"] == initial
    assert switched.json()["previous"] == "feature/x"

    log = client.get("/api/git/log", params={"projectId": project.project_id}, headers=auth_headers)
    assert log.status_code == 200, log.text
    log_payload = log.json()
    assert log_payload["current"] == initial
    assert [item["subject"] for item in log_payload["commits"]] == ["second commit", "init"]
    first = log_payload["commits"][0]
    assert len(first["sha"]) == 40
    assert first["sha"].startswith(first["shortSha"])
    assert first["author"] == "PiMac Test"
    assert first["date"].startswith("20")


def test_checkout_validation_and_guards(client: TestClient, auth_headers: dict[str, str], engine: Engine, env: dict[str, Path]) -> None:
    project_path = env["project"]
    _init_repo(project_path)
    project = _register(engine, project_path)

    missing = client.post(
        "/api/git/checkout",
        json={"projectId": project.project_id, "branch": "no-such-branch"},
        headers=auth_headers,
    )
    assert missing.status_code == 400
    assert missing.json()["error"]["details"]["reason"] == "not_found"

    for bad_name in ("bad name", "a..b", "x.lock", "a~1", "a:b"):
        response = client.post(
            "/api/git/checkout",
            json={"projectId": project.project_id, "branch": bad_name},
            headers=auth_headers,
        )
        assert response.status_code == 400, bad_name
        assert response.json()["error"]["code"] == "BAD_REQUEST"

    # 以 - 开头的名字被 pydantic/服务端任一层挡下，绝不能变成 git 选项
    flag_like = client.post(
        "/api/git/checkout",
        json={"projectId": project.project_id, "branch": "--force"},
        headers=auth_headers,
    )
    assert flag_like.status_code == 400

    current = _git(project_path, "symbolic-ref", "--short", "HEAD").strip()
    duplicate = client.post(
        "/api/git/checkout",
        json={"projectId": project.project_id, "branch": current, "create": True},
        headers=auth_headers,
    )
    assert duplicate.status_code == 400
    assert duplicate.json()["error"]["details"]["reason"] == "exists"

    # 非 git 目录
    plain = env["project"].parent / "plain"
    plain.mkdir()
    plain_project = engine.workspace.register(plain)
    not_repo = client.get("/api/git/branches", params={"projectId": plain_project.project_id}, headers=auth_headers)
    assert not_repo.status_code == 409
    assert not_repo.json()["error"]["code"] == "GIT_NOT_REPO"
    assert engine.workspace.git_branches(project.project_id)["current"] == current


def test_log_limit_and_empty_repository(client: TestClient, auth_headers: dict[str, str], engine: Engine, env: dict[str, Path]) -> None:
    project_path = env["project"]
    run_git(project_path, "init", "-q")
    run_git(project_path, "config", "user.name", "PiMac Test")
    run_git(project_path, "config", "user.email", "test@example.com")
    project = _register(engine, project_path)

    empty = client.get("/api/git/log", params={"projectId": project.project_id}, headers=auth_headers)
    assert empty.status_code == 200, empty.text
    assert empty.json()["commits"] == []
    assert empty.json()["head"] is None
    branches = client.get("/api/git/branches", params={"projectId": project.project_id}, headers=auth_headers)
    assert branches.status_code == 200
    assert branches.json()["branches"] == []

    for index in range(3):
        _commit_file(project_path, f"f{index}.txt", f"{index}\n", f"commit {index}")

    limited = client.get("/api/git/log", params={"projectId": project.project_id, "limit": 2}, headers=auth_headers)
    assert limited.status_code == 200
    assert [item["subject"] for item in limited.json()["commits"]] == ["commit 2", "commit 1"]
    assert limited.json()["head"] == limited.json()["commits"][0]["shortSha"]


def test_checkout_refused_in_readonly_mode(
    client: TestClient,
    auth_headers: dict[str, str],
    engine: Engine,
    env: dict[str, Path],
    monkeypatch,
) -> None:
    project_path = env["project"]
    _init_repo(project_path)
    _commit_file(project_path, "b.txt", "x\n", "other")
    project = _register(engine, project_path)
    initial = _git(project_path, "symbolic-ref", "--short", "HEAD").strip()
    _git(project_path, "branch", "other")

    monkeypatch.setenv("PI_WEB_TOKEN", "off")
    readonly_engine = Engine(Settings.from_env())
    with TestClient(create_app(readonly_engine, manage_lifecycle=False), client=("127.0.0.1", 51234)) as readonly_client:
        response = readonly_client.post(
            "/api/git/checkout",
            json={"projectId": project.project_id, "branch": "other"},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "READ_ONLY_MODE"
    assert _git(project_path, "symbolic-ref", "--short", "HEAD").strip() == initial


def test_git_subprocess_ignores_leaked_hook_env(
    client: TestClient, auth_headers: dict[str, str], engine: Engine, env: dict[str, Path], monkeypatch
) -> None:
    """从 git hook（post-commit）里跑时环境带着 GIT_DIR/GIT_INDEX_FILE 指向调用方仓库，
    PiCore 对项目目录执行的 git 必须不受其影响（否则 worktree/checkpoint 打错仓库或直接报索引打不开）。"""
    project_path = env["project"]
    _init_repo(project_path)
    project = _register(engine, project_path)
    # GIT_DIR 指向一个空目录：子进程若继承它，git 会认为项目不是仓库而报错；GIT_INDEX_FILE 复现 post-commit 的相对路径。
    bogus = project_path.parent / "bogus.git"
    bogus.mkdir()
    monkeypatch.setenv("GIT_DIR", str(bogus))
    monkeypatch.setenv("GIT_INDEX_FILE", ".git/index")
    branches = client.get(f"/api/git/branches?projectId={project.project_id}", headers=auth_headers)
    assert branches.status_code == 200, branches.text
    payload = branches.json()
    assert payload["current"] in {"main", "master"}
    assert [b["name"] for b in payload["branches"]] == [payload["current"]]
