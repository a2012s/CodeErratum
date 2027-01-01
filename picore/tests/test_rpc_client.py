"""RpcClient 回包判定：真实 pi 的拒绝是 type=response + success=false。"""

from __future__ import annotations

from typing import Any

import pytest

from picore.errors import ErrorCode, PimacError
from picore.rpc.commands import RpcClient, is_response


def test_response_success_false_raises_with_real_pi_string_error() -> None:
    client: RpcClient

    def send(payload: dict[str, Any]) -> None:
        client.handle(
            {
                "id": payload["id"],
                "type": "response",
                "command": payload["type"],
                "success": False,
                "error": "Cannot read properties of undefined (reading 'startsWith')",
            }
        )

    client = RpcClient(send, timeout=1.0)
    with pytest.raises(PimacError) as excinfo:
        client.request({"type": "switch_session", "sessionPath": "/missing.jsonl"})
    assert excinfo.value.code == ErrorCode.RPC_PARSE_ERROR
    assert "startsWith" in str(excinfo.value)
    assert excinfo.value.details == {"raw": "Cannot read properties of undefined (reading 'startsWith')"}


def test_response_success_true_returns_payload() -> None:
    client: RpcClient

    def send(payload: dict[str, Any]) -> None:
        reply = {"id": payload["id"], "type": "response", "command": payload["type"], "success": True, "data": {}}
        assert is_response(reply)
        client.handle(reply)

    client = RpcClient(send, timeout=1.0)
    response = client.request({"type": "get_state"})
    assert response["success"] is True
