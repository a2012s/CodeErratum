import PiMacKit
import SwiftUI

/// 变更工作台：左列 git 变更 + 轮次检查点，右列 diff 与变更操作（打开 / 还原 / 暂存 / 提交）。
struct ChangesView: View {
    @EnvironmentObject private var model: AppModel
    @State private var selectedPath: String?
    @State private var showCommitSheet = false
    @State private var commitMessage = ""
    @State private var revertTarget: String?
    @State private var restoreTarget: CheckpointRecord?
    /// 待确认删除的检查点（删 ref 不可撤销，必须二次确认）。
    @State private var deleteCheckpointTarget: CheckpointRecord?
    @State private var showNewBranchSheet = false
    @State private var newBranchName = ""

    var body: some View {
        HSplitView {
            VStack(spacing: 0) {
                HStack(spacing: 8) {
                    Text("变更")
                        .font(.callout.weight(.semibold))
                    if !model.workspace.changes.isEmpty {
                        Text("\(model.workspace.changes.count)")
                            .font(.caption2)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 1)
                            .background(Color.secondary.opacity(0.15), in: Capsule())
                    }
                    Spacer()
                    Button {
                        Task {
                            await model.workspace.refreshChanges()
                            await model.refreshCheckpoints()
                            await model.refreshGitHistory()
                            selectedPath = nil
                        }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                    .buttonStyle(.borderless)
                    .help("刷新 git 变更、分支、历史与检查点")
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 8)

                branchBar

                HStack(spacing: 8) {
                    Button {
                        Task { await model.stageAllChanges() }
                    } label: {
                        Label("暂存全部", systemImage: "tray.and.arrow.down")
                    }
                    .controlSize(.small)
                    .disabled(model.workspace.changes.isEmpty || model.workspace.isChangesActionBusy || model.serverMode == "readonly")

                    Button {
                        commitMessage = ""
                        showCommitSheet = true
                    } label: {
                        Label("提交…", systemImage: "checkmark.circle")
                    }
                    .controlSize(.small)
                    .disabled(model.workspace.changes.isEmpty || model.workspace.isChangesActionBusy || model.serverMode == "readonly")

                    if model.workspace.isChangesActionBusy {
                        ProgressView()
                            .controlSize(.small)
                    }
                    Spacer()
                }
                .padding(.horizontal, 12)
                .padding(.bottom, 8)
                Divider()
                content
                Divider()
                checkpointSection
                Divider()
                historySection
            }
            .frame(minWidth: 280, idealWidth: 330, maxWidth: 430)

            diffPane
                .frame(minWidth: 380)
        }
        .task {
            if model.workspace.changes.isEmpty {
                await model.workspace.refreshChanges()
            }
            await model.refreshCheckpoints()
            await model.refreshGitHistory()
        }
        .sheet(isPresented: $showCommitSheet) {
            VStack(alignment: .leading, spacing: 12) {
                Text("提交改动")
                    .font(.headline)
                Text("将把当前全部改动（含未跟踪文件）暂存并提交到当前分支。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                TextField("提交说明（必填）", text: $commitMessage, axis: .vertical)
                    .textFieldStyle(.roundedBorder)
                    .lineLimit(2...4)
                HStack {
                    Spacer()
                    Button("取消") { showCommitSheet = false }
                    Button("提交") {
                        let message = commitMessage
                        showCommitSheet = false
                        Task { await model.commitChanges(message: message) }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(commitMessage.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
            .padding(18)
            .frame(minWidth: 420)
        }
        .sheet(isPresented: $showNewBranchSheet) {
            VStack(alignment: .leading, spacing: 12) {
                Text("新建分支")
                    .font(.headline)
                Text("从当前 HEAD 新建并立即切换；工作区有未提交改动会被拒绝。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                TextField("分支名（如 feature/xxx）", text: $newBranchName)
                    .textFieldStyle(.roundedBorder)
                    .onSubmit { createBranchFromSheet() }
                HStack {
                    Spacer()
                    Button("取消") { showNewBranchSheet = false }
                    Button("新建并切换") { createBranchFromSheet() }
                        .buttonStyle(.borderedProminent)
                        .disabled(newBranchName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
            .padding(18)
            .frame(minWidth: 380)
        }
        .alert(
            "还原文件？",
            isPresented: Binding(
                get: { revertTarget != nil },
                set: { if !$0 { revertTarget = nil } }
            ),
            presenting: revertTarget
        ) { path in
            Button("还原", role: .destructive) {
                revertTarget = nil
                Task {
                    await model.revertChange(path: path)
                    selectedPath = nil
                    await model.workspace.loadDiff(path: nil)
                }
            }
            Button("取消", role: .cancel) { revertTarget = nil }
        } message: { path in
            Text("「\(path)」会被恢复到 HEAD；若它是未跟踪文件则会被删除。此操作不可撤销。")
        }
        .alert(
            "恢复检查点？",
            isPresented: Binding(
                get: { restoreTarget != nil },
                set: { if !$0 { restoreTarget = nil } }
            ),
            presenting: restoreTarget
        ) { checkpoint in
            Button("恢复", role: .destructive) {
                restoreTarget = nil
                Task {
                    await model.restoreCheckpoint(checkpoint)
                    selectedPath = nil
                    await model.workspace.loadDiff(path: nil)
                }
            }
            Button("取消", role: .cancel) { restoreTarget = nil }
        } message: { checkpoint in
            Text("工作树会回到「\(checkpoint.label ?? checkpoint.checkpointId)」时的状态（未跟踪文件保留）。当前未提交改动会丢失。")
        }
        .alert(
            "删除检查点？",
            isPresented: Binding(
                get: { deleteCheckpointTarget != nil },
                set: { if !$0 { deleteCheckpointTarget = nil } }
            ),
            presenting: deleteCheckpointTarget
        ) { checkpoint in
            Button("删除", role: .destructive) {
                deleteCheckpointTarget = nil
                Task { await model.deleteCheckpoint(checkpoint) }
            }
            Button("取消", role: .cancel) { deleteCheckpointTarget = nil }
        } message: { checkpoint in
            Text("「\(checkpoint.label ?? checkpoint.checkpointId)」这个回退点会被移除，之后无法再回到它。工作树与提交历史不受影响。")
        }
        .alert(
            "工作区有未提交改动",
            isPresented: Binding(
                get: { model.workspace.restoreConflict != nil },
                set: { if !$0 { model.dismissRestoreConflict() } }
            ),
            presenting: model.workspace.restoreConflict
        ) { _ in
            Button("覆盖并恢复", role: .destructive) {
                Task { await model.confirmRestoreOverwrite() }
            }
            Button("取消", role: .cancel) { model.dismissRestoreConflict() }
        } message: { conflict in
            Text(
                "恢复到「\(conflict.label)」会丢弃下列未提交改动（\(conflict.count) 个文件），此操作不可撤销：\n\n\(conflict.pathsPreview)"
            )
        }
    }

    @ViewBuilder
    private var content: some View {
        switch model.workspace.changesState {
        case .loading:
            ProgressView("读取 git 状态…")
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        case .failed(let message):
            VStack(spacing: 8) {
                Image(systemName: "exclamationmark.triangle")
                Text(message)
                    .font(.caption)
                    .multilineTextAlignment(.center)
                Button("重试") {
                    Task { await model.workspace.refreshChanges() }
                }
            }
            .padding()
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        default:
            if model.workspace.changes.isEmpty {
                Text("工作区干净，没有未提交变更")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                List(selection: $selectedPath) {
                    ForEach(model.workspace.changes) { change in
                        ChangeRow(change: change)
                            .tag(change.path)
                            .contextMenu {
                                Button("打开文件") {
                                    Task { await model.revealChange(path: change.path, open: true) }
                                }
                                Button("在 Finder 中显示") {
                                    Task { await model.revealChange(path: change.path) }
                                }
                                Divider()
                                Button("还原该文件…", role: .destructive) {
                                    revertTarget = change.path
                                }
                            }
                    }
                }
                .listStyle(.inset)
                .onChange(of: selectedPath) { _, newValue in
                    Task { await model.workspace.loadDiff(path: newValue) }
                }
            }
        }
    }

    // MARK: - 分支与历史

    private var branchBar: some View {
        HStack(spacing: 6) {
            Image(systemName: "arrow.triangle.branch")
                .font(.caption)
                .foregroundStyle(.secondary)
            if let branches = model.workspace.branches {
                Menu {
                    ForEach(branches.branches ?? []) { branch in
                        Button {
                            guard !branch.current else { return }
                            Task { await model.checkoutBranch(branch.name) }
                        } label: {
                            Text(branch.current ? "✓ \(branch.name)" : branch.name)
                        }
                    }
                } label: {
                    Text(branches.displayCurrent)
                        .font(.system(.caption, design: .monospaced))
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
                .menuStyle(.borderlessButton)
                .disabled(
                    model.workspace.isChangesActionBusy
                        || model.serverMode == "readonly"
                        || (branches.branches ?? []).count <= 1
                )
                .help("切换本地分支（工作区有未提交改动时会被拒绝）")
                Text(branches.headShort)
                    .font(.system(.caption2, design: .monospaced))
                    .foregroundStyle(.secondary)
            } else {
                Text("不是 git 仓库")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            Button {
                newBranchName = ""
                showNewBranchSheet = true
            } label: {
                Label("新建分支", systemImage: "plus")
                    .font(.caption)
            }
            .controlSize(.mini)
            .disabled(model.workspace.isChangesActionBusy || model.serverMode == "readonly")
            .help("从当前 HEAD 新建并切换分支")
        }
        .padding(.horizontal, 12)
        .padding(.bottom, 8)
    }

    private func createBranchFromSheet() {
        let name = newBranchName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty else { return }
        showNewBranchSheet = false
        Task { await model.checkoutBranch(name, create: true) }
    }

    private var historySection: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 6) {
                Image(systemName: "list.bullet.rectangle")
                Text("提交历史")
                    .font(.caption.weight(.semibold))
                Spacer()
                Button {
                    Task { await model.refreshGitHistory() }
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.caption)
                }
                .buttonStyle(.borderless)
                .help("刷新分支与提交历史")
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 6)

            if let message = model.workspace.gitHistoryState.errorText {
                Text(message)
                    .font(.caption2)
                    .foregroundStyle(.red)
                    .padding(.horizontal, 12)
                    .padding(.bottom, 6)
            } else if model.workspace.gitLog.isEmpty {
                Text(model.workspace.gitHistoryState.isLoading ? "读取提交历史…" : "还没有提交。")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .padding(.horizontal, 12)
                    .padding(.bottom, 8)
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 4) {
                        ForEach(model.workspace.gitLog.prefix(12)) { commit in
                            HStack(spacing: 6) {
                                Text(commit.shortSha)
                                    .font(.system(.caption2, design: .monospaced))
                                    .foregroundStyle(.secondary)
                                Text(commit.subject)
                                    .font(.caption2)
                                    .lineLimit(1)
                                    .truncationMode(.tail)
                                Spacer()
                            }
                            .padding(.horizontal, 12)
                            .padding(.vertical, 2)
                            .help("\(commit.author) · \(commit.date)")
                        }
                    }
                    .padding(.bottom, 6)
                }
                .frame(maxHeight: 130)
            }
        }
    }

    private var checkpointSection: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 6) {
                Image(systemName: "clock.arrow.circlepath")
                Text("轮次检查点")
                    .font(.caption.weight(.semibold))
                Spacer()
                Button {
                    Task { await model.refreshCheckpoints() }
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.caption)
                }
                .buttonStyle(.borderless)
                .help("刷新检查点")
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 6)

            if model.workspace.checkpoints.isEmpty {
                Text("工作树有未提交改动时，每轮对话开始前会自动打一份快照，可一键回退或删除。")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .padding(.horizontal, 12)
                    .padding(.bottom, 8)
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 4) {
                        ForEach(model.workspace.checkpoints.prefix(12)) { checkpoint in
                            HStack(spacing: 6) {
                                Text(checkpoint.shortCommit)
                                    .font(.system(.caption2, design: .monospaced))
                                    .foregroundStyle(.secondary)
                                Text(checkpoint.label ?? checkpoint.checkpointId)
                                    .font(.caption2)
                                    .lineLimit(1)
                                    .truncationMode(.tail)
                                Spacer()
                                Button("恢复") {
                                    restoreTarget = checkpoint
                                }
                                .controlSize(.mini)
                                .disabled(model.workspace.isChangesActionBusy || model.serverMode == "readonly")
                                Button {
                                    deleteCheckpointTarget = checkpoint
                                } label: {
                                    Image(systemName: "trash")
                                        .font(.caption)
                                }
                                .buttonStyle(.borderless)
                                .controlSize(.mini)
                                .help("删除这个检查点")
                                .disabled(model.workspace.isChangesActionBusy || model.serverMode == "readonly")
                            }
                            .padding(.horizontal, 12)
                            .padding(.vertical, 2)
                        }
                    }
                    .padding(.bottom, 6)
                }
                .frame(maxHeight: 130)
            }
        }
    }

    @ViewBuilder
    private var diffPane: some View {
        if let payload = model.workspace.selectedDiff {
            VStack(spacing: 0) {
                HStack(spacing: 8) {
                    Text(payload.path ?? "全部变更")
                        .font(.caption.weight(.semibold))
                        .lineLimit(1)
                        .truncationMode(.head)
                    if payload.truncated == true {
                        Text("已截断")
                            .font(.caption2)
                            .foregroundStyle(.orange)
                    }
                    Spacer()
                    if let path = payload.path, !path.isEmpty {
                        Button {
                            Task { await model.revealChange(path: path, open: true) }
                        } label: {
                            Label("打开", systemImage: "arrow.up.forward.app")
                        }
                        .controlSize(.small)
                        .help("用默认程序打开该文件")
                        Button {
                            Task { await model.revealChange(path: path) }
                        } label: {
                            Label("定位", systemImage: "folder")
                        }
                        .controlSize(.small)
                        .help("在 Finder 中显示")
                        Button(role: .destructive) {
                            revertTarget = path
                        } label: {
                            Label("还原", systemImage: "arrow.uturn.backward")
                        }
                        .controlSize(.small)
                        .disabled(model.workspace.isChangesActionBusy || model.serverMode == "readonly")
                        .help("恢复到 HEAD（未跟踪文件会被删除）")
                    }
                    Text("\(payload.lineCount ?? 0) 行")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                Divider()
                DiffTextView(diff: payload.diff ?? "")
            }
        } else {
            Text(selectedPath == nil ? "选择左侧文件查看 diff，或使用上方按钮暂存 / 提交" : "正在读取 diff…")
                .font(.callout)
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }
}

private struct ChangeRow: View {
    let change: GitChange

    var body: some View {
        HStack(spacing: 8) {
            Text(change.statusGlyph)
                .font(.system(.caption, design: .monospaced).weight(.bold))
                .foregroundStyle(color)
                .frame(width: 14)
            VStack(alignment: .leading, spacing: 1) {
                Text(change.path)
                    .font(.callout)
                    .lineLimit(1)
                    .truncationMode(.head)
                if let directory = change.directory, !directory.isEmpty {
                    Text(directory)
                        .font(.caption2)
                        .foregroundStyle(.tertiary)
                        .lineLimit(1)
                }
            }
            Spacer()
            Text(change.counterLabel)
                .font(.caption2)
                .foregroundStyle(.secondary)
        }
        .padding(.vertical, 1)
    }

    private var color: Color {
        switch change.statusGlyph {
        case "A": return .green
        case "M": return .orange
        case "D": return .red
        case "R": return .blue
        default: return .secondary
        }
    }
}

/// diff 文本渲染：按行着色。
struct DiffTextView: View {
    let diff: String

    private var lines: [String] {
        diff.isEmpty ? ["（空 diff）"] : diff.components(separatedBy: "\n")
    }

    var body: some View {
        ScrollView([.vertical, .horizontal]) {
            VStack(alignment: .leading, spacing: 0) {
                ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
                    Text(line.isEmpty ? " " : line)
                        .font(.system(size: 11.5, design: .monospaced))
                        .foregroundStyle(color(for: line))
                        .textSelection(.enabled)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 0.5)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            .padding(.vertical, 6)
        }
        .background(Color(nsColor: .textBackgroundColor))
    }

    private func color(for line: String) -> Color {
        if line.hasPrefix("+++") || line.hasPrefix("---") {
            return .secondary
        }
        if line.hasPrefix("+") { return .green }
        if line.hasPrefix("-") { return .red }
        if line.hasPrefix("@@") { return .blue }
        if line.hasPrefix("diff ") || line.hasPrefix("index ") { return .secondary }
        return .primary
    }
}
