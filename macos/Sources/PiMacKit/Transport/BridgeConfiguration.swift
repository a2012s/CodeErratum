import Foundation

/// PiCore 连接配置。
///
/// 优先级（与 picore/README.md 一致）：
///   1. 环境变量 `PIMAC_BASE_URL`（形如 `http://127.0.0.1:8787`）
///   2. `PIMAC_HOST` / `PIMAC_PORT`，缺省 `127.0.0.1:8787`
/// token：
///   1. `PIMAC_TOKEN`
///   2. `PIMAC_TOKEN_FILE`
///   3. `<baseDir>/token`，baseDir 默认 `~/Library/Application Support/PiMac`
///      （可用 `PIMAC_BASE_DIR` 覆盖）
public struct BridgeConfiguration: Sendable, Equatable {
    /// 客户端上报的版本号，与 PiCore 的 `picore/picore/__init__.py` `__version__` 对齐。
    ///
    /// 全仓唯一一处 Swift 字面量：`BridgeClient.RequestBuilder` 的默认参数引用它，避免两处
    /// 各写一个数字后各漂各的（历史上两处都是 `"0.3.0"`，真源早已是 `0.3.5`）。
    public static let clientVersion = "0.4.4"

    public let baseDirectory: URL
    public let tokenFile: URL
    public let baseURL: URL
    public let webSocketURL: URL
    public let token: String
    public let clientKind: String
    public let clientVersion: String
    public let protocolVersion: String
    public let deviceId: String

    public init(
        baseDirectory: URL,
        tokenFile: URL,
        baseURL: URL,
        webSocketURL: URL,
        token: String,
        clientKind: String = "mac",
        clientVersion: String = BridgeConfiguration.clientVersion,
        protocolVersion: String = "1.0",
        deviceId: String = BridgeConfiguration.persistentDeviceId()
    ) {
        self.baseDirectory = baseDirectory
        self.tokenFile = tokenFile
        self.baseURL = baseURL
        self.webSocketURL = webSocketURL
        self.token = token
        self.clientKind = clientKind
        self.clientVersion = clientVersion
        self.protocolVersion = protocolVersion
        self.deviceId = deviceId
    }

    /// 默认数据目录 `~/Library/Application Support/PiMac`
    public static func defaultBaseDirectory() -> URL {
        let home = FileManager.default.homeDirectoryForCurrentUser
        return home
            .appendingPathComponent("Library", isDirectory: true)
            .appendingPathComponent("Application Support", isDirectory: true)
            .appendingPathComponent("PiMac", isDirectory: true)
    }

    public static func load(environment: [String: String] = ProcessInfo.processInfo.environment) throws -> BridgeConfiguration {
        let baseDirPath = environment["PIMAC_BASE_DIR"].flatMap { $0.isEmpty ? nil : $0 }
        let baseDirectory = baseDirPath.map { URL(fileURLWithPath: ($0 as NSString).expandingTildeInPath, isDirectory: true) } ?? defaultBaseDirectory()

        let tokenFile: URL
        if let override = environment["PIMAC_TOKEN_FILE"], !override.isEmpty {
            tokenFile = URL(fileURLWithPath: (override as NSString).expandingTildeInPath)
        } else {
            tokenFile = baseDirectory.appendingPathComponent("token")
        }

        // base URL
        let baseURL: URL
        if let raw = environment["PIMAC_BASE_URL"], !raw.isEmpty, let url = URL(string: raw) {
            baseURL = url
        } else {
            let host = environment["PIMAC_HOST"].flatMap { $0.isEmpty ? nil : $0 } ?? "127.0.0.1"
            let port = Int(environment["PIMAC_PORT"] ?? "") ?? 8787
            var components = URLComponents()
            components.scheme = "http"
            components.host = host
            components.port = port
            guard let url = components.url else {
                throw ConfigurationError.invalidBaseURL(host: host, port: port)
            }
            baseURL = url
        }

        var wsComponents = URLComponents()
        wsComponents.scheme = (baseURL.scheme == "https") ? "wss" : "ws"
        wsComponents.host = baseURL.host ?? "127.0.0.1"
        wsComponents.port = baseURL.port
        wsComponents.path = "/api/ws"
        guard let wsURL = wsComponents.url else {
            throw ConfigurationError.invalidBaseURL(host: baseURL.host ?? "?", port: baseURL.port ?? 0)
        }

        // token
        let token: String
        if let raw = environment["PIMAC_TOKEN"], !raw.isEmpty {
            token = raw
        } else {
            guard FileManager.default.fileExists(atPath: tokenFile.path) else {
                throw ConfigurationError.tokenMissing(path: tokenFile.path)
            }
            let content: String
            do {
                content = try String(contentsOf: tokenFile, encoding: .utf8)
            } catch {
                throw ConfigurationError.tokenUnreadable(path: tokenFile.path, reason: error.localizedDescription)
            }
            token = content.trimmingCharacters(in: .whitespacesAndNewlines)
            if token.isEmpty {
                throw ConfigurationError.tokenMissing(path: tokenFile.path)
            }
        }

        let deviceId = environment["PIMAC_DEVICE_ID"].flatMap { $0.isEmpty ? nil : $0 } ?? persistentDeviceId()
        return BridgeConfiguration(
            baseDirectory: baseDirectory,
            tokenFile: tokenFile,
            baseURL: baseURL,
            webSocketURL: wsURL,
            token: token,
            deviceId: deviceId
        )
    }

    /// 设备标识持久化在 UserDefaults（不进 PiCore 数据目录）。
    public static func persistentDeviceId() -> String {
        let key = "PiMacDeviceId"
        if let existing = UserDefaults.standard.string(forKey: key), !existing.isEmpty {
            return existing
        }
        let generated = "mac-" + UUID().uuidString.lowercased()
        UserDefaults.standard.set(generated, forKey: key)
        return generated
    }

    /// 供 UI 显示（永远不打印 token 明文，只显示末尾 4 位）。
    public var maskedToken: String {
        guard token.count > 8 else { return String(repeating: "•", count: max(token.count, 4)) }
        return String(repeating: "•", count: 8) + token.suffix(4)
    }
}

public enum ConfigurationError: LocalizedError, Equatable {
    case tokenMissing(path: String)
    case tokenUnreadable(path: String, reason: String)
    case invalidBaseURL(host: String, port: Int)

    public var errorDescription: String? {
        switch self {
        case .tokenMissing(let path):
            return "未找到 PiCore token 文件：\(path)\n请先启动 PiCore（python -m picore），或设置 PIMAC_TOKEN / PIMAC_BASE_DIR。"
        case .tokenUnreadable(let path, let reason):
            return "token 文件不可读：\(path)（\(reason)）"
        case .invalidBaseURL(let host, let port):
            return "PiCore 地址无效：\(host):\(port)"
        }
    }
}
