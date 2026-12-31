"""HTTP 接口：健康检查、配对、项目、会话、文件、git、权限、审计、翻译。

所有执行类接口都在服务端判定只读模式（``PI_WEB_TOKEN=off``）后拒绝，
而不是只在 UI 上禁用按钮（PRD §7.5）。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, Request, Response
from pydantic import BaseModel, Field

from .. import usage as usage_agg
from ..config import PROTOCOL_VERSION, SERVER_VERSION
from ..errors import ErrorCode, PimacError
from ..paths import resolve_export_path
from ..providers import catalog as provider_catalog
from ..translate import rule_count, translate_command
from ..workspace import EXCLUDED_DIRS
from .auth import (
    AuthContext,
    authenticate_http,
    require_local,
    require_writable,
)


class PairNewBody(BaseModel):
    deviceName: str | None = Field(default=None, max_length=64)


class PairClaimBody(BaseModel):
    code: str
    deviceName: str | None = Field(default=None, max_length=64)
    deviceKind: str = "phone"


class PairApproveBody(BaseModel):
    pairingId: str
    verifyCode: str


class PairDenyBody(BaseModel):
    pairingId: str


class TrashCollectBody(BaseModel):
    """_trash 回收（评审 P3）。

    ``dryRun`` 默认 True：只回报将被删除的条目，不落任何删除动作；要真删必须显式传
    ``False``（客户端需二次确认后才会这么传）。
    """

    dryRun: bool = True
    maxAgeDays: int = Field(default=30, ge=0, le=3650)
    maxEntries: int = Field(default=500, ge=1, le=100000)
    maxBytes: int = Field(default=512 * 1024 * 1024, ge=0)


class SessionRenameBody(BaseModel):
    """重命名当前会话（对应斜杠命令 ``/name``）。"""

    name: str = Field(min_length=1, max_length=200)


class SessionExportBody(BaseModel):
    """导出会话 HTML（对应 ``/export``）；``path`` 留空由 pi 决定默认位置。"""

    path: str | None = None


class SessionForkBody(BaseModel):
    """从指定条目分叉（对应 ``/fork``）。"""

    entryId: str = Field(min_length=1)


class SessionShareBody(BaseModel):
    """导出会话 HTML（对应 ``/share``）。

    默认只导出到本机（分享＝用户自己把文件发出去）；``upload=True`` 才额外上传为
    GitHub secret gist，调用方必须已做过本机二次确认。
    """

    description: str | None = None
    upload: bool = False


class ProjectBody(BaseModel):
    path: str


class PromptBody(BaseModel):
    text: str
    images: list[dict[str, Any]] | None = None


class PermissionAnswerBody(BaseModel):
    value: Any = None
    index: int | None = None
    text: str | None = None


class TranslateBody(BaseModel):
    command: str


class WorktreeRemoveBody(BaseModel):
    projectId: str
    path: str


class WorktreeAddBody(BaseModel):
    projectId: str
    branch: str = Field(min_length=1, max_length=100)
    path: str | None = None


class GitStageBody(BaseModel):
    projectId: str
    paths: list[str] | None = None


class GitCommitBody(BaseModel):
    projectId: str
    message: str = Field(min_length=1, max_length=5000)
    paths: list[str] | None = None


class GitRevertBody(BaseModel):
    projectId: str
    path: str = Field(min_length=1)


class GitCheckoutBody(BaseModel):
    projectId: str
    branch: str = Field(min_length=1, max_length=100)
    #: True = 新建并切换（``git switch -c``）；False 只能切已有本地分支。
    create: bool = False


class FsRevealBody(BaseModel):
    projectId: str
    path: str = Field(min_length=1)
    open: bool = False


class TaskStartBody(BaseModel):
    """启动后台任务：``argv`` 直传不经 shell（空数组/超长由 BackgroundTaskManager 判 400）。"""

    projectId: str = Field(min_length=1)
    title: str | None = Field(default=None, max_length=120)
    argv: list[str]


class CheckpointRestoreBody(BaseModel):
    projectId: str
    checkpointId: str = Field(min_length=1, max_length=64)
    #: 工作区有未提交改动时必须显式确认（UI 二次确认后传 true），回退会覆盖它们。
    force: bool = False


class RuntimeRestartBody(BaseModel):
    """显式重启某个项目的 pi 进程（用于把 crashed 状态收敛回可用）。"""

    projectId: str = Field(min_length=1)


class SecretBody(BaseModel):
    """API Key 上送体：字段刻意不加长度/正则约束。

    ``RequestValidationError`` 的详情会回显 ``input``，若在这里加约束，校验失败时
    明文就会被回显。校验统一放在 ``SecretStore``（错误信息只带键名）。
    """

    name: str
    value: str


class SecretProbeBody(BaseModel):
    """探活请求体。

    ``value`` 可空：空表示"测内存里已存的那个"，不空表示"先试试我刚粘的这串"。
    同样不加长度/正则约束，理由与 ``SecretBody`` 一致。
    """

    name: str
    value: str | None = None


def _secret_actor(context: AuthContext) -> str:
    """审计主体标识：设备 id 优先，其次 token 来源，绝不记录 token 明文。"""
    if context.device_id:
        return f"device:{context.device_id}"
    if context.token_source:
        return f"token:{context.token_source}"
    return "mac"


def create_http_router(engine) -> APIRouter:
    router = APIRouter(prefix="/api")
    settings = engine.settings

    def auth(request: Request) -> AuthContext:
        return authenticate_http(request, settings, engine.devices)

    # ---- 健康检查（无需 token，便于 curl 冒烟）-------------------------
    @router.get("/health")
    def health() -> dict[str, Any]:
        return engine.health()

    @router.get("/status")
    def status(context: AuthContext = Depends(auth)) -> dict[str, Any]:
        payload = engine.health()
        payload["projects"] = engine.supervisor.list()
        payload["registries"] = engine.workspace.list()
        payload["pendingPermissions"] = [item.to_dict() for item in engine.permissions.pending()]
        payload["auth"] = {
            "deviceId": context.device_id,
            "kind": context.device_kind,
            "readonly": context.readonly,
            "isLocal": context.is_local,
        }
        return payload

    # ---- 配对（评审修正 B1：三段式）------------------------------------
    @router.post("/pair/new")
    def pair_new(request: Request, body: PairNewBody | None = None) -> dict[str, Any]:
        authenticate_http(request, settings, engine.devices)
        require_local(request, settings)
        pairing = engine.pairing.new_code()
        engine.audit.record(
            actor="mac",
            action="pair.new",
            argv=["pair", "new"],
            project=None,
            result="ok",
            detail={"pairingId": pairing.pairing_id, "deviceName": (body.deviceName if body else None)},
        )
        return {
            "pairingId": pairing.pairing_id,
            "code": pairing.code,
            "expiresAt": pairing.expires_at,
            "createdAt": pairing.created_at,
            "qrPayload": pairing.code,
        }

    @router.post("/pair/claim")
    def pair_claim(body: PairClaimBody) -> dict[str, Any]:
        pairing = engine.pairing.claim(body.code, body.deviceName, body.deviceKind)
        engine.audit.record(
            actor="phone",
            action="pair.claim",
            argv=["pair", "claim"],
            project=None,
            result="ok",
            detail={"pairingId": pairing.pairing_id, "deviceKind": body.deviceKind},
        )
        engine.connections.broadcast(
            {
                "type": "pair.pending",
                "pairingId": pairing.pairing_id,
                "deviceName": pairing.device_name,
                "verifyCode": pairing.verify_code,
                "deadlineAt": pairing.verify_deadline,
            }
        )
        return {
            "pairingId": pairing.pairing_id,
            "verifyCode": pairing.verify_code,
            "deadlineAt": pairing.verify_deadline,
        }

    @router.get("/pair/status/{pairing_id}")
    def pair_status(pairing_id: str) -> dict[str, Any]:
        return engine.pairing.status(pairing_id)

    @router.post("/pair/approve")
    def pair_approve(request: Request, body: PairApproveBody) -> dict[str, Any]:
        authenticate_http(request, settings, engine.devices)
        require_local(request, settings)
        pairing = engine.pairing.approve(body.pairingId, body.verifyCode)
        engine.audit.record(
            actor="mac",
            action="pair.approve",
            argv=["pair", "approve"],
            project=None,
            result="ok",
            detail={"pairingId": pairing.pairing_id, "deviceId": pairing.device_id},
        )
        engine.connections.broadcast(
            {"type": "pair.approved", "pairingId": pairing.pairing_id, "deviceId": pairing.device_id}
        )
        return {"pairingId": pairing.pairing_id, "state": pairing.state, "deviceId": pairing.device_id}

    @router.post("/pair/deny")
    def pair_deny(request: Request, body: PairDenyBody) -> dict[str, Any]:
        authenticate_http(request, settings, engine.devices)
        require_local(request, settings)
        pairing = engine.pairing.deny(body.pairingId)
        engine.audit.record(
            actor="mac",
            action="pair.deny",
            argv=["pair", "deny"],
            project=None,
            result="ok",
            detail={"pairingId": pairing.pairing_id},
        )
        return {"pairingId": pairing.pairing_id, "state": pairing.state}

    @router.get("/pair/pending")
    def pair_pending(request: Request) -> dict[str, Any]:
        authenticate_http(request, settings, engine.devices)
        require_local(request, settings)
        return {"items": engine.pairing.pending()}

    # ---- 设备 -----------------------------------------------------------
    @router.get("/devices")
    def devices(context: AuthContext = Depends(auth)) -> dict[str, Any]:
        return {"items": engine.devices.list()}

    @router.post("/devices/{device_id}/revoke")
    def revoke_device(device_id: str, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        require_writable(context)
        revoke = engine.devices.revoke(device_id)
        engine.audit.record(
            actor="mac",
            action="device.revoke",
            argv=["devices", "revoke", device_id],
            project=None,
            result="ok" if revoke else "error",
            detail={"deviceId": device_id},
        )
        return {"deviceId": device_id, "revoked": revoke}

    # ---- 项目 -----------------------------------------------------------
    @router.get("/projects")
    def list_projects(context: AuthContext = Depends(auth)) -> dict[str, Any]:
        return {"items": engine.workspace.list(), "runtimes": engine.supervisor.list()}

    @router.post("/projects")
    def create_project(body: ProjectBody, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        require_writable(context)
        project = engine.workspace.register(body.path)
        runtime = engine.supervisor.register(project.path)
        engine.audit.record(
            actor=context.device_kind or "mac",
            action="project.open",
            argv=["projects", "open", str(project.path)],
            project=project.project_id,
            result="ok",
        )
        return {"project": project.to_dict() if hasattr(project, "to_dict") else {
            "projectId": project.project_id,
            "name": project.name,
            "path": str(project.path),
        }, "runtime": runtime.status()}

    # ---- 会话 -----------------------------------------------------------
    @router.get("/sessions")
    def list_sessions(keyword: str | None = None, limit: int = 200, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        sessions = engine.sessions.list_sessions(keyword, limit=limit)
        return {"items": [session.to_dict() for session in sessions], "root": str(engine.sessions.root)}

    @router.get("/sessions/{session_id}")
    def session_transcript(session_id: str, limit: int = 500, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        return engine.sessions.read_transcript(session_id, limit=limit)

    @router.get("/sessions/{session_id}/tree")
    def session_tree(session_id: str, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        """会话条目树（/tree）：只读解析 .jsonl 的 id / parentId 链。"""
        return engine.sessions.read_tree(session_id)

    def _active_runtime(session_id: str) -> Any:
        """取「当前打开」的 runtime：rename/export/stats/fork/clone/share 都只作用于活动会话。

        两段式：先比对 runtime 已记录的 ``session_id``（纯读字段，零副作用），
        没命中再走 ``current_session_id()`` 给「ID 尚未由 pi 事件回填」的情况兜一次。
        """
        runtimes = engine.supervisor.runtimes()
        for runtime in runtimes:
            if runtime.session_id == session_id:
                return runtime
        for runtime in runtimes:
            if runtime.current_session_id() == session_id:
                return runtime
        raise PimacError(
            ErrorCode.SESSION_FILE_LOCKED,
            "该会话不是当前打开的会话，请先切换到该会话再操作。",
            details={"sessionId": session_id},
        )

    @router.post("/sessions/{session_id}/rename")
    async def rename_session(
        session_id: str,
        body: SessionRenameBody,
        context: AuthContext = Depends(auth),
    ) -> dict[str, Any]:
        require_writable(context)
        name = body.name.strip()
        if not name:
            raise PimacError(ErrorCode.BAD_REQUEST, "会话名称不能为空。")
        runtime = _active_runtime(session_id)
        result = await asyncio.to_thread(runtime.rename_session, name)
        # pi 的 set_session_name 只改内存态；未 flush 的会话不会落盘，列表就永远读不到
        # 新名字。这里补一次官方格式的 session_info 追加，保证「重命名」可被列表看到。
        persisted = await asyncio.to_thread(engine.sessions.append_session_name, session_id, name)
        return {"sessionId": session_id, "name": name, "result": result, "persisted": persisted}

    @router.post("/sessions/{session_id}/export")
    async def export_session(
        session_id: str,
        body: SessionExportBody | None = Body(default=None),
        context: AuthContext = Depends(auth),
    ) -> dict[str, Any]:
        require_writable(context)
        runtime = _active_runtime(session_id)
        payload = body or SessionExportBody()
        output_path = resolve_export_path(runtime.project.path, payload.path)
        return await asyncio.to_thread(runtime.export_html, output_path)

    @router.get("/sessions/{session_id}/stats")
    async def session_stats(session_id: str, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        runtime = _active_runtime(session_id)
        return await asyncio.to_thread(runtime.session_stats)

    @router.post("/sessions/{session_id}/fork")
    async def fork_session(
        session_id: str,
        body: SessionForkBody,
        context: AuthContext = Depends(auth),
    ) -> dict[str, Any]:
        require_writable(context)
        runtime = _active_runtime(session_id)
        return await asyncio.to_thread(runtime.fork_session, body.entryId)

    @router.post("/sessions/{session_id}/clone")
    async def clone_session(session_id: str, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        require_writable(context)
        runtime = _active_runtime(session_id)
        return await asyncio.to_thread(runtime.clone_session)

    @router.post("/sessions/{session_id}/share")
    async def share_session(
        session_id: str,
        body: SessionShareBody | None = Body(default=None),
        context: AuthContext = Depends(auth),
    ) -> dict[str, Any]:
        require_writable(context)
        runtime = _active_runtime(session_id)
        payload = body or SessionShareBody()
        return await asyncio.to_thread(runtime.share_session, payload.description, upload=payload.upload)

    @router.post("/sessions/{session_id}/delete")
    async def delete_session(session_id: str, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        require_writable(context)
        # 当前打开的会话拒绝删除（PRD §7.2）；判断前先纯读比对，避免为看一眼状态拉起 pi
        runtimes = engine.supervisor.runtimes()
        if any(runtime.session_id == session_id for runtime in runtimes) or any(
            runtime.current_session_id() == session_id for runtime in runtimes
        ):
            raise PimacError(
                ErrorCode.SESSION_FILE_LOCKED,
                "该会话当前处于打开状态，请先切换到其他会话再删除。",
                details={"sessionId": session_id},
            )
        result = await asyncio.to_thread(engine.sessions.delete, session_id)
        engine.audit.record(
            actor=context.device_kind or "mac",
            action="session.delete",
            argv=["sessions", "delete", session_id],
            project=None,
            result="ok",
            detail=result,
        )
        return result

    @router.get("/sessions-trash")
    def session_trash(context: AuthContext = Depends(auth)) -> dict[str, Any]:
        # stats 是新增字段（评审 P3）：客户端可用它提示"回收站已超限，建议清理"，
        # 不读这个字段的旧客户端不受影响。
        return {
            "items": engine.sessions.trash_entries(),
            "stats": engine.sessions.trash_stats(),
        }

    @router.post("/sessions-trash/collect")
    async def session_trash_collect(
        body: TrashCollectBody | None = Body(default=None),
        context: AuthContext = Depends(auth),
    ) -> dict[str, Any]:
        require_writable(context)
        payload = body or TrashCollectBody()
        result = await asyncio.to_thread(
            engine.sessions.collect_trash,
            dry_run=payload.dryRun,
            max_age_days=payload.maxAgeDays,
            max_entries=payload.maxEntries,
            max_bytes=payload.maxBytes,
        )
        engine.audit.record(
            actor=context.device_kind or "mac",
            action="sessions.trash.collect",
            argv=[
                "sessions",
                "trash",
                "collect",
                f"--dry-run={str(payload.dryRun).lower()}",
                f"--max-age-days={payload.maxAgeDays}",
            ],
            project=None,
            result="ok",
            detail={
                "dryRun": result["dryRun"],
                "removedCount": result["removedCount"],
                "freedBytes": result["freedBytes"],
            },
        )
        return result

    # ---- 文件 -----------------------------------------------------------
    @router.get("/fs/list")
    def fs_list(projectId: str, path: str = "", limit: int = 500, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        return engine.workspace.list_files(projectId, path, limit=limit)

    @router.get("/fs/file")
    def fs_file(projectId: str, path: str, download: bool = False, context: AuthContext = Depends(auth)) -> Response:
        payload = engine.workspace.read_file(projectId, path)
        disposition = "attachment" if download else "inline"
        return Response(
            content=payload["data"],
            media_type=payload["mime"],
            headers={
                "Content-Disposition": f'{disposition}; filename="{Path(payload["path"]).name}"',
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            },
        )

    @router.get("/fs/excluded")
    def fs_excluded(context: AuthContext = Depends(auth)) -> dict[str, Any]:
        return {"items": sorted(EXCLUDED_DIRS)}

    @router.post("/fs/reveal")
    def fs_reveal(body: FsRevealBody, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        """在 Finder 中定位文件（或 ``open=True`` 用默认程序打开）。"""
        require_writable(context)
        return engine.workspace.reveal(
            body.projectId,
            body.path,
            open_file=body.open,
            actor=context.device_kind or "mac",
        )

    # ---- git ------------------------------------------------------------
    @router.get("/git/changes")
    def git_changes(projectId: str, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        return engine.workspace.git_changes(projectId)

    @router.get("/git/diff")
    def git_diff(
        projectId: str,
        path: str | None = None,
        staged: bool = False,
        context: AuthContext = Depends(auth),
    ) -> dict[str, Any]:
        return engine.workspace.git_diff(projectId, path, staged=staged)

    @router.get("/git/worktrees")
    def git_worktrees(projectId: str, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        return engine.workspace.worktree_list(projectId)

    @router.post("/git/worktrees")
    def git_worktree_add(body: WorktreeAddBody, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        """新建 worktree 并登记为独立项目（= 独立 pi 进程，可并行跑会话）。"""
        require_writable(context)
        result = engine.workspace.worktree_add(
            body.projectId,
            body.branch,
            body.path,
            actor=context.device_kind or "mac",
        )
        project = engine.workspace.register(result["path"])
        runtime = engine.supervisor.register(project.path)
        result["project"] = {"projectId": project.project_id, "name": project.name, "path": str(project.path)}
        result["runtime"] = runtime.status()
        return result

    @router.post("/git/worktrees/remove")
    def git_worktree_remove(body: WorktreeRemoveBody, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        require_writable(context)
        return engine.workspace.worktree_remove(body.projectId, body.path, actor=context.device_kind or "mac")

    @router.post("/git/stage")
    def git_stage(body: GitStageBody, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        require_writable(context)
        return engine.workspace.git_stage(body.projectId, body.paths, actor=context.device_kind or "mac")

    @router.post("/git/commit")
    def git_commit(body: GitCommitBody, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        require_writable(context)
        return engine.workspace.git_commit(
            body.projectId,
            body.message,
            body.paths,
            actor=context.device_kind or "mac",
        )

    @router.post("/git/revert")
    def git_revert(body: GitRevertBody, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        require_writable(context)
        return engine.workspace.git_revert(body.projectId, body.path, actor=context.device_kind or "mac")

    @router.get("/git/branches")
    def git_branches(projectId: str, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        return engine.workspace.git_branches(projectId)

    @router.get("/git/log")
    def git_log(projectId: str, limit: int = 20, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        return engine.workspace.git_log(projectId, limit=limit)

    @router.post("/git/checkout")
    def git_checkout(body: GitCheckoutBody, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        """切换分支：工作区有未提交改动（含未跟踪文件）时拒绝（``GIT_WORKTREE_DIRTY``）。"""
        require_writable(context)
        return engine.workspace.git_checkout(
            body.projectId,
            body.branch,
            create=body.create,
            actor=context.device_kind or "mac",
        )

    # ---- 后台任务（B5 扩展契约，PiCore 本地执行）------------------------
    @router.get("/tasks")
    def tasks_list(projectId: str | None = None, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        return engine.tasks.list(projectId)

    @router.post("/tasks")
    def tasks_start(body: TaskStartBody, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        require_writable(context)
        return engine.tasks.start(
            body.projectId,
            body.argv,
            title=body.title,
            actor=context.device_kind or "mac",
        )

    @router.get("/tasks/{task_id}")
    def tasks_get(task_id: str, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        return engine.tasks.get(task_id)

    @router.post("/tasks/{task_id}/cancel")
    def tasks_cancel(task_id: str, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        require_writable(context)
        return engine.tasks.cancel(task_id, actor=context.device_kind or "mac")

    # ---- 用量汇总（会话文件账本，只读）----------------------------------
    @router.get("/usage/summary")
    def usage_summary(days: int = usage_agg.DEFAULT_DAYS, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        return usage_agg.summarize_usage(engine.sessions.root, days=days)

    @router.get("/usage/export")
    def usage_export(
        days: int = usage_agg.DEFAULT_DAYS,
        format: str = "json",
        context: AuthContext = Depends(auth),
    ) -> Response:
        """导出用量：``csv`` = 按日明细表，``json`` = 与 summary 同构的完整快照。"""
        if format not in ("csv", "json"):
            raise PimacError(ErrorCode.BAD_REQUEST, "format 只能是 csv 或 json。", details={"format": format})
        summary = usage_agg.summarize_usage(engine.sessions.root, days=days)
        if format == "csv":
            content = usage_agg.usage_csv(summary)
            media_type = "text/csv; charset=utf-8"
        else:
            content = json.dumps(summary, ensure_ascii=False, indent=2)
            media_type = "application/json; charset=utf-8"
        filename = f"pimac-usage-{summary['endDate']}.{format}"
        return Response(
            content=content,
            media_type=media_type,
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            },
        )

    # ---- 轮次检查点 -----------------------------------------------------
    @router.get("/checkpoints")
    def checkpoints(projectId: str, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        return engine.workspace.checkpoint_list(projectId)

    @router.post("/checkpoints/restore")
    def checkpoint_restore(body: CheckpointRestoreBody, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        require_writable(context)
        return engine.checkpoint_restore(
            body.projectId,
            body.checkpointId,
            force=body.force,
            actor=context.device_kind or "mac",
        )

    @router.delete("/checkpoints/{checkpoint_id}")
    def checkpoint_delete(
        checkpoint_id: str,
        projectId: str,
        context: AuthContext = Depends(auth),
    ) -> dict[str, Any]:
        """删除单个检查点 ref：用户手动清理旧快照的入口（历史无此能力，只能等仓库膨胀）。"""
        require_writable(context)
        return engine.checkpoint_delete(projectId, checkpoint_id, actor=context.device_kind or "mac")

    # ---- 跨会话收件箱 ---------------------------------------------------
    @router.post("/runtimes/restart")
    def restart_runtime(body: RuntimeRestartBody, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        """显式重启该项目的 pi 进程：崩溃后不必靠发消息才能恢复。"""
        require_writable(context)
        runtime = engine.supervisor.find(body.projectId)
        if runtime is None:
            raise PimacError(
                ErrorCode.PROJECT_NOT_FOUND,
                "项目未登记或 runtime 不存在。",
                details={"projectId": body.projectId},
            )
        return runtime.restart(
            reason=f"restart-by-{context.device_kind or 'mac'}",
            actor=context.device_kind or "mac",
        )

    @router.get("/inbox")
    def inbox(context: AuthContext = Depends(auth)) -> dict[str, Any]:
        """需要人处理的待办：待审批权限 + 崩溃的 runtime + 正在跑的 runtime。

        ``count`` 是「需要人动手」的条数（待审批 + 崩溃），不含 ``busy``——正在跑的
        会话只是状态展示，把它算进红点会让人点进去发现无事可做。分项另有 ``counts``。
        """
        pending_permissions = [item.to_dict() for item in engine.permissions.pending()]
        runtimes = engine.supervisor.list()
        crashed = [item for item in runtimes if item.get("state") == "crashed"]
        busy = [item for item in runtimes if item.get("state") == "busy"]
        counts = {
            "permissions": len(pending_permissions),
            "crashed": len(crashed),
            "busy": len(busy),
        }
        return {
            "permissions": pending_permissions,
            "crashed": crashed,
            "busy": busy,
            "counts": counts,
            "count": counts["permissions"] + counts["crashed"],
        }

    # ---- 权限卡片 -------------------------------------------------------
    @router.get("/permissions")
    def permissions(projectId: str | None = None, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        return {"items": [item.to_dict() for item in engine.permissions.pending(projectId)]}

    @router.post("/permissions/{permission_id}/answer")
    async def answer_permission(
        permission_id: str,
        body: PermissionAnswerBody,
        context: AuthContext = Depends(auth),
    ) -> dict[str, Any]:
        require_writable(context)
        decision: dict[str, Any] = body.model_dump(exclude_none=True)
        request = engine.permissions.answer(permission_id, decision)
        runtime = engine.supervisor.find(request.project_id)
        if runtime is not None:
            await asyncio.to_thread(runtime.deliver_permission, request)
        return request.to_dict()

    @router.post("/permissions/{permission_id}/close")
    def close_permission(permission_id: str, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        require_writable(context)
        request = engine.permissions.close(permission_id, reason="user-closed")
        return request.to_dict()

    # ---- 审计与翻译 -----------------------------------------------------
    @router.get("/audit")
    def audit_tail(limit: int = 100, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        return {"items": engine.audit.tail(limit)}

    @router.get("/translate/rules")
    def translate_rules(context: AuthContext = Depends(auth)) -> dict[str, Any]:
        return {"count": rule_count()}

    @router.post("/translate")
    def translate(body: TranslateBody, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        return translate_command(body.command)

    # ---- API Key（评审修正 B8：只存引用 + 受限注入）--------------------
    @router.put("/secrets")
    def put_secret(
        request: Request,
        body: SecretBody,
        context: AuthContext = Depends(auth),
    ) -> dict[str, Any]:
        # 双闸门：token 认证（依赖注入）+ 必须本机直连（任一代理头即拒绝）
        require_local(request, settings)
        require_writable(context)
        return engine.store_secret(body.name, body.value, actor=_secret_actor(context))

    @router.get("/secrets")
    def list_secrets(request: Request, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        require_local(request, settings)
        # secret 型只回 ``***`` + 尾 4 位；config 型（端点 / api version 等）回明文，
        # 否则用户没法确认 key 会被发到哪个域名。见 ``SecretStore.snapshot``。
        items = engine.secret_snapshot()
        return {"items": items, "count": len(items)}

    @router.post("/secrets/probe")
    async def probe_secret(
        request: Request,
        body: SecretProbeBody,
        context: AuthContext = Depends(auth),
    ) -> dict[str, Any]:
        """测试一个密钥能不能连通。只发 GET，不消耗模型额度。

        端点来自 ``probes.PROBE_TARGETS`` 常量表，**不接受客户端传 URL**，
        因此没有 SSRF 面；判定口径见 ``probes`` 模块文档。
        """
        require_local(request, settings)
        # 探活会主动外联，按写操作处理：只读模式下不给用。
        require_writable(context)
        return await asyncio.to_thread(
            engine.probe_secret, body.name, body.value, actor=_secret_actor(context)
        )

    @router.get("/providers")
    def list_providers(request: Request, context: AuthContext = Depends(auth)) -> dict[str, Any]:
        """客户端渲染用的 provider 清单（键名 + 分类，不含任何值）。"""
        require_local(request, settings)
        groups = provider_catalog()
        return {"providers": groups, "count": len(groups)}

    @router.delete("/secrets/{name}")
    def delete_secret(
        name: str,
        request: Request,
        context: AuthContext = Depends(auth),
    ) -> dict[str, Any]:
        require_local(request, settings)
        require_writable(context)
        return engine.remove_secret(name, actor=_secret_actor(context))

    return router


# --------------------------------------------------------------------------
# 应用装配
# --------------------------------------------------------------------------
SAFE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline'; connect-src 'self' ws: wss:; font-src 'self' data:; "
        "object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    ),
}


def create_app(engine, *, manage_lifecycle: bool = True):
    """组装 FastAPI 应用。

    ``manage_lifecycle=True`` 时由 uvicorn/test client 触发 ``engine.start()`` /
    ``engine.stop()``；测试里若需要手工管理可传 False。
    """
    from contextlib import asynccontextmanager

    from fastapi import FastAPI
    from fastapi.exceptions import RequestValidationError
    from fastapi.responses import JSONResponse
    from starlette.exceptions import HTTPException as StarletteHTTPException

    from .static import create_static_router
    from .ws import create_ws_router

    @asynccontextmanager
    async def lifespan(_: Any):
        if manage_lifecycle:
            engine.start()
        try:
            yield
        finally:
            if manage_lifecycle:
                engine.stop()

    app = FastAPI(
        title="PiCore",
        version=SERVER_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.engine = engine
    app.state.connections = engine.connections

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        for key, value in SAFE_HEADERS.items():
            response.headers.setdefault(key, value)
        return response

    @app.exception_handler(PimacError)
    async def handle_pimac_error(_: Request, exc: PimacError) -> JSONResponse:
        return JSONResponse(exc.to_http(), status_code=exc.http_status)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        error = PimacError(
            ErrorCode.BAD_REQUEST,
            "请求参数不合法。",
            details={"errors": exc.errors()[:5]},
        )
        return JSONResponse(error.to_http(), status_code=error.http_status)

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = ErrorCode.NOT_FOUND if exc.status_code == 404 else ErrorCode.BAD_REQUEST
        error = PimacError(code, str(exc.detail), details={"status": exc.status_code})
        return JSONResponse(error.to_http(), status_code=exc.status_code)

    app.include_router(create_http_router(engine))
    app.include_router(create_ws_router(app_state=app.state))
    app.include_router(create_static_router())
    return app
