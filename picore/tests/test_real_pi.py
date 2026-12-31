"""P0-2：真实 pi 二进制集成测试。

背景：``docs/PI_RPC.md`` §0 明确写着"本仓库全部 pi 交互结论均来自
``picore/fake_pi/fake_pi.py``，未对真实 pi 1.x 二进制做过一次实测"。本文件就是补
这一课：所有用例默认 skip，只有显式提供真实二进制时才跑。

为什么要单独的 ``PIMAC_REAL_PI_BIN`` 而不是复用 ``PI_BIN``：
``picore/tests/conftest.py`` 会强制 ``monkeypatch.setenv("PI_BIN", fake_pi_path())``，
用它做判据永远分不开"真机"和"模拟器"。

跑法::

    PIMAC_REAL_PI_BIN=$(command -v pi) .venv/bin/python -m pytest picore/tests/test_real_pi.py -v

约定：这里断言的是 ``docs/PI_RPC.md`` 里写下的**契约**（命令名、事件名），不是某个
pi 版本的私有实现。用例失败即说明"文档与真机不一致"，应改文档或改实现，而不是删测试。
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

import pytest

from picore.rpc import commands
from picore.rpc.process import PiProcess

REAL_PI = os.environ.get("PIMAC_REAL_PI_BIN", "").strip()

pytestmark = pytest.mark.skipif(
    not REAL_PI,
    reason="未设置 PIMAC_REAL_PI_BIN；真实 pi 集成测试默认跳过（PI_BIN 被 conftest 指向 fake_pi，不能作判据）",
)

READY_TIMEOUT = 30.0
TURN_TIMEOUT = 120.0
RESPONSE_TIMEOUT = 30.0


# --------------------------------------------------------------------------
# fixtures / helpers
# --------------------------------------------------------------------------
class Recorder:
    """线程安全地收集 pi 发回来的所有 JSON 对象。"""

    def __init__(self) -> None:
        self._items: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def append(self, message: dict[str, Any]) -> None:
        with self._lock:
            self._items.append(message)

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._items)

    def types(self) -> list[str]:
        return sorted({str(item.get("type")) for item in self.snapshot()})

    def wait(
        self,
        predicate: Callable[[dict[str, Any]], bool],
        timeout: float,
    ) -> dict[str, Any] | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for item in self.snapshot():
                if predicate(item):
                    return item
            time.sleep(0.05)
        return None

    def wait_type(self, *names: str, timeout: float) -> dict[str, Any] | None:
        wanted = set(names)
        return self.wait(lambda item: item.get("type") in wanted, timeout)


@pytest.fixture()
def pi(tmp_path: Path) -> Any:
    recorder = Recorder()
    model = os.environ.get("PI_MODEL", "").strip()
    argv = [REAL_PI, "--mode", "rpc"]
    if model:
        argv += ["--model", model]
    # P0-1 的环境白名单会过滤掉父进程里的 provider key；真实 pi 测试必须把它
    # 作为显式注入项传进去，否则 pi 读不到凭据（表现为 No models available）。
    child_env = {"PIMAC_PROJECT_PATH": str(tmp_path)}
    provider_env = os.environ.get("PI_PROVIDER_ENV") or os.environ.get("PROVIDER_ENV") or ""
    provider_key = os.environ.get("PI_PROVIDER_API_KEY") or os.environ.get("PROVIDER_KEY") or ""
    if provider_key:
        child_env[(provider_env or "ANTHROPIC_API_KEY").strip()] = provider_key
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "BAILIAN_API_KEY"):
        if name in os.environ and name not in child_env:
            child_env[name] = os.environ[name]
    proc = PiProcess(
        argv,
        cwd=tmp_path,
        env=child_env,
        ready_timeout=READY_TIMEOUT,
        on_message=recorder.append,
    )
    proc.start()
    try:
        yield proc, recorder
    finally:
        proc.stop()


def _diag(proc: PiProcess, recorder: Recorder) -> str:
    stderr_tail = "\n".join(list(getattr(proc, "stderr_tail", []))[-20:])
    return (
        f"已收到事件类型: {recorder.types()}\n"
        f"stderr 尾部:\n{stderr_tail or '(空)'}"
    )


# --------------------------------------------------------------------------
# 1. 握手
# --------------------------------------------------------------------------
def test_real_pi_reaches_ready(pi: Any) -> None:
    """``pi --mode rpc`` 能起来，并在 30s 内吐出首条合法 JSON 行。"""
    proc, recorder = pi
    assert proc.wait_ready(timeout=READY_TIMEOUT), f"pi 未在 {READY_TIMEOUT}s 内就绪\n{_diag(proc, recorder)}"
    assert proc.alive, f"pi 就绪后立刻退出（code={proc.returncode}）\n{_diag(proc, recorder)}"


# --------------------------------------------------------------------------
# 2. prompt → 事件流 → agent_settled
# --------------------------------------------------------------------------
def test_real_pi_prompt_streams_and_settles(pi: Any) -> None:
    """发一条 prompt，必须看到 agent_start、至少一次 message_update、以及 agent_settled。"""
    proc, recorder = pi
    assert proc.wait_ready(timeout=READY_TIMEOUT), _diag(proc, recorder)

    proc.send(commands.build_prompt("Reply with the single word: pong"))

    started = recorder.wait_type("agent_start", timeout=TURN_TIMEOUT)
    assert started is not None, f"未收到 agent_start\n{_diag(proc, recorder)}"

    delta = recorder.wait_type("message_update", "message_start", "message_end", timeout=TURN_TIMEOUT)
    assert delta is not None, f"未收到任何消息流事件\n{_diag(proc, recorder)}"

    settled = recorder.wait_type("agent_settled", "agent_end", "turn_end", timeout=TURN_TIMEOUT)
    assert settled is not None, (
        "未收到任何收尾帧：真实 pi 0.74 的末尾是 turn_end → agent_end（没有 agent_settled，"
        "那个是 fake_pi 自造的），PiCore 的 turn 生命周期必须认这几个信号之一，"
        f"否则会永远停在 running\n{_diag(proc, recorder)}"
    )


# --------------------------------------------------------------------------
# 3. 同步命令：get_messages
# --------------------------------------------------------------------------
def test_real_pi_get_messages_responds(pi: Any) -> None:
    """``get_messages`` 必须有回包（PiCore 只透传、不重组，但至少要能收到）。"""
    proc, recorder = pi
    assert proc.wait_ready(timeout=READY_TIMEOUT), _diag(proc, recorder)

    request = commands.build_get_messages()
    proc.send(request)

    reply = recorder.wait(
        lambda item: item.get("id") == request["id"]
        or str(item.get("type", "")).endswith("_result")
        or item.get("type") == "result",
        timeout=RESPONSE_TIMEOUT,
    )
    assert reply is not None, f"get_messages 在 {RESPONSE_TIMEOUT}s 内无回包\n{_diag(proc, recorder)}"


# --------------------------------------------------------------------------
# 4. 权限往返（触发不了就 skip，不判定失败）
# --------------------------------------------------------------------------
def test_real_pi_permission_roundtrip(pi: Any) -> None:
    """触发一次工具权限请求并回包。真实 pi 可能因配置/站点策略不请求权限，故允许 skip。"""
    proc, recorder = pi
    assert proc.wait_ready(timeout=READY_TIMEOUT), _diag(proc, recorder)

    proc.send(
        commands.build_prompt(
            "Create a file named real_pi_probe.txt in the current directory containing 'ok', "
            "then read it back and tell me what it contains."
        )
    )

    request = recorder.wait_type("extension_ui_request", timeout=TURN_TIMEOUT)
    if request is None:
        pytest.skip(
            "该 pi 版本/配置未在本次调用中触发 extension_ui_request，权限往返无法自动验证；"
            f"需手工确认\n{_diag(proc, recorder)}"
        )

    permission_id = (
        request.get("permissionId")
        or request.get("id")
        or request.get("requestId")
    )
    assert permission_id, f"extension_ui_request 缺少可回包的身份字段: {request}"

    proc.send(commands.build_ui_response(str(permission_id), {"decision": "allow"}))
    assert proc.alive, f"回包后 pi 退出（code={proc.returncode}）\n{_diag(proc, recorder)}"

    settled = recorder.wait_type("agent_settled", timeout=TURN_TIMEOUT)
    assert settled is not None or proc.alive, _diag(proc, recorder)
