import Foundation

/// PiCore HTTP 客户端（会话/项目/文件/git 等"请求-响应"接口）。
///
/// 与 `BridgeClient` 分工：WebSocket 走实时流与交互，HTTP 走只读查询与登记。
public struct PiCoreHTTPClient: Sendable {
    public let baseURL: URL
    public let token: String
    private let session: URLSession

    public init(baseURL: URL, token: String, session: URLSession = .shared) {
        self.baseURL = baseURL
        self.token = token
        self.session = session
    }

    public init(bridge: BridgeConfiguration, session: URLSession = .shared) {
        self.init(baseURL: bridge.baseURL, token: bridge.token, session: session)
    }

    // MARK: - 基础请求

    private func request(path: String, query: [URLQueryItem] = [], method: String = "GET", body: Data? = nil) throws -> URLRequest {
        guard var components = URLComponents(url: baseURL.appendingPathComponent(path), resolvingAgainstBaseURL: false) else {
            throw BridgeFailure(code: "BAD_URL", message: "PiCore 地址无效。")
        }
        if !query.isEmpty { components.queryItems = query }
        guard let url = components.url else {
            throw BridgeFailure(code: "BAD_URL", message: "PiCore 地址无效。")
        }
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if let body {
            request.httpBody = body
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        request.timeoutInterval = 20
        return request
    }

    private func send<T: Decodable>(_ type: T.Type, request: URLRequest) async throws -> T {
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else {
            throw BridgeFailure(code: "HTTP_NO_RESPONSE", message: "PiCore 未返回 HTTP 响应。")
        }
        guard (200..<300).contains(http.statusCode) else {
            if let error = try? JSONDecoder().decode(HTTPErrorEnvelope.self, from: data) {
                throw BridgeFailure(body: error.error)
            }
            throw BridgeFailure(
                code: "HTTP_\(http.statusCode)",
                message: "请求失败：HTTP \(http.statusCode) \(request.url?.path ?? "")"
            )
        }
        if let empty = EmptyPayload() as? T {
            return empty
        }
        do {
            return try JSONDecoder().decode(T.self, from: data)
        } catch {
            throw BridgeFailure(code: "HTTP_DECODE", message: "响应解析失败：\(error.localizedDescription)")
        }
    }

    /// 发请求并返回原始数据（导出 CSV / 文件下载用），错误仍按 `BridgeFailure` 抛。
    private func sendRaw(request: URLRequest) async throws -> (data: Data, response: HTTPURLResponse) {
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else {
            throw BridgeFailure(code: "HTTP_NO_RESPONSE", message: "PiCore 未返回 HTTP 响应。")
        }
        guard (200..<300).contains(http.statusCode) else {
            if let error = try? JSONDecoder().decode(HTTPErrorEnvelope.self, from: data) {
                throw BridgeFailure(body: error.error)
            }
            throw BridgeFailure(
                code: "HTTP_\(http.statusCode)",
                message: "请求失败：HTTP \(http.statusCode) \(request.url?.path ?? "")"
            )
        }
        return (data, http)
    }

    // MARK: - 健康 / 状态

    public func health() async throws -> HealthSnapshot {
        try await send(HealthSnapshot.self, request: request(path: "api/health"))
    }

    public func status() async throws -> StatusSnapshot {
        try await send(StatusSnapshot.self, request: request(path: "api/status"))
    }

    // MARK: - 项目

    public func projects() async throws -> [ProjectRecord] {
        let payload = try await send(ProjectsPayload.self, request: request(path: "api/projects"))
        return payload.items ?? []
    }

    /// 登记项目：WS 侧必须在 prompt 之前完成，否则 PiCore 返回 `PROJECT_NOT_FOUND`。
    public func openProject(path: String) async throws -> ProjectRecord {
        let body = try JSONEncoder().encode(["path": path])
        let request = try request(path: "api/projects", method: "POST", body: body)
        let payload = try await send(OpenProjectPayload.self, request: request)
        guard let project = payload.project else {
            throw BridgeFailure(code: "BAD_RESPONSE", message: "登记项目未返回项目信息。")
        }
        return project
    }

    // MARK: - 会话

    public func sessions(keyword: String? = nil) async throws -> (items: [SessionSummary], root: String?) {
        var query: [URLQueryItem] = []
        if let keyword, !keyword.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            query.append(URLQueryItem(name: "keyword", value: keyword))
        }
        let payload = try await send(SessionsPayload.self, request: request(path: "api/sessions", query: query))
        return (payload.items ?? [], payload.root)
    }

    public func transcript(sessionId: String, limit: Int = 500) async throws -> TranscriptPayload {
        try await send(
            TranscriptPayload.self,
            request: request(
                path: "api/sessions/\(sessionId)",
                query: [URLQueryItem(name: "limit", value: String(limit))]
            )
        )
    }

    public func deleteSession(sessionId: String) async throws {
        _ = try await send(EmptyPayload.self, request: request(path: "api/sessions/\(sessionId)/delete", method: "POST", body: Data("{}".utf8)))
    }

    // MARK: - 会话操作（右键菜单一期）
    //
    // 除 `sessionTree` 外都只对「当前打开的会话」生效：PiCore 用活动 runtime 校验，
    // 非当前会话会回 `SESSION_FILE_LOCKED`。客户端菜单据此提前置灰，别指望后端兜底。

    public func renameSession(sessionId: String, name: String) async throws -> SessionRenameResult {
        let body = try JSONEncoder().encode(["name": name])
        return try await send(
            SessionRenameResult.self,
            request: request(path: "api/sessions/\(sessionId)/rename", method: "POST", body: body)
        )
    }

    /// 导出 HTML。`path` 传 nil 时由 pi 决定落点；传值必须是项目目录内的绝对路径。
    public func exportSession(sessionId: String, path: String? = nil) async throws -> SessionExportResult {
        var payload: [String: String] = [:]
        if let path { payload["path"] = path }
        let body = try JSONSerialization.data(withJSONObject: payload)
        return try await send(
            SessionExportResult.self,
            request: request(path: "api/sessions/\(sessionId)/export", method: "POST", body: body)
        )
    }

    public func sessionStats(sessionId: String) async throws -> SessionStatsResult {
        try await send(SessionStatsResult.self, request: request(path: "api/sessions/\(sessionId)/stats"))
    }

    /// 从指定用户消息处分叉出新会话。
    public func forkSession(sessionId: String, entryId: String) async throws -> SessionBranchResult {
        let body = try JSONEncoder().encode(["entryId": entryId])
        return try await send(
            SessionBranchResult.self,
            request: request(path: "api/sessions/\(sessionId)/fork", method: "POST", body: body)
        )
    }

    public func cloneSession(sessionId: String) async throws -> SessionBranchResult {
        try await send(
            SessionBranchResult.self,
            request: request(path: "api/sessions/\(sessionId)/clone", method: "POST", body: Data("{}".utf8))
        )
    }

    /// 会话条目树：只读，任何会话（含非当前会话）都能查。
    public func sessionTree(sessionId: String) async throws -> SessionTreePayload {
        try await send(SessionTreePayload.self, request: request(path: "api/sessions/\(sessionId)/tree"))
    }

    // MARK: - 会话回收站（`_trash`：只读 + 清理）
    //
    // 客户端只发两个请求：读快照、发 GC。删不删、删哪些都由服务端按阈值判定，
    // 这里绝不自行推断路径或按列表逐条删文件。

    /// 回收站条目 + 占用统计（`GET /api/sessions-trash`）。
    public func trash() async throws -> TrashPayload {
        try await send(TrashPayload.self, request: request(path: "api/sessions-trash"))
    }

    /// 回收站 GC（`POST /api/sessions-trash/collect`）。
    ///
    /// `dryRun` 默认 `true`：只回报「将会删掉什么」，磁盘无变化；真删必须显式传
    /// `false`，且只删 `_trash` 一层下的 `*.jsonl`，活动会话不在其中。
    /// 阈值参数传 nil 表示用服务端默认（512 MiB / 500 条 / 30 天）。
    public func collectTrash(
        dryRun: Bool = true,
        maxAgeDays: Int? = nil,
        maxEntries: Int? = nil,
        maxBytes: Int? = nil
    ) async throws -> TrashCollectResult {
        struct CollectBody: Encodable {
            let dryRun: Bool
            let maxAgeDays: Int?
            let maxEntries: Int?
            let maxBytes: Int?
        }
        let body = try JSONEncoder().encode(
            CollectBody(dryRun: dryRun, maxAgeDays: maxAgeDays, maxEntries: maxEntries, maxBytes: maxBytes)
        )
        return try await send(
            TrashCollectResult.self,
            request: request(path: "api/sessions-trash/collect", method: "POST", body: body)
        )
    }

    // MARK: - API Key（B8）

    /// 把钥匙串里的密钥推给 PiCore（服务端只驻留内存，不落盘）。
    ///
    /// 仅本机直连 + 有写权限时可用；跨机或带代理头会被服务端以 `PAIR_NOT_LOCAL` 拒绝。
    @discardableResult
    public func pushSecret(name: String, value: String) async throws -> SecretSummary {
        let body = try JSONEncoder().encode(["name": name, "value": value])
        let payload = try await send(
            SecretMutationPayload.self,
            request: request(path: "api/secrets", method: "PUT", body: body)
        )
        return SecretSummary(
            name: payload.name ?? name,
            kind: payload.kind,
            masked: payload.masked,
            value: payload.value,
            updatedAt: nil
        )
    }

    /// 查询服务端内存中的密钥清单（secret 只回键名与尾 4 位掩码，config 回明文）。
    public func secrets() async throws -> [SecretSummary] {
        let payload = try await send(SecretsPayload.self, request: request(path: "api/secrets"))
        return payload.items ?? []
    }

    /// 测试一个密钥是否真的能连通（`POST /api/secrets/probe`）。
    ///
    /// `value` 传 nil / 空串表示「测 PiCore 内存里已存的那个」——对应「已保存，想复核一下」
    /// 的场景；传明文则是「先试试我刚粘的这串」，此时**不会**写入钥匙串。
    /// 后端只发一次 GET，不产生模型调用费用。
    public func probeSecret(name: String, value: String?) async throws -> SecretProbeResult {
        struct ProbeBody: Encodable {
            let name: String
            let value: String?
        }
        let body = try JSONEncoder().encode(ProbeBody(name: name, value: value))
        return try await send(
            SecretProbeResult.self,
            request: request(path: "api/secrets/probe", method: "POST", body: body)
        )
    }

    /// 查询受支持的 provider 清单（键名 + 分类 + 分组，不含任何值）。
    ///
    /// 客户端的输入框分组与「哪些键是配置、哪些是密钥」都以服务端为准，
    /// 避免 macOS 侧再维护一份会漂移的名单。
    public func providers() async throws -> [ProviderGroup] {
        let payload = try await send(ProvidersPayload.self, request: request(path: "api/providers"))
        return payload.providers ?? []
    }

    /// 从服务端内存中移除一个密钥（不影响钥匙串，需本地自行清理）。
    @discardableResult
    public func deleteSecret(name: String) async throws -> Bool {
        let payload = try await send(
            SecretMutationPayload.self,
            request: request(path: "api/secrets/\(name)", method: "DELETE")
        )
        return payload.deleted ?? false
    }

    // MARK: - 文件

    public func listFiles(projectId: String, path: String = "", limit: Int = 500) async throws -> FileListPayload {
        try await send(
            FileListPayload.self,
            request: request(
                path: "api/fs/list",
                query: [
                    URLQueryItem(name: "projectId", value: projectId),
                    URLQueryItem(name: "path", value: path),
                    URLQueryItem(name: "limit", value: String(limit)),
                ]
            )
        )
    }

    /// 读取文件内容（只读浏览）。返回原始字节与 MIME。
    public func fileContent(projectId: String, path: String) async throws -> FileContent {
        let request = try request(
            path: "api/fs/file",
            query: [
                URLQueryItem(name: "projectId", value: projectId),
                URLQueryItem(name: "path", value: path),
            ]
        )
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else {
            throw BridgeFailure(code: "HTTP_NO_RESPONSE", message: "PiCore 未返回 HTTP 响应。")
        }
        guard (200..<300).contains(http.statusCode) else {
            if let error = try? JSONDecoder().decode(HTTPErrorEnvelope.self, from: data) {
                throw BridgeFailure(body: error.error)
            }
            throw BridgeFailure(code: "HTTP_\(http.statusCode)", message: "读取文件失败：HTTP \(http.statusCode)")
        }
        let mime = http.value(forHTTPHeaderField: "Content-Type") ?? "application/octet-stream"
        return FileContent(path: path, mimeType: mime, data: data)
    }

    // MARK: - Git

    public func changes(projectId: String) async throws -> [GitChange] {
        let payload = try await send(
            GitChangesPayload.self,
            request: request(path: "api/git/changes", query: [URLQueryItem(name: "projectId", value: projectId)])
        )
        return payload.files ?? []
    }

    public func diff(projectId: String, path: String? = nil, staged: Bool = false) async throws -> GitDiffPayload {
        var query = [URLQueryItem(name: "projectId", value: projectId)]
        if let path { query.append(URLQueryItem(name: "path", value: path)) }
        if staged { query.append(URLQueryItem(name: "staged", value: "true")) }
        return try await send(GitDiffPayload.self, request: request(path: "api/git/diff", query: query))
    }

    // MARK: - 变更操作（暂存 / 提交 / 还原 / 定位文件）

    public func stage(projectId: String, paths: [String]? = nil) async throws -> [GitChange] {
        struct Body: Encodable {
            let projectId: String
            let paths: [String]?
        }
        let body = try JSONEncoder().encode(Body(projectId: projectId, paths: paths))
        let payload = try await send(
            GitChangesPayload.self,
            request: request(path: "api/git/stage", method: "POST", body: body)
        )
        return payload.files ?? []
    }

    public func commit(projectId: String, message: String, paths: [String]? = nil) async throws -> GitCommitResult {
        struct Body: Encodable {
            let projectId: String
            let message: String
            let paths: [String]?
        }
        let body = try JSONEncoder().encode(Body(projectId: projectId, message: message, paths: paths))
        return try await send(
            GitCommitResult.self,
            request: request(path: "api/git/commit", method: "POST", body: body)
        )
    }

    /// 显式重启某个项目的 pi 进程：崩溃后不必靠发消息才能恢复（GAP-4）。
    /// 返回的 runtime 状态与收件箱里的 `InboxRuntime` 同构，直接复用该模型。
    public func restartRuntime(projectId: String) async throws -> InboxRuntime {
        struct Body: Encodable { let projectId: String }
        let body = try JSONEncoder().encode(Body(projectId: projectId))
        return try await send(
            InboxRuntime.self,
            request: request(path: "api/runtimes/restart", method: "POST", body: body)
        )
    }

    public func revert(projectId: String, path: String) async throws -> GitMutationResult {
        struct Body: Encodable {
            let projectId: String
            let path: String
        }
        let body = try JSONEncoder().encode(Body(projectId: projectId, path: path))
        return try await send(
            GitMutationResult.self,
            request: request(path: "api/git/revert", method: "POST", body: body)
        )
    }

    /// 在 Finder 中定位文件（`open=true` 用默认程序打开）。
    public func reveal(projectId: String, path: String, open: Bool = false) async throws {
        struct Body: Encodable {
            let projectId: String
            let path: String
            let open: Bool
        }
        let body = try JSONEncoder().encode(Body(projectId: projectId, path: path, open: open))
        _ = try await send(
            EmptyPayload.self,
            request: request(path: "api/fs/reveal", method: "POST", body: body)
        )
    }

    // MARK: - 分支切换与提交历史

    public func branches(projectId: String) async throws -> GitBranchesPayload {
        try await send(
            GitBranchesPayload.self,
            request: request(path: "api/git/branches", query: [URLQueryItem(name: "projectId", value: projectId)])
        )
    }

    public func gitLog(projectId: String, limit: Int = 20) async throws -> GitLogPayload {
        try await send(
            GitLogPayload.self,
            request: request(
                path: "api/git/log",
                query: [
                    URLQueryItem(name: "projectId", value: projectId),
                    URLQueryItem(name: "limit", value: String(limit)),
                ]
            )
        )
    }

    /// 切换本地分支（`create=true` 新建并切换）；工作区脏时服务端回 409 `GIT_WORKTREE_DIRTY`。
    public func checkout(projectId: String, branch: String, create: Bool = false) async throws -> GitBranchesPayload {
        struct Body: Encodable {
            let projectId: String
            let branch: String
            let create: Bool
        }
        let body = try JSONEncoder().encode(Body(projectId: projectId, branch: branch, create: create))
        return try await send(
            GitBranchesPayload.self,
            request: request(path: "api/git/checkout", method: "POST", body: body)
        )
    }

    // MARK: - 检查点

    public func checkpoints(projectId: String) async throws -> [CheckpointRecord] {
        let payload = try await send(
            CheckpointsPayload.self,
            request: request(path: "api/checkpoints", query: [URLQueryItem(name: "projectId", value: projectId)])
        )
        return payload.checkpoints ?? []
    }

    public func restoreCheckpoint(
        projectId: String,
        checkpointId: String,
        force: Bool = false
    ) async throws -> CheckpointRestoreResult {
        struct Body: Encodable {
            let projectId: String
            let checkpointId: String
            let force: Bool
        }
        let body = try JSONEncoder().encode(Body(projectId: projectId, checkpointId: checkpointId, force: force))
        return try await send(
            CheckpointRestoreResult.self,
            request: request(path: "api/checkpoints/restore", method: "POST", body: body)
        )
    }

    public func deleteCheckpoint(
        projectId: String,
        checkpointId: String
    ) async throws -> CheckpointDeleteResult {
        try await send(
            CheckpointDeleteResult.self,
            request: request(
                path: "api/checkpoints/\(checkpointId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? checkpointId)",
                query: [URLQueryItem(name: "projectId", value: projectId)],
                method: "DELETE"
            )
        )
    }

    // MARK: - worktree 并行工作区

    public func worktrees(projectId: String) async throws -> [WorktreeInfo] {
        let payload = try await send(
            WorktreeListPayload.self,
            request: request(path: "api/git/worktrees", query: [URLQueryItem(name: "projectId", value: projectId)])
        )
        return payload.worktrees ?? []
    }

    public func addWorktree(projectId: String, branch: String, path: String? = nil) async throws -> WorktreeAddResult {
        struct Body: Encodable {
            let projectId: String
            let branch: String
            let path: String?
        }
        let body = try JSONEncoder().encode(Body(projectId: projectId, branch: branch, path: path))
        return try await send(
            WorktreeAddResult.self,
            request: request(path: "api/git/worktrees", method: "POST", body: body)
        )
    }

    public func removeWorktree(projectId: String, path: String) async throws {
        struct Body: Encodable {
            let projectId: String
            let path: String
        }
        let body = try JSONEncoder().encode(Body(projectId: projectId, path: path))
        _ = try await send(
            EmptyPayload.self,
            request: request(path: "api/git/worktrees/remove", method: "POST", body: body)
        )
    }

    // MARK: - 用量汇总

    public func usageSummary(days: Int = 30) async throws -> UsageSummary {
        try await send(
            UsageSummary.self,
            request: request(path: "api/usage/summary", query: [URLQueryItem(name: "days", value: String(days))])
        )
    }

    /// 导出用量（`format` 取 `csv` / `json`），返回文件内容与 `Content-Disposition` 里的文件名。
    public func usageExport(days: Int = 30, format: String) async throws -> (data: Data, filename: String) {
        let (data, http) = try await sendRaw(
            request: request(
                path: "api/usage/export",
                query: [
                    URLQueryItem(name: "days", value: String(days)),
                    URLQueryItem(name: "format", value: format),
                ]
            )
        )
        let disposition = http.value(forHTTPHeaderField: "Content-Disposition") ?? ""
        if let range = disposition.range(of: #"filename="([^"]+)""#, options: .regularExpression) {
            let token = String(disposition[range])
            let filename = token.replacingOccurrences(of: "filename=", with: "").trimmingCharacters(in: CharacterSet(charactersIn: "\""))
            if !filename.isEmpty { return (data, filename) }
        }
        return (data, "pimac-usage-\(format)")
    }

    // MARK: - 后台任务（B5 扩展契约）

    public func tasks(projectId: String? = nil) async throws -> [BackgroundTaskInfo] {
        var query: [URLQueryItem] = []
        if let projectId, !projectId.isEmpty {
            query.append(URLQueryItem(name: "projectId", value: projectId))
        }
        let payload = try await send(TaskListPayload.self, request: request(path: "api/tasks", query: query))
        return payload.items ?? []
    }

    public func startTask(projectId: String, title: String?, argv: [String]) async throws -> BackgroundTaskInfo {
        struct Body: Encodable {
            let projectId: String
            let title: String?
            let argv: [String]
        }
        let trimmed = title?.trimmingCharacters(in: .whitespacesAndNewlines)
        let body = try JSONEncoder().encode(Body(projectId: projectId, title: trimmed?.isEmpty == true ? nil : trimmed, argv: argv))
        return try await send(
            BackgroundTaskInfo.self,
            request: request(path: "api/tasks", method: "POST", body: body)
        )
    }

    public func cancelTask(taskId: String) async throws -> BackgroundTaskInfo {
        let encoded = taskId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? taskId
        return try await send(
            BackgroundTaskInfo.self,
            request: request(path: "api/tasks/\(encoded)/cancel", method: "POST")
        )
    }

    // MARK: - 跨会话收件箱

    public func inbox() async throws -> InboxPayload {
        try await send(InboxPayload.self, request: request(path: "api/inbox"))
    }
}

// MARK: - 辅助类型

public struct EmptyPayload: Decodable, Sendable {
    public init() {}
}

public struct HTTPErrorEnvelope: Decodable, Sendable {
    public let error: BridgeErrorBody
}

public struct FileContent: Sendable {
    public let path: String
    public let mimeType: String
    public let data: Data

    public var isImage: Bool { mimeType.hasPrefix("image/") }

    public var text: String? {
        if mimeType.hasPrefix("text/") || mimeType.contains("json") || mimeType.contains("xml") {
            return String(data: data, encoding: .utf8)
        }
        return String(data: data, encoding: .utf8)
    }

    public var byteCountLabel: String {
        ByteCountFormatter.string(fromByteCount: Int64(data.count), countStyle: .file)
    }
}
