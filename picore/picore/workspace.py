"""项目工作区：文件浏览、git changes/diff、worktree 管理、直接命令审计（B9）。

铁律：
- 所有路径在 PiCore 侧用 ``realpath`` + 项目根前缀校验（FR-504）；
- 直接执行的本地命令**不经过 shell**（argv 数组直传），并逐条写审计日志；
- 不列出 ``.git`` / ``node_modules`` / ``__pycache__`` / ``.venv`` / ``venv`` /
  ``.build`` / ``DerivedData``；不渲染 SVG。
"""

from __future__ import annotations

import hashlib
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .audit import AuditLog
from .errors import ErrorCode, PimacError
from .security import ensure_within, resolve_project_relative, to_posix_relative

EXCLUDED_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".build",
    "DerivedData",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
}

#: 文件服务白名单 MIME；SVG 一律不渲染（避免脚本注入）
ALLOWED_MIME = {
    "text/plain",
    "text/markdown",
    "text/csv",
    "text/css",
    "text/html",
    "application/json",
    "application/javascript",
    "application/xml",
    "application/pdf",
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
}

MIME_OVERRIDES = {
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".py": "text/plain",
    ".ts": "text/plain",
    ".tsx": "text/plain",
    ".js": "text/plain",
    ".json": "application/json",
    ".log": "text/plain",
    ".yml": "text/plain",
    ".yaml": "text/plain",
    ".toml": "text/plain",
    ".sh": "text/plain",
}

STATUS_LETTERS = ("M", "A", "U", "D", "R", "!")

#: 轮次检查点：每轮开始前把工作树写成 commit 对象，挂在独立命名空间下，
#: 不污染分支历史与 ``git log``；回退即把工作树恢复到该 commit。
CHECKPOINT_REF_PREFIX = "refs/pimac/checkpoints/"

#: 检查点保留策略：ref 可达会让 ``git gc`` 永不回收，每轮一个 ref 会单调膨胀。
#: 保留「最近 ``CHECKPOINT_KEEP_RECENT`` 个」+「最近 ``CHECKPOINT_KEEP_DAYS`` 天里
#: 每天最新的一个」，其余 ref 在每轮打点后清掉（commit/tree 对象随之可被 gc 回收）。
CHECKPOINT_KEEP_RECENT = 20
CHECKPOINT_KEEP_DAYS = 7

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_SAFE_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")


def project_id_for(path: Path) -> str:
    return hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()[:16]


@dataclass(slots=True)
class Project:
    project_id: str
    name: str
    path: Path

    def to_dict(self) -> dict[str, Any]:
        return {
            "projectId": self.project_id,
            "name": self.name,
            "path": str(self.path),
        }


def _run(
    argv: Sequence[str],
    cwd: Path,
    timeout: float = 30.0,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """argv 直传、不经过 shell（B9）。``env`` 只做追加覆盖，继承当前环境。

    继承前先剔除所有 ``GIT_*`` 变量：从 git hook（post-commit 会注入
    ``GIT_DIR`` / ``GIT_INDEX_FILE=.git/index`` 等）或外部 shell 启动时，
    这些变量会让子进程里的 git 指向调用方仓库而不是 ``project.path``，
    表现为 worktree/checkpoint 在别的仓库上执行甚至打开索引失败。
    """
    base = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    merged: dict[str, str] = {**base, **env} if env else base
    return subprocess.run(
        list(argv),
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        env=merged,
    )


class WorkspaceService:
    def __init__(self, audit: AuditLog, *, max_file_bytes: int = 2 * 1024 * 1024, max_diff_lines: int = 3000) -> None:
        self._audit = audit
        self._projects: dict[str, Project] = {}
        self._max_file_bytes = max_file_bytes
        self._max_diff_lines = max_diff_lines

    # ---- 项目登记 -------------------------------------------------------
    def register(self, path: str | Path) -> Project:
        resolved = Path(os.path.realpath(Path(path).expanduser()))
        if not resolved.is_dir():
            raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目目录不存在。", details={"path": str(resolved)})
        project = Project(project_id=project_id_for(resolved), name=resolved.name, path=resolved)
        self._projects[project.project_id] = project
        return project

    def get(self, project_id: str) -> Project:
        project = self._projects.get(project_id)
        if project is None:
            raise PimacError(ErrorCode.PROJECT_NOT_FOUND, "项目未登记。", details={"projectId": project_id})
        return project

    def list(self) -> list[dict[str, Any]]:
        return [project.to_dict() for project in self._projects.values()]

    def projects(self) -> Iterable[Project]:
        return list(self._projects.values())

    # ---- 文件浏览 -------------------------------------------------------
    def list_files(self, project_id: str, relative: str = "", *, limit: int = 500) -> dict[str, Any]:
        project = self.get(project_id)
        directory = resolve_project_relative(project.path, relative)
        if not directory.is_dir():
            raise PimacError(ErrorCode.BAD_REQUEST, "目标不是目录。", details={"path": relative})
        entries: list[dict[str, Any]] = []
        try:
            children = sorted(directory.iterdir(), key=lambda item: (item.is_file(), item.name.lower()))
        except OSError as exc:
            raise PimacError(ErrorCode.INTERNAL_ERROR, f"目录不可读：{exc}") from exc
        for child in children:
            if child.name in EXCLUDED_DIRS or child.name.startswith("."):
                continue
            try:
                stat = child.stat()
            except OSError:
                continue
            is_dir = child.is_dir()
            entries.append(
                {
                    "name": child.name,
                    "path": to_posix_relative(project.path, child),
                    "type": "directory" if is_dir else "file",
                    "size": 0 if is_dir else stat.st_size,
                    "modifiedAt": stat.st_mtime,
                }
            )
            if len(entries) >= limit:
                break
        return {
            "projectId": project_id,
            "path": to_posix_relative(project.path, directory) if directory != project.path else "",
            "entries": entries,
        }

    def read_file(self, project_id: str, relative: str) -> dict[str, Any]:
        project = self.get(project_id)
        target = resolve_project_relative(project.path, relative)
        if not target.is_file():
            raise PimacError(ErrorCode.BAD_REQUEST, "目标不是文件。", details={"path": relative})
        size = target.stat().st_size
        if size > self._max_file_bytes:
            raise PimacError(
                ErrorCode.FILE_TOO_LARGE,
                "文件超过大小上限，已拒绝下发。",
                details={"size": size, "limit": self._max_file_bytes},
            )
        mime = MIME_OVERRIDES.get(target.suffix.lower()) or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if mime not in ALLOWED_MIME:
            raise PimacError(
                ErrorCode.EXTENSION_UNSUPPORTED,
                "该文件类型不在白名单内，不下发。",
                details={"mime": mime, "path": relative},
            )
        data = target.read_bytes()
        self._audit.record(
            actor="picore",
            action="fs.read",
            argv=["fs.read", str(target)],
            project=project_id,
            result="ok",
            detail={"size": size, "mime": mime},
        )
        return {
            "projectId": project_id,
            "path": to_posix_relative(project.path, target),
            "mime": mime,
            "size": size,
            "data": data,
        }

    # ---- git ------------------------------------------------------------
    def _git(
        self,
        project: Project,
        args: Sequence[str],
        *,
        actor: str = "picore",
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        argv = ["git", *args]
        try:
            result = _run(argv, project.path, env=env)
        except FileNotFoundError as exc:
            self._audit.record(
                actor=actor,
                action="git",
                argv=argv,
                project=project.project_id,
                result="error",
                error="git not installed",
            )
            raise PimacError(ErrorCode.INTERNAL_ERROR, "git 不可用。") from exc
        except subprocess.TimeoutExpired as exc:
            self._audit.record(
                actor=actor, action="git", argv=argv, project=project.project_id, result="error", error="timeout"
            )
            raise PimacError(ErrorCode.RPC_TIMEOUT, "git 命令超时。") from exc
        self._audit.record(
            actor=actor,
            action="git",
            argv=argv,
            project=project.project_id,
            result="ok" if result.returncode == 0 else "error",
            error=None if result.returncode == 0 else result.stderr.strip()[:400],
            detail={"returncode": result.returncode},
        )
        return result

    def is_git_repo(self, project_id: str) -> bool:
        project = self.get(project_id)
        result = self._git(project, ["rev-parse", "--is-inside-work-tree"])
        return result.returncode == 0 and result.stdout.strip() == "true"

    def git_changes(self, project_id: str) -> dict[str, Any]:
        project = self.get(project_id)
        if not self.is_git_repo(project_id):
            raise PimacError(ErrorCode.GIT_NOT_REPO, "该项目不是 git 仓库。", details={"projectId": project_id})
        result = self._git(project, ["status", "--porcelain=v2", "-z"])
        entries = self._parse_status_v2(result.stdout)
        numstat = self._numstat(project)
        for entry in entries:
            stats = numstat.get(entry["path"])
            entry["additions"] = stats[0] if stats else 0
            entry["deletions"] = stats[1] if stats else 0
            entry["directory"] = str(Path(entry["path"]).parent.as_posix()) if "/" in entry["path"] else ""
        return {
            "projectId": project_id,
            "count": len(entries),
            "files": entries,
        }

    @staticmethod
    def _parse_status_v2(output: str) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        records = output.split("\0")
        index = 0
        while index < len(records):
            record = records[index]
            index += 1
            if not record:
                continue
            kind = record[0]
            if kind in {"1", "2"}:
                parts = record.split(" ")
                if len(parts) < 9:
                    continue
                xy = parts[1]
                path = parts[8]
                if kind == "2" and index < len(records):
                    original = records[index]
                    index += 1
                    entry_status = "R"
                    entries.append({"path": path, "status": entry_status, "originalPath": original})
                    continue
                entries.append({"path": path, "status": WorkspaceService._status_letter(xy)})
            elif kind == "u":
                parts = record.split(" ")
                if len(parts) >= 11:
                    entries.append({"path": parts[10], "status": "!"})
            elif kind == "?":
                path = record[2:]
                entries.append({"path": path, "status": "U"})
        return entries

    @staticmethod
    def _status_letter(xy: str) -> str:
        if "R" in xy or "C" in xy:
            return "R"
        if "D" in xy:
            return "D"
        if "A" in xy:
            return "A"
        if "U" in xy:
            return "!"
        return "M"

    def _numstat(self, project: Project) -> dict[str, tuple[int, int]]:
        result = self._git(project, ["diff", "--numstat", "-z", "HEAD"])
        if result.returncode != 0:
            result = self._git(project, ["diff", "--numstat", "-z"])
        stats: dict[str, tuple[int, int]] = {}
        chunks = result.stdout.split("\0")
        index = 0
        while index < len(chunks):
            chunk = chunks[index]
            index += 1
            if not chunk:
                continue
            parts = chunk.split("\t")
            if len(parts) < 3:
                continue
            added, removed, path = parts[0], parts[1], parts[2]
            if path == "" and index < len(chunks):
                path = chunks[index]
                index += 1
            try:
                stats[path] = (int(added), int(removed))
            except ValueError:
                stats[path] = (0, 0)
        return stats

    def git_diff(self, project_id: str, path: str | None = None, *, staged: bool = False) -> dict[str, Any]:
        project = self.get(project_id)
        if not self.is_git_repo(project_id):
            raise PimacError(ErrorCode.GIT_NOT_REPO, "该项目不是 git 仓库。", details={"projectId": project_id})
        args = ["diff", "--no-color"]
        if staged:
            args.append("--cached")
        if path:
            target = resolve_project_relative(project.path, path)
            args.extend(["--", to_posix_relative(project.path, target)])
        result = self._git(project, args)
        lines = result.stdout.splitlines()
        truncated = len(lines) > self._max_diff_lines
        if truncated:
            lines = lines[: self._max_diff_lines]
        return {
            "projectId": project_id,
            "path": path or "",
            "staged": staged,
            "truncated": truncated,
            "lineCount": len(lines),
            "diff": "\n".join(lines),
        }

    # ---- 变更操作：暂存 / 提交 / 还原 / 在 Finder 中打开 -----------------
    def _require_git(self, project_id: str) -> Project:
        project = self.get(project_id)
        if not self.is_git_repo(project_id):
            raise PimacError(ErrorCode.GIT_NOT_REPO, "该项目不是 git 仓库。", details={"projectId": project_id})
        return project

    def _relative_paths(self, project: Project, paths: Sequence[str] | None) -> list[str]:
        rels: list[str] = []
        for raw in paths or []:
            target = resolve_project_relative(project.path, raw)
            rels.append(to_posix_relative(project.path, target))
        return rels

    def git_stage(self, project_id: str, paths: Sequence[str] | None = None, *, actor: str = "mac") -> dict[str, Any]:
        """暂存指定路径（``paths`` 为空表示全部改动，含未跟踪文件）。"""
        project = self._require_git(project_id)
        args = ["add", "-A"]
        if paths:
            args.extend(["--", *self._relative_paths(project, paths)])
        result = self._git(project, args, actor=actor)
        if result.returncode != 0:
            raise PimacError(ErrorCode.INTERNAL_ERROR, f"暂存失败：{result.stderr.strip()[:300]}")
        return self.git_changes(project_id)

    def git_commit(
        self,
        project_id: str,
        message: str,
        paths: Sequence[str] | None = None,
        *,
        actor: str = "mac",
    ) -> dict[str, Any]:
        """提交改动。

        ``paths`` 非空时**只提交这些路径**：先只暂存这些路径，再用 pathspec 形式
        ``git commit -- <paths>`` 收窄提交范围——git 在带 pathspec 时按工作区内容
        提交这些路径、并忽略其它路径的暂存内容，所以用户之前点过「暂存全部」留下
        的其它文件不会被一起带走。
        ``paths`` 为空时提交当前暂存区（暂存区为空即报错，不看工作区）。
        """
        project = self._require_git(project_id)
        text = (message or "").strip()
        if not text:
            raise PimacError(ErrorCode.BAD_REQUEST, "提交说明不能为空。")
        if len(text) > 5000:
            raise PimacError(ErrorCode.BAD_REQUEST, "提交说明过长（上限 5000 字符）。")
        rels: list[str] = []
        if paths:
            rels = self._relative_paths(project, paths)
            self.git_stage(project_id, paths, actor=actor)
            # 判定必须看暂存区：git_changes 的 count 是工作区改动总数，用它判空会把
            # 「这些路径没改动、别的文件有改动」误判成可以提交。
            if self._git(project, ["diff", "--cached", "--quiet", "--", *rels]).returncode == 0:
                raise PimacError(ErrorCode.BAD_REQUEST, "没有可提交的改动。")
        elif self._git(project, ["diff", "--cached", "--quiet"]).returncode == 0:
            raise PimacError(ErrorCode.BAD_REQUEST, "没有可提交的改动。")
        args = ["commit", "-m", text]
        if rels:
            args.extend(["--", *rels])
        result = self._git(project, args, actor=actor)
        if result.returncode != 0:
            stderr = result.stderr.strip() or result.stdout.strip()
            if "nothing to commit" in stderr.lower():
                raise PimacError(ErrorCode.BAD_REQUEST, "没有可提交的改动。")
            raise PimacError(ErrorCode.INTERNAL_ERROR, f"提交失败：{stderr[:300]}")
        head = self._git(project, ["rev-parse", "--short", "HEAD"]).stdout.strip()
        return {
            "projectId": project_id,
            "commit": head,
            "message": text,
            "output": result.stdout.strip()[:1000],
            "changes": self.git_changes(project_id),
        }

    def git_revert(self, project_id: str, path: str, *, actor: str = "mac") -> dict[str, Any]:
        """把单个文件还原到 HEAD；未跟踪文件则直接删除（路径先做项目根校验）。"""
        project = self._require_git(project_id)
        if not path:
            raise PimacError(ErrorCode.BAD_REQUEST, "必须指定要还原的文件路径。")
        target = resolve_project_relative(project.path, path)
        rel = to_posix_relative(project.path, target)
        tracked = self._git(project, ["ls-files", "--error-unmatch", "--", rel])
        if tracked.returncode != 0:
            if target.is_dir():
                raise PimacError(ErrorCode.BAD_REQUEST, "只能还原文件，不能删除目录。", details={"path": rel})
            if not target.exists():
                raise PimacError(ErrorCode.NOT_FOUND, "文件不存在。", details={"path": rel})
            target.unlink()
            self._audit.record(
                actor=actor,
                action="git.revert",
                argv=["git", "revert", rel],
                project=project_id,
                result="ok",
                detail={"path": rel, "action": "deleted-untracked"},
            )
            return {"projectId": project_id, "path": rel, "action": "deleted-untracked"}
        has_head = self._git(project, ["rev-parse", "--verify", "HEAD"]).returncode == 0
        if has_head:
            result = self._git(project, ["restore", "--source=HEAD", "--staged", "--worktree", "--", rel], actor=actor)
            if result.returncode != 0:
                result = self._git(project, ["checkout", "HEAD", "--", rel], actor=actor)
        else:
            # 还没有任何提交：把新增文件从索引里撤掉
            result = self._git(project, ["rm", "--cached", "--ignore-unmatch", "--", rel], actor=actor)
        if result.returncode != 0:
            raise PimacError(ErrorCode.INTERNAL_ERROR, f"还原失败：{result.stderr.strip()[:300]}")
        self._audit.record(
            actor=actor,
            action="git.revert",
            argv=["git", "restore", rel],
            project=project_id,
            result="ok",
            detail={"path": rel, "action": "restored"},
        )
        return {"projectId": project_id, "path": rel, "action": "restored"}

    # ---- 分支与提交历史（只切已有本地分支 / 可选新建；脏工作区拒绝切换）----
    def _head_info(self, project: Project) -> tuple[str | None, bool]:
        """返回 ``(当前分支名或 None, 是否 detached)``；空仓库（unborn）也返回分支名。"""
        branch = self._git(project, ["symbolic-ref", "--quiet", "--short", "HEAD"])
        if branch.returncode == 0:
            return branch.stdout.strip() or None, False
        if self._git(project, ["rev-parse", "--verify", "HEAD"]).returncode == 0:
            return None, True
        return None, False

    def _dirty_paths(self, project: Project) -> list[str]:
        """工作区未提交改动（含未跟踪文件）的路径列表；读不到状态时直接报错而不是当作干净。"""
        result = self._git(project, ["status", "--porcelain"])
        if result.returncode != 0:
            raise PimacError(ErrorCode.INTERNAL_ERROR, f"无法读取工作区状态：{result.stderr.strip()[:300]}")
        paths: list[str] = []
        for line in result.stdout.splitlines():
            if not line.strip():
                continue
            entry = line[3:].strip()
            if " -> " in entry:
                entry = entry.split(" -> ", 1)[1]
            paths.append(entry.strip().strip('"'))
        return paths

    def git_branches(self, project_id: str) -> dict[str, Any]:
        """本地分支列表 + 当前分支（detached 时 ``current`` 为 None、``detached`` 为 True）。"""
        project = self._require_git(project_id)
        current, detached = self._head_info(project)
        head_result = self._git(project, ["rev-parse", "--short", "HEAD"])
        head = head_result.stdout.strip() if head_result.returncode == 0 else None
        listing = self._git(
            project,
            ["for-each-ref", "--format=%(refname:short)%09%(upstream:short)%09%(objectname:short)", "refs/heads"],
        )
        branches: list[dict[str, Any]] = []
        for line in listing.stdout.splitlines():
            parts = line.split("\t")
            if not parts or not parts[0]:
                continue
            branches.append(
                {
                    "name": parts[0],
                    "current": parts[0] == current,
                    "upstream": parts[1] if len(parts) > 1 and parts[1] else None,
                    "head": parts[2] if len(parts) > 2 and parts[2] else None,
                }
            )
        branches.sort(key=lambda item: (not item["current"], item["name"]))
        return {
            "projectId": project_id,
            "current": current,
            "detached": detached,
            "head": head,
            "branches": branches,
        }

    def git_log(self, project_id: str, limit: int = 20) -> dict[str, Any]:
        """当前 HEAD 的提交历史（最多 ``limit`` 条，上限 200）；空仓库返回空列表。"""
        project = self._require_git(project_id)
        limit = max(1, min(int(limit), 200))
        current, detached = self._head_info(project)
        if self._git(project, ["rev-parse", "--verify", "HEAD"]).returncode != 0:
            return {"projectId": project_id, "current": current, "detached": detached, "head": None, "commits": []}
        result = self._git(
            project,
            ["log", f"-n{limit}", "--format=%H%x1f%h%x1f%an%x1f%aI%x1f%s", "HEAD"],
        )
        if result.returncode != 0:
            raise PimacError(ErrorCode.INTERNAL_ERROR, f"读取提交历史失败：{result.stderr.strip()[:300]}")
        commits: list[dict[str, str]] = []
        for line in result.stdout.splitlines():
            parts = line.split("\x1f", 4)
            if len(parts) < 5:
                continue
            commits.append(
                {
                    "sha": parts[0],
                    "shortSha": parts[1],
                    "author": parts[2],
                    "date": parts[3],
                    "subject": parts[4],
                }
            )
        return {
            "projectId": project_id,
            "current": current,
            "detached": detached,
            "head": commits[0]["shortSha"] if commits else None,
            "commits": commits,
        }

    def git_checkout(self, project_id: str, branch: str, *, create: bool = False, actor: str = "mac") -> dict[str, Any]:
        """切换本地分支（``create=True`` 新建并切换）。

        工作区有任何未提交改动（**含未跟踪文件**）时一律拒绝（``GIT_WORKTREE_DIRTY``）：
        切分支会把改动带进另一条历史，或与目标分支冲突后半途失败；先让用户把改动
        提交或还原干净再切，失败时的状态才可预期。
        """
        project = self._require_git(project_id)
        name = (branch or "").strip()
        if not name or len(name) > 100 or name.startswith("-"):
            raise PimacError(ErrorCode.BAD_REQUEST, "分支名不合法。", details={"branch": (branch or "")[:100]})
        checked = self._git(project, ["check-ref-format", "--branch", name])
        if checked.returncode != 0 or checked.stdout.strip() != name:
            raise PimacError(ErrorCode.BAD_REQUEST, "分支名不合法。", details={"branch": name[:100]})
        exists = self._git(project, ["show-ref", "--verify", "--quiet", f"refs/heads/{name}"]).returncode == 0
        if create and exists:
            raise PimacError(ErrorCode.BAD_REQUEST, f"分支已存在：{name}", details={"branch": name, "reason": "exists"})
        if not create and not exists:
            raise PimacError(
                ErrorCode.BAD_REQUEST, f"分支不存在：{name}", details={"branch": name, "reason": "not_found"}
            )
        dirty = self._dirty_paths(project)
        if dirty:
            raise PimacError(
                ErrorCode.GIT_WORKTREE_DIRTY,
                f"工作区有 {len(dirty)} 处未提交改动，已拒绝切换分支；请先提交或还原。",
                details={"branch": name, "count": len(dirty), "paths": dirty[:20]},
            )
        previous, _ = self._head_info(project)
        args = ["switch", "-c", name] if create else ["switch", name]
        result = self._git(project, args, actor=actor)
        if result.returncode != 0:
            stderr = result.stderr.strip()
            if "would be overwritten" in stderr:
                raise PimacError(
                    ErrorCode.GIT_WORKTREE_DIRTY,
                    "切换分支会覆盖工作区文件，已拒绝。",
                    details={"branch": name},
                )
            raise PimacError(ErrorCode.INTERNAL_ERROR, f"切换分支失败：{stderr[:300]}")
        self._audit.record(
            actor=actor,
            action="git.checkout",
            argv=["git", *args],
            project=project_id,
            result="ok",
            detail={"branch": name, "previous": previous, "created": create},
        )
        payload = self.git_branches(project_id)
        payload["previous"] = previous
        payload["created"] = create
        return payload

    def reveal(self, project_id: str, path: str, *, open_file: bool = False, actor: str = "mac") -> dict[str, Any]:
        """在系统文件管理器里定位文件（``open_file=True`` 用默认程序打开）。"""
        project = self.get(project_id)
        target = resolve_project_relative(project.path, path)
        if not target.exists():
            raise PimacError(ErrorCode.NOT_FOUND, "文件不存在。", details={"path": path})
        if sys.platform == "darwin":
            argv = ["open", str(target)] if open_file else ["open", "-R", str(target)]
        elif sys.platform.startswith("win"):
            argv = ["explorer", f"/select,{target}"]
        else:
            argv = ["xdg-open", str(target if open_file else target.parent)]
        try:
            _run(argv, project.path, timeout=10.0)
        except (OSError, subprocess.SubprocessError) as exc:
            raise PimacError(ErrorCode.INTERNAL_ERROR, f"无法打开文件：{exc}") from exc
        self._audit.record(
            actor=actor,
            action="fs.reveal",
            argv=argv,
            project=project_id,
            result="ok",
            detail={"path": to_posix_relative(project.path, target), "open": open_file},
        )
        return {"projectId": project_id, "path": to_posix_relative(project.path, target), "opened": True}

    # ---- 轮次检查点（git 快照）------------------------------------------
    def checkpoint_create(
        self,
        project_id: str,
        checkpoint_id: str,
        label: str = "",
        *,
        actor: str = "picore",
    ) -> dict[str, Any] | None:
        """把当前工作树（含未跟踪、遵循 .gitignore）写成 commit 对象挂到独立 ref。

        非 git 仓库或检查点 ID 非法时返回 ``None`` / 抛 BAD_REQUEST；用临时
        ``GIT_INDEX_FILE`` 打包，**不改动**真实索引与工作树。
        """
        if not _SAFE_ID.match(checkpoint_id or ""):
            raise PimacError(ErrorCode.BAD_REQUEST, "检查点 ID 不合法。", details={"checkpointId": checkpoint_id})
        project = self.get(project_id)
        if not self.is_git_repo(project_id):
            return None
        with tempfile.TemporaryDirectory(prefix="pimac-ckpt-") as tmp:
            env = {
                "GIT_INDEX_FILE": str(Path(tmp) / "index"),
                "GIT_AUTHOR_NAME": "PiMac Checkpoint",
                "GIT_AUTHOR_EMAIL": "checkpoint@pimac.local",
                "GIT_COMMITTER_NAME": "PiMac Checkpoint",
                "GIT_COMMITTER_EMAIL": "checkpoint@pimac.local",
            }
            add = self._git(project, ["add", "-A"], env=env, actor=actor)
            if add.returncode != 0:
                raise PimacError(ErrorCode.INTERNAL_ERROR, f"创建检查点失败：{add.stderr.strip()[:300]}")
            tree = self._git(project, ["write-tree"], env=env, actor=actor)
            if tree.returncode != 0:
                raise PimacError(ErrorCode.INTERNAL_ERROR, f"创建检查点失败：{tree.stderr.strip()[:300]}")
            message = (label or checkpoint_id).strip()[:200]
            commit = self._git(project, ["commit-tree", tree.stdout.strip(), "-m", message], env=env, actor=actor)
            if commit.returncode != 0:
                raise PimacError(ErrorCode.INTERNAL_ERROR, f"创建检查点失败：{commit.stderr.strip()[:300]}")
            commit_id = commit.stdout.strip()
            self._git(
                project,
                ["update-ref", f"{CHECKPOINT_REF_PREFIX}{checkpoint_id}", commit_id],
                actor=actor,
            )
        return {
            "projectId": project_id,
            "checkpointId": checkpoint_id,
            "commit": commit_id,
            "label": message,
            "createdAt": time.time(),
        }

    def checkpoint_list(self, project_id: str) -> dict[str, Any]:
        project = self.get(project_id)
        if not self.is_git_repo(project_id):
            return {"projectId": project_id, "checkpoints": []}
        result = self._git(
            project,
            [
                "for-each-ref",
                "--format=%(refname)%09%(objectname)%09%(creatordate:unix)%09%(subject)",
                CHECKPOINT_REF_PREFIX,
            ],
        )
        items: list[dict[str, Any]] = []
        for line in result.stdout.splitlines():
            parts = line.split("\t", 3)
            if len(parts) < 4:
                continue
            ref, commit, created, subject = parts
            if not ref.startswith(CHECKPOINT_REF_PREFIX):
                continue
            try:
                created_at = float(created or 0)
            except ValueError:
                created_at = 0.0
            items.append(
                {
                    "checkpointId": ref[len(CHECKPOINT_REF_PREFIX) :],
                    "commit": commit,
                    "createdAt": created_at,
                    "label": subject,
                }
            )
        items.sort(key=lambda item: item["createdAt"], reverse=True)
        return {"projectId": project_id, "checkpoints": items}

    def worktree_has_changes(self, project_id: str) -> bool:
        """工作树是否有可记录的内容（含未跟踪文件，遵循 ``.gitignore``）。

        检查点会把当前工作树 ``add -A`` 写成 commit：工作树完全干净时打出来的
        commit 与上一轮 tree 完全相同，只有 commit ID 不同——纯冗余对象却会因为
        ref 可达而永不被 ``git gc`` 回收。每轮打点前用它判断，干净就跳过。
        """
        project = self.get(project_id)
        if not self.is_git_repo(project_id):
            return False
        result = self._git(project, ["status", "--porcelain"])
        if result.returncode != 0:
            return False
        return any(line.strip() for line in result.stdout.splitlines())

    def worktree_change_paths(self, project_id: str, *, limit: int = 200) -> dict[str, Any]:
        """工作树改动概览 ``{count, paths}``（Plan 模式事后校验用）。

        与 ``worktree_has_changes`` 的区别是它要"有哪些文件"，因为要报给用户；
        ``limit`` 只是防止超大仓库把路径全塞进一行日志。rename 行形如
        ``R  old -> new``，取箭头后的新路径（旧路径已不存在了）。
        """
        project = self.get(project_id)
        if not self.is_git_repo(project_id):
            return {"count": 0, "paths": []}
        result = self._git(project, ["status", "--porcelain"])
        if result.returncode != 0:
            return {"count": 0, "paths": []}
        paths: list[str] = []
        for line in result.stdout.splitlines():
            entry = line[3:].strip()
            if not entry:
                continue
            if " -> " in entry:
                entry = entry.split(" -> ", 1)[1]
            paths.append(entry.strip().strip('"'))
        return {"count": len(paths), "paths": paths[:limit]}

    def checkpoint_delete(self, project_id: str, checkpoint_id: str, *, actor: str = "picore") -> dict[str, Any]:
        """删除单个检查点（只删 ref，不动工作树、索引与分支历史）。"""
        project = self._require_git(project_id)
        commit = self._resolve_checkpoint(project, checkpoint_id)
        ref = f"{CHECKPOINT_REF_PREFIX}{checkpoint_id}"
        result = self._git(project, ["update-ref", "-d", ref, commit], actor=actor)
        if result.returncode != 0:
            raise PimacError(ErrorCode.INTERNAL_ERROR, f"删除检查点失败：{result.stderr.strip()[:300]}")
        self._audit.record(
            actor=actor,
            action="checkpoint.delete",
            argv=["checkpoint", "delete", checkpoint_id],
            project=project_id,
            result="ok",
            detail={"checkpointId": checkpoint_id, "commit": commit},
        )
        return {"projectId": project_id, "checkpointId": checkpoint_id, "deleted": True}

    def checkpoint_prune(
        self,
        project_id: str,
        *,
        keep: int = CHECKPOINT_KEEP_RECENT,
        keep_days: int = CHECKPOINT_KEEP_DAYS,
        actor: str = "picore",
    ) -> dict[str, Any]:
        """按保留策略清理检查点 ref。

        保留：最近 ``keep`` 个 + 最近 ``keep_days`` 个自然日里每天最新的一个（后者
        用来覆盖「隔天回来已经没有可回退点」）；其余 ref 全部删除。只动
        ``refs/pimac/checkpoints/``，不触碰工作树与分支历史。
        """
        project = self.get(project_id)
        if not self.is_git_repo(project_id):
            return {"projectId": project_id, "removed": [], "kept": 0}
        items = self.checkpoint_list(project_id)["checkpoints"]
        window = max(1, int(keep))
        keep_ids = {item["checkpointId"] for item in items[:window]}
        per_day: dict[str, str] = {}
        for item in items[window:]:
            created = item.get("createdAt") or 0
            day = datetime.fromtimestamp(created).strftime("%Y-%m-%d") if created else "unknown"
            per_day.setdefault(day, item["checkpointId"])
        for checkpoint_id in list(per_day.values())[: max(0, int(keep_days))]:
            keep_ids.add(checkpoint_id)
        removed: list[str] = []
        for item in items:
            checkpoint_id = item["checkpointId"]
            if checkpoint_id in keep_ids:
                continue
            ref = f"{CHECKPOINT_REF_PREFIX}{checkpoint_id}"
            self._git(project, ["update-ref", "-d", ref, item["commit"]], actor=actor)
            removed.append(checkpoint_id)
        if removed:
            self._audit.record(
                actor=actor,
                action="checkpoint.prune",
                argv=["checkpoint", "prune"],
                project=project_id,
                result="ok",
                detail={"removed": removed, "kept": len(items) - len(removed)},
            )
        return {"projectId": project_id, "removed": removed, "kept": len(items) - len(removed)}

    def _resolve_checkpoint(self, project: Project, checkpoint_id: str) -> str:
        if not _SAFE_ID.match(checkpoint_id or ""):
            raise PimacError(ErrorCode.BAD_REQUEST, "检查点 ID 不合法。", details={"checkpointId": checkpoint_id})
        ref = f"{CHECKPOINT_REF_PREFIX}{checkpoint_id}"
        result = self._git(project, ["rev-parse", "--verify", f"{ref}^{{commit}}"])
        if result.returncode != 0:
            raise PimacError(ErrorCode.NOT_FOUND, "检查点不存在。", details={"checkpointId": checkpoint_id})
        return result.stdout.strip()

    def checkpoint_restore(
        self,
        project_id: str,
        checkpoint_id: str,
        *,
        force: bool = False,
        actor: str = "mac",
    ) -> dict[str, Any]:
        """把工作树恢复到指定检查点（已跟踪/已暂存文件回滚；未跟踪文件保留）。

        回退会用检查点内容覆盖已跟踪文件，**未提交改动会随之丢失**：工作区不干净时
        必须由调用方显式传 ``force=True``（UI 二次确认后传），否则直接拒绝。
        """
        project = self._require_git(project_id)
        commit = self._resolve_checkpoint(project, checkpoint_id)
        # 只有**已跟踪文件**的改动才会被回退覆盖。未跟踪文件（``??``）本身不会被
        # 覆盖（保留在原地），把它算成「脏」会让「仓库里有一个未跟踪目录」这种
        # 极常见的情况永久卡住回退——用户只能先删文件或强制覆盖，体验不可用。
        lines = [line for line in self._git(project, ["status", "--porcelain"]).stdout.splitlines() if line.strip()]
        dirty = [line for line in lines if not line.startswith("??")]
        if dirty and not force:
            raise PimacError(
                ErrorCode.GIT_WORKTREE_DIRTY,
                f"工作区有 {len(dirty)} 处未提交改动，回退检查点会覆盖它们；确认后带 force 重试。",
                details={
                    "checkpointId": checkpoint_id,
                    "count": len(dirty),
                    "paths": [line[3:].strip() for line in dirty[:20]],
                },
            )
        result = self._git(project, ["checkout", commit, "--", "."], actor=actor)
        if result.returncode != 0:
            raise PimacError(ErrorCode.INTERNAL_ERROR, f"恢复检查点失败：{result.stderr.strip()[:300]}")
        current = [p for p in self._git(project, ["ls-files", "-z"]).stdout.split("\0") if p]
        tree = {p for p in self._git(project, ["ls-tree", "-r", "--name-only", "-z", commit]).stdout.split("\0") if p}
        extra = [p for p in current if p not in tree]
        if extra:
            self._git(project, ["rm", "-f", "--ignore-unmatch", "--", *extra], actor=actor)
        # 未跟踪文件（``??``）不进检查点，回退也不会碰它们，必须明确回给调用方：
        # 不报出来，用户就会以为工作树「完全回到了那一刻」，实际上一堆新建文件还
        # 原封不动躺在原地，下次提交时一并混进去。
        after = [line for line in self._git(project, ["status", "--porcelain"]).stdout.splitlines() if line.strip()]
        untracked = [line[3:].strip() for line in after if line.startswith("??")]
        self._audit.record(
            actor=actor,
            action="checkpoint.restore",
            argv=["checkpoint", "restore", checkpoint_id],
            project=project_id,
            result="ok",
            detail={
                "checkpointId": checkpoint_id,
                "commit": commit,
                "removed": len(extra),
                "untracked": len(untracked),
            },
        )
        return {
            "projectId": project_id,
            "checkpointId": checkpoint_id,
            "commit": commit,
            "removed": len(extra),
            "untracked": untracked[:20],
            "untrackedCount": len(untracked),
            "changes": self.git_changes(project_id),
        }

    # ---- worktree -------------------------------------------------------
    def worktree_list(self, project_id: str) -> dict[str, Any]:
        project = self.get(project_id)
        result = self._git(project, ["worktree", "list", "--porcelain"])
        if result.returncode != 0:
            raise PimacError(ErrorCode.GIT_NOT_REPO, "该项目不是 git 仓库。", details={"projectId": project_id})
        items: list[dict[str, Any]] = []
        current: dict[str, Any] = {}
        for line in result.stdout.splitlines():
            if not line.strip():
                if current:
                    items.append(current)
                    current = {}
                continue
            key, _, value = line.partition(" ")
            if key == "worktree":
                current["path"] = value
            elif key == "HEAD":
                current["head"] = value
            elif key == "branch":
                current["branch"] = value
            elif key == "bare":
                current["bare"] = True
            elif key == "detached":
                current["detached"] = True
        if current:
            items.append(current)
        return {"projectId": project_id, "worktrees": items}

    def worktree_add(
        self,
        project_id: str,
        branch: str,
        path: str | None = None,
        *,
        actor: str = "mac",
    ) -> dict[str, Any]:
        """新建并行工作树（默认落在主仓库同级 ``<项目名>-<分支>``）。

        分支已存在则直接检出该分支；路径禁止落在主工作树内部（避免递归污染）；
        自定义路径必须位于项目父目录之下（否则等于允许在任意目录建目录再登记成
        项目，是越权写入面）。
        """
        project = self._require_git(project_id)
        name = (branch or "").strip()
        if not name or ".." in name or not _SAFE_BRANCH.match(name):
            raise PimacError(ErrorCode.BAD_REQUEST, "分支名不合法。", details={"branch": branch})
        base = Path(os.path.realpath(project.path.parent))
        if path:
            target = Path(os.path.realpath(Path(path).expanduser()))
            if target == base or not target.is_relative_to(base):
                raise PimacError(
                    ErrorCode.BAD_REQUEST,
                    "自定义 worktree 路径必须位于项目父目录之下。",
                    details={"path": str(target), "baseDir": str(base)},
                )
        else:
            target = base / f"{project.name}-{name.replace('/', '-')}"
        target_str = str(target)
        if target == project.path or target_str.startswith(str(project.path) + os.sep):
            raise PimacError(ErrorCode.BAD_REQUEST, "worktree 路径不能位于主工作树内部。", details={"path": target_str})
        if target.exists():
            raise PimacError(ErrorCode.BAD_REQUEST, "目标路径已存在。", details={"path": target_str})
        exists = self._git(project, ["rev-parse", "--verify", f"refs/heads/{name}"]).returncode == 0
        args = ["worktree", "add", target_str, name] if exists else ["worktree", "add", "-b", name, target_str]
        result = self._git(project, args, actor=actor)
        if result.returncode != 0:
            raise PimacError(ErrorCode.INTERNAL_ERROR, f"创建 worktree 失败：{result.stderr.strip()[:300]}")
        return {
            "projectId": project_id,
            "path": target_str,
            "branch": name,
            "worktrees": self.worktree_list(project_id)["worktrees"],
        }

    def worktree_remove(self, project_id: str, target: str, *, actor: str = "picore") -> dict[str, Any]:
        project = self.get(project_id)
        if not target:
            raise PimacError(ErrorCode.BAD_REQUEST, "必须指定要移除的 worktree 路径。")
        resolved = Path(os.path.realpath(Path(target).expanduser()))
        # 只允许移除本项目之外的 worktree（不含 --force，避免丢弃未提交改动）
        if resolved == project.path:
            raise PimacError(ErrorCode.BAD_REQUEST, "不能移除当前项目主工作树。")
        result = self._git(project, ["worktree", "remove", str(resolved)], actor=actor)
        if result.returncode != 0:
            stderr = result.stderr.strip()
            if "modified or untracked" in stderr or "contains modified" in stderr:
                raise PimacError(
                    ErrorCode.GIT_WORKTREE_DIRTY,
                    "该 worktree 存在未提交改动，已拒绝移除（不加 --force）。",
                    details={"path": str(resolved)},
                )
            raise PimacError(ErrorCode.INTERNAL_ERROR, f"移除失败：{stderr[:300]}")
        return {"projectId": project_id, "removed": str(resolved)}

    # ---- 直接命令（白名单）---------------------------------------------
    def run_readonly_git(self, project_id: str, args: Sequence[str], *, actor: str) -> dict[str, Any]:
        """只读 git 命令的受控入口：仅允许固定子命令形态，argv 直传。"""
        allowed_prefixes = (
            ("status",),
            ("diff",),
            ("log",),
            ("worktree", "list"),
            ("rev-parse",),
        )
        args = list(args)
        if not any(tuple(args[: len(prefix)]) == prefix for prefix in allowed_prefixes):
            raise PimacError(
                ErrorCode.BAD_REQUEST,
                "该 git 子命令不在 PiCore 只读白名单内。",
                details={"args": args},
            )
        project = self.get(project_id)
        result = self._git(project, args, actor=actor)
        return {"returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr}


def ensure_git_available() -> bool:
    return shutil.which("git") is not None
