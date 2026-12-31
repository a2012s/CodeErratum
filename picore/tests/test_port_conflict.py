"""端口被占时的启动行为：必须一眼看懂，而不是「启动中 + 英文 errno 48」。

真实场景：用户双击两次图标、或旧的 PiCore 没退干净就再起一个。此时
uvicorn 的 startup 只吐一行 ``[Errno 48] error while attempting to bind``，
而 ``__main__`` 在它之前已经打过「PiCore ... 启动中：http://...」，用户看到的顺序是
「启动中 → 英文报错 → 进程没了」，既不知道是被占用，也不知道该干什么。

单实例锁兜不住这些情况：它锁的是 ``base_dir``，换一个 base_dir、加 ``--no-lock``、
或锁文件残留都到不了锁那一步，最后只剩端口冲突这一层。
"""

from __future__ import annotations

import logging
import socket
from pathlib import Path

import pytest

from picore.__main__ import main, port_available


@pytest.fixture()
def occupied_port() -> int:
    """占住一个端口并返回端口号；夹具结束时释放。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    port = int(sock.getsockname()[1])
    try:
        yield port
    finally:
        sock.close()


def test_port_available_true_for_free_port(env: dict[str, Path]) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    # 关掉之后应判为可用（TIME_WAIT 不该误报，靠 SO_REUSEADDR）
    assert port_available("127.0.0.1", port) is True


def test_port_available_false_when_listening(occupied_port: int) -> None:
    assert port_available("127.0.0.1", occupied_port) is False


def test_main_refuses_start_when_port_taken(
    env: dict[str, Path],
    dirs: dict[str, Path],
    occupied_port: int,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """启动必须返回 3，并在日志里用中文说清「端口被占 + 怎么办」。

    断言走 caplog 而不是读 picore.log：``configure_logging`` 用 ``basicConfig`` 挂
    FileHandler，而 pytest 已经给 root logger 装了 handler，basicConfig 此时是 no-op，
    文件里什么都不会有。抓日志用 caplog 才是稳定口径。
    """
    monkeypatch.setenv("PIMAC_PORT", str(occupied_port))
    with caplog.at_level(logging.INFO, logger="picore"):
        code = main(["--no-lock"])
    assert code == 3, "端口冲突的退出码要与 uvicorn 的 STARTUP_FAILURE 一致，不能是 0/1"

    log_text = caplog.text
    assert f"{occupied_port}" in log_text
    assert "端口" in log_text and "已被占用" in log_text
    # 解决路径必须写进日志：只说"被占"用户还得自己想下一步
    assert "--port" in log_text
    # 关键回归：不能再出现「启动中」——那会让人以为已经起来了
    assert "启动中" not in log_text


def test_main_reports_instance_lock_without_touching_port(
    env: dict[str, Path], dirs: dict[str, Path], caplog: pytest.LogCaptureFixture
) -> None:
    """有实例锁时走锁的分支（退出码 2），不应误报成端口问题。"""
    from picore.config import InstanceLock

    lock = InstanceLock(dirs["base"] / "picore.lock")
    assert lock.acquire() is True
    try:
        with caplog.at_level(logging.INFO, logger="picore"):
            code = main([])
        assert code == 2
        log_text = caplog.text
        assert "已有 PiCore 实例在运行" in log_text
        assert "端口" not in log_text
    finally:
        lock.release()