"""``python -m picore`` 入口：单实例锁 + uvicorn 启动。

用法::

    python -m picore                        # 127.0.0.1:8787
    python -m picore --host 0.0.0.0 --port 9000
    python -m picore --readonly             # 只读模式（等价 PI_WEB_TOKEN=off）
    PI_BIN=/opt/homebrew/bin/pi python -m picore
"""

from __future__ import annotations

import argparse
import socket
import dataclasses
import logging
import logging.handlers
import os
import sys
from pathlib import Path

from .app import Engine
from .config import DEFAULT_HOST, DEFAULT_PORT, PROTOCOL_VERSION, SERVER_VERSION, Settings
from .security import redact

logger = logging.getLogger("picore")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="picore", description="PiMac 本地桥接守护进程（PiCore）")
    parser.add_argument("--host", default=None, help=f"监听地址，默认 {DEFAULT_HOST}（不要随意暴露到公网）")
    parser.add_argument("--port", type=int, default=None, help=f"监听端口，默认 {DEFAULT_PORT}")
    parser.add_argument("--base-dir", default=None, help="数据目录，默认 ~/Library/Application Support/PiMac")
    parser.add_argument("--pi-bin", default=None, help="pi 可执行文件路径（默认读 PI_BIN 或 PATH 中的 pi）")
    parser.add_argument(
        "--readonly",
        action="store_true",
        help="只读模式：服务端拒绝 prompt/shell/打开项目等执行类请求（PRD §7.5）",
    )
    parser.add_argument("--log-level", default="info", choices=["critical", "error", "warning", "info", "debug"])
    parser.add_argument("--print-token", action="store_true", help="启动后打印本地 token（默认只打印前 6 位）")
    parser.add_argument("--no-lock", action="store_true", help="跳过单实例锁（仅测试/调试用）")
    return parser


def configure_logging(settings: Settings, level: str) -> None:
    settings.logs_dir.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        settings.picore_log_path,
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    handler.setFormatter(formatter)
    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(formatter)
    logging.basicConfig(level=getattr(logging, level.upper(), logging.INFO), handlers=[console, handler])


def port_available(host: str, port: int) -> bool:
    """端口能不能 bind。只是自检，不占位——真正 bind 由 uvicorn 做。

    允许 ``SO_REUSEADDR`` 是为了和 uvicorn 的判定对齐：POSIX 下 asyncio 的
    ``create_server`` 默认就带这个选项，纯处于 TIME_WAIT 的端口不算被占。
    不带这个选项会误报——上一个实例刚退出时，用户会莫名起不来。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = Settings.from_env()
    if args.host:
        settings.host = args.host
    if args.port:
        settings.port = args.port
    if args.base_dir:
        settings.base_dir = Path(args.base_dir).expanduser()
    if args.pi_bin:
        settings.pi_bin = args.pi_bin
    if args.readonly:
        settings.token_mode = "off"

    configure_logging(settings, args.log_level)

    lock = None
    if not args.no_lock:
        from .config import InstanceLock

        lock = InstanceLock(settings.base_dir / "picore.lock")
        if not lock.acquire():
            logger.error("已有 PiCore 实例在运行（%s），本次启动退出。", lock.path)
            return 2

    try:
        engine = Engine(settings)
        from .api.http import create_app

        app = create_app(engine)
        token = engine.settings.token
        shown = token if args.print_token and token else (f"{token[:6]}…" if token else "(只读模式无 token)")
        # 端口预检必须在"启动中"这句之前：uvicorn 的 startup 失败只吐一行
        # ``[Errno 48] address already in use``，而上一行日志已经宣称"启动中"，
        # 用户看到的顺序是「启动中 → 英文 errno → 进程没了」，看不出是被占用。
        # 单实例锁只保护同一个 base_dir，换 base_dir / --no-lock / 锁残留都到不了这里。
        if not port_available(settings.host, settings.port):
            logger.error(
                "端口 %s:%s 已被占用，PiCore 没有启动。"
                "通常是因为已经有一个 PiMac 在跑；先退出它，或用 --port 换一个端口。",
                settings.host,
                settings.port,
            )
            return 3
        logger.info(
            "PiCore %s / protocol %s 启动中：http://%s:%s（token: %s，只读: %s，pi: %s）",
            SERVER_VERSION,
            PROTOCOL_VERSION,
            settings.host,
            settings.port,
            shown,
            settings.readonly,
            engine.pi_bin_display(),
        )
        import uvicorn

        config = uvicorn.Config(
            app,
            host=settings.host,
            port=settings.port,
            log_level=args.log_level,
            access_log=False,
            server_header=False,
            date_header=False,
            proxy_headers=False,  # 绝不信任 X-Forwarded-*（评审修正 B1）
        )
        server = uvicorn.Server(config)
        try:
            server.run()
        except KeyboardInterrupt:
            logger.info("收到 Ctrl-C，正在退出。")
        return 0
    finally:
        if lock is not None:
            lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
