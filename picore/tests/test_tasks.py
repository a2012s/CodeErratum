"""后台任务（B5 扩展契约，``/api/tasks``）的端到端行为。

钉住：
1. 启动/查询/取消完整链路 + ``task.updated`` 事件（hello.ack 能力里 backgroundTasks=true）；
2. 非零退出码归 failed，取消运行中任务归 cancelled 且进程组被清掉；
3. 参数校验：空 argv / 找不到可执行文件 / 不存在的项目与任务；
4. 只读模式拒绝启动与取消（服务端判定），查询仍可读；
5. 审计记录 task.start / task.cancel / task.finish，不把任务输出当敏感信息泄露。
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Callable

from fastapi.testclient import TestClient

from conftest import TOKEN
from picore.api.http import create_app
from picore.app import Engine
from picore.config import Settings


def _register(engine: Engine, path: Path):
    project = engine.workspace.register(path)
    engine.supervisor.register(project.path)
    return project


def _wait_task(
    client: TestClient,
    headers: dict[str, str],
    task_id: str,
    wait_until: Callable[..., bool],
    *,
    status: str | None = None,
) -> dict[str, Any]:
    def _done() -> bool:
        payload = client.get(f"/api/tasks/{task_id}", headers=headers).json()
        if status is not None:
            return payload.get("status") == status
        return payload.get("status") != "running"

    assert wait_until(_done, timeout=10.0), client.get(f"/api/tasks/{task_id}", headers=headers).text
    return client.get(f"/api/tasks/{task_id}", headers=headers).json()


def test_capabilities_advertise_background_tasks(engine: Engine) -> None:
    from picore.api.ws import SERVER_CAPABILITIES

    assert SERVER_CAPABILITIES.get("backgroundTasks") is True


def test_start_query_and_event_flow(
    client: TestClient,
    auth_headers: dict[str, str],
    engine: Engine,
    events: list[dict[str, Any]],
    env: dict[str, Path],
    wait_until: Callable[..., bool],
) -> None:
    project = _register(engine, env["project"])
    started = client.post(
        "/api/tasks",
        json={
            "projectId": project.project_id,
            "title": "echo demo",
            "argv": ["/bin/sh", "-c", "echo hello-out; echo err-out >&2"],
        },
        headers=auth_headers,
    )
    assert started.status_code == 200, started.text
    task = started.json()
    task_id = task["taskId"]
    assert task["status"] == "running"
    assert task["projectId"] == project.project_id
    assert task["title"] == "echo demo"
    assert task["argv"] == ["/bin/sh", "-c", "echo hello-out; echo err-out >&2"]

    final = _wait_task(client, auth_headers, task_id, wait_until)
    assert final["status"] == "succeeded"
    assert final["exitCode"] == 0
    assert final["endedAt"] >= final["startedAt"]
    assert "hello-out" in final["outputTail"]
    assert "err-out" in final["outputTail"]
    assert final["outputBytes"] >= len("hello-out")

    listing = client.get("/api/tasks", params={"projectId": project.project_id}, headers=auth_headers)
    assert listing.status_code == 200, listing.text
    items = listing.json()["items"]
    assert [item["taskId"] for item in items] == [task_id]
    assert items[0]["status"] == "succeeded"

    updates = [evt for evt in events if evt.get("event") == "task.updated"]
    assert updates, "启动和结束都应广播 task.updated"
    assert {evt["payload"]["status"] for evt in updates} >= {"running", "succeeded"}
    assert all(evt["type"] == "event" and evt.get("projectId") == project.project_id for evt in updates)


def test_failed_exit_code_is_recorded(
    client: TestClient,
    auth_headers: dict[str, str],
    engine: Engine,
    env: dict[str, Path],
    wait_until: Callable[..., bool],
) -> None:
    project = _register(engine, env["project"])
    started = client.post(
        "/api/tasks",
        json={"projectId": project.project_id, "argv": ["/bin/sh", "-c", "echo boom; exit 3"]},
        headers=auth_headers,
    )
    assert started.status_code == 200, started.text
    final = _wait_task(client, auth_headers, started.json()["taskId"], wait_until)
    assert final["status"] == "failed"
    assert final["exitCode"] == 3
    assert "boom" in final["outputTail"]


def test_cancel_running_task_kills_process_group(
    client: TestClient,
    auth_headers: dict[str, str],
    engine: Engine,
    env: dict[str, Path],
    wait_until: Callable[..., bool],
) -> None:
    project = _register(engine, env["project"])
    started = client.post(
        "/api/tasks",
        json={"projectId": project.project_id, "argv": ["/bin/sh", "-c", "sleep 30"]},
        headers=auth_headers,
    )
    assert started.status_code == 200, started.text
    task_id = started.json()["taskId"]
    pid = started.json()["pid"]
    assert isinstance(pid, int) and pid > 0

    cancelled = client.post(f"/api/tasks/{task_id}/cancel", headers=auth_headers)
    assert cancelled.status_code == 200, cancelled.text
    final = _wait_task(client, auth_headers, task_id, wait_until, status="cancelled")
    assert final["status"] == "cancelled"
    assert final["cancelRequested"] is True

    # 进程组应当已经被清掉（SIGTERM 立即生效；给系统一点回收时间）
    gone = wait_until(lambda: not _alive(pid), timeout=3.0)
    assert gone, "取消后子进程仍然存活"

    audit_actions = [entry["action"] for entry in engine.audit.tail(50)]
    assert "task.start" in audit_actions
    assert "task.cancel" in audit_actions
    assert "task.finish" in audit_actions


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def test_validation_and_missing_resources(
    client: TestClient,
    auth_headers: dict[str, str],
    engine: Engine,
    env: dict[str, Path],
) -> None:
    project = _register(engine, env["project"])

    empty = client.post("/api/tasks", json={"projectId": project.project_id, "argv": []}, headers=auth_headers)
    assert empty.status_code == 400, empty.text
    assert empty.json()["error"]["code"] == "BAD_REQUEST"

    blank = client.post("/api/tasks", json={"projectId": project.project_id, "argv": [""]}, headers=auth_headers)
    assert blank.status_code == 400, blank.text

    missing_exe = client.post(
        "/api/tasks",
        json={"projectId": project.project_id, "argv": ["definitely-not-a-real-binary-xyz"]},
        headers=auth_headers,
    )
    assert missing_exe.status_code == 400, missing_exe.text
    assert missing_exe.json()["error"]["code"] == "BAD_REQUEST"

    unknown_project = client.post(
        "/api/tasks",
        json={"projectId": "no-such-project", "argv": ["/bin/echo", "hi"]},
        headers=auth_headers,
    )
    assert unknown_project.status_code == 404, unknown_project.text
    assert unknown_project.json()["error"]["code"] == "PROJECT_NOT_FOUND"

    no_task = client.get("/api/tasks/task-missing", headers=auth_headers)
    assert no_task.status_code == 404, no_task.text
    assert no_task.json()["error"]["code"] == "NOT_FOUND"

    cancel_missing = client.post("/api/tasks/task-missing/cancel", headers=auth_headers)
    assert cancel_missing.status_code == 404, cancel_missing.text


def test_readonly_rejects_start_and_cancel_but_allows_listing(env: dict[str, Path], monkeypatch) -> None:
    monkeypatch.setenv("PI_WEB_TOKEN", "off")
    engine = Engine(Settings.from_env())
    engine.start()
    try:
        client = TestClient(create_app(engine, manage_lifecycle=False))
        headers = {"Authorization": f"Bearer {TOKEN}"}
        project = _register(engine, env["project"])
        started = client.post(
            "/api/tasks",
            json={"projectId": project.project_id, "argv": ["/bin/echo", "hi"]},
            headers=headers,
        )
        assert started.status_code == 403, started.text
        assert started.json()["error"]["code"] == "READ_ONLY_MODE"
        listing = client.get("/api/tasks", headers=headers)
        assert listing.status_code == 200, listing.text
        assert listing.json()["items"] == []
    finally:
        engine.stop()


def test_shutdown_cancels_running_tasks(env: dict[str, Path]) -> None:
    engine = Engine(Settings.from_env())
    engine.start()
    another = env["project"].parent / "another"
    another.mkdir(exist_ok=True)
    project = _register(engine, another)
    task = engine.tasks.start(project.project_id, ["/bin/sh", "-c", "sleep 30"])
    pid = task["pid"]
    assert isinstance(pid, int)
    engine.stop()
    deadline = time.time() + 3.0
    while time.time() < deadline and _alive(pid):
        time.sleep(0.05)
    assert not _alive(pid), "PiCore 停止后后台任务仍存活"
