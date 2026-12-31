import XCTest
@testable import PiMacKit

/// 分支切换 / 提交历史 / 用量汇总 的客户端 + WorkspaceStore 链路测试（stub 网络）。
///
/// 锁三件事：
/// 1. checkout 请求体带 `create`，成功后分支、改动、提交历史一起刷新；
/// 2. 工作区脏被拒（409 `GIT_WORKTREE_DIRTY`）时返回 false、留下可见错误、不谎报成功；
/// 3. 用量 summary 能解码真实形状，导出带 `Content-Disposition` 文件名，失败不清空面板数据。
@MainActor
final class GitBranchHistoryTests: XCTestCase {

    private final class StubURLProtocol: URLProtocol {
        nonisolated(unsafe) static var handler: ((URLRequest, Data) -> (Int, [String: String], String))?

        nonisolated(unsafe) static var requests: [String] = []
        nonisolated(unsafe) static var bodies: [String: Data] = [:]

        override class func canInit(with request: URLRequest) -> Bool { true }
        override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

        private static func bodyData(of request: URLRequest) -> Data {
            if let body = request.httpBody { return body }
            guard let stream = request.httpBodyStream else { return Data() }
            stream.open()
            defer { stream.close() }
            var data = Data()
            var buffer = [UInt8](repeating: 0, count: 1024)
            while stream.hasBytesAvailable {
                let read = stream.read(&buffer, maxLength: buffer.count)
                if read <= 0 { break }
                data.append(buffer, count: read)
            }
            return data
        }

        override func startLoading() {
            let body = Self.bodyData(of: request)
            let path = request.url?.path ?? ""
            Self.requests.append("\(request.httpMethod ?? "GET") \(path)")
            if request.httpMethod == "POST" {
                Self.bodies[path] = body
            }
            let (status, headers, payload) = Self.handler?(request, body)
                ?? (500, [:], "{}")
            var fields = ["Content-Type": "application/json"]
            fields.merge(headers) { _, new in new }
            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: status,
                httpVersion: "HTTP/1.1",
                headerFields: fields
            )!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: Data(payload.utf8))
            client?.urlProtocolDidFinishLoading(self)
        }

        override func stopLoading() {}
    }

    private func makeStore(handler: @escaping (URLRequest, Data) -> (Int, [String: String], String)) async -> WorkspaceStore {
        StubURLProtocol.requests = []
        StubURLProtocol.bodies = [:]
        StubURLProtocol.handler = handler
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [StubURLProtocol.self]
        let client = PiCoreHTTPClient(
            baseURL: URL(string: "http://127.0.0.1:8787")!,
            token: "t0",
            session: URLSession(configuration: config)
        )
        let store = await WorkspaceStore()
        await MainActor.run { store.configure(client: client) }
        // 默认桩：项目列表与其它读路径给空壳，具体用例覆盖自己关心的那条。
        let original = StubURLProtocol.handler
        StubURLProtocol.handler = { request, body in
            switch request.url?.path ?? "" {
            case "/api/projects":
                return (200, [:], #"{"items":[{"projectId":"proj-a","name":"A","path":"/tmp/a"}]}"#)
            case "/api/git/changes":
                return (200, [:], #"{"files":[]}"#)
            case "/api/git/worktrees":
                return (200, [:], #"{"worktrees":[]}"#)
            default:
                return original?(request, body) ?? (200, [:], "{}")
            }
        }
        await store.refreshProjects()
        return store
    }

    // MARK: - 分支

    func testRefreshGitHistoryLoadsBranchesAndCommits() async {
        let store = await makeStore { request, _ in
            switch request.url?.path ?? "" {
            case "/api/git/branches":
                return (200, [:], """
                {"projectId":"proj-a","current":"main","detached":false,"head":"2a576a1",
                 "branches":[{"name":"main","current":true,"upstream":"origin/main","head":"2a576a1"},
                             {"name":"feature/usage","current":false,"upstream":null,"head":"e845898"}]}
                """)
            case "/api/git/log":
                return (200, [:], """
                {"projectId":"proj-a","current":"main","detached":false,"head":"2a576a1",
                 "commits":[{"sha":"2a576a1aaaa","shortSha":"2a576a1","author":"gugu","date":"2027-01-01T09:00:00+08:00","subject":"docs: 分支保护"},
                            {"sha":"e845898bbbb","shortSha":"e845898","author":"gugu","date":"2027-01-01T08:00:00+08:00","subject":"feat: 用量汇总"}]}
                """)
            default:
                return (200, [:], "{}")
            }
        }

        await store.refreshGitHistory()

        XCTAssertEqual(store.branches?.current, "main")
        XCTAssertEqual(store.branches?.headShort, "2a576a1")
        XCTAssertEqual(store.branches?.branches?.count, 2)
        XCTAssertEqual(store.gitLog.map(\.shortSha), ["2a576a1", "e845898"])
        XCTAssertEqual(store.gitHistoryState, .loaded)
    }

    func testCheckoutBranchPostsCreateFlagAndRefreshes() async {
        let store = await makeStore { request, _ in
            switch request.url?.path ?? "" {
            case "/api/git/checkout":
                return (200, [:], """
                {"projectId":"proj-a","current":"feature/x","detached":false,"head":"abc1234",
                 "previous":"main","created":true,
                 "branches":[{"name":"feature/x","current":true,"upstream":null,"head":"abc1234"},
                             {"name":"main","current":false,"upstream":null,"head":"def5678"}]}
                """)
            case "/api/git/log":
                return (200, [:], """
                {"projectId":"proj-a","current":"feature/x","detached":false,"head":"abc1234",
                 "commits":[{"sha":"abc1234aaa","shortSha":"abc1234","author":"gugu","date":"2027-01-01T09:00:00+08:00","subject":"wip"}]}
                """)
            default:
                return (200, [:], "{}")
            }
        }

        let ok = await store.checkoutBranch("  feature/x  ", create: true)

        XCTAssertTrue(ok)
        XCTAssertEqual(store.branches?.current, "feature/x")
        XCTAssertEqual(store.gitLog.map(\.shortSha), ["abc1234"])
        XCTAssertNil(store.lastChangesError)
        XCTAssertFalse(store.isChangesActionBusy)
        let bodyData = StubURLProtocol.bodies["/api/git/checkout"] ?? Data()
        let body = try? JSONSerialization.jsonObject(with: bodyData) as? [String: Any]
        XCTAssertEqual(body?["projectId"] as? String, "proj-a")
        XCTAssertEqual(body?["branch"] as? String, "feature/x")
        XCTAssertEqual(body?["create"] as? Bool, true)
        XCTAssertTrue(StubURLProtocol.requests.contains("GET /api/git/log"))
    }

    func testCheckoutDirtyWorktreeReportsErrorAndDoesNotPretendSuccess() async {
        let store = await makeStore { request, _ in
            switch request.url?.path ?? "" {
            case "/api/git/checkout":
                return (409, [:], """
                {"error":{"code":"GIT_WORKTREE_DIRTY","message":"工作区有 2 处未提交改动，已拒绝切换分支；请先提交或还原。",
                          "details":{"branch":"main","count":2,"paths":["a.ts","b.ts"]}}}
                """)
            default:
                return (200, [:], "{}")
            }
        }

        let ok = await store.checkoutBranch("main")

        XCTAssertFalse(ok, "脏工作区被拒不能谎报成功")
        XCTAssertTrue(store.lastChangesError?.contains("未提交改动") == true, store.lastChangesError ?? "nil")
        XCTAssertFalse(store.isChangesActionBusy)
        XCTAssertTrue(StubURLProtocol.requests.contains("POST /api/git/checkout"))
    }

    func testCheckoutEmptyBranchNameFailsWithoutRequest() async {
        let store = await makeStore { _, _ in (200, [:], "{}") }

        let ok = await store.checkoutBranch("   ")

        XCTAssertFalse(ok)
        XCTAssertEqual(store.lastChangesError, "分支名不能为空。")
        XCTAssertFalse(StubURLProtocol.requests.contains { $0.contains("/api/git/checkout") })
    }

    func testSwitchingProjectClearsBranchesAndHistory() async {
        let store = await makeStore { request, _ in
            switch request.url?.path ?? "" {
            case "/api/git/branches":
                return (200, [:], #"{"projectId":"proj-a","current":"main","branches":[{"name":"main","current":true}]}"#)
            case "/api/git/log":
                return (200, [:], #"{"commits":[{"sha":"a","shortSha":"a","author":"g","date":"2027-01-01","subject":"s"}]}"#)
            default:
                return (200, [:], "{}")
            }
        }
        await store.refreshGitHistory()
        XCTAssertNotNil(store.branches)
        XCTAssertEqual(store.gitLog.count, 1)

        store.selectedProjectId = "proj-b"

        XCTAssertNil(store.branches)
        XCTAssertTrue(store.gitLog.isEmpty)
        XCTAssertEqual(store.gitHistoryState, .idle)
    }

    // MARK: - 用量

    private static let usageJSON = """
    {"generatedAt":"2027-01-01T10:00:00+08:00","timezone":"Asia/Shanghai","days":30,
     "startDate":"2026-12-03","endDate":"2027-01-01",
     "today":{"date":"2027-01-01","input":300,"output":70,"cacheRead":500,"cacheWrite":0,"totalTokens":880,"cost":0.05,"messages":2,"cacheHitRate":0.625},
     "range":{"input":700,"output":170,"cacheRead":500,"cacheWrite":0,"totalTokens":1370,"cost":0.1,"messages":3,"cacheHitRate":0.4167},
     "byDay":[{"date":"2026-12-31","input":10,"output":5,"cacheRead":0,"cacheWrite":0,"totalTokens":15,"cost":0,"messages":1,"cacheHitRate":0},
              {"date":"2027-01-01","input":300,"output":70,"cacheRead":500,"cacheWrite":0,"totalTokens":880,"cost":0.05,"messages":2,"cacheHitRate":0.625}],
     "byModel":[{"provider":"bailian","model":"qwen3.8-flash","input":700,"output":170,"cacheRead":500,"cacheWrite":0,"totalTokens":1370,"cost":0.1,"messages":3,"cacheHitRate":0.4167}],
     "scan":{"files":4,"skipped":1}}
    """

    func testUsageSummaryDecodesAndFormats() async {
        let store = await makeStore { request, _ in
            if request.url?.path == "/api/usage/summary" { return (200, [:], Self.usageJSON) }
            return (200, [:], "{}")
        }

        await store.refreshUsage(days: 30)

        XCTAssertEqual(store.usageState, .loaded)
        XCTAssertEqual(store.usageSummary?.today.totalTokens, 880)
        XCTAssertEqual(store.usageSummary?.range.cacheHitRate, 0.4167)
        XCTAssertEqual(store.usageSummary?.byModel.first?.model, "qwen3.8-flash")
        XCTAssertEqual(store.usageSummary?.scan.skipped, 1)
        XCTAssertEqual(UsageFormat.percent(0.4167), "41.7%")
        XCTAssertEqual(UsageFormat.percent(nil), "—")
        XCTAssertEqual(UsageFormat.cost(0.05), "$0.0500")
        XCTAssertEqual(UsageFormat.cost(1.5), "$1.50")
        XCTAssertEqual(UsageFormat.tokens(1370), "1.4k")
        let summaryUrl = StubURLProtocol.requests.first { $0.contains("/api/usage/summary") }
        XCTAssertNotNil(summaryUrl)
    }

    func testUsageExportReturnsFilenameAndFailureKeepsPanel() async {
        let store = await makeStore { request, _ in
            switch request.url?.path ?? "" {
            case "/api/usage/export":
                return (
                    200,
                    ["Content-Type": "text/csv; charset=utf-8", "Content-Disposition": #"attachment; filename="pimac-usage-2027-01-01.csv""#],
                    "date,input\n2027-01-01,1\n"
                )
            case "/api/usage/summary":
                return (200, [:], Self.usageJSON)
            default:
                return (200, [:], "{}")
            }
        }
        await store.refreshUsage()

        let exported = await store.exportUsage(format: "csv")
        XCTAssertEqual(exported?.filename, "pimac-usage-2027-01-01.csv")
        XCTAssertEqual(String(decoding: exported?.data ?? Data(), as: UTF8.self), "date,input\n2027-01-01,1\n")
        XCTAssertNil(store.usageExportError)

        StubURLProtocol.handler = { request, _ in
            if request.url?.path == "/api/usage/export" {
                return (500, [:], #"{"error":{"code":"INTERNAL_ERROR","message":"导出失败"}}"#)
            }
            return (200, [:], "{}")
        }
        let failed = await store.exportUsage(format: "json")
        XCTAssertNil(failed)
        XCTAssertTrue(store.usageExportError?.contains("导出失败") == true, store.usageExportError ?? "nil")
        XCTAssertNotNil(store.usageSummary, "导出失败不能清掉已加载的用量面板")
        XCTAssertEqual(store.usageState, .loaded)
    }
}
