#!/usr/bin/env python3
"""验收探针：把 HUMAN-ACCEPTANCE 里"能自动化的那部分"变成可重复执行的测量。

`docs/HUMAN-ACCEPTANCE.md` 有 27 项动作组，其中一部分只能靠人（另一台机器试
`/pair/claim`、lldb 读内存、真机看 UI）。但另外几项是纯量化测量，人做既慢又不准：

- RC-01 环境兼容性 → 只需把版本快照记下来
- PF-01/02 冷启动耗时与内存 → 可以批量采样取中位数
- CT-04 多项目并发的资源曲线 → 需要同时开 N 个项目，脚本比我可靠

**这里测的是 PiMac 自身的进程管理开销，不是 pi 的推理开销。** 探针用
`picore/fake_pi` 起子进程（真 pi 需要模型凭据，一轮两分钟且计费，那属于
`tests/test_real_pi.py` 的活）。所以本报告里的 RSS 代表"PiMac 加一层包装的代价"，
不代表用户真实跑一轮对话时的内存峰值——真机数字要靠人按 HUMAN-ACCEPTANCE 记。

用法：
    picore/.venv/bin/python scripts/acceptance-probe.py
    picore/.venv/bin/python scripts/acceptance-probe.py --projects 5
    picore/.venv/bin/python scripts/acceptance-probe.py --md > 报告.md

退出码：0 = 测量完成（数字好坏由人判断，探针不做门禁判定）。
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PICORE_ROOT = REPO_ROOT / "picore"
sys.path.insert(0, str(PICORE_ROOT))

FAKE_PI = PICORE_ROOT / "fake_pi" / "fake_pi.py"


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------
def rss_kb(pid: int | None) -> int:
    """读进程 RSS（KB）。macOS / Linux 各一套，读不到返回 0。"""
    if not pid:
        return 0
    try:
        if sys.platform == "darwin":
            out = subprocess.run(
                ["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, timeout=5
            ).stdout.strip()
            return int(out) if out else 0
        out = Path(f"/proc/{pid}/status").read_text()
        for line in out.splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0
    return 0


def mb(kb: int) -> str:
    return f"{kb / 1024:.1f} MB"


def ensure_homebrew_path() -> None:
    """把 Homebrew 前缀前置到 PATH。

    Marvis 内置的 node 与 rollup/pi 这类原生二进制 ABI 对不上（见 check-all.sh 的
    同款注释），而 pi 本身是个 npm 包、靠 shebang 找 node——PATH 里没有真 node 时
    ``pi --version`` 会以 ``env: node: No such file or directory`` 静默失败，
    报告里就会写成"未安装"，把人误导成环境缺东西。
    """
    prefix = "/opt/homebrew/bin"
    if Path(prefix).is_dir():
        current = os.environ.get("PATH", "")
        if prefix not in current.split(os.pathsep):
            os.environ["PATH"] = prefix + os.pathsep + current


def version_of(cmd: list[str]) -> str:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
    except (OSError, subprocess.SubprocessError):
        return "未安装"
    text = (out.stdout or out.stderr or "").strip().splitlines()
    return text[0].strip() if text else "未安装"


# --------------------------------------------------------------------------
# 项目
# --------------------------------------------------------------------------
def make_project(root: Path, index: int) -> Path:
    """造一个带 git 的空项目：PiCore 的检查点 / 工作树能力都要求它是个 git 仓库。"""
    path = root / f"probe-project-{index}"
    path.mkdir(parents=True, exist_ok=True)
    (path / "README.md").write_text(f"# probe {index}\n", encoding="utf-8")
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "probe",
        "GIT_AUTHOR_EMAIL": "probe@example.com",
        "GIT_COMMITTER_NAME": "probe",
        "GIT_COMMITTER_EMAIL": "probe@example.com",
    }
    subprocess.run(["git", "init", "-q"], cwd=path, check=True, capture_output=True, env=env)
    subprocess.run(["git", "add", "-A"], cwd=path, check=True, capture_output=True, env=env)
    subprocess.run(
        ["git", "commit", "-qm", "init"], cwd=path, check=True, capture_output=True, env=env
    )
    return path


def measure_cold_start(project: Path, repeats: int = 3) -> dict[str, object]:
    """冷启动到 ready 的耗时。每次用完即停，下一轮仍是冷启动。"""
    from picore.app import Engine
    from picore.config import Settings

    samples: list[float] = []
    for _ in range(repeats):
        engine = Engine(Settings.from_env())
        engine.start()
        try:
            runtime = engine.supervisor.register(project)
            began = time.perf_counter()
            runtime.start()
            samples.append(round((time.perf_counter() - began) * 1000, 1))
            runtime.stop()
        finally:
            engine.stop()
    return {
        "samples_ms": samples,
        "median_ms": round(statistics.median(samples), 1),
        "min_ms": min(samples),
        "max_ms": max(samples),
    }


def measure_concurrency(projects: list[Path]) -> dict[str, object]:
    """同时起 N 个项目，测进程数与 RSS 峰值——对应 HUMAN-ACCEPTANCE 的 CT-04。"""
    from picore.app import Engine
    from picore.config import Settings

    engine = Engine(Settings.from_env())
    engine.start()
    runtimes = []
    try:
        began = time.perf_counter()
        for project in projects:
            runtime = engine.supervisor.register(project)
            runtime.start()
            runtimes.append(runtime)
        total_ms = round((time.perf_counter() - began) * 1000, 1)

        # 起来之后等一拍再采样，避免读到半初始化状态
        time.sleep(0.5)
        per_process = [rss_kb(r._process.pid if r._process else None) for r in runtimes]  # noqa: SLF001
        alive = sum(1 for r in runtimes if r.started)
        return {
            "count": len(runtimes),
            "alive": alive,
            "start_all_ms": total_ms,
            "per_process_kb": per_process,
            "per_process_mb": [round(kb / 1024, 1) for kb in per_process],
            "total_mb": round(sum(per_process) / 1024, 1),
            "average_mb": round(statistics.mean([kb / 1024 for kb in per_process]), 1)
            if per_process
            else 0.0,
        }
    finally:
        for runtime in runtimes:
            try:
                runtime.stop()
            except Exception:  # noqa: BLE001 - 探针不因收尾失败而丢报告
                pass
        engine.stop()


def measure_port_conflict() -> dict[str, object]:
    """同端口起第二个实例：报错必须一眼看懂「端口被占」，而不是一堆 traceback。

    这是真实用得到的场景——用户双击两次图标、或旧的 picore 没退干净就再起一个。
    """
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        port = sock.getsockname()[1]

        env = {
            **os.environ,
            "PIMAC_PORT": str(port),
            "PIMAC_TOKEN": "probe-token-0123456789",
            "PIMAC_BASE_DIR": tempfile.mkdtemp(prefix="pimac-probe-port-"),
            "PI_BIN": str(FAKE_PI),
        }
        try:
            # --no-lock：单实例锁锁的是 base_dir，会先于端口判定拦下来，
            # 用默认参数测不到端口这条分支
            out = subprocess.run(
                [sys.executable, "-m", "picore", "--no-lock"],
                cwd=str(PICORE_ROOT),
                capture_output=True,
                text=True,
                timeout=45,
                env=env,
            )
            text = ((out.stdout or "") + (out.stderr or "")).strip()
            return {
                "exit_code": out.returncode,
                # 合格线：中文说清"端口被占 + 怎么办"，且不出现"启动中"（那会让人以为起来了）
                "readable": "端口" in text and "已被占用" in text and "--port" in text,
                "no_false_start_line": "启动中" not in text,
                "output_tail": "\n".join(text.splitlines()[-6:]),
            }
        except subprocess.TimeoutExpired:
            return {"exit_code": None, "output_tail": "超时（45s）", "readable": False}


# --------------------------------------------------------------------------
# 报告
# --------------------------------------------------------------------------
def collect(project_count: int) -> dict[str, object]:
    root = Path(tempfile.mkdtemp(prefix="pimac-probe-"))
    os.environ.update(
        {
            "PIMAC_BASE_DIR": str(root / "base"),
            "PIMAC_TOKEN": "probe-token-0123456789",
            "PIMAC_HOST": "127.0.0.1",
            "PIMAC_SESSIONS_ROOT": str(root / "sessions"),
            "PI_BIN": str(FAKE_PI),
            "FAKE_PI_SESSION_DIR": str(root / "fake-sessions"),
            "FAKE_PI_DELTA_DELAY": "0",
            "FAKE_PI_DELTA_COUNT": "6",
        }
    )
    for key in ("PIMAC_PORT",):
        os.environ.pop(key, None)
    (root / "sessions").mkdir(parents=True, exist_ok=True)
    (root / "fake-sessions").mkdir(parents=True, exist_ok=True)

    projects = [make_project(root, i + 1) for i in range(project_count)]

    ensure_homebrew_path()
    report: dict[str, object] = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "environment": {
            "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
            "python": platform.python_version(),
            "node": version_of(["node", "--version"]),
            "swift": version_of(["swift", "--version"]),
            "pi": version_of(["pi", "--version"]),
            "git": version_of(["git", "--version"]),
        },
        "cold_start": measure_cold_start(projects[0]),
        "concurrency": measure_concurrency(projects),
        "port_conflict": measure_port_conflict(),
        "note": "子进程为 picore/fake_pi（真 pi 需模型凭据，属 test_real_pi.py）；"
        "RSS 代表 PiMac 包装层开销，不含模型推理。",
    }
    shutil.rmtree(root, ignore_errors=True)
    return report


def render_markdown(report: dict[str, object]) -> str:
    env = report["environment"]
    cold = report["cold_start"]
    conc = report["concurrency"]
    port = report["port_conflict"]
    lines = [
        f"# PiMac 验收探针报告（{report['generated_at']}）",
        "",
        "## 环境",
        "",
        "| 项 | 值 |",
        "|---|---|",
    ]
    for key, value in env.items():
        lines.append(f"| {key} | {value} |")

    lines += [
        "",
        "## 冷启动握手（到 ready，含 spawn + 握手）",
        "",
        f"- 中位数 **{cold['median_ms']} ms**（{cold['min_ms']} – {cold['max_ms']} ms，n={len(cold['samples_ms'])}）",
        f"- 原始样本：{', '.join(str(x) for x in cold['samples_ms'])} ms",
        "",
        "## 多项目并发（HUMAN-ACCEPTANCE CT-04）",
        "",
        f"- 项目数 {conc['count']}，成功启动 {conc['alive']}",
        f"- 全部启动耗时 {conc['start_all_ms']} ms",
        f"- 单进程 RSS：{', '.join(str(x) for x in conc['per_process_mb'])} MB（均值 {conc['average_mb']} MB）",
        f"- 合计 RSS：{conc['total_mb']} MB",
        "",
        "## 端口冲突时的报错质量",
        "",
        f"- 退出码：{port['exit_code']}",
        f"- 报错能直接看懂「端口被占」：{'是' if port['readable'] else '否'}",
        f"- 未出现误导性的「启动中」日志：{'是' if port.get('no_false_start_line') else '否'}",
        "- 输出尾部：",
        "",
        "```",
        str(port["output_tail"]),
        "```",
        "",
        f"> {report['note']}",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="PiMac 验收探针")
    parser.add_argument("--projects", type=int, default=3, help="并发项目数（默认 3）")
    parser.add_argument("--md", action="store_true", help="输出 Markdown（默认输出 JSON）")
    args = parser.parse_args()

    if not FAKE_PI.exists():
        print(f"✗ 找不到 fake_pi：{FAKE_PI}", file=sys.stderr)
        return 1

    report = collect(max(1, args.projects))
    if args.md:
        print(render_markdown(report))
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())