"""真实 pi 会话布局：文件名 ``<timestamp>_<sessionId>.jsonl``，canonical id 取 header。

PiCore 的会话列表、转录、重命名、删除与 ``switch_session`` 都按同一个 sessionId 工作；
真实 pi 的 ``get_state.sessionId`` 是 header 里的 uuid，而不是带时间戳前缀的文件 stem。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from picore.errors import ErrorCode, PimacError
from picore.sessions import SessionStore


def _write_real_session(path: Path, session_id: str, *, name: str | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        json.dumps(
            {
                "type": "session",
                "version": 3,
                "id": session_id,
                "timestamp": "2027-01-02T00:00:00.000Z",
                "cwd": "/tmp/project",
            }
        ),
        json.dumps(
            {
                "type": "message",
                "id": "m1",
                "parentId": None,
                "timestamp": "2027-01-02T00:00:01.000Z",
                "message": {"role": "user", "content": "hello"},
            }
        ),
    ]
    if name:
        lines.append(
            json.dumps(
                {
                    "type": "session_info",
                    "id": "info-1",
                    "parentId": "m1",
                    "timestamp": "2027-01-02T00:00:02.000Z",
                    "name": name,
                }
            )
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_real_pi_filename_uses_header_session_id(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    session_id = "01a2d22d-5cb1-7417-b519-e0795eecbf63"
    path = _write_real_session(
        root / "project-slug" / f"2027-01-02T00-00-00-000Z_{session_id}.jsonl",
        session_id,
    )
    store = SessionStore(root)

    listed = store.list_sessions()
    assert [item.session_id for item in listed] == [session_id]
    assert Path(listed[0].path) == path
    assert store.session_path(session_id) == path
    assert store.get(session_id).path == str(path)
    assert store.read_transcript(session_id)["sessionId"] == session_id
    assert store.read_tree(session_id)["sessionId"] == session_id

    written = store.append_session_name(session_id, "真实布局改名")
    assert written["written"] is True
    assert written["path"] == str(path)
    assert store.get(session_id).title == "真实布局改名"


def test_session_path_falls_back_to_header_id_for_unrelated_filename(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    session_id = "copied-session-id"
    path = _write_real_session(root / "nested" / "renamed-by-hand.jsonl", session_id)
    store = SessionStore(root)

    assert store.session_path(session_id) == path
    assert store.get(session_id).session_id == session_id
    assert [item.session_id for item in store.list_sessions()] == [session_id]


def test_open_session_protection_accepts_canonical_header_id(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    session_id = "01a2d22d-5cb1-7417-b519-e0795eecbf63"
    _write_real_session(root / "project-slug" / f"2027-01-02T00-00-00-000Z_{session_id}.jsonl", session_id)
    store = SessionStore(root, open_session_getter=lambda: [session_id])

    with pytest.raises(PimacError) as excinfo:
        store.delete(session_id)
    assert excinfo.value.code == ErrorCode.SESSION_FILE_LOCKED
