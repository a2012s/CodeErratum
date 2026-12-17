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

    /// 从剪贴板粘贴的 Key/地址/模型名常带换行或空格，传给脚本前统一清理
    var cleanBaseURL: String { baseURL.trimmingCharacters(in: .whitespacesAndNewlines) }
    var cleanAPIKey: String { apiKey.trimmingCharacters(in: .whitespacesAndNewlines) }
    var cleanAPIModel: String { apiModel.trimmingCharacters(in: .whitespacesAndNewlines) }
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

enum AsrBackend: String, CaseIterable, Identifiable {
    case auto = "auto"
    case qwen = "qwen"
    case whisper = "whisper"
    case cloud = "cloud"

    var id: String { rawValue }
    var label: String {
        switch self {
        case .auto: return "自动（优先 Qwen3-ASR）"
        case .qwen: return "Qwen3-ASR-1.7B"
        case .whisper: return "Whisper large-v3"
        case .cloud: return "云端（最准，需 API / 上传）"
        }
    }

    /// 是否依赖本机模型 / 命令行工具。云端引擎由服务端处理，仅依赖 ffmpeg + API。
    var isLocal: Bool { self != .cloud }
}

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
    var durationSeconds: Double = 0
    var progress: Double = 0
    var detail: String = ""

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

    private let whisperModelName = "ggml-large-v3.bin"
    private let vadModelName = "ggml-silero-v5.1.2.bin"
    private let qwenModelName = "Qwen3-ASR-1.7B-8bit"
    private let qwenAlignerName = "Qwen3-ForcedAligner-0.6B"

    func check(config: TranslationConfig, asrBackend: AsrBackend = .auto) async {
        isChecking = true
        var result: [EnvItem] = []
        // 云端识别由服务端完成，不需要本机 whisper / VAD / Qwen3-ASR 模型
        let cloudASR = (asrBackend == .cloud)

        let ffmpeg = findBinary(["ffmpeg"])
        result.append(EnvItem(
            id: "ffmpeg", title: "ffmpeg（音频抽取）", ok: ffmpeg != nil,
            detail: ffmpeg ?? "未找到", fix: "brew install ffmpeg", required: true))

        if cloudASR {
            // 云端识别：本地无需语音模型 / VAD / Qwen3-ASR，只需可用的 API 配置
            let urlOK = !config.baseURL.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            let keyOK = !config.apiKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            result.append(EnvItem(
                id: "cloud-asr-api",
                title: "云端识别 API 配置（Base URL + Key，音频将上传至服务商）",
                ok: urlOK && keyOK,
                detail: urlOK && keyOK ? "已填写（与在线翻译共用同一份配置）" : "缺少 Base URL 或 API Key",
                fix: "在「API 设置」填写服务商 Base URL 与 API Key；云端识别会用它们调用 qwen-audio-3.0-asr-flash",
                required: true))
        }

        let whisper = findBinary(["whisper-cli"])
        result.append(EnvItem(
            id: "whisper", title: "whisper-cli（语音识别）", ok: whisper != nil,
            detail: whisper ?? "未找到", fix: "brew install whisper-cpp", required: !cloudASR))

        let vadSeg = findBinary(["whisper-vad-speech-segments"])
        result.append(EnvItem(
            id: "vad-segments", title: "whisper-vad-speech-segments（分块人声分段）", ok: vadSeg != nil,
            detail: vadSeg ?? "未找到", fix: "brew reinstall whisper-cpp", required: !cloudASR))

        let qwenPython = findQwenPython()
        result.append(EnvItem(
            id: "qwen-runtime",
            title: "Qwen3-ASR 识别运行时（日语/韩语更强，推荐）",
            ok: qwenPython != nil,
            detail: qwenPython ?? "未安装（自动回退 Whisper large-v3）",
            fix: "uv tool install \"mlx-qwen3-asr[aligner]\"（或 pip3 install \"mlx-qwen3-asr[aligner]\"）",
            required: false))

        let fmHome = FileManager.default.homeDirectoryForCurrentUser
        let qwenMain = fmHome.appendingPathComponent(".cache/qwen3-asr/\(qwenModelName)/model.safetensors")
        let qwenAlign = fmHome.appendingPathComponent(".cache/qwen3-asr/\(qwenAlignerName)/model.safetensors")
        let qwenMainSize = (try? FileManager.default.attributesOfItem(atPath: qwenMain.path)[.size] as? NSNumber)?.intValue ?? 0
        let qwenAlignSize = (try? FileManager.default.attributesOfItem(atPath: qwenAlign.path)[.size] as? NSNumber)?.intValue ?? 0
        let qwenModelOK = qwenMainSize > 1_000_000_000 && qwenAlignSize > 1_000_000_000
        result.append(EnvItem(
            id: "qwen-model",
            title: "Qwen3-ASR-1.7B 模型 + 强制对齐模型（约 4.3GB）",
            ok: qwenModelOK,
            detail: qwenModelOK
                ? String(format: "已下载 %.2f GB", Double(qwenMainSize + qwenAlignSize) / 1_073_741_824)
                : "未下载（首次识别时自动从 ModelScope 下载，无需手动操作）",
            fix: "开始识别时会自动下载；也可执行 python3 asr_qwen.py --download",
            required: false))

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
        let modelOK = modelSize > 2_500_000_000
        result.append(EnvItem(
            id: "whisper-model", title: "语音模型 large-v3（高精度）", ok: modelOK,
            detail: modelOK ? String(format: "%.2f GB", Double(modelSize) / 1_073_741_824) : "未下载或文件不完整",
            fix: "mkdir -p ~/.cache/whisper && curl -L -o ~/.cache/whisper/\(whisperModelName) https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/\(whisperModelName)",
            required: !cloudASR))

        let vadURL = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".cache/whisper/\(vadModelName)")
        let vadSize = (try? FileManager.default.attributesOfItem(atPath: vadURL.path)[.size] as? NSNumber)?.intValue ?? 0
        let vadOK = vadSize > 500_000
        result.append(EnvItem(
            id: "vad-model", title: "VAD 模型 silero-v5.1.2（抑制无对白片段幻觉）", ok: vadOK,
            detail: vadOK ? String(format: "%.0f KB，已启用", Double(vadSize) / 1024) : "未下载或文件不完整",
            fix: "mkdir -p ~/.cache/whisper && curl -L -o ~/.cache/whisper/\(vadModelName) https://hf-mirror.com/ggml-org/whisper-vad/resolve/main/\(vadModelName)",
            required: !cloudASR))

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

    func workbuddyPrompt(config: TranslationConfig, asrBackend: AsrBackend = .auto) -> String {
        let cloudASR = (asrBackend == .cloud)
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
        let asrLine = cloudASR
            ? "- 语音识别：云端 qwen-audio-3.0-asr-flash（需 API Base URL + Key，音频会上传；无需本地模型）"
            : "- 语音识别：本地引擎（Qwen3-ASR-1.7B 优先，回退 Whisper large-v3）"

        let stepLocal = """
        1. 安装缺失的命令行工具（ffmpeg、whisper.cpp）。
        \(config.backend == .ollama ? "2. 启动 Ollama 服务并拉取模型 \(config.ollamaModel)。" : "2. 在线 API 模式无需安装 Ollama；请在 App「API 设置」中填写 Base URL、API Key 与模型名，并点「测试连接」验证。")
        3. 下载 VAD 模型 silero-v5.1.2（约 0.9MB）到 ~/.cache/whisper/；Whisper 模式下还需 whisper large-v3（约 3.1GB）。推荐安装 Qwen3-ASR：`uv tool install "mlx-qwen3-asr[aligner]"`，首次识别会自动从 ModelScope 下载 Qwen3-ASR-1.7B 与 Qwen3-ForcedAligner-0.6B（约 4.3GB）到 ~/.cache/qwen3-asr/。
        """
        let stepCloud = """
        1. 安装 ffmpeg（brew install ffmpeg），云端识别无需 whisper.cpp / VAD / 本地模型。
        2. 在 App「API 设置」填写支持 DashScope generation 协议的服务商 Base URL 与 API Key（云端识别与在线翻译共用），并点「测试连接」验证。
        3. 确认该服务商已开通 qwen-audio-3.0-asr-flash 音频识别模型；如端点不同，可用环境变量 ASR_CLOUD_BASE_URL 指定。
        """

        return """
        我在 macOS 上使用「字幕工坊」App 生成日/韩影视的中文字幕。当前环境检查如下，请帮我补齐缺失项并实际验证可用。

        【系统信息】
        - macOS：\(osVersion)（\(build)）
        - 芯片：\(chip) / \(arch)
        - App 路径：\(appPath)
        \(backendLine)
        \(asrLine)

        【环境检查结果】
        \(lines)

        【请执行】
        \(cloudASR ? stepCloud : stepLocal)
        4. 重新打开「字幕工坊」，确认环境检查面板中必需项全部为“就绪”。
        5. 如果发现 App 源码或内置脚本有兼容问题，直接修复并重新编译。

        不要只给文字说明，请在本机实际执行安装、配置与验证，并把结果告诉我。
        """
    }

    func installCommands(config: TranslationConfig, asrBackend: AsrBackend = .auto) -> String {
        var commands: [String] = []
        let cloudASR = (asrBackend == .cloud)
        let brewMissing = items.first(where: { $0.id == "brew" })?.ok == false
        if brewMissing {
            commands.append("# 先安装 Homebrew：/bin/bash -c \"$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)\"")
        }
        if items.first(where: { $0.id == "ffmpeg" })?.ok == false {
            commands.append("brew install ffmpeg")
        }
        if !cloudASR {
            if items.first(where: { $0.id == "whisper" })?.ok == false {
                commands.append("brew install whisper-cpp")
            }
            if items.first(where: { $0.id == "vad-segments" })?.ok == false {
                commands.append("brew reinstall whisper-cpp")
            }
            if items.first(where: { $0.id == "qwen-runtime" })?.ok == false {
                commands.append("# Qwen3-ASR 日语/韩语识别（推荐；模型首次识别自动下载）")
                commands.append("uv tool install \"mlx-qwen3-asr[aligner]\" || pip3 install \"mlx-qwen3-asr[aligner]\"")
            }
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
            commands.append("curl -L -o ~/.cache/whisper/ggml-large-v3.bin https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/ggml-large-v3.bin")
        }
        if items.first(where: { $0.id == "vad-model" })?.ok == false {
            commands.append("mkdir -p ~/.cache/whisper")
            commands.append("curl -L -o ~/.cache/whisper/ggml-silero-v5.1.2.bin https://hf-mirror.com/ggml-org/whisper-vad/resolve/main/ggml-silero-v5.1.2.bin")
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

    private func findQwenPython() -> String? {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let candidates = [
            home + "/.local/share/uv/tools/mlx-qwen3-asr/bin/python",
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python3"
        ]
        for path in candidates where FileManager.default.isExecutableFile(atPath: path) {
            let out = shell("\"\(path)\" -c 'import mlx_qwen3_asr' >/dev/null 2>&1 && echo OK")
            if out == "OK" { return path }
        }
        return nil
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
            env["LLM_BASE_URL"] = config.cleanBaseURL
            env["LLM_API_KEY"] = config.cleanAPIKey
            env["LLM_MODEL"] = config.cleanAPIModel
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
    @Published var asrBackend: AsrBackend = .auto {
        didSet { UserDefaults.standard.set(asrBackend.rawValue, forKey: "asrBackend") }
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
    @Published var startedAt: Date?
    @Published private(set) var logFileURL: URL?

    var config: TranslationConfig {
        TranslationConfig(backend: backend, ollamaModel: model,
                          baseURL: apiBaseURL, apiKey: apiKey, apiModel: apiModel)
    }

    private var process: Process?
    private var currentPath: String?
    private var logBuffer = ""
    private var logHandle: FileHandle?
    private let maxLogLines = 20000

    init() {
        let d = UserDefaults.standard
        if let raw = d.string(forKey: "translateBackend"),
           let saved = TranslateBackend(rawValue: raw) { backend = saved }
        if let rawAsr = d.string(forKey: "asrBackend"),
           let savedAsr = AsrBackend(rawValue: rawAsr) { asrBackend = savedAsr }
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
        startedAt = Date()
        openLogFile()
        appendLog("启动：\(pending.count) 个待处理文件，翻译后端 \(backend.label)")

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/bin/bash")
        proc.arguments = [script.path] + pending.map { $0.url.path }
        var env = ProcessInfo.processInfo.environment
        env["SUB_LANG"] = language.rawValue
        env["ASR_BACKEND"] = asrBackend.rawValue
        env["TRANSLATE_BACKEND"] = backend.rawValue
        env["OLLAMA_MODEL"] = model
        env["LLM_BASE_URL"] = config.cleanBaseURL
        env["LLM_API_KEY"] = config.cleanAPIKey
        env["LLM_MODEL"] = config.cleanAPIModel
        env["PYTHONUNBUFFERED"] = "1"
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
                self.flushLogBuffer()
                if terminated.terminationStatus != 0 {
                    for i in self.jobs.indices {
                        if self.jobs[i].status != .done { self.jobs[i].status = .failed }
                    }
                }
                self.isRunning = false
                self.startedAt = nil
                self.appendLog("进程结束，退出码 \(terminated.terminationStatus)")
                self.closeLogFile()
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
        // 先终止脚本的子进程（whisper-cli / python），否则只杀 bash 会留下孤儿进程继续跑
        let children = Process()
        children.executableURL = URL(fileURLWithPath: "/usr/bin/pkill")
        children.arguments = ["-TERM", "-P", "\(process.processIdentifier)"]
        try? children.run()
        children.waitUntilExit()
        process.terminate()
        appendLog("已请求停止")
    }

    func reveal(_ job: Job) {
        guard let url = job.outputURL else { return }
        NSWorkspace.shared.activateFileViewerSelecting([url])
    }

    private func consume(_ text: String) {
        logBuffer += text
        while let idx = logBuffer.firstIndex(where: { $0 == "\n" || $0 == "\r" || $0 == "\r\n" }) {
            let line = String(logBuffer[..<idx])
            logBuffer.removeSubrange(logBuffer.startIndex...idx)
            handle(line)
        }
    }

    private func flushLogBuffer() {
        let rest = logBuffer
        logBuffer = ""
        guard !rest.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        handle(rest)
    }

    private func isNoise(_ line: String) -> Bool {
        let prefixes = [
            "ggml_", "load_backend:", "whisper_model_load", "whisper_init_state",
            "whisper_print_timings", "system_info:", "whisper_full_with_state",
            "read_audio_data:", "output_srt:", "whisper_cli:"
        ]
        if prefixes.contains(where: { line.hasPrefix($0) }) { return true }
        // ffmpeg 的统计进度行（旧版脚本 -stats 产生，含 \r）
        if line.hasPrefix("frame=") || line.hasPrefix("size=") { return true }
        // rmvb/rm 容器的索引告警，无害但不理解会以为出错
        if line.contains("Invalid stream index") && line.hasPrefix("[in#") { return true }
        return false
    }

    /// 解析 whisper-cli 的片段行 `[00:00:05.760 --> 00:00:13.260]  文本`，返回结束时间（秒）
    private func segmentEndSeconds(_ line: String) -> Double? {
        guard line.hasPrefix("["), let arrow = line.range(of: " --> ") else { return nil }
        let rest = line[arrow.upperBound...]
        guard let close = rest.firstIndex(of: "]") else { return nil }
        let stamp = rest[..<close].trimmingCharacters(in: .whitespaces)
        let parts = stamp.split(separator: ":")
        guard parts.count == 3 else { return nil }
        let h = Double(parts[0]) ?? 0
        let m = Double(parts[1]) ?? 0
        let s = Double(parts[2].replacingOccurrences(of: ",", with: ".")) ?? 0
        return h * 3600 + m * 60 + s
    }

    private func clock(_ seconds: Double) -> String {
        let t = Int(max(0, seconds))
        return String(format: "%02d:%02d:%02d", t / 3600, (t % 3600) / 60, t % 60)
    }

    private func parseClock(_ text: String) -> Double? {
        let parts = text.split(separator: ":")
        guard parts.count == 3,
              let h = Double(parts[0]), let m = Double(parts[1]), let s = Double(parts[2]) else { return nil }
        return h * 3600 + m * 60 + s
    }

    private var currentIndex: Int? {
        guard let currentPath else { return nil }
        return jobs.firstIndex(where: { $0.url.path == currentPath })
    }

    private func handle(_ line: String) {
        let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        if isNoise(trimmed) { return }

        // 识别片段行：更新进度并保留文本
        if let endSec = segmentEndSeconds(trimmed) {
            if let idx = currentIndex, jobs[idx].status == .recognizing {
                let total = jobs[idx].durationSeconds
                if total > 0 {
                    let p = min(0.995, max(0, endSec / total))
                    jobs[idx].progress = p
                    jobs[idx].detail = "\(Int(p * 100))% · \(clock(endSec)) / \(clock(total))"
                } else {
                    jobs[idx].detail = "已识别到 \(clock(endSec))"
                }
            }
            appendLog(trimmed)
            return
        }

        appendLog(trimmed)

        if trimmed.hasPrefix("==== 处理: ") {
            let path = trimmed
                .replacingOccurrences(of: "==== 处理: ", with: "")
                .replacingOccurrences(of: " ====", with: "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            currentPath = path
            setStatus(path, .extracting)
            if let idx = currentIndex {
                jobs[idx].progress = 0
                jobs[idx].detail = ""
                jobs[idx].durationSeconds = 0
            }
        } else if trimmed.hasPrefix("音频时长: ") {
            if let idx = currentIndex,
               let sec = parseClock(trimmed.replacingOccurrences(of: "音频时长: ", with: "")) {
                jobs[idx].durationSeconds = sec
                putDetail(idx, "音频 \(clock(sec))")
            }
        } else if trimmed.contains("语音识别") {
            setStatus(currentPath, .recognizing)
        } else if trimmed.hasPrefix("识别完成") {
            if let idx = currentIndex {
                jobs[idx].progress = 1
                putDetail(idx, trimmed)
            }
        } else if trimmed.contains("翻译成中文") || trimmed.contains("检测到 SRT") {
            setStatus(currentPath, .translating)
            if let idx = currentIndex {
                jobs[idx].progress = 0
                jobs[idx].detail = ""
            }
        } else if trimmed.hasPrefix("翻译 ") && trimmed.contains("/") {
            // 例如：翻译 31-60/1234 ...（本批请求进行中，进度先不前进）
            setStatus(currentPath, .translating)
            if let idx = currentIndex, let slash = trimmed.firstIndex(of: "/") {
                let left = trimmed[..<slash]
                let right = trimmed[slash...].dropFirst()
                let totalStr = String(right.prefix { $0.isNumber })
                let rangeStr = String(left.dropFirst("翻译 ".count))
                if let total = Int(totalStr), total > 0 {
                    putDetail(idx, "正在翻译 \(rangeStr)/\(total) 条")
                }
            }
        } else if trimmed.hasPrefix("译文 ") && trimmed.contains("/") {
            // 例如：译文 31-60/1234（本批已翻译完成）
            setStatus(currentPath, .translating)
            if let idx = currentIndex, let slash = trimmed.firstIndex(of: "/") {
                let left = trimmed[..<slash]
                let right = trimmed[slash...].dropFirst()
                let totalStr = String(right.prefix { $0.isNumber })
                let endStr = String((left.split(separator: "-").last ?? left).filter { $0.isNumber })
                if let total = Int(totalStr), total > 0, let end = Int(endStr) {
                    let p = min(1, Double(end) / Double(total))
                    jobs[idx].progress = p
                    putDetail(idx, "\(end)/\(total) 条")
                }
            }
        } else if trimmed.hasPrefix("完成 → ") {
            let path = String(trimmed.dropFirst("完成 → ".count))
                .trimmingCharacters(in: .whitespacesAndNewlines)
            if let idx = jobs.firstIndex(where: { $0.url.path == currentPath }) {
                jobs[idx].status = .done
                jobs[idx].outputURL = URL(fileURLWithPath: path)
                jobs[idx].progress = 1
                jobs[idx].detail = ""
            }
        }
    }

    private func putDetail(_ idx: Int, _ text: String) {
        guard jobs.indices.contains(idx), jobs[idx].status != .done else { return }
        jobs[idx].detail = text
    }

    private func setStatus(_ path: String?, _ status: JobStatus) {
        guard let path, let idx = jobs.firstIndex(where: { $0.url.path == path }) else { return }
        if jobs[idx].status != .done { jobs[idx].status = status }
    }

    private func openLogFile() {
        let fm = FileManager.default
        let dir = fm.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Logs/SubtitleStudio", isDirectory: true)
        try? fm.createDirectory(at: dir, withIntermediateDirectories: true)
        let url = dir.appendingPathComponent("latest.log")
        fm.createFile(atPath: url.path, contents: nil)
        logHandle = try? FileHandle(forWritingTo: url)
        logFileURL = url
    }

    private func closeLogFile() {
        try? logHandle?.close()
        logHandle = nil
    }

    private func appendLog(_ line: String) {
        logs.append(line)
        if logs.count > maxLogLines { logs.removeFirst(logs.count - maxLogLines) }
        if let handle = logHandle, let data = (line + "\n").data(using: .utf8) {
            try? handle.write(contentsOf: data)
        }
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
    @State private var copiedLogs = false
    @State private var now = Date()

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
        .frame(minWidth: 780, minHeight: 840)
        .navigationTitle("字幕工坊")
        .onAppear { recheck() }
        .onReceive(Timer.publish(every: 1, on: .main, in: .common).autoconnect()) { now = $0 }
        .onReceive(NotificationCenter.default.publisher(for: .openSubtitleFiles)) { note in
            if let urls = note.object as? [URL], !urls.isEmpty {
                addFiles(urls)
            }
        }
        .onChange(of: runner.asrBackend) { _, _ in recheck() }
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
        Task { await checker.check(config: runner.config, asrBackend: runner.asrBackend) }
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
                     ? (runner.asrBackend == .cloud ? "ffmpeg / 云端识别 / API 配置均可用" : (runner.backend == .online ? "ffmpeg / 语音识别 / API 配置均可用" : "ffmpeg / 语音识别 / Ollama / 模型均可用"))
                     : missing.map { $0.title }.joined(separator: "、"))
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
            }
            Spacer()
            if !missing.isEmpty {
                Button("复制给 WorkBuddy") {
                    checker.copyToPasteboard(checker.workbuddyPrompt(config: runner.config, asrBackend: runner.asrBackend))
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
                    Text("支持 mp4 / mkv / mov / srt，可一次拖入多个；识别后会保留原语言 .srt")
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
                                Text(job.detail.isEmpty ? job.status.rawValue : "\(job.status.rawValue) \(job.detail)")
                                    .font(.caption)
                                    .foregroundStyle(job.status.color)
                                    .lineLimit(1)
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

    private var activeJob: Job? {
        runner.jobs.first { $0.status == .extracting || $0.status == .recognizing || $0.status == .translating }
    }

    private var progressBar: some View {
        HStack(spacing: 10) {
            if let job = activeJob {
                ProgressView(value: min(1, max(0, job.progress)), total: 1)
                    .frame(maxWidth: .infinity)
                Text(progressLabel(job))
                    .font(.caption)
                    .monospacedDigit()
                    .lineLimit(1)
            } else if runner.isRunning {
                ProgressView(value: Double(runner.doneCount), total: Double(max(runner.jobs.count, 1)))
                Text("\(runner.doneCount)/\(runner.jobs.count)")
                    .font(.caption)
                    .monospacedDigit()
            } else {
                Text("就绪").font(.caption).foregroundStyle(.secondary)
            }
        }
        .frame(height: 18)
    }

    private func progressLabel(_ job: Job) -> String {
        var parts: [String] = [job.status.rawValue]
        if !job.detail.isEmpty { parts.append(job.detail) }
        if runner.isRunning, let start = runner.startedAt {
            let elapsed = Int(max(0, now.timeIntervalSince(start)))
            parts.append("已用时 " + String(format: "%02d:%02d", elapsed / 60, elapsed % 60))
        }
        return parts.joined(separator: " · ")
    }

    private var logPanel: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                Text("运行日志").font(.caption.bold()).foregroundStyle(.secondary)
                Text("共 \(runner.logs.count) 行")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                Spacer()
                if copiedLogs {
                    Text("已复制到剪贴板")
                        .font(.caption2)
                        .foregroundStyle(.green)
                }
                Button(copiedLogs ? "已复制" : "复制日志") { copyAllLogs() }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(runner.logs.isEmpty)
            }
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 2) {
                        ForEach(Array(runner.logs.enumerated()), id: \.offset) { offset, line in
                            Text(line)
                                .font(.system(size: 11, design: .monospaced))
                                .fontWeight(logWeight(line))
                                .foregroundStyle(logColor(line))
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .id(offset)
                                .contextMenu {
                                    Button("复制这一行") { copyText(line) }
                                    Button("复制全部日志") { copyAllLogs() }
                                }
                        }
                    }
                    .padding(8)
                }
                .background(Color.black.opacity(0.04))
                .cornerRadius(8)
                .frame(height: 250)
                .onChange(of: runner.logs.count) { _, _ in
                    guard !runner.logs.isEmpty else { return }
                    proxy.scrollTo(runner.logs.count - 1, anchor: .bottom)
                }
            }
            Text("提示：可选中文字按 ⌘C 复制，或点右上角「复制日志」；右键某一行可单独复制。翻译阶段会成对显示「原文 / 中文」。")
                .font(.caption2)
                .foregroundStyle(.secondary)
        }
    }

    private func logColor(_ line: String) -> Color {
        if line.hasPrefix("译文 ") && line.contains("/") { return .accentColor }
        if line.hasPrefix("#") {
            if line.contains(" 中文：") { return .primary }
            if line.contains(" 原文：") { return .secondary }
        }
        return .primary
    }

    private func logWeight(_ line: String) -> Font.Weight {
        if line.hasPrefix("译文 ") && line.contains("/") { return .bold }
        if line.hasPrefix("#") && line.contains(" 中文：") { return .semibold }
        return .regular
    }

    private func copyText(_ text: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
    }

    private func copyAllLogs() {
        guard !runner.logs.isEmpty else { return }
        copyText(runner.logs.joined(separator: "\n"))
        copiedLogs = true
        Task {
            try? await Task.sleep(nanoseconds: 1_800_000_000)
            copiedLogs = false
        }
    }

    private var footer: some View {
        HStack {
            Text("输出：与视频同名的 .zh.srt（中文）及原语言 .ja/.ko.srt，IINA/VLC/mpv 可加载")
                .font(.caption2)
                .foregroundStyle(.secondary)
            if let logURL = runner.logFileURL {
                Button("打开日志文件") {
                    NSWorkspace.shared.activateFileViewerSelecting([logURL])
                }
                .buttonStyle(.borderless)
                .font(.caption2)
            }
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

            HStack(spacing: 10) {
                Text("语音识别引擎").font(.callout)
                Picker("", selection: $runner.asrBackend) {
                    ForEach(AsrBackend.allCases) { Text($0.label).tag($0) }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .frame(width: 520)
                Spacer()
            }
            if runner.asrBackend == .cloud {
                Text("云端引擎会把音频上传到你配置的 API 服务商，准确度最高但会产生流量费用；其余三种在本地完成，视频不离开本机。")
                    .font(.caption)
                    .foregroundStyle(.orange)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }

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
                    checker.copyToPasteboard(checker.workbuddyPrompt(config: runner.config, asrBackend: runner.asrBackend))
                    runner.log("已复制环境诊断信息")
                }
                .buttonStyle(.borderedProminent)
                Button("复制安装命令") {
                    checker.copyToPasteboard(checker.installCommands(config: runner.config, asrBackend: runner.asrBackend))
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
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate

    var body: some Scene {
        // 单窗口：WindowGroup 在同一文件被系统「打开方式」触发时会多开一个窗口，
        // 两个窗口各有一份 runner，会重复启动任务。字幕工坊只需要一个主窗口。
        Window("字幕工坊", id: "main") {
            ContentView()
        }
        .defaultSize(width: 900, height: 880)
    }
}

extension Notification.Name {
    static let openSubtitleFiles = Notification.Name("SubtitleStudio.openFiles")
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    // 支持「打开方式 / 拖到 Dock 图标 / open -a 字幕工坊 视频」
    func application(_ application: NSApplication, open urls: [URL]) {
        // 窗口被关掉时先把主窗口调回来，保证 ContentView 能收到通知
        if let window = application.windows.first(where: { $0.canBecomeMain }) {
            window.makeKeyAndOrderFront(nil)
        }
        NotificationCenter.default.post(name: .openSubtitleFiles, object: urls)
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !flag, let window = sender.windows.first(where: { $0.canBecomeMain }) {
            window.makeKeyAndOrderFront(nil)
        }
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        false
    }
}
