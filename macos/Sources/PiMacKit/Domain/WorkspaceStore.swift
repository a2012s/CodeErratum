import Foundation

/// 工作区状态（项目 / 会话列表 / Changes / Files 浏览）。
///
/// 所有数据都来自 PiCore HTTP 接口，客户端不做本地索引，也不缓存磁盘内容。
/// 只读约束：这里没有任何写文件、删工作区文件、执行命令的方法。会话操作
/// （重命名 / 导出 / 压缩 / 删除 / 分叉 / 分享）只作用于会话元数据与会话文件，
/// 且全部委托给 PiCore，客户端不直接碰磁盘。
@MainActor
public final class WorkspaceStore: ObservableObject {

    public enum LoadState: Equatable, Sendable {
        case idle
        case loading
        case loaded
        case failed(String)

        public var isLoading: Bool { self == .loading }
        public var errorText: String? {
            if case .failed(let message) = self { return message }
            return nil
        }
    }

    @Published public private(set) var projects: [ProjectRecord] = []
    @Published public private(set) var sessions: [SessionSummary] = []
    @Published public private(set) var sessionsRoot: String?
    /// 会话搜索关键词（服务端按标题/路径过滤）。
    @Published public private(set) var sessionKeyword: String = ""
    @Published public private(set) var changes: [GitChange] = []
    @Published public private(set) var entries: [FileEntry] = []
    @Published public private(set) var currentPath: String = ""
    @Published public private(set) var openFile: OpenFile?
    @Published public private(set) var selectedDiff: GitDiffPayload?
    /// 轮次检查点（每轮 prompt 前自动打的工作树快照）。
    @Published public private(set) var checkpoints: [CheckpointRecord] = []
    /// 并行工作树（git worktree）。
    @Published public private(set) var worktrees: [WorktreeInfo] = []
    /// 当前分支与本地分支列表（`GET /api/git/branches`）。
    @Published public private(set) var branches: GitBranchesPayload?
    /// 当前 HEAD 的提交历史（`GET /api/git/log`）。
    @Published public private(set) var gitLog: [GitCommitEntry] = []
    /// 用量汇总：全局会话账本，不随项目切换；`usageDays` 为当前统计窗口。
    @Published public private(set) var usageDays: Int = 30
    @Published public private(set) var usageSummary: UsageSummary?
    @Published public private(set) var usageExportError: String?

    @Published public private(set) var projectsState: LoadState = .idle
    @Published public private(set) var sessionsState: LoadState = .idle
    @Published public private(set) var changesState: LoadState = .idle
    @Published public private(set) var filesState: LoadState = .idle
    @Published public private(set) var checkpointsState: LoadState = .idle
    @Published public private(set) var gitHistoryState: LoadState = .idle
    @Published public private(set) var usageState: LoadState = .idle

    /// 变更操作（暂存 / 提交 / 还原 / 检查点 / worktree）进行中的标签与最近错误。
    @Published public private(set) var changesActionInFlight: String?
    @Published public private(set) var lastChangesError: String?
    /// 检查点回退待确认的覆盖冲突（有未提交改动），非空时 UI 弹二次确认。
    @Published public private(set) var restoreConflict: CheckpointRestoreConflict?
    /// 最近一次回退后仍留在工作区的未跟踪文件数：它们不在检查点里，回退不会删，
    /// UI 必须提示，否则用户会以为工作树已经「完全回到那一刻」。
    @Published public private(set) var lastRestoreUntrackedCount: Int = 0

    public var isChangesActionBusy: Bool { changesActionInFlight != nil }

    @Published public var selectedProjectId: String? {
        didSet {
            guard oldValue != selectedProjectId else { return }
            openFile = nil
            selectedDiff = nil
            entries = []
            changes = []
            checkpoints = []
            worktrees = []
            branches = nil
            gitLog = []
            gitHistoryState = .idle
            currentPath = ""
            restoreConflict = nil
            lastRestoreUntrackedCount = 0
        }
    }

    @Published public var selectedSessionId: String?

    public struct OpenFile: Sendable, Equatable {
        public let path: String
        public let mimeType: String
        public let text: String?
        public let byteCount: Int

        public var isBinary: Bool { text == nil }
    }

    private var client: PiCoreHTTPClient?

    public init() {}

    public var selectedProject: ProjectRecord? {
        guard let selectedProjectId else { return projects.first }
        return projects.first { $0.projectId == selectedProjectId } ?? projects.first
    }

    /// 连接就绪后注入 HTTP 客户端（token 可能是刚读到的）。
    public func configure(client: PiCoreHTTPClient) {
        self.client = client
    }

    private func requireClient() throws -> PiCoreHTTPClient {
        guard let client else {
            throw BridgeFailure(code: "BRIDGE_NOT_CONNECTED", message: "尚未配置 PiCore 连接。")
        }
        return client
    }

    // MARK: - 项目

    public func refreshProjects() async {
        projectsState = .loading
        do {
            let client = try requireClient()
            let items = try await client.projects()
            projects = items
            if selectedProjectId == nil { selectedProjectId = items.first?.projectId }
            projectsState = .loaded
        } catch {
            projectsState = .failed(Self.describe(error))
        }
    }

    /// 登记（打开）一个本地项目目录。WS 侧 prompt 前必须先完成登记。
    @discardableResult
    public func openProject(path: String) async -> ProjectRecord? {
        projectsState = .loading
        do {
            let client = try requireClient()
            let project = try await client.openProject(path: path)
            if let index = projects.firstIndex(where: { $0.projectId == project.projectId }) {
                projects[index] = project
            } else {
                projects.append(project)
            }
            selectedProjectId = project.projectId
            projectsState = .loaded
            return project
        } catch {
            projectsState = .failed(Self.describe(error))
            return nil
        }
    }

    public func removeProjectLocally(projectId: String) {
        projects.removeAll { $0.projectId == projectId }
        if selectedProjectId == projectId {
            selectedProjectId = projects.first?.projectId
        }
    }

    // MARK: - 会话

    public func refreshSessions() async {
        sessionsState = .loading
        do {
            let client = try requireClient()
            let keyword = sessionKeyword.isEmpty ? nil : sessionKeyword
            let result = try await client.sessions(keyword: keyword)
            sessions = result.items
            sessionsRoot = result.root
            if selectedSessionId == nil { selectedSessionId = result.items.first?.sessionId }
            sessionsState = .loaded
        } catch {
            sessionsState = .failed(Self.describe(error))
        }
    }

    /// 按关键词搜索会话（空串恢复全量）。由侧栏搜索框防抖后调用。
    public func searchSessions(keyword: String) async {
        let trimmed = keyword.trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed != sessionKeyword else { return }
        sessionKeyword = trimmed
        await refreshSessions()
    }

    public func loadTranscript(sessionId: String, limit: Int = 500) async -> TranscriptPayload? {
        do {
            let client = try requireClient()
            return try await client.transcript(sessionId: sessionId, limit: limit)
        } catch {
            sessionsState = .failed(Self.describe(error))
            return nil
        }
    }

    // MARK: - Changes

    public func refreshChanges() async {
        guard let project = selectedProject else { return }
        changesState = .loading
        do {
            let client = try requireClient()
            changes = try await client.changes(projectId: project.projectId)
            changesState = .loaded
        } catch {
            changesState = .failed(Self.describe(error))
        }
    }

    public func loadDiff(path: String?, staged: Bool = false) async {
        guard let project = selectedProject else { return }
        do {
            let client = try requireClient()
            selectedDiff = try await client.diff(projectId: project.projectId, path: path, staged: staged)
        } catch {
            changesState = .failed(Self.describe(error))
        }
    }

    // MARK: - 变更操作（暂存 / 提交 / 还原 / 定位文件）

    private func runChangesAction<T>(_ label: String, _ body: (PiCoreHTTPClient) async throws -> T) async -> T? {
        guard changesActionInFlight == nil else {
            lastChangesError = "上一个变更操作还在进行中，请稍候。"
            return nil
        }
        changesActionInFlight = label
        lastChangesError = nil
        defer { changesActionInFlight = nil }
        do {
            let client = try requireClient()
            return try await body(client)
        } catch {
            lastChangesError = Self.describe(error)
            return nil
        }
    }

    public func clearChangesError() {
        lastChangesError = nil
    }

    /// 暂存全部改动（含未跟踪文件）。
    @discardableResult
    public func stageAll() async -> Bool {
        guard let project = selectedProject else { return false }
        let files: [GitChange]? = await runChangesAction("暂存") { client in
            try await client.stage(projectId: project.projectId)
        }
        guard let files else { return false }
        changes = files
        return true
    }

    /// 提交改动（`paths` 为 nil 表示全部已暂存/未暂存改动一起提交）。
    public func commitChanges(message: String, paths: [String]? = nil) async -> GitCommitResult? {
        guard let project = selectedProject else { return nil }
        let result: GitCommitResult? = await runChangesAction("提交") { client in
            try await client.commit(projectId: project.projectId, message: message, paths: paths)
        }
        guard let result else { return nil }
        changes = result.changes?.files ?? []
        selectedDiff = nil
        await refreshCheckpoints()
        return result
    }

    /// 还原单个文件（未跟踪文件会被删除）。
    @discardableResult
    public func revertChange(path: String) async -> Bool {
        guard let project = selectedProject else { return false }
        let result: GitMutationResult? = await runChangesAction("还原") { client in
            try await client.revert(projectId: project.projectId, path: path)
        }
        guard result != nil else { return false }
        selectedDiff = nil
        await refreshChanges()
        return true
    }

    /// 在 Finder 中定位文件（`open=true` 用默认程序打开）。
    @discardableResult
    public func revealChange(path: String, open: Bool = false) async -> Bool {
        guard let project = selectedProject else { return false }
        let ok: Bool? = await runChangesAction("定位文件") { client in
            try await client.reveal(projectId: project.projectId, path: path, open: open)
            return true
        }
        return ok == true
    }

    // MARK: - 轮次检查点

    public func refreshCheckpoints() async {
        guard let project = selectedProject else { return }
        checkpointsState = .loading
        do {
            let client = try requireClient()
            checkpoints = try await client.checkpoints(projectId: project.projectId)
            checkpointsState = .loaded
        } catch {
            checkpointsState = .failed(Self.describe(error))
        }
    }

    /// 检查点回退被未提交改动挡住时的待确认信息（服务端 409 ``GIT_WORKTREE_DIRTY``）。
    ///
    /// 服务端对脏工作树是**拒绝**而不是自动覆盖：回退会把已跟踪文件的改动丢掉，
    /// 只有用户明确点了「覆盖并恢复」才带 ``force`` 重试，避免一次点击静默毁掉工作。
    public struct CheckpointRestoreConflict: Sendable, Equatable, Identifiable {
        public let checkpoint: CheckpointRecord
        public let paths: [String]

        public var id: String { checkpoint.checkpointId }
        public var label: String { checkpoint.label ?? checkpoint.checkpointId }
        public var count: Int { paths.count }

        /// 弹窗里最多列 3 条路径，其余折叠成数量。
        public var pathsPreview: String {
            let shown = paths.prefix(3).joined(separator: "\n")
            return paths.count > 3 ? "\(shown)\n…共 \(paths.count) 个文件" : shown
        }
    }

    /// 把工作树恢复到指定检查点（未跟踪文件保留）。
    ///
    /// ``force == false`` 时若工作区有未提交改动，服务端返回 409：这里不当作失败，
    /// 而是落到 ``restoreConflict`` 让 UI 弹二次确认，用户确认后再带 ``force`` 重试。
    @discardableResult
    public func restoreCheckpoint(_ checkpoint: CheckpointRecord, force: Bool = false) async -> Bool {
        guard let project = selectedProject else { return false }
        guard changesActionInFlight == nil else {
            lastChangesError = "上一个变更操作还在进行中，请稍候。"
            return false
        }
        guard let client = try? requireClient() else {
            lastChangesError = BridgeFailure.notConnected.message
            return false
        }
        changesActionInFlight = "恢复检查点"
        lastChangesError = nil
        defer { changesActionInFlight = nil }
        do {
            let result = try await client.restoreCheckpoint(
                projectId: project.projectId,
                checkpointId: checkpoint.checkpointId,
                force: force
            )
            lastRestoreUntrackedCount = result.untrackedCount ?? 0
        } catch {
            if case let failure as BridgeFailure = error,
               failure.code == "GIT_WORKTREE_DIRTY",
               !force {
                let paths = (failure.details?["paths"]?.arrayValue ?? []).compactMap { $0.stringValue }
                restoreConflict = CheckpointRestoreConflict(checkpoint: checkpoint, paths: paths)
                return false
            }
            lastChangesError = Self.describe(error)
            return false
        }
        restoreConflict = nil
        selectedDiff = nil
        await refreshChanges()
        await refreshCheckpoints()
        return true
    }

    /// 用户在「有未提交改动」弹窗里确认覆盖后重试。
    @discardableResult
    public func confirmRestoreConflict() async -> Bool {
        guard let conflict = restoreConflict else { return false }
        return await restoreCheckpoint(conflict.checkpoint, force: true)
    }

    public func clearRestoreConflict() {
        restoreConflict = nil
    }

    /// 删除一个检查点（只删 `refs/pimac/checkpoints/<id>`，不动工作树与分支历史）。
    ///
    /// 为什么需要它：每轮 prompt 前都会打点，保留策略之外的旧点由服务端自动 prune，
    /// 但「这一轮我不想留这个回退点」只能由用户手动删——此前协议里只有 list 与 restore，
    /// 客户端根本没有清理入口。
    ///
    /// 与 restore / revert 一样走 ``changesActionInFlight``：删除会改写 ref，并发操作容易撞。
    @discardableResult
    public func deleteCheckpoint(_ checkpoint: CheckpointRecord) async -> Bool {
        guard let project = selectedProject else { return false }
        guard changesActionInFlight == nil else {
            lastChangesError = "上一个变更操作还在进行中，请稍候。"
            return false
        }
        guard let client = try? requireClient() else {
            lastChangesError = BridgeFailure.notConnected.message
            return false
        }
        changesActionInFlight = "删除检查点"
        lastChangesError = nil
        defer { changesActionInFlight = nil }
        do {
            _ = try await client.deleteCheckpoint(
                projectId: project.projectId,
                checkpointId: checkpoint.checkpointId
            )
        } catch {
            lastChangesError = Self.describe(error)
            return false
        }
        await refreshCheckpoints()
        return true
    }

    // MARK: - worktree 并行工作区

    public func refreshWorktrees() async {
        guard let project = selectedProject else { return }
        do {
            let client = try requireClient()
            worktrees = try await client.worktrees(projectId: project.projectId)
        } catch {
            // 非 git 仓库时静默（界面按空列表处理）
            worktrees = []
        }
    }

    /// 新建 worktree 并登记为独立项目（每个项目一个 pi 进程，可并行跑会话）。
    public func addWorktree(branch: String) async -> WorktreeAddResult? {
        guard let project = selectedProject else { return nil }
        let result: WorktreeAddResult? = await runChangesAction("创建 worktree") { client in
            try await client.addWorktree(projectId: project.projectId, branch: branch)
        }
        guard let result else { return nil }
        await refreshProjects()
        await refreshWorktrees()
        return result
    }

    /// 移除 worktree（有未提交改动时服务端拒绝，不加 --force）。
    @discardableResult
    public func removeWorktree(_ worktree: WorktreeInfo) async -> Bool {
        guard let project = selectedProject else { return false }
        let ok: Bool? = await runChangesAction("移除 worktree") { client in
            try await client.removeWorktree(projectId: project.projectId, path: worktree.path)
            return true
        }
        guard ok == true else { return false }
        await refreshProjects()
        await refreshWorktrees()
        return true
    }

    // MARK: - 分支切换与提交历史

    /// 刷新分支列表。非 git 仓库时按「没有分支」处理（不弹错，改动页签照常可用）。
    public func refreshBranches() async {
        guard let project = selectedProject else { return }
        do {
            let client = try requireClient()
            branches = try await client.branches(projectId: project.projectId)
        } catch {
            branches = nil
        }
    }

    public func refreshGitLog(limit: Int = 20) async {
        guard let project = selectedProject else { return }
        gitHistoryState = .loading
        do {
            let client = try requireClient()
            let payload = try await client.gitLog(projectId: project.projectId, limit: limit)
            gitLog = payload.commits ?? []
            gitHistoryState = .loaded
        } catch {
            gitLog = []
            gitHistoryState = .failed(Self.describe(error))
        }
    }

    /// 进入历史页签时一次拉齐：分支列表 + 提交历史。
    public func refreshGitHistory() async {
        await refreshBranches()
        await refreshGitLog()
    }

    /// 切换本地分支（`create=true` 新建并切换）。
    ///
    /// 工作区有未提交改动（含未跟踪文件）时服务端回 409 `GIT_WORKTREE_DIRTY` 并拒绝：
    /// 这里把错误原样落到 `lastChangesError`，调用方按失败提示，不能当成功。
    @discardableResult
    public func checkoutBranch(_ branch: String, create: Bool = false) async -> Bool {
        guard let project = selectedProject else { return false }
        let name = branch.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty else {
            lastChangesError = "分支名不能为空。"
            return false
        }
        let payload: GitBranchesPayload? = await runChangesAction(create ? "新建分支" : "切换分支") { client in
            try await client.checkout(projectId: project.projectId, branch: name, create: create)
        }
        guard let payload else { return false }
        branches = payload
        selectedDiff = nil
        await refreshChanges()
        await refreshGitLog()
        return true
    }

    // MARK: - 用量汇总（全局会话账本）

    public func refreshUsage(days: Int? = nil) async {
        if let days { usageDays = days }
        usageState = .loading
        do {
            let client = try requireClient()
            usageSummary = try await client.usageSummary(days: usageDays)
            usageState = .loaded
        } catch {
            usageState = .failed(Self.describe(error))
        }
    }

    /// 导出用量（csv / json）。失败时把原因落到 `usageExportError`，不清掉当前面板数据。
    public func exportUsage(format: String) async -> (data: Data, filename: String)? {
        usageExportError = nil
        do {
            let client = try requireClient()
            return try await client.usageExport(days: usageDays, format: format)
        } catch {
            usageExportError = Self.describe(error)
            return nil
        }
    }

    // MARK: - Files（只读浏览）

    public func listFiles(path: String = "") async {
        guard let project = selectedProject else { return }
        filesState = .loading
        do {
            let client = try requireClient()
            let payload = try await client.listFiles(projectId: project.projectId, path: path)
            entries = (payload.entries ?? []).sorted { lhs, rhs in
                if lhs.isDirectory != rhs.isDirectory { return lhs.isDirectory }
                return lhs.name.localizedStandardCompare(rhs.name) == .orderedAscending
            }
            currentPath = payload.path ?? path
            filesState = .loaded
        } catch {
            filesState = .failed(Self.describe(error))
        }
    }

    public func enterDirectory(_ entry: FileEntry) async {
        guard entry.isDirectory else {
            await openFile(entry)
            return
        }
        await listFiles(path: entry.path)
    }

    public func goUp() async {
        guard !currentPath.isEmpty else { return }
        var components = currentPath.split(separator: "/").map(String.init)
        if !components.isEmpty { components.removeLast() }
        await listFiles(path: components.joined(separator: "/"))
    }

    public func openFile(_ entry: FileEntry) async {
        await openFile(path: entry.path)
    }

    public func openFile(path: String) async {
        guard let project = selectedProject else { return }
        do {
            let client = try requireClient()
            let content = try await client.fileContent(projectId: project.projectId, path: path)
            openFile = OpenFile(
                path: content.path,
                mimeType: content.mimeType,
                text: content.isImage ? nil : content.text,
                byteCount: content.data.count
            )
        } catch {
            filesState = .failed(Self.describe(error))
        }
    }

    public func closeFile() {
        openFile = nil
    }

    // MARK: - 会话操作（右键菜单一期）
    //
    // 统一约定：返回 `nil` 表示失败，失败原因写进 `lastSessionActionError`，
    // 由 UI 决定用 toast 还是 alert 呈现；成功路径自己刷新会话列表。

    /// 会话操作进行中的标记（用于菜单项显示进度并防重复点击）。
    @Published public private(set) var sessionActionInFlight: String?
    @Published public private(set) var lastSessionActionError: String?

    public var isSessionActionBusy: Bool { sessionActionInFlight != nil }

    private func beginSessionAction(_ label: String) throws -> PiCoreHTTPClient {
        let client = try requireClient()
        sessionActionInFlight = label
        lastSessionActionError = nil
        return client
    }

    private func endSessionAction() {
        sessionActionInFlight = nil
    }

    @discardableResult
    private func runSessionAction<T>(_ label: String, _ body: (PiCoreHTTPClient) async throws -> T) async -> T? {
        do {
            let client = try beginSessionAction(label)
            defer { endSessionAction() }
            return try await body(client)
        } catch {
            lastSessionActionError = Self.describe(error)
            return nil
        }
    }

    public func clearSessionActionError() {
        lastSessionActionError = nil
    }

    /// 重命名当前会话（只对活动会话有效）。
    @discardableResult
    public func renameSession(sessionId: String, name: String) async -> Bool {
        let result: SessionRenameResult? = await runSessionAction("重命名") { client in
            try await client.renameSession(sessionId: sessionId, name: name)
        }
        guard result != nil else { return false }
        await refreshSessions()
        return true
    }

    /// 导出为 HTML。返回落盘路径；失败返回 nil。
    public func exportSession(sessionId: String, path: String? = nil) async -> String? {
        let result: SessionExportResult? = await runSessionAction("导出") { client in
            try await client.exportSession(sessionId: sessionId, path: path)
        }
        guard let path = result?.path, !path.isEmpty else {
            if result != nil { lastSessionActionError = "导出完成但没有返回文件路径。" }
            return nil
        }
        return path
    }

    public func sessionStats(sessionId: String) async -> SessionStats? {
        let result: SessionStatsResult? = await runSessionAction("统计") { client in
            try await client.sessionStats(sessionId: sessionId)
        }
        return result?.stats
    }

    /// 分叉：成功后 PiCore 已切到新会话，这里同步刷新列表并返回新会话 ID。
    public func forkSession(sessionId: String, entryId: String) async -> String? {
        let result: SessionBranchResult? = await runSessionAction("分叉") { client in
            try await client.forkSession(sessionId: sessionId, entryId: entryId)
        }
        guard let result else { return nil }
        if result.cancelled == true { return nil }
        await refreshSessions()
        if let newId = result.sessionId {
            selectedSessionId = newId
            return newId
        }
        return nil
    }

    /// 克隆：整段会话复制为新会话。
    public func cloneSession(sessionId: String) async -> String? {
        let result: SessionBranchResult? = await runSessionAction("克隆") { client in
            try await client.cloneSession(sessionId: sessionId)
        }
        guard let result, result.cancelled != true else { return nil }
        await refreshSessions()
        if let newId = result.sessionId {
            selectedSessionId = newId
            return newId
        }
        return nil
    }

    /// 会话条目树（只读，任何会话都能查）。
    public func sessionTree(sessionId: String) async -> SessionTreePayload? {
        await runSessionAction("读取条目树") { client in
            try await client.sessionTree(sessionId: sessionId)
        }
    }

    /// 删除：服务端把会话文件移进回收站，不物理删除。
    @discardableResult
    public func deleteSession(sessionId: String) async -> Bool {
        let ok: Bool? = await runSessionAction("删除") { client in
            try await client.deleteSession(sessionId: sessionId)
            return true
        }
        guard ok == true else { return false }
        if selectedSessionId == sessionId { selectedSessionId = nil }
        await refreshSessions()
        return true
    }

    // MARK: - 会话回收站（`_trash`：只读 + 清理）
    //
    // 与「会话操作」分开维护状态：回收站不针对某个会话，也不该被会话菜单的忙碌标记卡住。
    // 唯一会动磁盘的路径是 `collectTrash()`，且必须先用 `previewTrashCollect()` 拿预览，
    // 由界面二次确认后才允许真删。

    @Published public private(set) var trashEntries: [TrashEntry] = []
    @Published public private(set) var trashStats: TrashStats?
    @Published public private(set) var trashState: LoadState = .idle
    /// 最近一次 dryRun 预览（真删按钮据此解锁；真删成功后清空）。
    @Published public private(set) var trashPreview: TrashCollectResult?
    /// 最近一次真删结果（用于界面回执）。
    @Published public private(set) var trashLastCollect: TrashCollectResult?
    @Published public private(set) var trashInFlight: Bool = false
    @Published public private(set) var lastTrashError: String?

    public var isTrashBusy: Bool { trashInFlight }

    /// 拉取回收站快照。条目按 mtime 升序（最旧在前），与后端「先删最旧」的规则一致。
    public func refreshTrash() async {
        trashState = .loading
        do {
            let client = try requireClient()
            let payload = try await client.trash()
            trashEntries = (payload.items ?? []).sorted {
                ($0.updatedAt ?? 0, $0.path) < ($1.updatedAt ?? 0, $1.path)
            }
            trashStats = payload.stats
            trashState = .loaded
        } catch {
            trashState = .failed(Self.describe(error))
        }
    }

    /// dryRun 预览：只回报「将删哪些」，磁盘无变化。
    @discardableResult
    public func previewTrashCollect() async -> TrashCollectResult? {
        let result = await runTrashAction { client in
            try await client.collectTrash(dryRun: true)
        }
        guard let result else { return nil }
        // 预览不是真删，旧的完成回执要清掉，免得界面同时显示两条结论。
        trashLastCollect = nil
        trashPreview = result
        return result
    }

    /// 真删（`dryRun: false`）。只清 `_trash` 内的文件，活动会话不受影响。
    @discardableResult
    public func collectTrash() async -> TrashCollectResult? {
        let result = await runTrashAction { client in
            try await client.collectTrash(dryRun: false)
        }
        guard let result else { return nil }
        trashPreview = nil
        trashLastCollect = result
        if let stats = result.stats { trashStats = stats }
        await refreshTrash()
        return result
    }

    /// 清掉预览 / 回执 / 错误（关窗或手动刷新时调用）。
    public func clearTrashFeedback() {
        trashPreview = nil
        trashLastCollect = nil
        lastTrashError = nil
    }

    private func runTrashAction(_ body: (PiCoreHTTPClient) async throws -> TrashCollectResult) async -> TrashCollectResult? {
        guard !trashInFlight else { return nil }
        trashInFlight = true
        lastTrashError = nil
        defer { trashInFlight = false }
        do {
            let client = try requireClient()
            return try await body(client)
        } catch {
            lastTrashError = Self.describe(error)
            return nil
        }
    }

    // MARK: - 后台任务（B5 扩展契约，PiCore 本地执行）

    @Published public private(set) var backgroundTasks: [BackgroundTaskInfo] = []
    @Published public private(set) var tasksState: LoadState = .idle
    @Published public private(set) var tasksInFlight: Bool = false
    @Published public private(set) var lastTasksError: String?

    /// 拉取任务列表（活动加已完成，服务端按开始时间倒序）；生命周期与 PiCore 进程一致。
    public func refreshTasks() async {
        tasksState = .loading
        do {
            let client = try requireClient()
            backgroundTasks = try await client.tasks()
            tasksState = .loaded
        } catch {
            tasksState = .failed(Self.describe(error))
        }
    }

    @discardableResult
    public func startTask(projectId: String, title: String?, argv: [String]) async -> Bool {
        guard !tasksInFlight else { return false }
        tasksInFlight = true
        lastTasksError = nil
        defer { tasksInFlight = false }
        do {
            let client = try requireClient()
            _ = try await client.startTask(projectId: projectId, title: title, argv: argv)
            await refreshTasks()
            return true
        } catch {
            lastTasksError = Self.describe(error)
            return false
        }
    }

    @discardableResult
    public func cancelTask(taskId: String) async -> Bool {
        guard !tasksInFlight else { return false }
        tasksInFlight = true
        lastTasksError = nil
        defer { tasksInFlight = false }
        do {
            let client = try requireClient()
            _ = try await client.cancelTask(taskId: taskId)
            await refreshTasks()
            return true
        } catch {
            lastTasksError = Self.describe(error)
            return false
        }
    }

    // MARK: - 工具

    public static func describe(_ error: Error) -> String {
        if let failure = error as? BridgeFailure {
            return "\(failure.code)：\(failure.message)"
        }
        return error.localizedDescription
    }
}
