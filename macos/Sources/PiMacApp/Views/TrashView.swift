import PiMacKit
import SwiftUI

/// 独立窗口的 scene id。菜单命令与侧栏按钮都从这里取，避免字符串写散。
enum PiMacWindowID {
    static let trash = "trash"
    static let usage = "usage"
    static let tasks = "tasks"
}

/// 会话回收站：**只读 + 清理**。
///
/// 数据全部来自 PiCore：`GET /api/sessions-trash` 给条目与统计，
/// `POST /api/sessions-trash/collect` 做 GC。窗口本身不碰磁盘，
/// 也不会按列表逐条删文件 —— 删哪些由服务端按阈值（512 MiB / 500 条 / 30 天）判定。
///
/// 真删的授权链固定为三步：`预览清理`（dryRun，磁盘无变化）→ 二次确认 → `确认清理`。
struct TrashWindowView: View {
    @EnvironmentObject private var model: AppModel
    @State private var confirmCollect = false

    private var store: WorkspaceStore { model.workspace }

    private var canCollect: Bool {
        store.trashPreview?.hasCandidates == true && !store.isTrashBusy
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            header
            Divider()
            content
            Divider()
            footer
        }
        .frame(minWidth: 640, minHeight: 520)
        .task { await model.refreshTrash() }
        .alert("清理回收站？", isPresented: $confirmCollect) {
            Button("取消", role: .cancel) {}
            Button("确认清理", role: .destructive) {
                Task { await model.collectTrash() }
            }
        } message: {
            Text(confirmMessage)
        }
    }

    // MARK: - 头部

    private var header: some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text("会话回收站")
                    .font(.title3.weight(.semibold))
                Text("删除的会话先落到 `_trash`，这里能看占用、按阈值清理。只清回收站，不影响进行中的会话。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer()
            Button {
                Task {
                    await model.refreshTrash()
                    store.clearTrashFeedback()
                }
            } label: {
                Label("刷新", systemImage: "arrow.clockwise")
            }
            .disabled(store.isTrashBusy || store.trashState.isLoading)
        }
        .padding(.horizontal, 20)
        .padding(.vertical, 16)
    }

    // MARK: - 主体

    @ViewBuilder
    private var content: some View {
        VStack(alignment: .leading, spacing: 12) {
            statsBar
            if let stats = store.trashStats, stats.isOverLimit {
                overLimitBanner(stats)
            }
            if case .failed(let message) = store.trashState {
                Label(message, systemImage: "exclamationmark.triangle.fill")
                    .font(.callout)
                    .foregroundStyle(.red)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 20)
            }
            entryList
        }
        .padding(.vertical, 14)
    }

    private var statsBar: some View {
        let stats = store.trashStats
        return HStack(spacing: 24) {
            statItem("条目", value: stats.map { "\($0.countValue)" } ?? "—")
            statItem("占用", value: stats?.bytesLabel ?? "—")
            statItem("最旧", value: Self.dateLabel(stats?.oldestDate))
            statItem("最新", value: Self.dateLabel(stats?.newestDate))
            Spacer()
            if let limits = stats?.limits {
                Text("上限 \(limits.maxBytesLabel) / \(limits.maxEntriesLabel) / \(limits.maxAgeDaysLabel)")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
        }
        .padding(.horizontal, 20)
    }

    private func statItem(_ label: String, value: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(label)
                .font(.caption2)
                .foregroundStyle(.secondary)
            Text(value)
                .font(.callout)
                .monospacedDigit()
        }
    }

    private func overLimitBanner(_ stats: TrashStats) -> some View {
        let reasons = stats.overLimitReasons
        let text = reasons.isEmpty ? "回收站已超过服务端阈值，建议清理。" : "回收站已超限：" + reasons.joined(separator: "；") + "。"
        return Label(text, systemImage: "exclamationmark.triangle.fill")
            .font(.callout)
            .foregroundStyle(.orange)
            .fixedSize(horizontal: false, vertical: true)
            .padding(10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Color.orange.opacity(0.12), in: RoundedRectangle(cornerRadius: 8))
            .padding(.horizontal, 20)
    }

    @ViewBuilder
    private var entryList: some View {
        if store.trashState.isLoading && store.trashEntries.isEmpty {
            ProgressView("正在读取回收站…")
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if store.trashEntries.isEmpty {
            emptyState
        } else {
            List(store.trashEntries) { entry in
                TrashEntryRow(entry: entry)
            }
            .listStyle(.inset)
        }
    }

    private var emptyState: some View {
        VStack(spacing: 8) {
            Image(systemName: "trash")
                .font(.system(size: 28))
                .foregroundStyle(.secondary)
            Text("回收站是空的")
                .font(.callout)
            Text("被删除的会话会先落到 `_trash`，到期或超限后再由这里的清理动作回收。")
                .font(.caption)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .padding(20)
    }

    // MARK: - 底部操作

    private var footer: some View {
        VStack(alignment: .leading, spacing: 10) {
            if let error = store.lastTrashError {
                Label(error, systemImage: "exclamationmark.octagon.fill")
                    .font(.callout)
                    .foregroundStyle(.red)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if let preview = store.trashPreview {
                resultBox(preview)
            }
            if let done = store.trashLastCollect {
                resultBox(done)
            }

            HStack(spacing: 10) {
                Button {
                    Task { await model.previewTrashCollect() }
                } label: {
                    Label("预览清理", systemImage: "eye")
                }
                .disabled(store.isTrashBusy || store.trashEntries.isEmpty)
                .help("dryRun：只算「会删掉哪些」，磁盘不会有任何变化")

                Button(role: .destructive) {
                    confirmCollect = true
                } label: {
                    Label("确认清理", systemImage: "trash.slash")
                }
                .disabled(!canCollect)
                .help(canCollect ? "按预览结果真正删除 _trash 内的文件" : "先做一次预览，确认要删的条目")

                if store.isTrashBusy {
                    ProgressView()
                        .controlSize(.small)
                }
                Spacer()
                Text("清理只删 `_trash` 里的会话文件，不能撤销。")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
        }
        .padding(.horizontal, 20)
        .padding(.vertical, 14)
    }

    private func resultBox(_ result: TrashCollectResult) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(result.title)
                .font(.callout.weight(.semibold))
            Text(result.summaryText)
                .font(.caption)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            (result.isPreview ? Color.blue : Color.green).opacity(0.10),
            in: RoundedRectangle(cornerRadius: 8)
        )
    }

    private var confirmMessage: String {
        guard let preview = store.trashPreview else {
            return "没有可用的预览结果。"
        }
        return "将永久删除 \(preview.removedCountValue) 条回收站条目，释放 \(preview.freedBytesLabel)。此操作不可撤销，进行中的会话不受影响。"
    }

    private static let formatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.dateFormat = "MM-dd HH:mm"
        return formatter
    }()

    private static func dateLabel(_ date: Date?) -> String {
        guard let date else { return "—" }
        return formatter.string(from: date)
    }
}

// MARK: - 行

private struct TrashEntryRow: View {
    let entry: TrashEntry

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: "doc.text")
                .foregroundStyle(.secondary)
            VStack(alignment: .leading, spacing: 2) {
                Text(entry.name)
                    .font(.callout)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Text(entry.path)
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
            Spacer(minLength: 12)
            Text(entry.sizeLabel)
                .font(.caption)
                .monospacedDigit()
            Text(entry.updatedDate.map { Self.formatter.string(from: $0) } ?? "—")
                .font(.caption)
                .foregroundStyle(.secondary)
                .monospacedDigit()
        }
        .padding(.vertical, 2)
    }

    private static let formatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.dateFormat = "MM-dd HH:mm"
        return formatter
    }()
}
