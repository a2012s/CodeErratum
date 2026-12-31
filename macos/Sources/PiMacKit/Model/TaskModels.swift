import Foundation

/// 后台任务（B5 扩展契约）：`GET /api/tasks` 的条目。
///
/// 与 Web 端 `web/src/lib/tasks.ts` 同一口径：
/// - 任务由 PiCore 直接启动（argv 数组直传，不经 shell）；
/// - 状态 running / succeeded / failed / cancelled；
/// - 客户端入口只在 `hello.ack.capabilities.backgroundTasks == true` 时出现。
public struct BackgroundTaskInfo: Decodable, Sendable, Equatable, Identifiable {
    public let taskId: String
    public let projectId: String
    public let title: String
    public let argv: [String]?
    public let cwd: String?
    public let status: String
    public let exitCode: Int?
    public let pid: Int?
    public let startedAt: Double?
    public let endedAt: Double?
    public let cancelRequested: Bool?
    public let outputTail: String?
    public let outputBytes: Int?

    public var id: String { taskId }
    public var isRunning: Bool { status == "running" }
    public var statusLabel: String { TaskFormat.statusLabel(status) }
    public var resultDetail: String { TaskFormat.resultDetail(self) }
    public var commandText: String { TaskFormat.commandText(argv ?? []) }

    public init(
        taskId: String,
        projectId: String,
        title: String,
        argv: [String]? = nil,
        cwd: String? = nil,
        status: String,
        exitCode: Int? = nil,
        pid: Int? = nil,
        startedAt: Double? = nil,
        endedAt: Double? = nil,
        cancelRequested: Bool? = nil,
        outputTail: String? = nil,
        outputBytes: Int? = nil
    ) {
        self.taskId = taskId
        self.projectId = projectId
        self.title = title
        self.argv = argv
        self.cwd = cwd
        self.status = status
        self.exitCode = exitCode
        self.pid = pid
        self.startedAt = startedAt
        self.endedAt = endedAt
        self.cancelRequested = cancelRequested
        self.outputTail = outputTail
        self.outputBytes = outputBytes
    }
}

/// `GET /api/tasks` 列表包裹。
public struct TaskListPayload: Decodable, Sendable, Equatable {
    public let items: [BackgroundTaskInfo]?
}

public enum TaskFormat {
    public static func statusLabel(_ status: String) -> String {
        switch status {
        case "running": return "运行中"
        case "succeeded": return "已完成"
        case "failed": return "失败"
        case "cancelled": return "已取消"
        default: return status.isEmpty ? "未知" : status
        }
    }

    public static func resultDetail(_ task: BackgroundTaskInfo) -> String {
        if task.isRunning {
            if let pid = task.pid { return "PID \(pid)" }
            return ""
        }
        if let code = task.exitCode { return "退出码 \(code)" }
        if task.status == "cancelled" { return "已请求取消" }
        return ""
    }

    /// 命令数组 → 展示文本（只做视觉拼接，不负责重新解析执行）。
    public static func commandText(_ argv: [String]) -> String {
        argv.map { part in
            let needsQuote = part.rangeOfCharacter(from: CharacterSet.whitespacesAndNewlines.union(CharacterSet(charactersIn: "\"'\\"))) != nil
            if !needsQuote { return part }
            let escaped = part.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "\"", with: "\\\"")
            return "\"\(escaped)\""
        }.joined(separator: " ")
    }
}

/// 命令行拆词（与 Web 端 `parseCommandLine` 同口径，本地纯逻辑，不经 shell）。
public enum TaskCommandLine {
    public enum ParseError: Error, LocalizedError, Equatable {
        case unclosedQuote

        public var errorDescription: String? {
            switch self {
            case .unclosedQuote: return "引号未闭合"
            }
        }
    }

    public static func parse(_ input: String) throws -> [String] {
        var argv: [String] = []
        var current = ""
        var hasToken = false
        var quote: Character?
        let chars = Array(input)
        var i = 0
        while i < chars.count {
            let ch = chars[i]
            if let active = quote {
                if active == "'" {
                    if ch == "'" { quote = nil } else { current.append(ch) }
                    i += 1
                    continue
                }
                // 双引号：只认 \" 与 \\ 转义
                if ch == "\"" {
                    quote = nil
                } else if ch == "\\", i + 1 < chars.count, chars[i + 1] == "\"" || chars[i + 1] == "\\" {
                    current.append(chars[i + 1])
                    i += 1
                } else {
                    current.append(ch)
                }
                i += 1
                continue
            }
            if ch == "'" || ch == "\"" {
                quote = ch
                hasToken = true
                i += 1
                continue
            }
            if ch == "\\", i + 1 < chars.count {
                current.append(chars[i + 1])
                hasToken = true
                i += 2
                continue
            }
            if ch.isWhitespace {
                if hasToken {
                    argv.append(current)
                    current = ""
                    hasToken = false
                }
                i += 1
                continue
            }
            current.append(ch)
            hasToken = true
            i += 1
        }
        if quote != nil { throw ParseError.unclosedQuote }
        if hasToken { argv.append(current) }
        return argv
    }
}
