import XCTest
@testable import PiMacKit

/// 后台任务（B5 扩展契约）的模型解析、命令行拆词与 HTTP 客户端链路。
@MainActor
final class TaskModelsTests: XCTestCase {

    // MARK: - 模型辅助

    func testTaskPayloadDecodeAndHelpers() throws {
        let json = """
        {"items":[
          {"taskId":"task-1","projectId":"proj-a","title":"pytest","argv":["python3","-m","pytest","-q"],
           "status":"running","exitCode":null,"pid":4321,"outputTail":"collecting...","outputBytes":12},
          {"taskId":"task-2","projectId":"proj-a","title":"build","argv":["/bin/sh","-c","npm run build"],
           "status":"failed","exitCode":2,"outputTail":"boom","outputBytes":4}
        ]}
        """
        let payload = try JSONDecoder().decode(TaskListPayload.self, from: Data(json.utf8))
        let tasks = try XCTUnwrap(payload.items)
        XCTAssertEqual(tasks.map(\.taskId), ["task-1", "task-2"])
        XCTAssertTrue(tasks[0].isRunning)
        XCTAssertEqual(tasks[0].statusLabel, "运行中")
        XCTAssertEqual(tasks[0].resultDetail, "PID 4321")
        XCTAssertEqual(tasks[0].commandText, "python3 -m pytest -q")
        XCTAssertEqual(tasks[1].statusLabel, "失败")
        XCTAssertEqual(tasks[1].resultDetail, "退出码 2")
        XCTAssertEqual(tasks[1].commandText, #"/bin/sh -c "npm run build""#)
    }

    func testStatusLabelsAndCancelledDetail() {
        XCTAssertEqual(TaskFormat.statusLabel("succeeded"), "已完成")
        XCTAssertEqual(TaskFormat.statusLabel("cancelled"), "已取消")
        XCTAssertEqual(TaskFormat.statusLabel("weird"), "weird")
        XCTAssertEqual(TaskFormat.statusLabel(""), "未知")
        let cancelled = BackgroundTaskInfo(
            taskId: "t", projectId: "p", title: "x", status: "cancelled",
            exitCode: nil, cancelRequested: true
        )
        XCTAssertEqual(cancelled.resultDetail, "已请求取消")
        XCTAssertFalse(cancelled.isRunning)
    }

    func testCommandTextQuotesWhitespaceAndEscapes() {
        XCTAssertEqual(TaskFormat.commandText(["git", "log", "--oneline"]), "git log --oneline")
        XCTAssertEqual(TaskFormat.commandText(["echo", "a b"]), #"echo "a b""#)
        XCTAssertEqual(TaskFormat.commandText(["echo", "say \"hi\""]), #"echo "say \"hi\"""#)
    }

    // MARK: - 命令行拆词

    func testParseCommandLine() throws {
        XCTAssertEqual(try TaskCommandLine.parse("python3 -m pytest -q"), ["python3", "-m", "pytest", "-q"])
        XCTAssertEqual(try TaskCommandLine.parse(#"/bin/sh -c "npm test && npm run build""#), ["/bin/sh", "-c", "npm test && npm run build"])
        XCTAssertEqual(try TaskCommandLine.parse("echo 'hello world'"), ["echo", "hello world"])
        XCTAssertEqual(try TaskCommandLine.parse(#"echo "say \"hi\"""#), ["echo", "say \"hi\""])
        XCTAssertEqual(try TaskCommandLine.parse(#"cmd a\ b"#), ["cmd", "a b"])
        XCTAssertEqual(try TaskCommandLine.parse("printf '%s' ''"), ["printf", "%s", ""])
        XCTAssertEqual(try TaskCommandLine.parse(#"echo 'a\b$c'"#), ["echo", #"a\b$c"#])
        XCTAssertEqual(try TaskCommandLine.parse("   "), [])
    }

    func testParseCommandLineRejectsUnclosedQuote() {
        XCTAssertThrowsError(try TaskCommandLine.parse("echo \"unterminated")) { error in
            XCTAssertEqual(error as? TaskCommandLine.ParseError, .unclosedQuote)
            XCTAssertEqual((error as? LocalizedError)?.errorDescription, "引号未闭合")
        }
        XCTAssertThrowsError(try TaskCommandLine.parse("echo 'oops"))
    }

    // MARK: - HTTP 客户端

    private final class StubURLProtocol: URLProtocol {
        nonisolated(unsafe) static var handler: ((URLRequest, Data) -> (Int, String))?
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
            if request.httpMethod == "POST" { Self.bodies[path] = body }
            let (status, payload) = Self.handler?(request, body) ?? (500, "{}")
            let response = HTTPURLResponse(
                url: request.url!,
                statusCode: status,
                httpVersion: "HTTP/1.1",
                headerFields: ["Content-Type": "application/json"]
            )!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: Data(payload.utf8))
            client?.urlProtocolDidFinishLoading(self)
        }

        override func stopLoading() {}
    }

    private func makeClient(handler: @escaping (URLRequest, Data) -> (Int, String)) -> PiCoreHTTPClient {
        StubURLProtocol.requests = []
        StubURLProtocol.bodies = [:]
        StubURLProtocol.handler = handler
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [StubURLProtocol.self]
        return PiCoreHTTPClient(
            baseURL: URL(string: "http://127.0.0.1:8787")!,
            token: "t0",
            session: URLSession(configuration: config)
        )
    }

    func testClientListStartCancelEndpoints() async throws {
        let client = makeClient { request, _ in
            let path = request.url?.path ?? ""
            if path == "/api/tasks" && request.httpMethod == "POST" {
                return (200, #"{"taskId":"task-1","projectId":"proj-a","title":"跑单测","argv":["python3","-m","pytest"],"status":"running","pid":99}"#)
            }
            if path == "/api/tasks/task-1/cancel" {
                return (200, #"{"taskId":"task-1","projectId":"proj-a","title":"跑单测","argv":["python3","-m","pytest"],"status":"cancelled","cancelRequested":true}"#)
            }
            return (200, #"{"items":[{"taskId":"task-1","projectId":"proj-a","title":"跑单测","argv":["python3","-m","pytest"],"status":"running"}]}"#)
        }

        let tasks = try await client.tasks()
        XCTAssertEqual(tasks.map(\.taskId), ["task-1"])

        let started = try await client.startTask(projectId: "proj-a", title: "跑单测", argv: ["python3", "-m", "pytest"])
        XCTAssertEqual(started.status, "running")
        let body = try XCTUnwrap(StubURLProtocol.bodies["/api/tasks"])
        let decoded = try JSONDecoder().decode([String: JSONValue].self, from: body)
        XCTAssertEqual(decoded["projectId"]?.stringValue, "proj-a")
        XCTAssertEqual(decoded["title"]?.stringValue, "跑单测")
        XCTAssertEqual(decoded["argv"]?.arrayValue?.compactMap(\.stringValue), ["python3", "-m", "pytest"])

        let cancelled = try await client.cancelTask(taskId: "task-1")
        XCTAssertEqual(cancelled.status, "cancelled")
        XCTAssertTrue(StubURLProtocol.requests.contains("POST /api/tasks/task-1/cancel"))
    }

    func testClientStartOmitsBlankTitle() async throws {
        let client = makeClient { request, _ in
            if request.httpMethod == "POST" {
                return (200, #"{"taskId":"t","projectId":"proj-a","title":"echo hi","argv":["echo","hi"],"status":"running"}"#)
            }
            return (200, #"{"items":[]}"#)
        }
        _ = try await client.startTask(projectId: "proj-a", title: "   ", argv: ["echo", "hi"])
        let body = try XCTUnwrap(StubURLProtocol.bodies["/api/tasks"])
        let decoded = try JSONDecoder().decode([String: JSONValue].self, from: body)
        XCTAssertNil(decoded["title"])
    }

    func testClientSurfacesServerErrorCode() async {
        let client = makeClient { _, _ in
            (400, #"{"error":{"code":"BAD_REQUEST","message":"找不到可执行文件：nope"}}"#)
        }
        do {
            _ = try await client.startTask(projectId: "proj-a", title: nil, argv: ["nope"])
            XCTFail("应当抛错")
        } catch let failure as BridgeFailure {
            XCTAssertEqual(failure.code, "BAD_REQUEST")
            XCTAssertTrue(failure.message.contains("找不到可执行文件"))
        } catch {
            XCTFail("错误类型不对：\(error)")
        }
    }
}
