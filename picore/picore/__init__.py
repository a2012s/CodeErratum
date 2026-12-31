"""PiCore：PiMac 本地桥接守护进程。

模块地图（IMPLEMENTATION_PLAN 第 1 节）：

- ``config``   运行期配置 / ``state.json`` 原子写 / 单实例锁
- ``security`` 认证、本机判定、Origin 校验、路径 realpath 校验、日志脱敏
- ``devices`` / ``pairing`` 设备注册与三段式配对（评审修正 B1）
- ``rpc``      pi 子进程、JSONL RPC 命令与事件归一化、supervisor
- ``stream``   流式合批与 seq 补发
- ``sessions`` 会话 ``.jsonl`` 扫描 / ``_trash``
- ``workspace`` 文件浏览、git changes/diff/worktree
- ``permissions`` 权限请求 ↔ 卡片配对与超时
- ``translate``  命令翻译查表（FR-403）
- ``api``      HTTP / WebSocket 接口
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.4.4"
