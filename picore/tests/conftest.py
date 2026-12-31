"""pytest 公共夹具：临时数据目录 + fake_pi 环境 + Engine / TestClient。"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest

PICORE_ROOT = Path(__file__).resolve().parents[1]
if str(PICORE_ROOT) not in sys.path:
    sys.path.insert(0, str(PICORE_ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from fake_pi import fake_pi_path  # noqa: E402
from picore.api.http import create_app  # noqa: E402
from picore.app import Engine  # noqa: E402
from picore.config import Settings  # noqa: E402

TOKEN = "test-token-0123456789"


@pytest.fixture()
def dirs(tmp_path: Path) -> dict[str, Path]:
    paths = {
        "base": tmp_path / "PiMac",
        "sessions": tmp_path / "sessions",
        "fake_sessions": tmp_path / "fake-sessions",
        "project": tmp_path / "project",
    }
    for key in ("sessions", "fake_sessions", "project"):
        paths[key].mkdir(parents=True, exist_ok=True)
    return paths


@pytest.fixture()
def env(dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """所有环境变量都指向临时目录，绝不碰用户真实数据。"""
    monkeypatch.setenv("PIMAC_BASE_DIR", str(dirs["base"]))
    monkeypatch.setenv("PIMAC_TOKEN", TOKEN)
    monkeypatch.setenv("PIMAC_HOST", "127.0.0.1")
    monkeypatch.setenv("PIMAC_PORT", "8787")
    monkeypatch.setenv("PIMAC_SESSIONS_ROOT", str(dirs["sessions"]))
    monkeypatch.setenv("PI_BIN", fake_pi_path())
    monkeypatch.setenv("FAKE_PI_SESSION_DIR", str(dirs["fake_sessions"]))
    monkeypatch.setenv("FAKE_PI_DELTA_DELAY", "0")
    monkeypatch.setenv("FAKE_PI_DELTA_COUNT", "6")
    monkeypatch.setenv("FAKE_PI_UI_TIMEOUT", "10")
    monkeypatch.delenv("FAKE_PI_MODE", raising=False)
    monkeypatch.delenv("FAKE_PI_NO_UI", raising=False)
    monkeypatch.delenv("FAKE_PI_UI_METHOD", raising=False)
    monkeypatch.delenv("PI_WEB_TOKEN", raising=False)
    return dirs


# --------------------------------------------------------------------------
# Engine
# --------------------------------------------------------------------------
def make_engine() -> Engine:
    return Engine(Settings.from_env())


@pytest.fixture()
def engine(env: dict[str, Path]) -> Iterator[Engine]:
    instance = make_engine()
    instance.start()
    try:
        yield instance
    finally:
        instance.stop()


@pytest.fixture()
def events(engine: Engine) -> list[dict[str, Any]]:
    """接管 Supervisor 的广播出口，把消息收进列表（不依赖 WS 连接）。"""
    captured: list[dict[str, Any]] = []
    engine.supervisor._publish_raw = captured.append  # noqa: SLF001 - 测试钩子
    return captured


@pytest.fixture()
def wait_until() -> Callable[..., Any]:
    def _wait(predicate: Callable[[], bool], timeout: float = 15.0, interval: float = 0.02) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(interval)
        return False

    return _wait


@pytest.fixture()
def client(engine: Engine) -> Iterator[TestClient]:
    app = create_app(engine, manage_lifecycle=False)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------
def wait_for(predicate: Callable[[], bool], timeout: float = 15.0, interval: float = 0.02) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def messages_of(events: list[dict[str, Any]], msg_type: str) -> list[dict[str, Any]]:
    return [item for item in events if item.get("type") == msg_type]


def run_git(cwd: Path, *args: str) -> None:
    import subprocess

    subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        env={
            # 从 git hook 里跑时外层会带 GIT_DIR / GIT_INDEX_FILE 等，会把临时仓库的 git 命令指回调用方仓库。
            **{key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
            "GIT_AUTHOR_NAME": "PiMac Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "PiMac Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        },
    )
