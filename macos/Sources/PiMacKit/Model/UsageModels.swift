import Foundation

/// 单次 LLM 请求的 token 用量。字段与 pi 的 `message.usage` 一一对应。
///
/// pi 自己的 TUI footer 就是拿这份数据画 `↑12k ↓3k R8k W0 $0.012`，PiMac 只是
/// 原样接过来展示，不做任何计费换算（口径由 provider / pi 决定）。
public struct TokenUsage: Decodable, Sendable, Equatable {
    public let input: Int
    public let output: Int
    public let cacheRead: Int
    public let cacheWrite: Int
    public let totalTokens: Int
    public let cost: TokenCost

    public init(
        input: Int,
        output: Int,
        cacheRead: Int,
        cacheWrite: Int,
        totalTokens: Int,
        cost: TokenCost
    ) {
        self.input = input
        self.output = output
        self.cacheRead = cacheRead
        self.cacheWrite = cacheWrite
        self.totalTokens = totalTokens
        self.cost = cost
    }
}

/// 单次请求的费用明细（单位：账户币种，pi 按 provider 定价换算）。
public struct TokenCost: Decodable, Sendable, Equatable {
    public let input: Double
    public let output: Double
    public let cacheRead: Double
    public let cacheWrite: Double
    public let total: Double

    public init(input: Double = 0, output: Double = 0, cacheRead: Double = 0, cacheWrite: Double = 0, total: Double = 0) {
        self.input = input
        self.output = output
        self.cacheRead = cacheRead
        self.cacheWrite = cacheWrite
        self.total = total
    }

    public static let zero = TokenCost()
}

/// `usage.message` 帧：一条 assistant 消息收口后的用量。
public struct MessageUsageReport: Decodable, Sendable, Equatable {
    public let projectId: String
    public let turnId: String
    public let messageId: String
    public let model: String
    public let provider: String
    public let stopReason: String
    public let usage: TokenUsage
    /// 当前模型的上下文窗口（取不到时为 0）。
    public let contextWindow: Int
}

/// 会话级累计用量（口径与 pi footer 相同：全部 assistant 消息求和）。
public struct SessionUsageTotals: Decodable, Sendable, Equatable {
    public let input: Int
    public let output: Int
    public let cacheRead: Int
    public let cacheWrite: Int
    public let totalTokens: Int
    public let cost: Double
    public let requests: Int
}

/// `usage.session` 帧：一轮结束时刷新的会话累计与上下文占用。
public struct SessionUsageReport: Decodable, Sendable, Equatable {
    public let projectId: String
    public let sessionId: String
    public let model: String
    public let contextWindow: Int
    /// 最近一次请求的 prompt 体量（input + 缓存读写），即"当前上下文占用"。
    public let contextTokens: Int
    public let contextPercent: Double
    public let usage: SessionUsageTotals
}

/// 与 pi footer 一致的 token 数量缩写：1000 以下原样、10k 以下一位小数、再往上取整。
public enum TokenFormat {
    public static func short(_ count: Int) -> String {
        if count < 1_000 { return "\(count)" }
        if count < 10_000 { return String(format: "%.1fk", Double(count) / 1_000) }
        if count < 1_000_000 { return "\(Int((Double(count) / 1_000).rounded()))k" }
        if count < 10_000_000 { return String(format: "%.1fM", Double(count) / 1_000_000) }
        return "\(Int((Double(count) / 1_000_000).rounded()))M"
    }

    /// `8.8k/131k（6.7%）` 这类上下文占用串。
    public static func context(tokens: Int, window: Int, percent: Double) -> String {
        guard window > 0 else { return short(tokens) }
        return String(format: "%@/%@（%.1f%%）", short(tokens), short(window), percent)
    }
}

// MARK: - 用量汇总（GET /api/usage/summary）

/// 一个时间桶的用量合计（今日 / 区间 / 按日共用）。
public struct UsageTotals: Decodable, Sendable, Equatable {
    public let date: String?
    public let input: Int
    public let output: Int
    public let cacheRead: Int
    public let cacheWrite: Int
    public let totalTokens: Int
    public let cost: Double
    public let messages: Int
    /// cacheRead / (input + cacheRead)；区间内没有输入时为 nil。
    public let cacheHitRate: Double?
}

/// 按模型的用量行。
public struct UsageModelRow: Decodable, Sendable, Equatable, Identifiable {
    public let provider: String
    public let model: String
    public let input: Int
    public let output: Int
    public let cacheRead: Int
    public let cacheWrite: Int
    public let totalTokens: Int
    public let cost: Double
    public let messages: Int
    public let cacheHitRate: Double?

    public var id: String { "\(provider)/\(model)" }
}

public struct UsageScanInfo: Decodable, Sendable, Equatable {
    public let files: Int
    public let skipped: Int
}

/// 会话文件账本的聚合快照（口径见 `picore/picore/usage.py`）。
public struct UsageSummary: Decodable, Sendable, Equatable {
    public let generatedAt: String
    public let timezone: String
    public let days: Int
    public let startDate: String
    public let endDate: String
    public let today: UsageTotals
    public let range: UsageTotals
    public let byDay: [UsageTotals]
    public let byModel: [UsageModelRow]
    public let scan: UsageScanInfo
}

/// 用量摘要的展示格式化（与 Web 端 `web/src/lib/usage.ts` 同口径）。
public enum UsageFormat {
    public static func tokens(_ value: Int) -> String {
        TokenFormat.short(value)
    }

    public static func cost(_ value: Double) -> String {
        value >= 1 ? String(format: "$%.2f", value) : String(format: "$%.4f", value)
    }

    public static func percent(_ rate: Double?) -> String {
        guard let rate, rate.isFinite else { return "—" }
        return String(format: "%.1f%%", rate * 100)
    }
}
