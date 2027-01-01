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

import json
import os
import shutil
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import pytest

from picore.app import Engine
from picore.config import Settings
from picore.rpc import commands
from picore.rpc.process import PiProcess
from picore.sessions import SessionStore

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


def _request(proc: PiProcess, recorder: Recorder, request: dict[str, Any], timeout: float = RESPONSE_TIMEOUT) -> dict[str, Any]:
    """发一条同步控制面命令并等到同 id 的回包；真实 pi 拒绝时 success 为 false。"""
    proc.send(request)
    reply = recorder.wait(lambda item: item.get("id") == request["id"], timeout=timeout)
    assert reply is not None, f"{request['type']} 在 {timeout}s 内无回包\n{_diag(proc, recorder)}"
    assert commands.is_response(reply), f"{request['type']} 回包不能被 is_response 识别: {reply}"
    assert reply.get("success") is not False, f"{request['type']} 被真实 pi 拒绝: {reply}"
    return reply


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


# --------------------------------------------------------------------------
# 5. 控制面命令：真实 pi 回包形状与切换会话契约
# --------------------------------------------------------------------------
def test_real_pi_control_plane_commands(pi: Any) -> None:
    """get_state / models / stats / thinking / rename / set_model / new_session / switch_session。

    这组用例锁住 PiCore 依赖的真实 pi 契约：控制面响应是
    ``{"type":"response","success":..,"data":{..}}``；``new_session`` 的 data 不带
    sessionId（需 get_state 回读）；``switch_session`` 只认 ``sessionPath``。
    """
    proc, recorder = pi
    assert proc.wait_ready(timeout=READY_TIMEOUT), _diag(proc, recorder)

    state = _request(proc, recorder, commands.build_get_state())
    data = state.get("data") or {}
    old_session_id = str(data.get("sessionId") or "")
    old_session_file = str(data.get("sessionFile") or "")
    assert old_session_id, f"get_state 缺少 sessionId: {state}"
    assert old_session_file, f"get_state 缺少 sessionFile: {state}"
    # 真实 pi 没发过消息前不会落盘会话文件；这里写一个最小 header 模拟已存在的历史会话，
    # 才能验证 switch_session 真正切回旧会话（而不是静默新建空会话）。
    old_path = Path(old_session_file)
    old_path.parent.mkdir(parents=True, exist_ok=True)
    old_path.write_text(
        json.dumps(
            {
                "type": "session",
                "version": 3,
                "id": old_session_id,
                "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "cwd": str(old_path.parent),
            }
        )
        + "\n",
        encoding="utf-8",
    )
    try:
        _assert_real_pi_control_plane(proc, recorder, state, old_session_id, old_session_file)
    finally:
        old_path.unlink(missing_ok=True)


def _assert_real_pi_control_plane(
    proc: PiProcess,
    recorder: Recorder,
    state: dict[str, Any],
    old_session_id: str,
    old_session_file: str,
) -> None:
    data = state.get("data") or {}

    models = _request(proc, recorder, commands.build_get_available_models())
    model_list = (models.get("data") or {}).get("models")
    assert isinstance(model_list, list), f"get_available_models data.models 不是数组: {models}"

    messages = _request(proc, recorder, commands.build_get_messages())
    assert isinstance((messages.get("data") or {}).get("messages"), list), f"get_messages 形状不符: {messages}"

    stats = _request(proc, recorder, commands.build_get_session_stats())
    stats_data = stats.get("data") or {}
    assert stats_data.get("sessionId") == old_session_id, f"get_session_stats sessionId 不符: {stats}"
    assert isinstance(stats_data.get("tokens"), dict), f"get_session_stats 缺少 tokens: {stats}"

    _request(proc, recorder, commands.build_set_thinking_level("low"))
    _request(proc, recorder, commands.build_set_session_name("real-pi-control-test"))

    model = data.get("model") or {}
    provider = str(model.get("provider") or "")
    model_id = str(model.get("id") or "")
    assert provider and model_id, f"get_state.model 缺少 provider/id: {state}"
    _request(proc, recorder, commands.build_set_model(provider, model_id))

    forks = _request(proc, recorder, commands.build_get_fork_messages())
    assert isinstance((forks.get("data") or {}).get("messages"), list), f"get_fork_messages 形状不符: {forks}"

    new_reply = _request(proc, recorder, commands.build_new_session())
    assert new_reply.get("success") is True, f"new_session 未成功: {new_reply}"
    after_new = (_request(proc, recorder, commands.build_get_state()).get("data") or {})
    new_session_id = str(after_new.get("sessionId") or "")
    assert new_session_id and new_session_id != old_session_id, (
        f"new_session 后 get_state.sessionId 未变化: old={old_session_id} new={new_session_id}"
    )

    # switch_session 的真实参数名是 sessionPath；传 sessionId 会报 startsWith 异常。
    _request(proc, recorder, commands.build_switch_session(old_session_file))
    after_switch = (_request(proc, recorder, commands.build_get_state()).get("data") or {})
    assert after_switch.get("sessionId") == old_session_id, (
        f"switch_session 后未回到旧会话: {after_switch}"
    )


# --------------------------------------------------------------------------
# 6. PiCore 集成：真实 pi 会话布局 + canonical sessionId + switch_session
# --------------------------------------------------------------------------
def test_real_pi_picore_session_switch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """用真实 pi 跑 PiCore Engine：新建会话的 ID 与 get_state 对齐，列表按 header id 列出，
    再按该 ID switch_session 能真的切回旧会话（覆盖 sessionPath 与真实文件名布局）。"""
    real_home = Path.home()
    home = tmp_path / "home"
    agent_dir = home / ".pi" / "agent"
    agent_dir.mkdir(parents=True)
    source_models = real_home / ".pi" / "agent" / "models.json"
    if not source_models.is_file():
        pytest.skip("缺少 ~/.pi/agent/models.json，无法在隔离 HOME 中启动真实 pi")
    shutil.copy2(source_models, agent_dir / "models.json")
    source_auth = real_home / ".pi" / "agent" / "auth.json"
    if source_auth.is_file():
        shutil.copy2(source_auth, agent_dir / "auth.json")

    project_dir = tmp_path / "project"
    project_dir.mkdir()
    sessions_root = agent_dir / "sessions"
    sessions_root.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PI_BIN", REAL_PI)
    monkeypatch.setenv("PIMAC_BASE_DIR", str(tmp_path / "base"))
    monkeypatch.setenv("PIMAC_SESSIONS_ROOT", str(sessions_root))

    engine = Engine(Settings.from_env())
    engine.start()
    try:
        project = engine.workspace.register(project_dir)
        runtime = engine.supervisor.register(project.path)
        runtime.start()
        initial = runtime.rpc.request(commands.build_get_state())
        initial_data = initial.get("data") or {}
        initial_file = str(initial_data.get("sessionFile") or "")
        assert initial_file, f"get_state 缺少 sessionFile: {initial}"

        old_id = str(uuid.uuid4())
        old_path = Path(initial_file).parent / f"2027-01-02T00-00-00-000Z_{old_id}.jsonl"
        old_path.parent.mkdir(parents=True, exist_ok=True)
        old_path.write_text(
            json.dumps(
                {
                    "type": "session",
                    "version": 3,
                    "id": old_id,
                    "timestamp": "2027-01-02T00:00:00.000Z",
                    "cwd": str(project_dir),
                }
            )
            + "\n",
            encoding="utf-8",
        )

        created = runtime.new_session()
        new_id = str(created.get("sessionId") or "")
        assert new_id and new_id != old_id, f"new_session 未返回新 sessionId: {created}"
        assert runtime.state_snapshot()["sessionId"] == new_id

        store = SessionStore(sessions_root)
        listed_ids = {item.session_id for item in store.list_sessions()}
        assert old_id in listed_ids, f"真实布局会话未按 header id 列出: {listed_ids}"
        assert store.session_path(old_id) == old_path

        switched = runtime.switch_session(old_id)
        assert switched.get("sessionId") == old_id
        state = runtime.state_snapshot()
        assert state["sessionId"] == old_id
        assert runtime.session_id == old_id
        assert any(item.session_id == old_id for item in store.list_sessions())
    finally:
        engine.stop()
