import AppKit
import SwiftUI
import UniformTypeIdentifiers

// MARK: - Data

enum LanguageMode: String, CaseIterable, Identifiable {
    case auto = "auto"
    case japanese = "ja"
    case korean = "ko"

    var id: String { rawValue }
    var label: String {
        switch self {
        case .auto: return "自动识别"
        case .japanese: return "日语"
        case .korean: return "韩语"
        }
    }
}

enum TranslateBackend: String, CaseIterable, Identifiable {
    case ollama = "ollama"
    case online = "openai"

    var id: String { rawValue }
    var label: String {
        switch self {
        case .ollama: return "本地 Ollama"
        case .online: return "在线 API"
        }
    }
}

struct TranslationConfig {
    var backend: TranslateBackend
    var ollamaModel: String
    var baseURL: String
    var apiKey: String
    var apiModel: String

    var modelLabel: String {
        backend == .online ? apiModel : ollamaModel
    }
}

struct LLMProviderPreset: Identifiable {
    let id = UUID()
    let name: String
    let baseURL: String
    let model: String
}

let llmPresets: [LLMProviderPreset] = [
    LLMProviderPreset(name: "自定义", baseURL: "", model: ""),
    LLMProviderPreset(name: "DeepSeek", baseURL: "https://api.deepseek.com/v1", model: "deepseek-chat"),
    LLMProviderPreset(name: "OpenAI", baseURL: "https://api.openai.com/v1", model: "gpt-4o-mini"),
    LLMProviderPreset(name: "通义千问（兼容模式）", baseURL: "https://dashscope.aliyuncs.com/compatible-mode/v1", model: "qwen-plus"),
    LLMProviderPreset(name: "智谱 GLM", baseURL: "https://open.bigmodel.cn/api/paas/v4", model: "glm-4-flash"),
    LLMProviderPreset(name: "Moonshot", baseURL: "https://api.moonshot.cn/v1", model: "moonshot-v1-8k"),
    LLMProviderPreset(name: "硅基流动", baseURL: "https://api.siliconflow.cn/v1", model: "Qwen/Qwen2.5-7B-Instruct"),
]

enum JobStatus: String {
    case waiting = "等待"
    case extracting = "抽取音频"
    case recognizing = "语音识别"
    case translating = "翻译中"
    case done = "完成"
    case failed = "失败"

    var color: Color {
        switch self {
        case .waiting: return .secondary
        case .extracting, .recognizing, .translating: return .orange
        case .done: return .green
        case .failed: return .red
        }
    }
}

struct Job: Identifiable, Equatable {
    let id = UUID()
    let url: URL
    var status: JobStatus = .waiting
    var outputURL: URL?

    static func == (a: Job, b: Job) -> Bool { a.id == b.id }
}

struct EnvItem: Identifiable {
    let id: String
    let title: String
    let ok: Bool
    let detail: String
    let fix: String
    let required: Bool
    var statusText: String { ok ? "就绪" : "缺失" }
}

// MARK: - Environment checking

@MainActor
final class EnvironmentChecker: ObservableObject {
    @Published var items: [EnvItem] = []
    @Published var isChecking = false

    var missingRequired: [EnvItem] { items.filter { !$0.ok && $0.required } }
    var hasMissingRequired: Bool { !missingRequired.isEmpty }

    private let whisperModelName = "ggml-large-v3-turbo.bin"

    func check(config: TranslationConfig) async {
        isChecking = true
        var result: [EnvItem] = []

        let ffmpeg = findBinary(["ffmpeg"])
        result.append(EnvItem(
            id: "ffmpeg", title: "ffmpeg（音频抽取）", ok: ffmpeg != nil,
            detail: ffmpeg ?? "未找到", fix: "brew install ffmpeg", required: true))

        let whisper = findBinary(["whisper-cli"])
        result.append(EnvItem(
            id: "whisper", title: "whisper-cli（语音识别）", ok: whisper != nil,
            detail: whisper ?? "未找到", fix: "brew install whisper-cpp", required: true))

        if config.backend == .ollama {
            let ollamaCLI = findBinary(["ollama"])
            result.append(EnvItem(
                id: "ollama-cli", title: "Ollama 命令行", ok: ollamaCLI != nil,
                detail: ollamaCLI ?? "未找到", fix: "brew install --cask ollama（或到 ollama.com/download 安装）", required: true))

            let service = await fetchOllamaModels()
            result.append(EnvItem(
                id: "ollama-service", title: "Ollama 服务", ok: service.ok,
                detail: service.detail, fix: "打开 Ollama App，或执行 ollama serve", required: true))

            let hasModel = service.models.contains(config.ollamaModel)
            result.append(EnvItem(
                id: "ollama-model", title: "翻译模型 \(config.ollamaModel)", ok: hasModel,
                detail: hasModel ? "已安装" : "未安装，当前模型：\(service.models.isEmpty ? "无" : service.models.joined(separator: ", "))",
                fix: "ollama pull \(config.ollamaModel)", required: true))
        } else {
            let urlOK = !config.baseURL.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            result.append(EnvItem(
                id: "api-url", title: "在线 API 地址", ok: urlOK,
                detail: urlOK ? config.baseURL : "未填写 Base URL",
                fix: "在「API 设置」中填写服务商的 Base URL，例如 https://api.deepseek.com/v1", required: true))

            let keyOK = !config.apiKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            result.append(EnvItem(
                id: "api-key", title: "在线 API Key", ok: keyOK,
                detail: keyOK ? "已填写（\(config.apiKey.count) 字符）" : "未填写 API Key",
                fix: "在「API 设置」中填写 API Key，可用「测试连接」验证", required: true))

            let modelOK = !config.apiModel.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            result.append(EnvItem(
                id: "api-model", title: "在线模型名称", ok: modelOK,
                detail: modelOK ? config.apiModel : "未填写模型名称",
                fix: "在「API 设置」中填写模型名，例如 deepseek-chat", required: true))
        }

        let modelURL = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".cache/whisper/\(whisperModelName)")
        let modelSize = (try? FileManager.default.attributesOfItem(atPath: modelURL.path)[.size] as? NSNumber)?.intValue ?? 0
        let modelOK = modelSize > 100_000_000
        result.append(EnvItem(
            id: "whisper-model", title: "语音模型 large-v3-turbo", ok: modelOK,
            detail: modelOK ? String(format: "%.2f GB", Double(modelSize) / 1_073_741_824) : "未下载或文件不完整",
            fix: "mkdir -p ~/.cache/whisper && curl -L -o ~/.cache/whisper/\(whisperModelName) https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/\(whisperModelName)",
            required: true))

        let brew = findBinary(["brew"])
        result.append(EnvItem(
            id: "brew", title: "Homebrew（可选，便于安装）", ok: brew != nil,
            detail: brew ?? "未找到", fix: "到 brew.sh 安装 Homebrew", required: false))

        let fm = FileManager.default
        let playerLocations: [(String, String)] = [
            ("/Applications/IINA.app", "IINA"),
            ("/Applications/VLC.app", "VLC"),
            ("/Applications/mpv.app", "mpv"),
            ("/Applications/Infuse.app", "Infuse"),
            (NSHomeDirectory() + "/Applications/IINA.app", "IINA"),
            (NSHomeDirectory() + "/Applications/VLC.app", "VLC"),
            (NSHomeDirectory() + "/Applications/mpv.app", "mpv")
        ]
        let foundPlayers = playerLocations.filter { fm.fileExists(atPath: $0.0) }.map { $0.1 }
        result.append(EnvItem(
            id: "player", title: "外挂字幕播放器（可选）", ok: !foundPlayers.isEmpty,
            detail: foundPlayers.isEmpty ? "未找到 IINA / VLC / mpv / Infuse" : foundPlayers.joined(separator: "、"),
            fix: "推荐 IINA（iina.io）；VLC、mpv、Infuse 也能加载同名字幕", required: false))

        items = result
        isChecking = false
    }

    func workbuddyPrompt(config: TranslationConfig) -> String {
        let osVersion = shell("sw_vers -productVersion")
        let build = shell("sw_vers -buildVersion")
        let chip = shell("sysctl -n machdep.cpu.brand_string")
        let arch = shell("uname -m")
        let appPath = Bundle.main.bundlePath

        let lines = items.map { item in
            "- [\(item.ok ? "OK" : "缺失")] \(item.title)：\(item.detail)\n  建议：\(item.fix)"
        }.joined(separator: "\n")

        let backendLine = config.backend == .online
            ? "- 翻译后端：在线 API（Base URL：\(config.baseURL)，模型：\(config.apiModel)，密钥请用户在 GUI 内填写）"
            : "- 翻译后端：本地 Ollama，模型：\(config.ollamaModel)"

        return """
        我在 macOS 上使用「字幕工坊」App 生成日/韩影视的中文字幕。当前环境检查如下，请帮我补齐缺失项并实际验证可用。

        【系统信息】
        - macOS：\(osVersion)（\(build)）
        - 芯片：\(chip) / \(arch)
        - App 路径：\(appPath)
        \(backendLine)

        【环境检查结果】
        \(lines)

        【请执行】
        1. 安装缺失的命令行工具（ffmpeg、whisper.cpp）。
        \(config.backend == .ollama ? "2. 启动 Ollama 服务并拉取模型 \(config.ollamaModel)。" : "2. 在线 API 模式无需安装 Ollama；请在 App「API 设置」中填写 Base URL、API Key 与模型名，并点「测试连接」验证。")
        3. 下载 whisper large-v3-turbo 到 ~/.cache/whisper/，优先使用 hf-mirror 源。
        4. 重新打开「字幕工坊」，确认环境检查面板全部为“就绪”。
        5. 如果发现 App 源码或内置脚本有兼容问题，直接修复并重新编译。

        不要只给文字说明，请在本机实际执行安装、配置与验证，并把结果告诉我。
        """
    }

    func installCommands(config: TranslationConfig) -> String {
        var commands: [String] = []
        let brewMissing = items.first(where: { $0.id == "brew" })?.ok == false
        if brewMissing {
            commands.append("# 先安装 Homebrew：/bin/bash -c \"$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)\"")
        }
        if items.first(where: { $0.id == "ffmpeg" })?.ok == false {
            commands.append("brew install ffmpeg")
        }
        if items.first(where: { $0.id == "whisper" })?.ok == false {
            commands.append("brew install whisper-cpp")
        }
        if config.backend == .ollama {
            if items.first(where: { $0.id == "ollama-cli" })?.ok == false {
                commands.append("brew install --cask ollama")
            }
            if items.first(where: { $0.id == "ollama-service" })?.ok == false {
                commands.append("open -a Ollama")
            }
            if items.first(where: { $0.id == "ollama-model" })?.ok == false {
                commands.append("ollama pull \(config.ollamaModel)")
            }
        }
        if items.first(where: { $0.id == "whisper-model" })?.ok == false {
            commands.append("mkdir -p ~/.cache/whisper")
            commands.append("curl -L -o ~/.cache/whisper/ggml-large-v3-turbo.bin https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo.bin")
        }
        if commands.isEmpty { return "# 环境已就绪，无需安装命令" }
        return commands.joined(separator: "\n")
    }

    func copyToPasteboard(_ text: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
    }

    private func fetchOllamaModels() async -> (ok: Bool, detail: String, models: [String]) {
        guard let url = URL(string: "http://127.0.0.1:11434/api/tags") else {
            return (false, "地址无效", [])
        }
        do {
            let (data, response) = try await URLSession.shared.data(from: url)
            guard let http = response as? HTTPURLResponse, http.statusCode == 200 else {
                return (false, "HTTP \((response as? HTTPURLResponse)?.statusCode ?? 0)", [])
            }
            let json = try JSONSerialization.jsonObject(with: data) as? [String: Any]
            let models = (json?["models"] as? [[String: Any]])?.compactMap { $0["name"] as? String } ?? []
            return (!models.isEmpty, models.isEmpty ? "已连接，但无模型" : "已连接，\(models.count) 个模型", models)
        } catch {
            return (false, "未连接：\(error.localizedDescription)", [])
        }
    }

    private func findBinary(_ names: [String]) -> String? {
        let fm = FileManager.default
        let dirs = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
        for dir in dirs {
            for name in names {
                let path = dir + "/" + name
                if fm.isExecutableFile(atPath: path) { return path }
            }
        }
        let envPath = ProcessInfo.processInfo.environment["PATH"] ?? ""
        for dir in envPath.split(separator: ":") {
            for name in names {
                let path = String(dir) + "/" + name
                if fm.isExecutableFile(atPath: path) { return path }
            }
        }
        return nil
    }

    private func shell(_ command: String) -> String {
        let task = Process()
        task.executableURL = URL(fileURLWithPath: "/bin/bash")
        task.arguments = ["-lc", command]
        let pipe = Pipe()
        task.standardOutput = pipe
        task.standardError = pipe
        try? task.run()
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        return String(data: data, encoding: .utf8)?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    }
}

// MARK: - API connection tester

@MainActor
final class ConnectionTester: ObservableObject {
    @Published var isTesting = false
    @Published var result = ""
    @Published var succeeded: Bool?

    func test(config: TranslationConfig) async {
        guard let script = Bundle.main.url(forResource: "translate_srt", withExtension: "py") else {
            result = "找不到内置脚本 translate_srt.py"
            succeeded = false
            return
        }
        isTesting = true
        succeeded = nil
        result = "正在连接…"

        let outcome: (Bool, String) = await Task.detached(priority: .userInitiated) {
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: "/bin/bash")
            proc.arguments = ["-c", "python3 \"$SUB_SCRIPT\" --test"]
            var env = ProcessInfo.processInfo.environment
            env["SUB_SCRIPT"] = script.path
            env["TRANSLATE_BACKEND"] = config.backend.rawValue
            env["OLLAMA_HOST"] = "http://127.0.0.1:11434"
            env["OLLAMA_MODEL"] = config.ollamaModel
            env["LLM_BASE_URL"] = config.baseURL
            env["LLM_API_KEY"] = config.apiKey
            env["LLM_MODEL"] = config.apiModel
            proc.environment = env
            let out = Pipe()
            let err = Pipe()
            proc.standardOutput = out
            proc.standardError = err
            do {
                try proc.run()
                let data = out.fileHandleForReading.readDataToEndOfFile()
                let errData = err.fileHandleForReading.readDataToEndOfFile()
                proc.waitUntilExit()
                if let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                   let ok = json["ok"] as? Bool, let detail = json["detail"] as? String {
                    return (ok, detail)
                }
                let stdout = String(data: data, encoding: .utf8)?
                    .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                let stderr = String(data: errData, encoding: .utf8)?
                    .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                return (false, "无法解析测试输出：\(stdout.isEmpty ? stderr : stdout)")
            } catch {
                return (false, "启动测试失败：\(error.localizedDescription)")
            }
        }.value

        isTesting = false
        succeeded = outcome.0
        result = outcome.1
    }
}

// MARK: - Runner

@MainActor
final class SubtitleRunner: ObservableObject {
    @Published var jobs: [Job] = []
    @Published var logs: [String] = []
    @Published var isRunning = false
    @Published var language: LanguageMode = .auto
    @Published var model: String = "qwen3:14b" {
        didSet { UserDefaults.standard.set(model, forKey: "ollamaModel") }
    }
    @Published var backend: TranslateBackend = .ollama {
        didSet { UserDefaults.standard.set(backend.rawValue, forKey: "translateBackend") }
    }
    @Published var apiBaseURL: String = "" {
        didSet { UserDefaults.standard.set(apiBaseURL, forKey: "llmBaseURL") }
    }
    @Published var apiKey: String = "" {
        didSet { UserDefaults.standard.set(apiKey, forKey: "llmAPIKey") }
    }
    @Published var apiModel: String = "" {
        didSet { UserDefaults.standard.set(apiModel, forKey: "llmModel") }
    }
    @Published var autoStart = true

    var config: TranslationConfig {
        TranslationConfig(backend: backend, ollamaModel: model,
                          baseURL: apiBaseURL, apiKey: apiKey, apiModel: apiModel)
    }

    private var process: Process?
    private var currentPath: String?
    private var logBuffer = ""
    private let maxLogLines = 400

    init() {
        let d = UserDefaults.standard
        if let raw = d.string(forKey: "translateBackend"),
           let saved = TranslateBackend(rawValue: raw) { backend = saved }
        if let saved = d.string(forKey: "ollamaModel"), !saved.isEmpty { model = saved }
        apiBaseURL = d.string(forKey: "llmBaseURL") ?? ""
        apiKey = d.string(forKey: "llmAPIKey") ?? ""
        apiModel = d.string(forKey: "llmModel") ?? ""
    }

    var pendingCount: Int {
        jobs.filter { $0.status == .waiting || $0.status == .failed }.count
    }
    var doneCount: Int { jobs.filter { $0.status == .done }.count }

    func add(_ urls: [URL]) {
        for url in urls {
            guard url.isFileURL else { continue }
            if jobs.contains(where: { $0.url.path == url.path }) { continue }
            jobs.append(Job(url: url))
        }
    }

    func clear() {
        guard !isRunning else { return }
        jobs.removeAll()
        logs.removeAll()
        logBuffer = ""
    }

    func log(_ line: String) { appendLog(line) }

    func start() {
        guard !isRunning, pendingCount > 0 else { return }
        guard let script = Bundle.main.url(forResource: "auto_subtitle", withExtension: "command") else {
            appendLog("错误：找不到内置脚本 auto_subtitle.command")
            return
        }

        let pending = jobs.filter { $0.status == .waiting || $0.status == .failed }
        isRunning = true
        appendLog("启动：\(pending.count) 个待处理文件，翻译后端 \(backend.label)")

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/bin/bash")
        proc.arguments = [script.path] + pending.map { $0.url.path }
        var env = ProcessInfo.processInfo.environment
        env["SUB_LANG"] = language.rawValue
        env["TRANSLATE_BACKEND"] = backend.rawValue
        env["OLLAMA_MODEL"] = model
        env["LLM_BASE_URL"] = apiBaseURL
        env["LLM_API_KEY"] = apiKey
        env["LLM_MODEL"] = apiModel
        proc.environment = env

        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = pipe

        pipe.fileHandleForReading.readabilityHandler = { handle in
            let data = handle.availableData
            guard !data.isEmpty else { return }
            let text = String(data: data, encoding: .utf8)
                ?? String(decoding: data, as: UTF8.self)
            Task { @MainActor in self.consume(text) }
        }

        proc.terminationHandler = { terminated in
            Task { @MainActor in
                pipe.fileHandleForReading.readabilityHandler = nil
                self.process = nil
                if terminated.terminationStatus != 0 {
                    for i in self.jobs.indices {
                        if self.jobs[i].status != .done { self.jobs[i].status = .failed }
                    }
                }
                self.isRunning = false
                self.appendLog("进程结束，退出码 \(terminated.terminationStatus)")
            }
        }

        do {
            try proc.run()
            self.process = proc
        } catch {
            isRunning = false
            appendLog("启动失败：\(error.localizedDescription)")
        }
    }

    func stop() {
        guard let process, process.isRunning else { return }
        process.terminate()
        appendLog("已请求停止")
    }

    func reveal(_ job: Job) {
        guard let url = job.outputURL else { return }
        NSWorkspace.shared.activateFileViewerSelecting([url])
    }

    private func consume(_ text: String) {
        logBuffer += text
        while let idx = logBuffer.firstIndex(of: "\n") {
            let line = String(logBuffer[..<idx])
            logBuffer.removeSubrange(logBuffer.startIndex...idx)
            handle(line)
        }
    }

    private func handle(_ line: String) {
        let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        appendLog(trimmed)

        if trimmed.hasPrefix("==== 处理: ") {
            let path = trimmed
                .replacingOccurrences(of: "==== 处理: ", with: "")
                .replacingOccurrences(of: " ====", with: "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            currentPath = path
            setStatus(path, .extracting)
        } else if trimmed.contains("语音识别") {
            setStatus(currentPath, .recognizing)
        } else if trimmed.contains("翻译成中文") || trimmed.contains("检测到 SRT") {
            setStatus(currentPath, .translating)
        } else if trimmed.hasPrefix("完成 → ") {
            let path = String(trimmed.dropFirst("完成 → ".count))
                .trimmingCharacters(in: .whitespacesAndNewlines)
            if let idx = jobs.firstIndex(where: { $0.url.path == currentPath }) {
                jobs[idx].status = .done
                jobs[idx].outputURL = URL(fileURLWithPath: path)
            }
        } else if trimmed.hasPrefix("翻译 ") {
            setStatus(currentPath, .translating)
        }
    }

    private func setStatus(_ path: String?, _ status: JobStatus) {
        guard let path, let idx = jobs.firstIndex(where: { $0.url.path == path }) else { return }
        if jobs[idx].status != .done { jobs[idx].status = status }
    }

    private func appendLog(_ line: String) {
        logs.append(line)
        if logs.count > maxLogLines { logs.removeFirst(logs.count - maxLogLines) }
    }
}

// MARK: - UI

struct ContentView: View {
    @StateObject private var runner = SubtitleRunner()
    @StateObject private var checker = EnvironmentChecker()
    @State private var isTargeted = false
    @State private var showImporter = false
    @State private var showEnvDetail = false
    @State private var showAPISettings = false

    private var importerTypes: [UTType] {
        var types: [UTType] = [.movie, .audiovisualContent, .text, .data]
        if let srt = UTType(filenameExtension: "srt") { types.append(srt) }
        return types
    }

    var body: some View {
        VStack(spacing: 12) {
            header
            environmentBanner
            dropZone
            controls
            jobList
            progressBar
            logPanel
            footer
        }
        .padding(18)
        .frame(minWidth: 780, minHeight: 720)
        .navigationTitle("字幕工坊")
        .onAppear { recheck() }
        .onChange(of: runner.backend) { _, _ in recheck() }
        .onChange(of: runner.model) { _, _ in recheck() }
        .onChange(of: runner.apiBaseURL) { _, _ in recheck() }
        .onChange(of: runner.apiKey) { _, _ in recheck() }
        .onChange(of: runner.apiModel) { _, _ in recheck() }
        .fileImporter(
            isPresented: $showImporter,
            allowedContentTypes: importerTypes,
            allowsMultipleSelection: true
        ) { result in
            switch result {
            case .success(let urls): addFiles(urls)
            case .failure(let error): runner.log("选择文件失败：\(error.localizedDescription)")
            }
        }
        .sheet(isPresented: $showEnvDetail) { environmentSheet }
        .sheet(isPresented: $showAPISettings) { apiSettingsSheet }
    }

    private func recheck() {
        Task { await checker.check(config: runner.config) }
    }

    private var header: some View {
        HStack {
            Image(systemName: "captions.bubble")
                .font(.system(size: 30))
                .foregroundStyle(Color.accentColor)
            VStack(alignment: .leading, spacing: 2) {
                Text("字幕工坊").font(.title2.bold())
                Text("日/韩影视 → 中文字幕（本地识别 + 本地/在线翻译）")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            Button("API 设置") { showAPISettings = true }
                .buttonStyle(.bordered)
            Button("环境检查") { showEnvDetail = true }
                .buttonStyle(.bordered)
        }
    }

    private var environmentBanner: some View {
        let missing = checker.missingRequired
        return HStack(spacing: 10) {
            Image(systemName: checker.isChecking ? "hourglass" : (missing.isEmpty ? "checkmark.circle.fill" : "exclamationmark.triangle.fill"))
                .font(.title3)
                .foregroundStyle(checker.isChecking ? Color.secondary : (missing.isEmpty ? Color.green : Color.orange))
            VStack(alignment: .leading, spacing: 1) {
                Text(checker.isChecking ? "正在检查运行环境…" : (missing.isEmpty ? "环境就绪" : "缺少 \(missing.count) 项必需环境"))
                    .font(.subheadline.bold())
                Text(missing.isEmpty
                     ? (runner.backend == .online ? "ffmpeg / whisper / API 配置均可用" : "ffmpeg / whisper / Ollama / 模型均可用")
                     : missing.map { $0.title }.joined(separator: "、"))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
            }
            Spacer()
            if !missing.isEmpty {
                Button("复制给 WorkBuddy") {
                    checker.copyToPasteboard(checker.workbuddyPrompt(config: runner.config))
                    runner.log("已复制环境诊断信息，可粘贴给 WorkBuddy 自动配置")
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.small)
            }
            Button("详情") { showEnvDetail = true }
                .buttonStyle(.bordered)
                .controlSize(.small)
            Button("重新检查") { recheck() }
                .buttonStyle(.borderless)
                .controlSize(.small)
        }
        .padding(10)
        .background(missing.isEmpty ? Color.green.opacity(0.08) : Color.orange.opacity(0.10))
        .cornerRadius(10)
    }

    private var dropZone: some View {
        RoundedRectangle(cornerRadius: 16)
            .fill(isTargeted ? Color.accentColor.opacity(0.12) : Color.secondary.opacity(0.06))
            .overlay(
                RoundedRectangle(cornerRadius: 16)
                    .stroke(isTargeted ? Color.accentColor : Color.secondary.opacity(0.35),
                            style: StrokeStyle(lineWidth: 2, dash: [8, 6]))
            )
            .overlay(
                VStack(spacing: 6) {
                    Image(systemName: "folder.badge.plus")
                        .font(.system(size: 34))
                        .foregroundStyle(Color.accentColor)
                    Text(runner.isRunning ? "正在处理中…" : "把视频或 .srt 文件拖到这里")
                        .font(.headline)
                    Text("支持 mp4 / mkv / mov / srt，可一次拖入多个")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Button("或点击选择文件") { showImporter = true }
                        .buttonStyle(.borderless)
                        .disabled(runner.isRunning)
                }
            )
            .frame(height: 140)
            .onDrop(of: [.fileURL], isTargeted: $isTargeted) { providers in
                guard !runner.isRunning else { return false }
                for provider in providers {
                    _ = provider.loadObject(ofClass: URL.self) { url, _ in
                        if let url { Task { @MainActor in addFiles([url]) } }
                    }
                }
                return true
            }
    }

    private var controls: some View {
        VStack(spacing: 10) {
            HStack(spacing: 14) {
                Picker("语言", selection: $runner.language) {
                    ForEach(LanguageMode.allCases) { Text($0.label).tag($0) }
                }
                .pickerStyle(.segmented)
                .frame(width: 230)

                Picker("翻译后端", selection: $runner.backend) {
                    ForEach(TranslateBackend.allCases) { Text($0.label).tag($0) }
                }
                .pickerStyle(.segmented)
                .frame(width: 230)

                if runner.backend == .ollama {
                    Picker("本地模型", selection: $runner.model) {
                        Text("qwen3:14b（质量优先）").tag("qwen3:14b")
                        Text("qwen3.5:9b（速度优先）").tag("qwen3.5:9b")
                    }
                    .pickerStyle(.menu)
                    .frame(width: 200)
                } else {
                    HStack(spacing: 4) {
                        Text(runner.apiModel.isEmpty ? "未配置在线模型" : runner.apiModel)
                            .font(.caption)
                            .foregroundStyle(runner.apiModel.isEmpty ? Color.orange : Color.primary)
                            .lineLimit(1)
                        Button("设置") { showAPISettings = true }
                            .buttonStyle(.borderless)
                            .font(.caption)
                    }
                    .frame(width: 200)
                }

                Toggle("拖入后自动开始", isOn: $runner.autoStart)
                    .toggleStyle(.switch)

                Spacer()

                if runner.isRunning {
                    Button("停止") { runner.stop() }
                        .buttonStyle(.bordered)
                } else {
                    Button("开始生成") {
                        if checker.hasMissingRequired {
                            showEnvDetail = true
                            runner.log("环境未就绪，已打开环境检查面板")
                        } else {
                            runner.start()
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(runner.pendingCount == 0)
                }
                Button("清空") { runner.clear() }
                    .buttonStyle(.bordered)
                    .disabled(runner.isRunning)
            }
        }
    }

    private var jobList: some View {
        Group {
            if runner.jobs.isEmpty {
                AnyView(
                    RoundedRectangle(cornerRadius: 10)
                        .fill(Color.secondary.opacity(0.05))
                        .overlay(Text("暂无任务").foregroundStyle(.secondary))
                        .frame(height: 84)
                )
            } else {
                AnyView(
                    List {
                        ForEach(runner.jobs) { job in
                            HStack(spacing: 10) {
                                Image(systemName: job.url.pathExtension.lowercased() == "srt" ? "text.alignleft" : "film")
                                    .foregroundStyle(.secondary)
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(job.url.lastPathComponent).font(.system(size: 13, weight: .medium))
                                    if let out = job.outputURL {
                                        Text(out.lastPathComponent)
                                            .font(.caption2)
                                            .foregroundStyle(.secondary)
                                    }
                                }
                                Spacer()
                                Text(job.status.rawValue)
                                    .font(.caption)
                                    .foregroundStyle(job.status.color)
                                if job.status == .done {
                                    Button("显示") { runner.reveal(job) }
                                        .buttonStyle(.borderless)
                                        .font(.caption)
                                }
                            }
                            .padding(.vertical, 3)
                        }
                    }
                    .listStyle(.plain)
                    .frame(height: 140)
                )
            }
        }
    }

    private var progressBar: some View {
        HStack(spacing: 10) {
            if runner.isRunning {
                ProgressView(value: Double(runner.doneCount), total: Double(max(runner.jobs.count, 1)))
                Text("\(runner.doneCount)/\(runner.jobs.count)")
                    .font(.caption)
                    .monospacedDigit()
            } else {
                Text("就绪").font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    private var logPanel: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("运行日志").font(.caption.bold()).foregroundStyle(.secondary)
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 1) {
                        ForEach(Array(runner.logs.enumerated()), id: \.offset) { offset, line in
                            Text(line)
                                .font(.system(size: 11, design: .monospaced))
                                .foregroundStyle(.primary)
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .id(offset)
                        }
                    }
                    .padding(6)
                }
                .background(Color.black.opacity(0.04))
                .cornerRadius(8)
                .frame(height: 120)
                .onChange(of: runner.logs.count) { _, _ in
                    proxy.scrollTo(runner.logs.count - 1, anchor: .bottom)
                }
            }
        }
    }

    private var footer: some View {
        HStack {
            Text("输出：与视频同名的 .zh.srt，IINA/VLC/mpv 可加载")
                .font(.caption2)
                .foregroundStyle(.secondary)
            Spacer()
            Text("开源版 · 本地识别 + 本地/在线翻译")
                .font(.caption2)
                .foregroundStyle(.secondary)
        }
    }

    private var environmentSheet: some View {
        VStack(spacing: 12) {
            HStack {
                Text("环境检查").font(.title3.bold())
                Spacer()
                Button("关闭") { showEnvDetail = false }
                    .buttonStyle(.borderless)
            }

            Text("缺失必需项时，可复制诊断信息发给 WorkBuddy，让它在本机自动安装并验证。")
                .font(.caption)
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, alignment: .leading)

            List(checker.items) { item in
                HStack(alignment: .top, spacing: 10) {
                    Image(systemName: item.ok ? "checkmark.circle.fill" : "xmark.circle.fill")
                        .foregroundStyle(item.ok ? .green : .red)
                    VStack(alignment: .leading, spacing: 3) {
                        HStack {
                            Text(item.title).font(.system(size: 13, weight: .medium))
                            if !item.required {
                                Text("可选").font(.caption2).foregroundStyle(.secondary)
                            }
                        }
                        Text(item.detail).font(.caption).foregroundStyle(.secondary)
                        if !item.ok {
                            Text(item.fix)
                                .font(.caption2)
                                .foregroundStyle(.orange)
                                .textSelection(.enabled)
                        }
                    }
                    Spacer()
                }
                .padding(.vertical, 3)
            }
            .listStyle(.plain)
            .frame(minHeight: 300)

            HStack {
                Button("复制给 WorkBuddy") {
                    checker.copyToPasteboard(checker.workbuddyPrompt(config: runner.config))
                    runner.log("已复制环境诊断信息")
                }
                .buttonStyle(.borderedProminent)
                Button("复制安装命令") {
                    checker.copyToPasteboard(checker.installCommands(config: runner.config))
                    runner.log("已复制安装命令")
                }
                .buttonStyle(.bordered)
                Spacer()
                Button("重新检查") { recheck() }
                    .buttonStyle(.bordered)
            }
        }
        .padding(18)
        .frame(minWidth: 680, minHeight: 520)
    }

    private var apiSettingsSheet: some View {
        APISettingsView(runner: runner)
    }

    private func addFiles(_ urls: [URL]) {
        runner.add(urls)
        guard runner.autoStart else { return }
        if checker.hasMissingRequired {
            showEnvDetail = true
            runner.log("环境未就绪，已打开环境检查面板")
        } else {
            runner.start()
        }
    }
}

struct APISettingsView: View {
    @ObservedObject var runner: SubtitleRunner
    @Environment(\.dismiss) private var dismiss
    @StateObject private var tester = ConnectionTester()
    @State private var selectedPreset = 0

    var body: some View {
        VStack(spacing: 14) {
            HStack {
                Image(systemName: "network")
                    .font(.title2)
                    .foregroundStyle(Color.accentColor)
                VStack(alignment: .leading, spacing: 2) {
                    Text("翻译 API 设置").font(.title3.bold())
                    Text("支持任何 OpenAI 兼容的 /chat/completions 接口")
                        .font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
                Button("完成") { dismiss() }
                    .buttonStyle(.borderedProminent)
            }

            Form {
                Picker("翻译后端", selection: $runner.backend) {
                    ForEach(TranslateBackend.allCases) { Text($0.label).tag($0) }
                }
                .pickerStyle(.segmented)

                if runner.backend == .online {
                    Picker("服务商预设", selection: $selectedPreset) {
                        ForEach(Array(llmPresets.indices), id: \.self) { i in
                            Text(llmPresets[i].name).tag(i)
                        }
                    }
                    .onChange(of: selectedPreset) { _, new in
                        let p = llmPresets[new]
                        if !p.baseURL.isEmpty {
                            runner.apiBaseURL = p.baseURL
                            runner.apiModel = p.model
                        }
                    }

                    TextField("Base URL，例如 https://api.deepseek.com/v1", text: $runner.apiBaseURL)
                        .textFieldStyle(.roundedBorder)
                    SecureField("API Key", text: $runner.apiKey)
                        .textFieldStyle(.roundedBorder)
                    TextField("模型名，例如 deepseek-chat", text: $runner.apiModel)
                        .textFieldStyle(.roundedBorder)

                    HStack {
                        Button {
                            Task { await tester.test(config: runner.config) }
                        } label: {
                            if tester.isTesting {
                                ProgressView().controlSize(.small)
                                Text("测试中…")
                            } else {
                                Text("测试连接")
                            }
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(tester.isTesting)

                        if let ok = tester.succeeded {
                            Image(systemName: ok ? "checkmark.circle.fill" : "xmark.circle.fill")
                                .foregroundStyle(ok ? Color.green : Color.red)
                            Text(ok ? "连接成功" : "连接失败")
                                .foregroundStyle(ok ? Color.green : Color.red)
                                .font(.caption)
                        }
                        Spacer()
                    }

                    if !tester.result.isEmpty {
                        Text(tester.result)
                            .font(.caption)
                            .foregroundStyle(tester.succeeded == true ? Color.green : Color.orange)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }

                    Text("密钥只保存在本机 UserDefaults，不会上传到本项目服务器。字幕文本会发送给所选 API 服务商处理。")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                } else {
                    Picker("本地模型", selection: $runner.model) {
                        Text("qwen3:14b（质量优先）").tag("qwen3:14b")
                        Text("qwen3.5:9b（速度优先）").tag("qwen3.5:9b")
                    }
                    .pickerStyle(.menu)

                    HStack {
                        Button {
                            Task { await tester.test(config: runner.config) }
                        } label: {
                            if tester.isTesting {
                                ProgressView().controlSize(.small)
                                Text("测试中…")
                            } else {
                                Text("测试 Ollama 连接")
                            }
                        }
                        .buttonStyle(.bordered)
                        .disabled(tester.isTesting)
                        Spacer()
                    }
                    if !tester.result.isEmpty {
                        Text(tester.result)
                            .font(.caption)
                            .foregroundStyle(tester.succeeded == true ? Color.green : Color.orange)
                            .textSelection(.enabled)
                    }
                }
            }
            .formStyle(.grouped)
        }
        .padding(18)
        .frame(minWidth: 560, minHeight: 480)
        .onAppear {
            if let idx = llmPresets.firstIndex(where: { $0.baseURL == runner.apiBaseURL }) {
                selectedPreset = idx
            }
        }
    }
}

@main
struct SubtitleStudioApp: App {
    var body: some Scene {
        WindowGroup { ContentView() }
    }
}
