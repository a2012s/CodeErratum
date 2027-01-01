"""会话树 / 分叉 / 克隆 / 分享：REST + WS 两条链路。

对应 PRD「侧栏会话右键菜单」一期范围里此前没有服务端支撑的四项：
``/tree``、``/fork``、``/clone``、``/share``；顺带覆盖 rename / export / stats
的 REST 入口（GUI 走 REST 拿结构化返回值，WS 留给 CLI / MCP）。

全部跑在 ``fake_pi`` 替身上，不触碰真实 ``~/.pi``。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import unquote, urlparse

import pytest
from fastapi.testclient import TestClient

from picore.api.http import create_app
from picore.app import Engine
from picore.config import PROTOCOL_VERSION, Settings
from picore.share import create_gist

Predicate = Callable[[dict[str, Any]], bool]


# --------------------------------------------------------------------------
# 夹具
# --------------------------------------------------------------------------
@pytest.fixture()
def branch_engine(env: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    monkeypatch.setenv("FAKE_PI_NO_UI", "1")
    # fake_pi 把会话写在 FAKE_PI_SESSION_DIR；tree / 删除等走 SessionStore，
    # 这里把两者对齐，才能对同一个文件做读树与回收。
    monkeypatch.setenv("PIMAC_SESSIONS_ROOT", str(env["fake_sessions"]))
    instance = Engine(Settings.from_env())
    instance.start()
    try:
        yield instance
    finally:
        instance.stop()


@pytest.fixture()
def branch_client(branch_engine: Engine) -> Iterator[TestClient]:
    app = create_app(branch_engine, manage_lifecycle=False)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def branch_headers(branch_engine: Engine) -> dict[str, str]:
    return {"Authorization": f"Bearer {branch_engine.settings.token}"}


@pytest.fixture()
def branch_project(branch_client: TestClient, branch_headers: dict[str, str], dirs: dict[str, Path]) -> str:
    response = branch_client.post("/api/projects", json={"path": str(dirs["project"])}, headers=branch_headers)
    assert response.status_code == 200, response.text
    return response.json()["project"]["projectId"]


def _ws_url(engine: Engine) -> str:
    return f"/api/ws?token={engine.settings.token}"


def _hello(ws: Any) -> dict[str, Any]:
    ws.send_text(
        json.dumps(
            {
                "type": "hello",
                "id": "hello-branch",
                "protocolVersion": PROTOCOL_VERSION,
                "clientKind": "mac",
            }
        )
    )
    return json.loads(ws.receive_text())


def _drain(ws: Any, predicate: Predicate, *, limit: int = 400) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    seen: list[dict[str, Any]] = []
    for _ in range(limit):
        frame = json.loads(ws.receive_text())
        seen.append(frame)
        if predicate(frame):
            return frame, seen
    raise AssertionError(f"未收到期望帧；最近帧：{seen[-3:]}")


def _call(ws: Any, project_id: str, payload: dict[str, Any], predicate: Predicate):
    ws.send_text(json.dumps({"projectId": project_id, **payload}, ensure_ascii=False))
    return _drain(ws, predicate)


def _is_action(action: str) -> Predicate:
    return lambda frame: frame.get("type") == "result" and frame.get("action") == action


def _is_frame_type(name: str) -> Predicate:
    """PiCore → 客户端的事件是平铺帧：``{"type": "agent_settled", ...}``。"""
    return lambda frame: frame.get("type") == name


def _state(ws: Any, project_id: str, request_id: str = "state-1") -> dict[str, Any]:
    frame, _ = _call(ws, project_id, {"type": "get_state", "id": request_id}, lambda item: item.get("type") == "session.state")
    return frame


def _run_turn(ws: Any, project_id: str, text: str, request_id: str = "p-1") -> None:
    """发一轮 prompt 并等到 settled；中途任何 error 帧都立刻判失败，避免死等。"""
    ws.send_text(json.dumps({"type": "prompt", "id": request_id, "projectId": project_id, "text": text}, ensure_ascii=False))
    frame, _ = _drain(ws, lambda item: item.get("type") in {"turn.ended", "error"}, limit=2000)
    assert frame.get("type") != "error", frame


# --------------------------------------------------------------------------
# 1. 会话树：REST
# --------------------------------------------------------------------------
def test_session_tree_rest(branch_client: TestClient, branch_engine: Engine, branch_project: str, branch_headers: dict[str, str]) -> None:
    with branch_client.websocket_connect(_ws_url(branch_engine)) as ws:
        _hello(ws)
        session_id = _state(ws, branch_project)["sessionId"]
        _run_turn(ws, branch_project, "第一条")

    response = branch_client.get(f"/api/sessions/{session_id}/tree", headers=branch_headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sessionId"] == session_id
    assert body["count"] >= 2
    nodes = body["nodes"]
    assert all(node["entryId"] for node in nodes)
    roles = [node["role"] for node in nodes]
    assert "user" in roles and "assistant" in roles
    # 链式结构：根节点没有 parentId，叶子节点唯一
    assert nodes[0]["parentId"] in (None, "")
    assert sum(1 for node in nodes if node["isLeaf"]) == 1
    assert nodes[0]["preview"]


def test_session_tree_rejects_unknown_session(branch_client: TestClient, branch_headers: dict[str, str]) -> None:
    response = branch_client.get("/api/sessions/nope-nope/tree", headers=branch_headers)
    assert response.status_code == 404, response.text


# --------------------------------------------------------------------------
# 2. rename / export / stats 的 REST 入口
# --------------------------------------------------------------------------
def test_rest_rename_export_stats(
    branch_client: TestClient,
    branch_engine: Engine,
    branch_headers: dict[str, str],
    branch_project: str,
    dirs: dict[str, Path],
) -> None:
    # 这些操作只对「当前打开的会话」生效，所以必须趁 ws 还连着调
    with branch_client.websocket_connect(_ws_url(branch_engine)) as ws:
        _hello(ws)
        session_id = _state(ws, branch_project)["sessionId"]
        _run_turn(ws, branch_project, "写点东西")

        renamed = branch_client.post(
            f"/api/sessions/{session_id}/rename", json={"name": "右键菜单一期"}, headers=branch_headers
        )
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["name"] == "右键菜单一期"

        # 回归保护：pi 的 set_session_name 只改内存态，未 flush 的会话不落盘，
        # 曾导致「重命名成功但列表永远是 sessionId」。重命名后必须以新标题出现在列表里。
        listed = branch_client.get("/api/sessions", headers=branch_headers)
        assert listed.status_code == 200, listed.text
        titles = {item["sessionId"]: item["title"] for item in listed.json()["items"]}
        assert titles.get(session_id) == "右键菜单一期"

        export_path = dirs["project"] / "exports" / "session.html"
        exported = branch_client.post(
            f"/api/sessions/{session_id}/export", json={"path": str(export_path)}, headers=branch_headers
        )
        assert exported.status_code == 200, exported.text
        assert Path(exported.json()["path"]) == export_path
        assert export_path.is_file()

        rejected = branch_client.post(
            f"/api/sessions/{session_id}/export", json={"path": "/tmp/outside.html"}, headers=branch_headers
        )
        assert rejected.status_code == 400, rejected.text
        assert "项目目录内" in rejected.json()["error"]["message"]

        stats = branch_client.get(f"/api/sessions/{session_id}/stats", headers=branch_headers)
        assert stats.status_code == 200, stats.text
        assert stats.json()["stats"]["messageCount"] >= 2


def test_rest_operations_require_active_session(
    branch_client: TestClient, branch_headers: dict[str, str], branch_project: str
) -> None:
    response = branch_client.post("/api/sessions/not-active/rename", json={"name": "x"}, headers=branch_headers)
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "SESSION_FILE_LOCKED"
    assert "切换到该会话" in response.json()["error"]["message"]


# --------------------------------------------------------------------------
# 3. fork / get_fork_messages（WS）
# --------------------------------------------------------------------------
def test_fork_messages_then_fork_creates_new_session(
    branch_client: TestClient, branch_engine: Engine, branch_project: str, branch_headers: dict[str, str]
) -> None:
    with branch_client.websocket_connect(_ws_url(branch_engine)) as ws:
        _hello(ws)
        old_session = _state(ws, branch_project)["sessionId"]
        _run_turn(ws, branch_project, "第一轮")

        listed, _ = _call(ws, branch_project, {"type": "get_fork_messages", "id": "fm-1"}, _is_action("get_fork_messages"))
        messages = listed["result"]["messages"]
        assert len(messages) >= 1
        assert messages[0]["text"] == "第一轮"
        entry_id = messages[0]["entryId"]
        assert entry_id

        forked, seen = _call(
            ws,
            branch_project,
            {"type": "fork_session", "id": "fork-1", "entryId": entry_id},
            _is_action("fork_session"),
        )
        assert forked["result"]["cancelled"] is False
        new_session = forked["result"]["sessionId"]
        assert new_session and new_session != old_session
        # 分叉后当前会话已切换，必须广播，否则 GUI 还停在旧会话上
        switched = [frame for frame in seen if frame.get("type") == "session.switched"]
        assert switched and switched[-1]["sessionId"] == new_session
        # 状态帧也要跟上，否则侧栏高亮不动
        assert _state(ws, branch_project, "state-2")["sessionId"] == new_session

    # 新会话可读树，且历史被带过来了
    tree = branch_client.get(f"/api/sessions/{new_session}/tree", headers=branch_headers)
    assert tree.status_code == 200, tree.text
    assert tree.json()["count"] >= 1


def test_fork_rejects_missing_entry(branch_client: TestClient, branch_engine: Engine, branch_project: str) -> None:
    with branch_client.websocket_connect(_ws_url(branch_engine)) as ws:
        _hello(ws)
        frame, _ = _call(
            ws,
            branch_project,
            {"type": "fork_session", "id": "fork-bad", "entryId": "missing"},
            lambda item: item.get("type") in {"error", "result"},
        )
    assert frame["type"] == "error"
    # pi 侧的失败不带结构化 code，PiCore 统一收敛成 RPC_PARSE_ERROR；
    # 这里只保证「不能被静默忽略，且错误可读」
    assert frame["error"]["message"]


# --------------------------------------------------------------------------
# 4. clone（WS）
# --------------------------------------------------------------------------
def test_clone_copies_current_session(branch_client: TestClient, branch_engine: Engine, branch_project: str) -> None:
    with branch_client.websocket_connect(_ws_url(branch_engine)) as ws:
        _hello(ws)
        old_session = _state(ws, branch_project)["sessionId"]
        _run_turn(ws, branch_project, "被克隆的一轮")

        cloned, seen = _call(ws, branch_project, {"type": "clone_session", "id": "clone-1"}, _is_action("clone_session"))
        assert cloned["result"]["cancelled"] is False
        new_session = cloned["result"]["sessionId"]
        assert new_session and new_session != old_session
        assert any(frame.get("type") == "session.switched" for frame in seen)
        assert _state(ws, branch_project, "state-2")["sessionId"] == new_session


# --------------------------------------------------------------------------
# 5. share（WS）：默认只导出到本机；gh 只在显式 upload 时用替身，不联网
# --------------------------------------------------------------------------
def test_share_session_defaults_to_local_export(
    branch_client: TestClient,
    branch_engine: Engine,
    branch_project: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """不传 upload 时不得上传：分享＝把导出文件交给用户自己发。"""

    def boom(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise AssertionError("默认分享不应调用 create_gist")

    monkeypatch.setattr("picore.rpc.supervisor.create_gist", boom)

    with branch_client.websocket_connect(_ws_url(branch_engine)) as ws:
        _hello(ws)
        _run_turn(ws, branch_project, "要导出的那一轮")
        shared, _ = _call(
            ws,
            branch_project,
            {"type": "share_session", "id": "share-local", "description": "本地"},
            _is_action("share_session"),
        )

    result = shared["result"]
    assert result["uploaded"] is False
    assert result.get("url") is None
    assert Path(result["path"]).is_file(), "默认分享必须先把 HTML 导出到本机"


def test_share_session_uses_gh(
    branch_client: TestClient,
    branch_engine: Engine,
    branch_project: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str | None]] = []

    def fake_create_gist(html_path: str, *, description: str | None = None, **_: Any) -> dict[str, Any]:
        calls.append((html_path, description))
        assert Path(html_path).is_file(), "分享前必须先导出 HTML"
        return {"url": "https://gist.github.com/fake/abc123", "id": "abc123", "path": html_path}

    monkeypatch.setattr("picore.rpc.supervisor.create_gist", fake_create_gist)

    with branch_client.websocket_connect(_ws_url(branch_engine)) as ws:
        _hello(ws)
        _run_turn(ws, branch_project, "要分享的一轮")
        shared, _ = _call(
            ws,
            branch_project,
            {"type": "share_session", "id": "share-1", "description": "演示", "upload": True},
            _is_action("share_session"),
        )

    result = shared["result"]
    assert result["url"] == "https://gist.github.com/fake/abc123"
    assert result["gistId"] == "abc123"
    assert result["uploaded"] is True
    assert calls and calls[0][1] == "演示"


def test_create_gist_without_gh(tmp_path: Path) -> None:
    html = tmp_path / "s.html"
    html.write_text("<html></html>", encoding="utf-8")
    with pytest.raises(Exception) as excinfo:  # PimacError
        create_gist(str(html), which=lambda _name: None)
    assert "gh" in str(excinfo.value)


def test_create_gist_parses_url(tmp_path: Path) -> None:
    html = tmp_path / "s.html"
    html.write_text("<html></html>", encoding="utf-8")

    class Result:
        returncode = 0
        stdout = "- Creating gist s.html\nhttps://gist.github.com/a2012s/deadbeef\n"
        stderr = ""

    gist = create_gist(
        str(html),
        description="demo",
        which=lambda _name: "/opt/homebrew/bin/gh",
        runner=lambda *a, **k: Result(),
    )
    assert gist["url"] == "https://gist.github.com/a2012s/deadbeef"
    assert gist["id"] == "deadbeef"
    assert urlparse(gist["url"]).scheme == "https"
    assert unquote(gist["path"]) == str(html)


# --------------------------------------------------------------------------
# 5.1 REST 入口：fork / clone / share / delete（macOS 客户端走 REST 而非 WS）
# --------------------------------------------------------------------------
def test_rest_fork_clone_share_delete(
    branch_client: TestClient,
    branch_engine: Engine,
    branch_headers: dict[str, str],
    branch_project: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GUI 侧栏菜单全部走 REST，这里锁住路径与返回字段，避免客户端解码踩空。

    注意链路顺序：fork / clone 都会把 PiCore 的活动会话切到新会话，
    所以每次调用都必须用「当前活动会话 id」拼 URL，否则会吃到 SESSION_FILE_LOCKED。
    """
    import picore.rpc.supervisor as supervisor_module

    def fake_create_gist(html_path: str, description: str = "", **_kwargs: Any) -> dict[str, Any]:
        return {"url": "https://gist.github.com/a2012s/cafebabe", "id": "cafebabe", "path": html_path}

    monkeypatch.setattr(supervisor_module, "create_gist", fake_create_gist)

    with branch_client.websocket_connect(_ws_url(branch_engine)) as ws:
        _hello(ws)
        session_id = _state(ws, branch_project)["sessionId"]
        _run_turn(ws, branch_project, "第一轮")

        tree = branch_client.get(f"/api/sessions/{session_id}/tree", headers=branch_headers).json()
        entry_id = next(node["entryId"] for node in tree["nodes"] if node["role"] == "user")

        forked = branch_client.post(
            f"/api/sessions/{session_id}/fork", json={"entryId": entry_id}, headers=branch_headers
        )
        assert forked.status_code == 200, forked.text
        fork_body = forked.json()
        assert fork_body["cancelled"] is False
        fork_id = fork_body["sessionId"]
        assert fork_id and fork_id != session_id

        cloned = branch_client.post(f"/api/sessions/{fork_id}/clone", headers=branch_headers)
        assert cloned.status_code == 200, cloned.text
        clone_id = cloned.json()["sessionId"]
        assert clone_id and clone_id not in {session_id, fork_id}

        shared = branch_client.post(
            f"/api/sessions/{clone_id}/share",
            json={"description": "右键菜单", "upload": True},
            headers=branch_headers,
        )
        assert shared.status_code == 200, shared.text
        share_body = shared.json()
        assert share_body["url"] == "https://gist.github.com/a2012s/cafebabe"
        assert share_body["sessionId"] == clone_id
        assert share_body["uploaded"] is True

        # REST 默认也不上传：只导出到本机。
        local = branch_client.post(f"/api/sessions/{clone_id}/share", json={}, headers=branch_headers)
        assert local.status_code == 200, local.text
        local_body = local.json()
        assert local_body["uploaded"] is False
        assert local_body.get("url") is None
        assert Path(local_body["path"]).is_file()

        # 删除不是当前活动的会话（当前活动是 clone），应成功移入回收站。
        listed = branch_client.get("/api/sessions", headers=branch_headers).json()
        victims = [item["sessionId"] for item in listed["items"] if item["sessionId"] != clone_id]
        assert victims, listed
        deleted = branch_client.post(f"/api/sessions/{victims[0]}/delete", headers=branch_headers)
        assert deleted.status_code == 200, deleted.text
        gone = branch_client.get(f"/api/sessions/{victims[0]}", headers=branch_headers)
        assert gone.status_code == 404, gone.text


def test_rest_delete_rejects_active_session(
    branch_client: TestClient, branch_engine: Engine, branch_headers: dict[str, str], branch_project: str
) -> None:
    """菜单里对当前会话的删除项是置灰的，这个断言保证置灰确有必要。"""
    with branch_client.websocket_connect(_ws_url(branch_engine)) as ws:
        _hello(ws)
        session_id = _state(ws, branch_project)["sessionId"]
        _run_turn(ws, branch_project, "占位")

        response = branch_client.post(f"/api/sessions/{session_id}/delete", headers=branch_headers)
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "SESSION_FILE_LOCKED"


# --------------------------------------------------------------------------
# 6. protocol schema 覆盖（新命令必须在 oneOf 里）
# --------------------------------------------------------------------------
def test_new_commands_present_in_schema() -> None:
    schema_path = Path(__file__).resolve().parents[2] / "protocol" / "bridge.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    refs = {item.get("$ref", "").rsplit("/", 1)[-1] for item in schema["oneOf"] if isinstance(item, dict)}
    for name in ("forkSession", "cloneSession", "getForkMessages", "shareSession", "getSessionTree"):
        assert name in refs, f"{name} 未进入协议 oneOf"
        assert name in schema["$defs"]
    control = set(schema["x-message-families"]["control"])
    for msg_type in ("fork_session", "clone_session", "get_fork_messages", "share_session", "get_session_tree"):
        assert msg_type in control


def test_switch_session_sends_session_path_and_returns_session_id(
    branch_client: TestClient, branch_engine: Engine, branch_headers: dict[str, str], branch_project: str
) -> None:
    """真实 pi 的 switch_session 只认 sessionPath：PiCore 必须解析成文件路径再发。"""
    with branch_client.websocket_connect(_ws_url(branch_engine)) as ws:
        hello = _hello(ws)
        assert hello["type"] == "hello.ack"
        old_session = str(_state(ws, branch_project)["sessionId"])
        _run_turn(ws, branch_project, "create a persisted session")

        ws.send_text(json.dumps({"type": "new_session", "id": "new-1", "projectId": branch_project}))
        created, _ = _drain(ws, _is_action("new_session"))
        assert created["sessionId"] and created["sessionId"] != old_session
        assert _state(ws, branch_project)["sessionId"] == created["sessionId"]

        ws.send_text(
            json.dumps(
                {"type": "switch_session", "id": "switch-1", "projectId": branch_project, "sessionId": old_session}
            )
        )
        switched, _ = _drain(ws, _is_action("switch_session"))
        assert switched["sessionId"] == old_session
        assert switched["result"]["sessionId"] == old_session
        assert _state(ws, branch_project)["sessionId"] == old_session


def test_switch_session_rejects_unknown_session_file(
    branch_client: TestClient, branch_engine: Engine, branch_project: str
) -> None:
    """不存在的会话在调用 pi 之前就报 SESSION_NOT_FOUND（404）。"""
    with branch_client.websocket_connect(_ws_url(branch_engine)) as ws:
        assert _hello(ws)["type"] == "hello.ack"
        ws.send_text(
            json.dumps(
                {
                    "type": "switch_session",
                    "id": "switch-missing",
                    "projectId": branch_project,
                    "sessionId": "missing-session-id",
                }
            )
        )
        frame, _ = _drain(ws, lambda item: item.get("type") == "error")
        assert frame["error"]["code"] == "SESSION_NOT_FOUND"
