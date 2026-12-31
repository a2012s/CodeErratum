import AppKit
import Combine
import Foundation
import PiMacKit

/// 应用级运行时：把 BridgeClient 的事件流翻译成领域层状态。
///
/// 视图层只持有 `AppModel` 与三个领域对象，**不直接持有 socket / Process / Pipe**。
@MainActor
public final class AppModel: ObservableObject {

    // MARK: - 连接

    @Published public private(set) var connection: ConnectionState = .idle
    @Published public private(set) var configuration: BridgeConfiguration?
    @Published public private(set) var bootstrapError: String?
    @Published public private(set) var lastError: String?
    @Published public private(set) var serverMode: String = "unknown"
    /// B5 扩展能力：PiCore 在 hello.ack.capabilities 里声明后，才显示后台任务入口。
    @Published public private(set) var backgroundTasksAvailable: Bool = false
    @Published public private(set) var serverVersion: String = "—"
    @Published public private(set) var protocolVersion: String = "—"
    @Published public private(set) var isInitialLoadDone = false

    // MARK: - 领域层

    public let sessions = SessionStore()
    public let permissions = PermissionCenter()
    public let workspace = WorkspaceStore()

    // MARK: - 界面态

    @Published public var composerText: String = ""
    /// 正在发送中（防双击重复提交）。
    @Published public var isSendingPrompt: Bool = false
    @Published public var showCommandPalette = false
    @Published public var showSettings = false
    @Published public var detailTab: DetailTab = .conversation
    @Published public var sidebarSelection: String?
    @Published public var toast: String?

    // MARK: - 模型 / 思考 / Plan / 通知（第一批）

    /// 最近一次 `session.state` 快照（模型、思考等级、Plan 模式）。
    @Published public private(set) var sessionState: SessionStateMessage?
    /// `get_available_models` 拉到的可选模型。
    @Published public private(set) var availableModels: [ModelOption] = []
    /// 任务级 Plan 模式（开启后本轮只出计划、不改文件）。
    @Published public private(set) var planMode: Bool = false
    /// 上一轮失败/崩溃后是否可一键重试。
    @Published public private(set) var canRetryLastTurn: Bool = false
    /// 系统通知开关（完成 / 出错 / 需要确认时提醒）。
    @Published public var notificationsEnabled: Bool = true {
        didSet { UserDefaults.standard.set(notificationsEnabled, forKey: Self.notificationsKey) }
    }
    /// 跨会话收件箱待处理数量（待审批权限 + 崩溃的 runtime）。
    @Published public private(set) var inboxCount: Int = 0
    /// 收件箱里崩溃的 runtime 明细：用于提供「重启」入口（GAP-4）。
    @Published public private(set) var inboxCrashed: [InboxRuntime] = []

    static let notificationsKey = "PiMac.notificationsEnabled"

    // MARK: - API Key（B8）

    /// 钥匙串仓库：密钥只存本机引用，值不写配置文件、不进日志。
    public let keychain = KeychainStore()
    /// 设置界面展示用的配置项状态（secret 只有掩码，config 回显明文，从不含密钥明文）。
    @Published public private(set) var apiKeyStatuses: [APIKeyStatus] = []
    /// 服务端 `/api/providers` 的 provider 分组（界面下拉的唯一真源）。
    @Published public private(set) var providerGroups: [ProviderGroup] = []
    /// 最近一次与服务端同步密钥的错误（仅错误码/文案，不含值）。
    @Published public private(set) var secretsSyncError: String?
    /// 「测试连接」的结果，按键名缓存（界面切换 provider 时仍能看到上次结论）。
    @Published public private(set) var probeResults: [String: SecretProbeResult] = [:]
    /// 正在探活的键名集合（用于按钮转圈与防重复点击）。
    @Published public private(set) var probingNames: Set<String> = []

    // MARK: - 登录项（B7：SMAppService 优先，launchd plist 兜底）

    /// 登录项是否已生效（`SMAppService.mainApp.status == .enabled`）。
    @Published public private(set) var launchAtLoginEnabled = false
    /// 是否需要用户在「系统设置 > 通用 > 登录项」里批准。
    @Published public private(set) var launchAtLoginNeedsApproval = false
    /// 最近一次状态说明 / 失败原因（含 launchd 兜底指引），界面原样展示，禁止静默失败。
    @Published public private(set) var launchAtLoginDetail: String?

    public enum DetailTab: String, CaseIterable, Identifiable {
        case conversation
        case changes
        case files

        public var id: String { rawValue }

        public var title: String {
            switch self {
            case .conversation: return "会话"
            case .changes: return "变更"
            case .files: return "文件"
            }
        }

        public var systemImage: String {
            switch self {
            case .conversation: return "bubble.left.and.text.bubble.right"
            case .changes: return "arrow.triangle.branch"
            case .files: return "folder"
            }
        }
    }

    /// 登录项控制器（ServiceManagement 调用只在这里，状态映射到上面的 `@Published`）。
    private let loginItem = LoginItemController()
    private var bridge: BridgeClient?
    private var http: PiCoreHTTPClient?
    /// 最近一次成功登记的项目路径。PiCore 重启后 `/api/projects` 会先返回空，
    /// 用它静默重新登记，避免详情区切到空状态、看起来像会话消失。
    /// 持久化到 UserDefaults：App 自身重启后同样需要恢复，不能只活在内存里。
    private var lastProjectPath: String? = UserDefaults.standard.string(forKey: "PiMac.lastProjectPath") {
        didSet {
            UserDefaults.standard.set(lastProjectPath, forKey: "PiMac.lastProjectPath")
        }
    }
    private var eventTask: Task<Void, Never>?
    private var autoPromptTask: Task<Void, Never>?
    private let autoPromptText: String?
    private let exitAfterAutoPrompt: Bool
    private let notifier = SystemNotifier()
    /// 最近一次成功发出的 prompt 文本 + 它属于哪个项目：pi 崩溃后「重试本轮」直接重发它。
    /// 必须带上项目归属，否则切项目后重试会把上一个项目的输入发到当前项目（跨项目串话）。
    private var lastPromptText: String?
    private var lastPromptProjectId: String?
    /// 本轮崩溃/出错的 turn.ended 已经通知过了吗？pi.exit 紧跟其后，避免重复弹两次通知。
    private var turnErrorNotified = false

    /// 当前项目是否还有可重试的上一轮输入。
    private var hasRetryablePrompt: Bool {
        guard let text = lastPromptText, !text.isEmpty else { return false }
        return lastPromptProjectId == workspace.selectedProject?.projectId
    }

    /// SessionStore / WorkspaceStore 是各自的 ObservableObject，视图只订阅 AppModel。
    /// 不把它们的变化转发上来，流式增量即使进了 store 界面也不会重绘 —— 表现就是
    /// "消息发出去了、回复也在日志里，但界面上一直没有回复"。
    private var storeChangeObservers: [AnyCancellable] = []

    public init() {
        let environment = ProcessInfo.processInfo.environment
        let raw = environment["PIMAC_AUTOPROMPT"] ?? ""
        autoPromptText = raw.isEmpty ? nil : raw
        exitAfterAutoPrompt = (environment["PIMAC_EXIT_AFTER_AUTOPROMPT"] ?? "") == "1"
        if UserDefaults.standard.object(forKey: Self.notificationsKey) != nil {
            notificationsEnabled = UserDefaults.standard.bool(forKey: Self.notificationsKey)
        }
        startStoreObservation()
    }

    /// 订阅各子 store 的 objectWillChange 并转发到 AppModel（见属性注释）。
    /// 必须放在 init 末尾调用：闭包里捕获 self 时所有存储属性都得已初始化。
    private func startStoreObservation() {
        storeChangeObservers = [sessions.objectWillChange, workspace.objectWillChange].map { publisher in
            publisher.sink { [weak self] _ in
                self?.objectWillChange.send()
            }
        }
    }

    // MARK: - 启动

    public func bootstrap() async {
        guard bridge == nil else { return }
        do {
            let configuration = try BridgeConfiguration.load()
            self.configuration = configuration
            PiLog.info("配置就绪：base=\(configuration.baseURL.absoluteString) ws=\(configuration.webSocketURL.absoluteString) token=\(configuration.maskedToken)", "app")

            let http = PiCoreHTTPClient(bridge: configuration)
            self.http = http
            workspace.configure(client: http)

            let client = BridgeClient(configuration: .init(bridge: configuration))
            self.bridge = client

            permissions.sendDecision = { [weak self] permissionId, decision in
                await self?.deliver(permissionId: permissionId, decision: decision)
            }

            eventTask = Task { [weak self, client] in
                for await event in client.events {
                    await MainActor.run {
                        self?.handle(event)
                    }
                }
            }

            await client.start()
            await refreshAll()
            // 连接成功后才推送钥匙串里的密钥：PiCore 只在内存持有，重启即丢。
            await syncSecrets()
            bootstrapError = nil
        } catch {
            bootstrapError = WorkspaceStore.describe(error)
            PiLog.error("启动失败：\(bootstrapError ?? "未知错误")", "app")
        }
    }

    public func reconnect() async {
        guard let bridge else { return }
        await bridge.stop(reason: "手动重连")
        self.bridge = nil
        eventTask?.cancel()
        eventTask = nil
        await bootstrap()
    }

    // MARK: - 事件分发

    private func handle(_ event: BridgeEvent) {
        switch event {
        case .stateChanged(let state):
            connection = state
            if case .ready(let mode, let serverVersion, let protocolVersion) = state {
                self.serverMode = mode
                self.serverVersion = serverVersion
                self.protocolVersion = protocolVersion
                // 连接已恢复：清掉上一次断连留下的错误，否则会出现
                // 「状态栏显示已连接、输入框上方还挂着连不上」的矛盾画面。
                self.lastError = nil
                Task { await refreshAll() }
                // 重连/首次就绪后补推密钥：PiCore 重启会丢掉内存里的 Key，
                // 只有钥匙串是持久来源。
                Task { await self.syncSecrets() }
                scheduleAutoPromptIfNeeded()
            }

        case .helloAck(let ack):
            serverMode = ack.mode
            serverVersion = ack.serverVersion
            protocolVersion = ack.protocolVersion
            backgroundTasksAvailable = ack.capabilities["backgroundTasks"] ?? false

        case .streamDelta(let delta):
            PiLog.info("分发 delta → SessionStore：messageId=\(delta.messageId) seq=\(delta.seq) kind=\(delta.kind) 现有消息 \(sessions.messages.count) 条", "app")
            sessions.accept(delta)

        case .streamResend(let resend):
            sessions.apply(resend)

        case .messageUser(let user):
            sessions.adoptExternalUserMessage(user)

        case .turnStarted(let started):
            sessions.startTurn(started)
            canRetryLastTurn = false

        case .turnEnded(let ended):
            sessions.finish(ended)
            permissions.closeTurn(turnId: ended.turnId)
            if ended.status == "error" {
                canRetryLastTurn = hasRetryablePrompt
                notifyTurnEnded(ended)
                // pi 崩溃时服务端先发 turn.ended（reason=pi-crashed）再发 pi.exit，
                // 记下「已经通知过」，让随后的 handlePiExit 不再重复弹一次。
                turnErrorNotified = true
            } else if ended.status == "done" {
                canRetryLastTurn = false
                notifyTurnEnded(ended)
            }
            updateDockBadge()
            if autoPromptText != nil {
                PiLog.info(
                    "AUTOPROMPT_TURN_ENDED status=\(ended.status) deltas=\(sessions.acceptedDeltaCount) chars=\(sessions.messages.reduce(0) { $0 + $1.text.count }) permissions=\(permissions.cards.count)",
                    "app"
                )
                if exitAfterAutoPrompt {
                    Task {
                        try? await Task.sleep(nanoseconds: 300_000_000)
                        exit(0)
                    }
                }
            }

        case .permissionRequest(let request):
            // 服务端已保证同一 permissionId 只投递一次 ui.request；这里仍按 permissionId
            // 去重，避免重连补投导致重复作答。
            let alreadyTracked = permissions.cards.contains { $0.request.permissionId == request.permissionId }
            permissions.open(request)
            sessions.attachPermission(request)
            updateDockBadge()
            PiLog.info("权限卡入列：\(request.permissionId) kind=\(request.payload.kind)", "app")
            if !NSApplication.shared.isActive, notificationsEnabled {
                let title = Self.permissionTitle(request)
                notifier.notify(title: "PiMac 需要你确认", body: title)
            }
            if autoPromptText != nil, !alreadyTracked {
                Task {
                    // 自动化验证用：按最保守默认值作答，模拟用户点确认
                    let decision = Self.conservativeDecision(for: request)
                    PiLog.info("AUTOPROMPT_ANSWER \(request.permissionId) → \(decision.auditLabel)", "app")
                    let failure = await permissions.submit(permissionId: request.permissionId, decision: decision)
                    if let failure {
                        PiLog.warn("权限回传失败：\(failure.code) \(failure.message)", "app")
                    }
                }
            }

        case .permissionResolved(let resolved):
            permissions.resolve(resolved)
            updateDockBadge()
            PiLog.info("权限卡终态：\(resolved.permissionId) status=\(resolved.status)", "app")

        case .messages(let result):
            // 只接受当前会话的转录：get_messages 的返回可能晚于用户切换会话到达，
            // 无条件 loadTranscript 会用旧会话内容整体替换当前会话（表现为会话内容
            // 突然变成别的会话、或已被清空的会话又"回魂"）。
            let target = result.sessionId
            let targetId = (target ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            if targetId.isEmpty {
                // 没有 sessionId 的回包无法判定归属。loadTranscript 会先 reset()，
                // 在流式过程中用它会直接清空当前会话，宁可不采纳。
                if sessions.isStreaming || !sessions.messages.isEmpty {
                    PiLog.warn("丢弃无 sessionId 的转录回包（避免清空当前会话）", "app")
                } else {
                    sessions.loadTranscript(result.messages ?? [], sessionId: nil)
                }
            } else if let current = sessions.sessionId, !current.isEmpty, targetId != current {
                PiLog.warn("丢弃过期转录：sessionId=\(targetId) 当前=\(current)", "app")
            } else {
                sessions.loadTranscript(result.messages ?? [], sessionId: targetId)
            }

        case .sessionChanged(_, let sessionId):
            if !sessionId.isEmpty {
                // session.created/switched 可能只是回显当前会话（例如列表刷新、
                // 或 openSession 自己触发的广播）。同 id 时再 switchSession 会
                // reset 掉正在流式输出的消息，表现为「会话突然被清空」。
                if sessionId != sessions.sessionId {
                    sessions.switchSession(sessionId)
                }
                workspace.selectedSessionId = sessionId
            }
            Task { await workspace.refreshSessions() }

        case .serverError(let error):
            lastError = "\(error.code)：\(error.message)"

        case .handshakeFailed(let failure):
            lastError = "\(failure.code)：\(failure.message)"

        case .event(let event):
            if event.event == "pi.exit" {
                handlePiExit(event)
                return
            }
            if event.event == "checkpoint.created" || event.event == "checkpoint.deleted" {
                // 另一端（手机/另一台 Mac）打点或删除后，本端列表要立刻跟上，
                // 否则会留一条点开即 404 的幽灵快照。事件带项目维度，别的项目不用刷。
                if let projectId = event.projectId, projectId != workspace.selectedProject?.projectId {
                    return
                }
                Task { await workspace.refreshCheckpoints() }
                return
            }
            if event.event == "plan.violation" {
                handlePlanViolation(event)
                return
            }
            if event.event == "checkpoint.restored" {
                // 回退改的是工作树本体：改动列表和检查点列表都要重拉。
                // 本端发起的回退已在各自动作里刷过，重复刷新是幂等的，不再弹提示。
                if let projectId = event.projectId, projectId != workspace.selectedProject?.projectId {
                    return
                }
                Task {
                    await workspace.refreshChanges()
                    await workspace.refreshCheckpoints()
                }
                return
            }
            sessions.applyToolEvent(event)

        case .usageMessage(let report):
            sessions.applyMessageUsage(report)

        case .usageSession(let report):
            sessions.applySessionUsage(report)

        case .sessionState(let state):
            sessionState = state
            if let plan = state.planMode { planMode = plan }

        case .result(let result):
            if result.action == "get_available_models" {
                applyModelsResult(result.result)
            }

        case .channelClosed, .unknown:
            break
        }
    }

    // MARK: - 崩溃自恢复 / 通知

    /// Plan 模式事后校验的告警：服务端发现本轮工作树相对开轮基线有增量。
    ///
    /// Plan 模式在 pi 侧只是 prompt 前缀，模型仍可能「嘴上答应、手上照改」；
    /// 这里如实报出改了什么，并刷新改动列表，别让用户以为工作树没被动过。
    private func handlePlanViolation(_ event: EventMessage) {
        if let projectId = event.projectId, projectId != workspace.selectedProject?.projectId {
            return
        }
        let count = event.payload?["count"]?.intValue ?? 0
        let paths = (event.payload?["paths"]?.arrayValue ?? []).compactMap(\.stringValue)
        let sample = paths.prefix(3).joined(separator: "、")
        let text: String
        if sample.isEmpty {
            text = "计划模式本轮改动了 \(count) 个文件。回退可用上一轮检查点。"
        } else if paths.count > 3 {
            text = "计划模式本轮改动了工作树：\(sample) 等 \(count) 个文件。回退可用上一轮检查点。"
        } else {
            text = "计划模式本轮改动了工作树：\(sample)。回退可用上一轮检查点。"
        }
        toast = text
        lastError = text
        Task { await workspace.refreshChanges() }
    }

    private func handlePiExit(_ event: EventMessage) {
        let code = event.payload?["code"]?.intValue
        let message = code.map { "pi 进程意外退出（code=\($0)），本轮已中断。" } ?? "pi 进程意外退出，本轮已中断。"
        lastError = message
        if sessions.isStreaming {
            sessions.failTurn(BridgeFailure(code: "PI_CRASHED", message: message))
        }
        if hasRetryablePrompt { canRetryLastTurn = true }
        // 崩溃时 turn.ended 已经在前面通知过了；这里只补「空闲态 pi 自己退出」的通知。
        if notificationsEnabled, !NSApplication.shared.isActive, !turnErrorNotified {
            notifier.notify(title: "PiMac 进程崩溃", body: message)
        }
        turnErrorNotified = false
        // 崩溃后 runtime 状态变 crashed，收件箱角标要立刻跟上。
        Task { await refreshInbox() }
    }

    /// 重试上一轮输入：pi 崩溃或本轮出错后，一键重发最近一次 prompt。
    /// 只重试**当前项目**的那一轮，切过项目就作废（否则会串到别的项目里去）。
    public func retryLastTurn() async {
        guard hasRetryablePrompt, let text = lastPromptText else {
            toast = "没有可重试的上一轮输入。"
            canRetryLastTurn = false
            return
        }
        composerText = text
        canRetryLastTurn = false
        await sendPrompt()
    }

    private func notifyTurnEnded(_ ended: TurnEnded) {
        guard notificationsEnabled, !NSApplication.shared.isActive else { return }
        if ended.status == "error" {
            notifier.notify(title: "PiMac 本轮出错", body: ended.error?.message ?? "请回到窗口查看")
            return
        }
        let preview = sessions.messages.last(where: { $0.role == .assistant })?.text ?? ""
        let body = preview.trimmingCharacters(in: .whitespacesAndNewlines)
        notifier.notify(title: "PiMac 回复完成", body: body.isEmpty ? "本轮已完成" : body)
    }

    /// Dock 角标 = 待处理权限数（没有待办时清空）。
    private func updateDockBadge() {
        let pending = permissions.cards.filter(\.isPending).count
        NSApplication.shared.dockTile.badgeLabel = pending > 0 ? "\(pending)" : nil
    }

    static func permissionTitle(_ request: UiRequest) -> String {
        switch request.payload {
        case .select(let payload): return payload.title
        case .confirm(let payload): return payload.title
        case .input(let payload): return payload.title
        case .editor(let payload): return payload.title
        }
    }

    // MARK: - 模型 / 思考等级 / Plan 模式

    private func applyModelsResult(_ value: JSONValue?) {
        guard let items = value?.objectValue?["models"]?.arrayValue else { return }
        availableModels = items.compactMap { item in
            guard let object = item.objectValue,
                  let id = object["id"]?.stringValue, !id.isEmpty else { return nil }
            return ModelOption(
                id: id,
                provider: object["provider"]?.stringValue ?? "",
                name: object["name"]?.stringValue ?? ""
            )
        }
    }

    /// 拉取当前模型 / 思考等级与可选模型清单（项目切换、会话切换后调用）。
    public func refreshSessionState() async {
        guard let projectId = workspace.selectedProject?.projectId, let bridge else { return }
        _ = try? await bridge.getState(projectId: projectId)
        _ = try? await bridge.getAvailableModels(projectId: projectId)
    }

    /// 「未连接 / 未选项目」时按钮静默 return，用户只会觉得按钮坏了，这里统一给提示。
    private func requireBridge() -> (projectId: String, bridge: BridgeClient)? {
        guard let projectId = workspace.selectedProject?.projectId, let bridge else {
            toast = "尚未连接 PiCore，请稍候重试。"
            return nil
        }
        return (projectId, bridge)
    }

    public func selectModel(_ model: ModelOption) async {
        guard let (projectId, bridge) = requireBridge() else { return }
        do {
            try await bridge.setModel(projectId: projectId, provider: model.provider, modelId: model.id)
        } catch {
            toast = WorkspaceStore.describe(error)
        }
    }

    public func cycleModel() async {
        guard let (projectId, bridge) = requireBridge() else { return }
        do {
            try await bridge.cycleModel(projectId: projectId)
        } catch {
            toast = WorkspaceStore.describe(error)
        }
    }

    public func setThinkingLevel(_ level: String) async {
        guard let (projectId, bridge) = requireBridge() else { return }
        do {
            try await bridge.setThinkingLevel(projectId: projectId, level: level)
        } catch {
            toast = WorkspaceStore.describe(error)
        }
    }

    public func cycleThinkingLevel() async {
        guard let (projectId, bridge) = requireBridge() else { return }
        do {
            try await bridge.cycleThinkingLevel(projectId: projectId)
        } catch {
            toast = WorkspaceStore.describe(error)
        }
    }

    /// 切换任务级 Plan 模式（下一轮起生效，只出计划不改文件）。
    /// 只在服务端确认成功后才改本地状态：失败就保持原样，不能让开关显示成已打开。
    public func setPlanMode(_ enabled: Bool) async {
        guard let (projectId, bridge) = requireBridge() else { return }
        do {
            try await bridge.setPlanMode(projectId: projectId, enabled: enabled)
            planMode = enabled
        } catch {
            planMode = !enabled
            toast = WorkspaceStore.describe(error)
        }
    }

    // MARK: - 变更操作 / 检查点 / worktree（第一批、第二批）

    private func reportChangesError() -> Bool {
        if let error = workspace.lastChangesError {
            toast = error
            workspace.clearChangesError()
            return false
        }
        return true
    }

    public func stageAllChanges() async {
        let ok = await workspace.stageAll()
        guard ok, reportChangesError() else { return }
        toast = "已暂存全部改动"
    }

    public func commitChanges(message: String) async {
        let trimmed = message.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            toast = "提交说明不能为空。"
            return
        }
        let result = await workspace.commitChanges(message: trimmed)
        guard result != nil, reportChangesError() else { return }
        toast = "已提交 \(result?.commit ?? "")"
        await workspace.refreshCheckpoints()
    }

    public func revertChange(path: String) async {
        let ok = await workspace.revertChange(path: path)
        guard ok, reportChangesError() else { return }
        toast = "已还原 \(path)"
    }

    public func revealChange(path: String, open: Bool = false) async {
        let ok = await workspace.revealChange(path: path, open: open)
        if !ok { _ = reportChangesError() }
    }

    public func restoreCheckpoint(_ checkpoint: CheckpointRecord, force: Bool = false) async {
        let ok = await workspace.restoreCheckpoint(checkpoint, force: force)
        guard ok, reportChangesError() else { return }
        toast = Self.restoreToast(
            base: "已恢复到检查点 \(checkpoint.shortCommit.isEmpty ? checkpoint.checkpointId : checkpoint.shortCommit)",
            untracked: workspace.lastRestoreUntrackedCount
        )
    }

    /// 未跟踪文件不在检查点里，回退不会删它们：不提示，用户会以为工作树已经
    /// 完全回到那一刻，后来提交时把这些残留文件一并带了进去。
    private static func restoreToast(base: String, untracked: Int) -> String {
        untracked > 0 ? "\(base)，另有 \(untracked) 个未跟踪文件仍在工作区（回退不会删除它们）" : base
    }

    /// 检查点回退被未提交改动挡住后，用户确认「覆盖并恢复」。
    public func confirmRestoreOverwrite() async {
        let ok = await workspace.confirmRestoreConflict()
        guard ok, reportChangesError() else { return }
        toast = Self.restoreToast(base: "已覆盖未提交改动并恢复检查点", untracked: workspace.lastRestoreUntrackedCount)
    }

    public func dismissRestoreConflict() {
        workspace.clearRestoreConflict()
    }

    /// 删除单个检查点（UI 侧先弹二次确认，这里假定用户已确认）。
    public func deleteCheckpoint(_ checkpoint: CheckpointRecord) async {
        let ok = await workspace.deleteCheckpoint(checkpoint)
        guard ok, reportChangesError() else { return }
        toast = "已删除检查点 \(checkpoint.shortCommit.isEmpty ? checkpoint.checkpointId : checkpoint.shortCommit)"
    }

    public func refreshCheckpoints() async {
        await workspace.refreshCheckpoints()
    }

    public func refreshWorktrees() async {
        await workspace.refreshWorktrees()
    }

    /// 新建并行工作树并切到它（每个 worktree 登记为独立项目 = 独立 pi 进程）。
    public func createWorktree(branch: String) async {
        let trimmed = branch.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            toast = "分支名不能为空。"
            return
        }
        guard let result = await workspace.addWorktree(branch: trimmed) else {
            _ = reportChangesError()
            return
        }
        toast = "已创建 worktree：\(result.branch ?? trimmed)"
        if let project = result.project {
            await selectProject(project)
        }
    }

    public func removeWorktree(_ worktree: WorktreeInfo) async {
        let ok = await workspace.removeWorktree(worktree)
        guard ok, reportChangesError() else { return }
        toast = "已移除 worktree"
    }

    // MARK: - 分支切换与提交历史

    public func refreshGitHistory() async {
        await workspace.refreshGitHistory()
    }

    /// 切换分支（`create=true` 新建并切换）；工作区有未提交改动时服务端拒绝并弹原因。
    public func checkoutBranch(_ branch: String, create: Bool = false) async {
        let name = branch.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty else {
            toast = "分支名不能为空。"
            return
        }
        let ok = await workspace.checkoutBranch(name, create: create)
        guard ok, reportChangesError() else { return }
        toast = create ? "已新建并切换到 \(name)" : "已切换到 \(name)"
    }

    public func searchSessions(keyword: String) async {
        await workspace.searchSessions(keyword: keyword)
    }

    /// 跨会话收件箱：待审批权限 + 崩溃 runtime 数量（侧栏角标）。
    public func refreshInbox() async {
        guard let http else { return }
        do {
            let payload = try await http.inbox()
            inboxCount = payload.count ?? 0
            inboxCrashed = payload.crashed ?? []
        } catch {
            // 收件箱是增强信息，失败不打断主流程
        }
    }

    /// 重启某个崩溃的 runtime：把 crashed 收敛回 ready，不用发消息来「唤醒」。
    public func restartRuntime(projectId: String) async {
        guard let http else { return }
        do {
            let runtime = try await http.restartRuntime(projectId: projectId)
            let label = runtime.name ?? projectId
            toast = runtime.state == "ready" ? "已重启 \(label)" : "已发起重启 \(label)"
            await refreshInbox()
        } catch {
            toast = WorkspaceStore.describe(error)
        }
    }

    public static func conservativeDecision(for request: UiRequest) -> PermissionDecision {
        switch request.payload {
        case .select(let payload):
            let index = payload.options.isEmpty ? 0 : min(max(payload.defaultIndex, 0), payload.options.count - 1)
            return .select(index: index)
        case .confirm(let payload):
            return .confirm(payload.default)
        case .input(let payload):
            return .input(payload.default ?? "")
        case .editor(let payload):
            return .editor(payload.initialText)
        }
    }

    // MARK: - 权限回传

    private func deliver(permissionId: String, decision: PermissionDecision) async -> BridgeFailure? {
        guard let bridge else {
            return BridgeFailure(code: "BRIDGE_NOT_CONNECTED", message: "尚未连接 PiCore。")
        }
        let projectId = permissions.card(for: permissionId)?.request.projectId ?? workspace.selectedProject?.projectId
        do {
            try await bridge.respondPermission(permissionId: permissionId, projectId: projectId, decision: decision)
            return nil
        } catch {
            return (error as? BridgeFailure) ?? BridgeFailure(code: "WS_SEND_FAILED", message: error.localizedDescription)
        }
    }

    /// 用户在权限卡上作答；`decision == nil` 表示用户主动关闭该次确认。
    public func answerPermission(permissionId: String, decision: PermissionDecision?) async -> BridgeFailure? {
        let projectId = permissions.card(for: permissionId)?.request.projectId ?? workspace.selectedProject?.projectId
        guard let decision else {
            permissions.dismiss(permissionId: permissionId)
            if let bridge {
                _ = try? await bridge.cancelPermission(permissionId: permissionId, projectId: projectId)
            }
            return nil
        }
        return await permissions.submit(permissionId: permissionId, decision: decision)
    }

    // MARK: - API Key / Provider 配置（B8：钥匙串引用 + 受限注入）

    /// 界面预置的键名（仅用于「自定义输入框」的合法性提示与离线兜底）。
    ///
    /// 完整清单以 `GET /api/providers` 为准，这里不再硬编码 provider 名单。
    public static var knownAPIKeyNames: [String] { APIKeyNames.exact.sorted() }

    /// 拉取服务端 provider 清单；失败时退化为内置最小集合（不影响已配置项的操作）。
    public func refreshProviderCatalog() async {
        guard let http else {
            providerGroups = Self.fallbackProviderGroups
            return
        }
        do {
            let groups = try await http.providers()
            providerGroups = groups.isEmpty ? Self.fallbackProviderGroups : groups
        } catch {
            let failure = (error as? BridgeFailure) ?? BridgeFailure(code: "PROVIDERS_FAILED", message: error.localizedDescription)
            PiLog.warn("provider 清单拉取失败：\(failure.code)", "app")
            providerGroups = Self.fallbackProviderGroups
        }
    }

    /// 后端未起 / 旧版本无 `/api/providers` 时的兜底分组（只留最常用的两家）。
    static var fallbackProviderGroups: [ProviderGroup] {
        [
            ProviderGroup(
                id: "anthropic",
                label: "Anthropic Claude",
                entries: [
                    ProviderEntry(name: "ANTHROPIC_API_KEY"),
                    ProviderEntry(name: "ANTHROPIC_OAUTH_TOKEN"),
                ]
            ),
            ProviderGroup(
                id: "openai",
                label: "OpenAI",
                note: "官方端点；pi 不读 OPENAI_BASE_URL，第三方兼容端点需在 models.json 里定义 provider",
                entries: [ProviderEntry(name: "OPENAI_API_KEY")]
            ),
        ]
    }

    /// 连接成功 / 重连后把钥匙串里已有的密钥推给 PiCore，并刷新掩码状态。
    public func syncSecrets() async {
        guard let http else { return }
        await refreshProviderCatalog()
        var pushed = 0
        for name in keychain.listKeys() {
            guard let value = keychain.load(name: name) else { continue }
            do {
                _ = try await http.pushSecret(name: name, value: value)
                pushed += 1
            } catch {
                let failure = (error as? BridgeFailure) ?? BridgeFailure(code: "SECRET_PUSH_FAILED", message: error.localizedDescription)
                // 只记键名与错误码，绝不记值。
                PiLog.warn("密钥推送失败：\(name) \(failure.code)", "app")
                secretsSyncError = "\(name) 推送失败：\(failure.errorDescription ?? failure.code)"
            }
        }
        if pushed > 0 {
            PiLog.info("已推送 \(pushed) 个密钥到 PiCore（键名：\(keychain.listKeys().joined(separator: ",")))", "app")
        }
        await refreshSecretStatuses()
    }

    /// 只刷新状态（不动钥匙串）：合并本地键名与服务端返回的掩码 / 配置明文。
    ///
    /// 列表只展示「本地钥匙串里已有」或「服务端内存中已有」的项，
    /// 未配置的 provider 不占列表位置（从录入区的分组下拉里选）。
    public func refreshSecretStatuses() async {
        var serverItems: [SecretSummary] = []
        if let http {
            do {
                serverItems = try await http.secrets()
                secretsSyncError = nil
            } catch {
                let failure = (error as? BridgeFailure) ?? BridgeFailure(code: "SECRET_LIST_FAILED", message: error.localizedDescription)
                secretsSyncError = failure.errorDescription
            }
        }
        let localKeys = Set(keychain.listKeys())
        let serverNames = Set(serverItems.map(\.name))
        let names = localKeys.union(serverNames).sorted()
        apiKeyStatuses = names.map { name in
            let item = serverItems.first { $0.name == name }
            return APIKeyStatus(
                name: name,
                kind: APIKeyNames.kind(of: name) ?? (item?.isConfig == true ? .config : .secret),
                inKeychain: localKeys.contains(name),
                onServer: serverNames.contains(name),
                masked: item?.masked,
                plainValue: item?.value
            )
        }
    }

    /// 录入一个密钥或配置项：先写钥匙串（唯一持久位置），再推给 PiCore 内存。
    /// - Returns: 失败文案；成功返回 nil。
    public func saveAPIKey(name rawName: String, value: String) async -> String? {
        let name = APIKeyNames.normalize(rawName)
        guard APIKeyNames.isAllowed(name) else {
            return "键名不在白名单内：以设置面板「模型密钥」里列出的键名为准（含各家自定义 provider 的 _API_KEY）。"
        }
        // 粘贴常带尾随换行/空格：统一裁掉后再判空，存与推都用同一个值，
        // 否则会出现「钥匙串里不带空白、推给 PiCore 的带空白」这种不一致。
        let value = APIKeyNames.normalizeValue(value)
        guard !value.isEmpty else { return "值不能为空。" }
        guard !APIKeyNames.hasControlCharacters(value) else {
            return "值里含换行/制表等控制字符，请重新粘贴。"
        }

        let outcome = keychain.save(name: name, value: value)
        guard outcome.isSuccess else {
            let reason = outcome.degradedReason ?? "钥匙串写入失败。"
            PiLog.warn("钥匙串写入失败：\(name) status=\(outcome.status)", "app")
            return reason
        }

        if let http {
            do {
                _ = try await http.pushSecret(name: name, value: value)
            } catch {
                let failure = (error as? BridgeFailure) ?? BridgeFailure(code: "SECRET_PUSH_FAILED", message: error.localizedDescription)
                secretsSyncError = failure.errorDescription
                await refreshSecretStatuses()
                return "已存入钥匙串，但推送到 PiCore 失败：\(failure.errorDescription ?? failure.code)"
            }
        }
        await refreshSecretStatuses()
        secretsSyncError = nil
        return nil
    }

    /// 清除一个密钥或配置项：本地钥匙串与服务端内存都清掉（服务端只清内存，不影响磁盘）。
    public func deleteAPIKey(name rawName: String) async -> String? {
        let name = APIKeyNames.normalize(rawName)
        guard APIKeyNames.isAllowed(name) else { return "键名不在白名单内。" }

        let outcome = keychain.delete(name: name)
        if let http {
            do {
                _ = try await http.deleteSecret(name: name)
            } catch {
                let failure = (error as? BridgeFailure) ?? BridgeFailure(code: "SECRET_DELETE_FAILED", message: error.localizedDescription)
                secretsSyncError = failure.errorDescription
            }
        }
        await refreshSecretStatuses()
        if !outcome.isSuccess {
            return outcome.degradedReason ?? "钥匙串删除失败。"
        }
        return nil
    }

    // MARK: - 测试连接（B8：录入前先验一遍）

    /// 测一个键能不能连通，结果写进 `probeResults[name]`。
    ///
    /// - Parameters:
    ///   - rawName: 键名（会先归一化并校验白名单）。
    ///   - value: 输入框里的明文；传空表示测 PiCore 内存里已存的那个。
    /// - Returns: 请求层面的失败文案；**探活本身失败（401 / 连不上）不算失败**，
    ///   那种结论由 `probeResults` 里的 `outcome` 表达，界面按结论渲染。
    ///
    /// 明文只出现在这一次请求体里：不写钥匙串、不写日志、不进 `probeResults`。
    public func probeAPIKey(name rawName: String, value: String?) async -> String? {
        let name = APIKeyNames.normalize(rawName)
        guard APIKeyNames.isAllowed(name) else {
            return "键名不在白名单内，无法测试：\(name)"
        }
        guard let http else {
            return "PiCore 未连接，无法测试。请先启动 PiCore 后重试。"
        }
        guard !probingNames.contains(name) else { return nil }

        probingNames.insert(name)
        defer { probingNames.remove(name) }

        let trimmed = (value ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        do {
            let result = try await http.probeSecret(name: name, value: trimmed.isEmpty ? nil : trimmed)
            probeResults[name] = result
            // 只记键名、结论与耗时，不记值。
            PiLog.info("密钥探活：\(name) outcome=\(result.outcome ?? "-") ok=\(result.ok == true)", "app")
            return nil
        } catch {
            let failure = (error as? BridgeFailure) ?? BridgeFailure(code: "SECRET_PROBE_FAILED", message: error.localizedDescription)
            return failure.errorDescription ?? failure.code
        }
    }

    /// 清掉某个键的探活结论（改了输入框内容或清空时调用，避免残留旧绿灯）。
    public func clearProbeResult(name rawName: String) {
        probeResults.removeValue(forKey: APIKeyNames.normalize(rawName))
    }

    // MARK: - 登录项（B7）

    /// 读取系统当前登录项状态（只读，不改设置）。设置界面打开时调用。
    public func refreshLaunchAtLogin() {
        apply(loginItem.currentStatus())
    }

    /// 用户拨动「开机自动启动」开关。注册失败与需审批都必须回显给用户，禁止静默失败。
    public func setLaunchAtLogin(_ enabled: Bool) {
        apply(loginItem.setEnabled(enabled))
    }

    /// 跳转「系统设置 > 通用 > 登录项」（需审批时用）。
    public func openLoginItemsSettings() {
        loginItem.openSystemSettingsLoginItems()
    }

    private func apply(_ status: LoginItemController.Status) {
        switch status {
        case .enabled:
            launchAtLoginEnabled = true
            launchAtLoginNeedsApproval = false
            launchAtLoginDetail = "已登记为登录项：下次登录 macOS 时自动启动 PiMac。可在「系统设置 > 通用 > 登录项」中查看或关闭。"
            PiLog.info("登录项已启用（SMAppService.mainApp）", "app")
        case .unregistered:
            launchAtLoginEnabled = false
            launchAtLoginNeedsApproval = false
            launchAtLoginDetail = "未登记登录项：PiMac 不会随开机启动。"
        case .requiresApproval:
            launchAtLoginEnabled = false
            launchAtLoginNeedsApproval = true
            launchAtLoginDetail = """
            系统已记录该登录项，但需要你手动批准后才会生效：打开「系统设置 > 通用 > 登录项」，把 PiMac 设为允许。
            若希望不依赖系统审批，可改用下面的兜底方案。
            """ + "\n" + LoginItemController.fallbackHint
            PiLog.warn("登录项待用户批准（SMAppService.requiresApproval）", "app")
        case .failed(let reason):
            launchAtLoginEnabled = false
            launchAtLoginNeedsApproval = false
            launchAtLoginDetail = "注册登录项失败：\(reason)\n" + LoginItemController.fallbackHint
            PiLog.warn("登录项注册失败：\(reason)", "app")
        }
    }

    // MARK: - 数据刷新

    public func refreshAll() async {
        await workspace.refreshProjects()
        // PiCore 重启后 supervisor 的项目登记是内存态，`/api/projects` 会先返回空列表。
        // 直接刷新会让详情区切到「还没有选择项目」，正在看/正在输出的会话看起来凭空消失；
        // 这里用最近一次已知路径静默重新登记，且**不**调用 sessions.reset()。
        if workspace.projects.isEmpty,
           let path = lastProjectPath,
           FileManager.default.fileExists(atPath: path) {
            PiLog.warn("项目列表为空（PiCore 可能刚重启），自动重新登记：\(path)", "app")
            await workspace.openProject(path: path)
        }
        if let project = workspace.selectedProject {
            lastProjectPath = project.path
        }
        await workspace.refreshSessions()
        if let projectId = workspace.selectedProject?.projectId {
            await bridge?.setResumeProject(projectId)
        }
        if detailTab == .changes {
            await workspace.refreshChanges()
            await workspace.refreshCheckpoints()
            await workspace.refreshWorktrees()
        }
        if detailTab == .files { await workspace.listFiles(path: "") }
        await refreshSessionState()
        await refreshInbox()
        isInitialLoadDone = true
    }

    public func selectTab(_ tab: DetailTab) {
        detailTab = tab
        Task {
            switch tab {
            case .conversation: break
            case .changes:
                await workspace.refreshChanges()
                await workspace.refreshCheckpoints()
                await workspace.refreshWorktrees()
            case .files: await workspace.listFiles(path: "")
            }
        }
    }

    public func selectProject(_ project: ProjectRecord) async {
        // 只有真正切换到不同项目才清空会话；列表刷新/重复选中同一项目回写
        // selection 时不能 reset，否则正在输出的内容会被整段清掉。
        let changed = ConversationPresentation.shouldResetSession(
            currentProjectId: workspace.selectedProjectId,
            targetProjectId: project.projectId
        )
        workspace.selectedProjectId = project.projectId
        lastProjectPath = project.path
        await bridge?.setResumeProject(project.projectId)
        if changed {
            sessions.reset()
            sessionState = nil
            availableModels = []
            planMode = false
            canRetryLastTurn = false
            // 上一轮的 prompt 属于旧项目，切项目后必须作废，禁止「重试本轮」跨项目重发。
            lastPromptText = nil
            lastPromptProjectId = nil
        }
        await workspace.refreshSessions()
        await workspace.refreshChanges()
        await refreshSessionState()
    }

    public func addProject(path: String) async {
        guard let project = await workspace.openProject(path: path) else { return }
        await selectProject(project)
        toast = "已登记项目：\(project.displayName)"
    }

    // MARK: - 会话操作

    public func sendPrompt() async {
        // 防重复提交：双击发送按钮、或回车与按钮几乎同时触发时，之前会发两次 prompt
        // （表现为"没点也会自动又提交一次"）。
        guard !isSendingPrompt else { return }
        let text = composerText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        guard let projectId = workspace.selectedProject?.projectId else {
            toast = "请先在侧边栏选择或登记一个项目。"
            return
        }
        guard let bridge else {
            toast = "尚未连接 PiCore。"
            return
        }
        // 运行中发送 = steer 追加指令（不打断当前轮）；空闲时才开新 turn。
        if sessions.isStreaming {
            isSendingPrompt = true
            defer { isSendingPrompt = false }
            composerText = ""
            let localId = sessions.appendUserPrompt(text)
            do {
                try await bridge.steer(projectId: projectId, text: text)
            } catch {
                let failure = (error as? BridgeFailure) ?? BridgeFailure(code: "WS_SEND_FAILED", message: error.localizedDescription)
                // 追加指令没发出去：撤掉本地回显并把文字退回输入框，不能留下
                // 「界面显示已发送、pi 其实没收到」的假象。
                sessions.discardLocalUserMessage(localId)
                composerText = text
                lastError = failure.errorDescription
                toast = "追加指令发送失败，内容已退回输入框。"
            }
            return
        }
        isSendingPrompt = true
        defer { isSendingPrompt = false }
        composerText = ""
        lastPromptText = text
        lastPromptProjectId = projectId
        sessions.appendUserPrompt(text)
        do {
            try await bridge.prompt(projectId: projectId, text: text, sessionId: sessions.sessionId)
        } catch {
            let failure = (error as? BridgeFailure) ?? BridgeFailure(code: "WS_SEND_FAILED", message: error.localizedDescription)
            sessions.failTurn(failure)
            lastError = failure.errorDescription
            canRetryLastTurn = true
        }
    }

    public func abortTurn() async {
        guard let projectId = workspace.selectedProject?.projectId, let bridge else { return }
        do {
            try await bridge.abort(projectId: projectId)
        } catch {
            toast = WorkspaceStore.describe(error)
        }
    }

    public func newSession() async {
        guard let projectId = workspace.selectedProject?.projectId, let bridge else { return }
        // 先发请求、成功后再清空：之前先 reset 再请求，一旦 PiCore 侧失败
        // （READ_ONLY_MODE / 超时 / pi 未就绪）本地会话已被清空且无法恢复。
        do {
            try await bridge.newSession(projectId: projectId)
            sessions.reset()
            permissions.clearAll()
            canRetryLastTurn = false
            await workspace.refreshSessions()
            await refreshSessionState()
        } catch {
            toast = WorkspaceStore.describe(error)
        }
    }

    /// 切换到历史会话：先用 `switch_session` 让 PiCore 打开该会话，再用磁盘转录重建界面。
    public func openSession(_ session: SessionSummary) async {
        workspace.selectedSessionId = session.sessionId
        sessions.switchSession(session.sessionId)
        if let projectId = workspace.selectedProject?.projectId {
            _ = try? await bridge?.switchSession(projectId: projectId, sessionId: session.sessionId)
        }
        if let transcript = await workspace.loadTranscript(sessionId: session.sessionId) {
            sessions.loadTranscript(transcript.messages ?? [], sessionId: session.sessionId)
        }
        canRetryLastTurn = false
        await refreshSessionState()
    }

    /// 用 `get_messages` 从 PiCore 侧重建当前会话（权威来源）。
    public func reloadMessages() async {
        guard let projectId = workspace.selectedProject?.projectId, let bridge else { return }
        do {
            try await bridge.getMessages(projectId: projectId, sessionId: sessions.sessionId)
        } catch {
            toast = WorkspaceStore.describe(error)
        }
    }

    // MARK: - 会话右键菜单（一期）

    /// 当前活动会话 ID（PiCore 侧同一时刻只有一个打开的会话）。
    public var currentSessionId: String? { sessions.sessionId }

    /// 已有会话操作在跑时不再叠加，避免同一会话并发写。
    private func sessionActionAllowed() -> Bool {
        guard !workspace.isSessionActionBusy else {
            toast = "上一个会话操作还在进行中，请稍候。"
            return false
        }
        return true
    }

    @discardableResult
    private func reportSessionError() -> Bool {
        if let error = workspace.lastSessionActionError {
            toast = error
            workspace.clearSessionActionError()
            return false
        }
        return true
    }

    public func renameSession(_ session: SessionSummary, to name: String) async -> Bool {
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            toast = "会话名称不能为空。"
            return false
        }
        guard sessionActionAllowed() else { return false }
        let ok = await workspace.renameSession(sessionId: session.sessionId, name: trimmed)
        guard ok, reportSessionError() else { return false }
        toast = "已重命名为「\(trimmed)」"
        return true
    }

    /// 导出 HTML，返回落盘路径（失败返回 nil 并已弹 toast）。
    public func exportSession(_ session: SessionSummary) async -> String? {
        guard sessionActionAllowed() else { return nil }
        let path = await workspace.exportSession(sessionId: session.sessionId)
        guard let path, reportSessionError() else { return nil }
        toast = "已导出：\((path as NSString).lastPathComponent)"
        return path
    }

    /// 压缩上下文：走 WS 控制面（`compact`），与 CLI 的 `/compact` 同一条链路。
    public func compactSession() async {
        guard sessionActionAllowed() else { return }
        guard let projectId = workspace.selectedProject?.projectId, let bridge else {
            toast = "尚未连接 PiCore。"
            return
        }
        do {
            _ = try await bridge.compactSession(projectId: projectId)
            toast = "已请求压缩上下文"
        } catch {
            toast = WorkspaceStore.describe(error)
        }
    }

    public func sessionStats(_ session: SessionSummary) async -> SessionStats? {
        guard sessionActionAllowed() else { return nil }
        let stats = await workspace.sessionStats(sessionId: session.sessionId)
        guard stats != nil, reportSessionError() else { return nil }
        return stats
    }

    /// 分叉候选：条目树里 role=user 的节点（PiCore 的 fork 只接受用户消息 entryId）。
    public func forkCandidates(for session: SessionSummary) async -> [SessionTreeNode] {
        guard sessionActionAllowed() else { return [] }
        let tree = await workspace.sessionTree(sessionId: session.sessionId)
        guard reportSessionError() else { return [] }
        return (tree?.nodes ?? []).filter(\.isForkCandidate)
    }

    public func forkSession(_ session: SessionSummary, at entryId: String) async -> String? {
        guard sessionActionAllowed() else { return nil }
        let newId = await workspace.forkSession(sessionId: session.sessionId, entryId: entryId)
        guard let newId, reportSessionError() else { return nil }
        // PiCore 侧已经切到新会话，本地跟着换到新 id 再拉一次转录，
        // 否则界面还停在旧会话的消息上。
        sessions.switchSession(newId)
        permissions.clearAll()
        await reloadMessages()
        toast = "已从该消息分叉出新会话"
        return newId
    }

    public func cloneSession(_ session: SessionSummary) async -> String? {
        guard sessionActionAllowed() else { return nil }
        let newId = await workspace.cloneSession(sessionId: session.sessionId)
        guard let newId, reportSessionError() else { return nil }
        sessions.switchSession(newId)
        permissions.clearAll()
        await reloadMessages()
        toast = "已克隆出新会话"
        return newId
    }

    /// 删除（移入回收站）。调用方负责弹确认框；这里只执行。
    public func deleteSession(_ session: SessionSummary) async {
        guard sessionActionAllowed() else { return }
        guard session.sessionId != currentSessionId else {
            // 后端同样会拒绝，这里提前拦住，避免用户白点一次。
            toast = "该会话当前处于打开状态，请先切换到其他会话再删除。"
            return
        }
        let ok = await workspace.deleteSession(sessionId: session.sessionId)
        guard ok, reportSessionError() else { return }
        toast = "已移入回收站"
    }

    // MARK: - 会话回收站（`_trash`：只读 + 清理）
    //
    // 真删的授权链固定为：预览（dryRun）→ 界面二次确认 → `collectTrash`。
    // 这里不提供「跳过预览直接清」的入口，避免误触把回收站清空。

    /// 打开窗口时拉快照；失败原因由 store 记录，界面直接读 `trashState`。
    // MARK: - 用量汇总（独立窗口）

    public func refreshUsage(days: Int? = nil) async {
        await workspace.refreshUsage(days: days)
    }

    // MARK: - 后台任务（B5 扩展契约，仅能力声明后可用）

    public func refreshTasks() async {
        await workspace.refreshTasks()
    }

    /// 把命令行拆成 argv 后经 PiCore 启动；失败原因写回 toast（不静默吞掉）。
    @discardableResult
    public func startBackgroundTask(title: String, command: String) async -> Bool {
        guard backgroundTasksAvailable else {
            toast = "服务端未声明后台任务能力。"
            return false
        }
        guard serverMode != "readonly" else {
            toast = "只读模式下不能启动后台任务。"
            return false
        }
        guard let projectId = workspace.selectedProject?.projectId else {
            toast = "先选择一个项目再启动后台任务。"
            return false
        }
        let argv: [String]
        do {
            argv = try TaskCommandLine.parse(command)
        } catch {
            toast = (error as? LocalizedError)?.errorDescription ?? "命令格式有误"
            return false
        }
        guard !argv.isEmpty else {
            toast = "命令不能为空。"
            return false
        }
        let ok = await workspace.startTask(projectId: projectId, title: title, argv: argv)
        if ok {
            toast = "已启动后台任务"
        } else {
            toast = workspace.lastTasksError ?? "启动后台任务失败"
        }
        return ok
    }

    @discardableResult
    public func cancelBackgroundTask(taskId: String) async -> Bool {
        guard serverMode != "readonly" else {
            toast = "只读模式下不能取消后台任务。"
            return false
        }
        let ok = await workspace.cancelTask(taskId: taskId)
        toast = ok ? "已请求取消后台任务" : (workspace.lastTasksError ?? "取消后台任务失败")
        return ok
    }

    /// 导出用量：成功返回 (数据, 文件名)；失败把原因写进 `workspace.usageExportError`。
    public func exportUsage(format: String) async -> (data: Data, filename: String)? {
        await workspace.exportUsage(format: format)
    }

    public func refreshTrash() async {
        await workspace.refreshTrash()
    }

    /// dryRun 预览，返回「将删几条 / 释放多少」；失败弹 toast 并返回 nil。
    public func previewTrashCollect() async -> TrashCollectResult? {
        let result = await workspace.previewTrashCollect()
        if result == nil, let error = workspace.lastTrashError {
            toast = error
        }
        return result
    }

    /// 真删回收站（`_trash` 内的文件，不影响活动会话）。
    public func collectTrash() async {
        guard let result = await workspace.collectTrash() else {
            if let error = workspace.lastTrashError { toast = error }
            return
        }
        if result.removedCountValue == 0 {
            toast = "没有需要清理的条目。"
        } else {
            toast = "已清理 \(result.removedCountValue) 条，释放 \(result.freedBytesLabel)"
        }
    }

    // MARK: - 自动化冒烟（PIMAC_AUTOPROMPT）

    private func scheduleAutoPromptIfNeeded() {
        guard let autoPromptText, autoPromptTask == nil else { return }
        autoPromptTask = Task { [weak self] in
            guard let self else { return }
            await self.runAutoPrompt(autoPromptText)
        }
    }

    private func runAutoPrompt(_ text: String) async {
        PiLog.info("AUTOPROMPT_START text=\(text)", "app")

        // 项目必须先在 PiCore 登记，否则 WS 会回 PROJECT_NOT_FOUND
        let envPath = ProcessInfo.processInfo.environment["PIMAC_PROJECT"] ?? FileManager.default.currentDirectoryPath
        if workspace.projects.isEmpty {
            await workspace.openProject(path: envPath)
        }
        guard let projectId = workspace.selectedProject?.projectId else {
            PiLog.error("AUTOPROMPT_ABORT 无可用项目", "app")
            if exitAfterAutoPrompt { exit(2) }
            return
        }
        await bridge?.setResumeProject(projectId)
        PiLog.info("AUTOPROMPT_PROJECT projectId=\(projectId) path=\(envPath)", "app")

        composerText = text
        await sendPrompt()
        PiLog.info("AUTOPROMPT_SENT", "app")

        // 等待轮次结束（或 30s 超时）
        let deadline = Date().addingTimeInterval(30)
        while Date() < deadline {
            if !sessions.isStreaming, sessions.acceptedDeltaCount > 0 {
                let chars = sessions.messages.reduce(0) { $0 + $1.text.count }
                PiLog.info(
                    "AUTOPROMPT_DONE deltas=\(sessions.acceptedDeltaCount) messages=\(sessions.messages.count) chars=\(chars) permissions=\(permissions.cards.count)",
                    "app"
                )
                if exitAfterAutoPrompt {
                    try? await Task.sleep(nanoseconds: 300_000_000)
                    exit(0)
                }
                return
            }
            try? await Task.sleep(nanoseconds: 200_000_000)
        }
        PiLog.warn("AUTOPROMPT_TIMEOUT deltas=\(sessions.acceptedDeltaCount)", "app")
        if exitAfterAutoPrompt { exit(3) }
    }
}
