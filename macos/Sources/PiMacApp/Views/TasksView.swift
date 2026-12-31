import PiMacKit
import SwiftUI

/// 后台任务窗口（B5 扩展契约）：PiCore 本地执行长耗时命令，argv 直传不经 shell。
///
/// 入口只在 `hello.ack.capabilities.backgroundTasks == true` 时出现在菜单里；
/// 窗口本身不碰进程，只经 `GET /api/tasks` / `POST /api/tasks` / `cancel` 与 PiCore 交互。
struct TasksWindowView: View {
    @EnvironmentObject private var model: AppModel
    @State private var title = ""
    @State private var command = ""
    @State private var formError = ""

    private var store: WorkspaceStore { model.workspace }

    private var canWrite: Bool {
        model.backgroundTasksAvailable && model.serverMode != "readonly"
    }

    private var selectedProjectId: Binding<String?> {
        Binding(
            get: { store.selectedProjectId ?? store.projects.first?.projectId },
            set: { store.selectedProjectId = $0 }
        )
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            header
            Divider()
            form
            Divider()
            content
        }
        .frame(minWidth: 720, minHeight: 560)
        .task { await model.refreshTasks() }
    }

    private var header: some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text("后台任务")
                    .font(.title3.weight(.semibold))
                Text("PiCore 本地执行：argv 数组直传，不经过 shell；输出只保留尾部，重启后清空。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            Button {
                Task { await model.refreshTasks() }
            } label: {
                Image(systemName: "arrow.clockwise")
            }
            .help("刷新任务列表")
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
    }

    private var form: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 10) {
                Picker("项目", selection: selectedProjectId) {
                    ForEach(store.projects, id: \.projectId) { project in
                        Text(project.name.isEmpty ? project.projectId : project.name).tag(Optional(project.projectId))
                    }
                }
                .frame(maxWidth: 240)
                .disabled(store.projects.isEmpty)
                TextField("标题（可选，默认取命令）", text: $title)
                    .textFieldStyle(.roundedBorder)
                    .frame(maxWidth: 220)
            }
            HStack(spacing: 10) {
                TextField("命令，如 /bin/sh -c \"npm test\" 或 python3 -m pytest -q", text: $command)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(.body, design: .monospaced))
                    .onSubmit { submit() }
                Button(store.tasksInFlight ? "提交中…" : "启动") { submit() }
                    .disabled(!canWrite || store.tasksInFlight || store.selectedProject == nil || command.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
            if model.serverMode == "readonly" {
                Text("只读模式下只能查看，不能启动或取消任务。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            if !formError.isEmpty {
                Text(formError)
                    .font(.caption)
                    .foregroundStyle(.red)
            }
            if let error = store.lastTasksError, !error.isEmpty {
                Text(error)
                    .font(.caption)
                    .foregroundStyle(.red)
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
    }

    private func submit() {
        formError = ""
        do {
            let argv = try TaskCommandLine.parse(command)
            guard !argv.isEmpty else {
                formError = "命令不能为空"
                return
            }
        } catch {
            formError = (error as? LocalizedError)?.errorDescription ?? "命令格式有误"
            return
        }
        Task {
            if await model.startBackgroundTask(title: title, command: command) {
                title = ""
                command = ""
            }
        }
    }

    @ViewBuilder
    private var content: some View {
        if store.backgroundTasks.isEmpty {
            switch store.tasksState {
            case .loading:
                ProgressView("读取后台任务…")
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            case .failed(let message):
                VStack(spacing: 8) {
                    Image(systemName: "exclamationmark.triangle")
                    Text(message)
                        .font(.caption)
                        .multilineTextAlignment(.center)
                    Button("重试") { Task { await model.refreshTasks() } }
                }
                .padding()
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            default:
                Text("还没有后台任务。长耗时命令（测试 / 构建 / 本地服务）可放这里跑。")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        } else {
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 10) {
                    ForEach(store.backgroundTasks) { task in
                        taskRow(task)
                        Divider()
                    }
                }
                .padding(16)
            }
        }
    }

    private func taskRow(_ task: BackgroundTaskInfo) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(task.title)
                    .font(.headline)
                Text(task.statusLabel)
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(statusColor(task.status))
                Text(task.resultDetail)
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .monospacedDigit()
                if let bytes = task.outputBytes, bytes > 0 {
                    Text("\(bytes) 字节")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .monospacedDigit()
                }
                Spacer()
                if task.isRunning {
                    Button("取消") {
                        Task { _ = await model.cancelBackgroundTask(taskId: task.taskId) }
                    }
                    .disabled(model.serverMode == "readonly" || store.tasksInFlight)
                }
            }
            Text(task.commandText)
                .font(.system(.caption, design: .monospaced))
                .foregroundStyle(.secondary)
                .lineLimit(2)
                .textSelection(.enabled)
            if let tail = task.outputTail, !tail.isEmpty {
                ScrollView {
                    Text(tail)
                        .font(.system(size: 11, design: .monospaced))
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .textSelection(.enabled)
                }
                .frame(maxHeight: 120)
                .padding(8)
                .background(Color.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 8))
            }
        }
    }

    private func statusColor(_ status: String) -> Color {
        switch status {
        case "running": return .accentColor
        case "succeeded": return .green
        case "failed": return .red
        case "cancelled": return .secondary
        default: return .primary
        }
    }
}
