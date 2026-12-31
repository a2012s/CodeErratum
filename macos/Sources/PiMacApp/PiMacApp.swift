import AppKit
import PiMacKit
import SwiftUI

@main
struct PiMacMain: App {
    @StateObject private var model = AppModel()
    @Environment(\.openWindow) private var openWindow

    init() {
        // `swift run PiMacApp` 不是 app bundle，需要显式把进程提升为前台应用，
        // 否则窗口不会出现在 Dock / 前台。
        NSApplication.shared.setActivationPolicy(.regular)
    }

    var body: some Scene {
        WindowGroup("PiMac") {
            RootView()
                .environmentObject(model)
                .frame(minWidth: 1000, minHeight: 640)
                .task {
                    await model.bootstrap()
                    NSApplication.shared.activate(ignoringOtherApps: true)
                }
        }
        .windowToolbarStyle(.unified)
        .commands {
            CommandGroup(after: .newItem) {
                Button("命令面板…") {
                    model.showCommandPalette = true
                }
                .keyboardShortcut("k", modifiers: .command)

                Button("新建会话") {
                    Task { await model.newSession() }
                }
                .keyboardShortcut("n", modifiers: [.command, .shift])

                Button("刷新全部") {
                    Task { await model.refreshAll() }
                }
                .keyboardShortcut("r", modifiers: .command)

                Button("重新连接 PiCore") {
                    Task { await model.reconnect() }
                }
                .keyboardShortcut("r", modifiers: [.command, .shift])

                Button("会话回收站…") {
                    openWindow(id: PiMacWindowID.trash)
                }
                .keyboardShortcut("t", modifiers: [.command, .shift])

                Button("用量汇总…") {
                    openWindow(id: PiMacWindowID.usage)
                }
                .keyboardShortcut("u", modifiers: [.command, .shift])
            }

            CommandGroup(after: .appSettings) {
                Button("设置…") {
                    model.showSettings = true
                }
                .keyboardShortcut(",", modifiers: .command)
            }
        }

        // 会话回收站：独立窗口（只读 + 清理），与主窗口共用同一个 AppModel / WorkspaceStore。
        Window("会话回收站", id: PiMacWindowID.trash) {
            TrashWindowView()
                .environmentObject(model)
        }
        .defaultSize(width: 720, height: 600)

        // 用量汇总：独立窗口（跨项目，读取会话文件账本；支持 CSV / JSON 导出）。
        Window("用量汇总", id: PiMacWindowID.usage) {
            UsageWindowView()
                .environmentObject(model)
        }
        .defaultSize(width: 760, height: 640)
    }
}
