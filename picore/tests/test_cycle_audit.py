"""cycle_model / cycle_thinking_level 的审计 detail 回退。

真实 pi 1.12.0 的这两个命令响应 data 为 null（1.10.0 的 cycle_model 给
data.model）；审计记录不能写空字符串，必须回退到随后 get_state 的生效状态。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from picore.audit import AuditLog
from picore.config import Settings
from picore.permissions import PermissionCenter
from picore.rpc.supervisor import ProjectRuntime
from picore.stream import StreamAggregator
from picore.workspace import Project


class _StubRpc:
    def __init__(self, responses: dict[str, dict[str, Any]]) -> None:
        self._responses = responses
        self.requests: list[str] = []

    def request(self, payload: dict[str, Any]) -> dict[str, Any]:
        command = str(payload.get("type") or "")
        self.requests.append(command)
        return dict(self._responses[command])


def _runtime(tmp_path: Path, responses: dict[str, dict[str, Any]]) -> tuple[ProjectRuntime, AuditLog, list[dict[str, Any]]]:
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    audit = AuditLog(None)
    events: list[dict[str, Any]] = []
    runtime = ProjectRuntime(
        Project(project_id="p1", name="demo", path=project_dir),
        settings=Settings(base_dir=tmp_path),
        audit=audit,
        stream=StreamAggregator(interval_ms=10),
        permissions=PermissionCenter(),
        publish=events.append,
    )
    runtime._rpc = _StubRpc(responses)  # type: ignore[assignment]
    runtime.ensure_started = lambda: None  # type: ignore[method-assign]
    return runtime, audit, events


def _state_response(thinking_level: str = "high") -> dict[str, Any]:
    return {
        "type": "response",
        "command": "get_state",
        "success": True,
        "data": {
            "sessionId": "s1",
            "model": {"id": "real-model", "provider": "real-provider"},
            "thinkingLevel": thinking_level,
        },
    }


def test_cycle_model_audit_falls_back_to_state_when_response_data_is_null(tmp_path: Path) -> None:
    runtime, audit, events = _runtime(
        tmp_path,
        {
            "cycle_model": {"type": "response", "command": "cycle_model", "success": True, "data": None},
            "get_state": _state_response(),
        },
    )

    runtime.cycle_model()

    entry = audit.tail()[-1]
    assert entry["action"] == "pi.cycle_model"
    assert entry["detail"] == {
        "cycle": "model",
        "modelId": "real-model",
        "provider": "real-provider",
    }
    assert events[-1]["type"] == "session.state"
    assert events[-1]["modelId"] == "real-model"


def test_cycle_thinking_audit_falls_back_to_state_when_response_data_is_null(tmp_path: Path) -> None:
    runtime, audit, events = _runtime(
        tmp_path,
        {
            "cycle_thinking_level": {
                "type": "response",
                "command": "cycle_thinking_level",
                "success": True,
                "data": None,
            },
            "get_state": _state_response("high"),
        },
    )

    runtime.cycle_thinking_level()

    entry = audit.tail()[-1]
    assert entry["action"] == "pi.cycle_thinking"
    assert entry["detail"] == {"level": "high"}
    assert events[-1]["type"] == "session.state"
    assert events[-1]["thinkingLevel"] == "high"
