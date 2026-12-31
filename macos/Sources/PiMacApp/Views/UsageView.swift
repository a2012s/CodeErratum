import AppKit
import PiMacKit
import SwiftUI

/// 用量汇总窗口：今日 / 最近 N 天合计、缓存命中率、按模型与按日拆分、CSV / JSON 导出。
///
/// 数据源是 `GET /api/usage/summary`（会话文件账本），口径与 Web 端一致。
/// 导出走系统保存面板，不把 token 拼进 URL。
struct UsageWindowView: View {
    @EnvironmentObject private var model: AppModel

    private var store: WorkspaceStore { model.workspace }
    private let ranges = [7, 30, 90]

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            header
            Divider()
            content
            Divider()
            footer
        }
        .frame(minWidth: 680, minHeight: 560)
        .task { await model.refreshUsage() }
    }

    // MARK: - 头部

    private var header: some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text("用量汇总")
                    .font(.title3.weight(.semibold))
                Text("按本地时区归日；命中率 = 缓存读 /（输入 + 缓存读）；数据来自会话文件账本。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            Picker("", selection: Binding(
                get: { store.usageDays },
                set: { days in Task { await model.refreshUsage(days: days) } }
            )) {
                ForEach(ranges, id: \.self) { days in
                    Text("\(days) 天").tag(days)
                }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .frame(width: 220)

            Button {
                Task { await model.refreshUsage() }
            } label: {
                Image(systemName: "arrow.clockwise")
            }
            .help("重新统计")
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
    }

    // MARK: - 主体

    @ViewBuilder
    private var content: some View {
        if let summary = store.usageSummary {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    cards(summary)
                    modelSection(summary)
                    dayChart(summary)
                }
                .padding(16)
            }
            .overlay(alignment: .topTrailing) {
                if store.usageState.isLoading {
                    ProgressView().controlSize(.small).padding(10)
                }
            }
        } else {
            switch store.usageState {
            case .loading:
                ProgressView("统计用量…")
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            case .failed(let message):
                VStack(spacing: 8) {
                    Image(systemName: "exclamationmark.triangle")
                    Text(message)
                        .font(.caption)
                        .multilineTextAlignment(.center)
                    Button("重试") { Task { await model.refreshUsage() } }
                }
                .padding()
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            default:
                Text("暂无用量数据。")
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
    }

    private func cards(_ summary: UsageSummary) -> some View {
        HStack(alignment: .top, spacing: 12) {
            card(
                title: "今日（\(summary.today.date ?? summary.endDate)）",
                big: UsageFormat.tokens(summary.today.totalTokens),
                lines: [
                    breakdown(summary.today),
                    "成本 \(UsageFormat.cost(summary.today.cost))",
                ]
            )
            card(
                title: "最近 \(summary.days) 天合计（\(summary.startDate) ~ \(summary.endDate)）",
                big: UsageFormat.tokens(summary.range.totalTokens),
                lines: [
                    breakdown(summary.range),
                    "成本 \(UsageFormat.cost(summary.range.cost))",
                ]
            )
            card(
                title: "缓存命中率（最近 \(summary.days) 天）",
                big: UsageFormat.percent(summary.range.cacheHitRate),
                lines: [
                    "缓存读 \(UsageFormat.tokens(summary.range.cacheRead)) / 输入 \(UsageFormat.tokens(summary.range.input))"
                ]
            )
        }
    }

    private func breakdown(_ totals: UsageTotals) -> String {
        "入 \(UsageFormat.tokens(totals.input)) · 出 \(UsageFormat.tokens(totals.output)) · 缓存读 \(UsageFormat.tokens(totals.cacheRead)) · \(totals.messages) 轮"
    }

    private func card(title: String, big: String, lines: [String]) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.caption)
                .foregroundStyle(.secondary)
                .lineLimit(2)
            Text(big)
                .font(.system(size: 24, weight: .bold, design: .rounded))
                .monospacedDigit()
            ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
                Text(line)
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(12)
        .background(Color.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 10))
    }

    @ViewBuilder
    private func modelSection(_ summary: UsageSummary) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("按模型")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            if summary.byModel.isEmpty {
                Text("这段时间没有 assistant 用量记录。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else {
                ForEach(summary.byModel) { row in
                    HStack(spacing: 8) {
                        Text(row.model)
                            .font(.system(.caption, design: .monospaced))
                            .lineLimit(1)
                        Text("(\(row.provider))")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                        Spacer()
                        Text("\(UsageFormat.tokens(row.totalTokens)) tokens · \(row.messages) 轮 · 命中 \(UsageFormat.percent(row.cacheHitRate)) · \(UsageFormat.cost(row.cost))")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .monospacedDigit()
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func dayChart(_ summary: UsageSummary) -> some View {
        let maxTokens = max(1, summary.byDay.map(\.totalTokens).max() ?? 0)
        VStack(alignment: .leading, spacing: 6) {
            Text("按日")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            HStack(alignment: .bottom, spacing: 2) {
                ForEach(Array(summary.byDay.enumerated()), id: \.offset) { _, row in
                    Capsule()
                        .fill(row.totalTokens > 0 ? Color.accentColor : Color.secondary.opacity(0.2))
                        .frame(maxWidth: .infinity)
                        .frame(height: max(2, CGFloat(row.totalTokens) / CGFloat(maxTokens) * 80))
                        .help("\(row.date ?? "") · \(UsageFormat.tokens(row.totalTokens)) tokens · \(row.messages) 轮")
                }
            }
            .frame(height: 84, alignment: .bottom)
            HStack {
                Text(summary.startDate)
                Spacer()
                Text(summary.endDate)
            }
            .font(.caption2)
            .foregroundStyle(.secondary)
        }
    }

    // MARK: - 底部（导出）

    private var footer: some View {
        HStack(spacing: 10) {
            if let summary = store.usageSummary {
                Text("扫描 \(summary.scan.files) 个会话文件" + (summary.scan.skipped > 0 ? "，\(summary.scan.skipped) 条缺时间戳已跳过" : "") + " · 时区 \(summary.timezone)")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
            if let error = store.usageExportError {
                Text("导出失败：\(error)")
                    .font(.caption2)
                    .foregroundStyle(.red)
            }
            Spacer()
            Button("导出 CSV") { export(format: "csv") }
                .disabled(store.usageSummary == nil)
            Button("导出 JSON") { export(format: "json") }
                .disabled(store.usageSummary == nil)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 10)
    }

    private func export(format: String) {
        Task {
            guard let result = await model.exportUsage(format: format) else { return }
            let panel = NSSavePanel()
            panel.nameFieldStringValue = result.filename
            panel.canCreateDirectories = true
            if panel.runModal() == .OK, let url = panel.url {
                do {
                    try result.data.write(to: url)
                    model.toast = "已导出 \(result.filename)"
                } catch {
                    model.toast = "写入失败：\(error.localizedDescription)"
                }
            }
        }
    }
}
