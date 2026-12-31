import Foundation
import XCTest
@testable import PiMacKit

/// `WebSocketOpenCenter` 的握手闸门：`waitOpen` 只有三种出路——收到 didOpen 放行、
/// 超时抛 `WS_OPEN_TIMEOUT`、连接被关/掉线抛 `WS_CLOSED`/`WS_ERROR`。三条路里只要有一条
/// 漏唤醒，`CheckedContinuation` 就永远悬挂，表现是"点连接后一直转圈、日志什么都没有"。
/// 这里用真实的 `URLSessionWebSocketTask`（**不 resume**，不发网络请求）拿 taskIdentifier，
/// 再直接驱动 delegate 回调，所以不需要 PiCore 在跑。
final class WebSocketOpenCenterTests: XCTestCase {

    /// 造一个未启动的 web socket task，只用来贡献 taskIdentifier 与回调参数。
    private func makeTask() -> (URLSession, URLSessionWebSocketTask) {
        let session = URLSession(configuration: .ephemeral)
        let task = session.webSocketTask(with: URL(string: "ws://127.0.0.1:9/api/ws")!)
        return (session, task)
    }

    // MARK: - 三条出路

    func testWaitOpenTimesOutWhenNoCallbackArrives() async {
        let center = WebSocketOpenCenter()
        let started = Date()
        do {
            try await center.waitOpen(taskIdentifier: 4242, timeout: 0.2)
            XCTFail("没有任何回调时 waitOpen 必须超时")
        } catch let failure as BridgeFailure {
            XCTAssertEqual(failure.code, "WS_OPEN_TIMEOUT")
        } catch {
            XCTFail("应抛 BridgeFailure，实际是 \(error)")
        }
        // 超时后必须真的返回，不能靠外层取消才退出
        XCTAssertLessThan(Date().timeIntervalSince(started), 1.5)
    }

    func testDidOpenReleasesWaiter() async throws {
        let (session, task) = makeTask()
        defer { task.cancel() }
        let center = WebSocketOpenCenter()

        // 先挂等待者，再模拟握手完成
        let waiting = Task { try await center.waitOpen(taskIdentifier: task.taskIdentifier, timeout: 3) }
        try await Task.sleep(nanoseconds: 80_000_000)
        center.urlSession(session, webSocketTask: task, didOpenWithProtocol: nil)

        try await waiting.value   // 不抛 = 放行
    }

    func testDidCloseWakesWaiterAsClosed() async throws {
        let (session, task) = makeTask()
        defer { task.cancel() }
        let center = WebSocketOpenCenter()

        let waiting = Task { () -> BridgeFailure? in
            do {
                try await center.waitOpen(taskIdentifier: task.taskIdentifier, timeout: 5)
                return nil
            } catch {
                return error as? BridgeFailure
            }
        }
        try await Task.sleep(nanoseconds: 80_000_000)
        let closed = Date()
        center.urlSession(session, webSocketTask: task, didCloseWith: .normalClosure, reason: nil)

        let failure = await waiting.value
        XCTAssertEqual(failure?.code, "WS_CLOSED")
        XCTAssertTrue(failure?.message.contains("1000") ?? false, "关闭码要带出来，实际文案：\(failure?.message ?? "nil")")
        // 是"被唤醒"而不是"等到 5s 超时"
        XCTAssertLessThan(Date().timeIntervalSince(closed), 1.0)
    }

    // MARK: - detach

    func testDetachWakesWaiterWithClosed() async throws {
        let center = WebSocketOpenCenter()
        let waiting = Task { () -> BridgeFailure? in
            do {
                try await center.waitOpen(taskIdentifier: 7, timeout: 5)
                return nil
            } catch {
                return error as? BridgeFailure
            }
        }
        try await Task.sleep(nanoseconds: 80_000_000)
        let detached = Date()
        center.detach(taskIdentifier: 7)

        let failure = await waiting.value
        XCTAssertEqual(failure?.code, "WS_CLOSED")
        XCTAssertLessThan(Date().timeIntervalSince(detached), 1.0)
    }

    func testDetachKeepsOriginalError() async throws {
        let center = WebSocketOpenCenter()
        let waiting = Task { () -> BridgeFailure? in
            do {
                try await center.waitOpen(taskIdentifier: 8, timeout: 5)
                return nil
            } catch {
                return error as? BridgeFailure
            }
        }
        try await Task.sleep(nanoseconds: 80_000_000)
        let original = BridgeFailure(code: "WS_ERROR", message: "连不上 PiCore 后端（连接被拒绝）。")
        center.detach(taskIdentifier: 8, error: original)

        let failure = await waiting.value
        XCTAssertEqual(failure?.code, "WS_ERROR", "detach 给了 error 时不能覆盖成 WS_CLOSED")
        XCTAssertEqual(failure?.message, original.message)
    }

    func testDetachUnknownTaskIsNoOp() {
        let center = WebSocketOpenCenter()
        center.detach(taskIdentifier: 999)
        center.detach(taskIdentifier: 999, error: BridgeFailure(code: "X", message: "y"))
        // 不崩、不悬挂即通过
    }

    func testWaitOpenResolvesImmediatelyAfterEarlyDidOpen() async throws {
        // 时序反过来：didOpen 先到（gate 尚未建），waitOpen 后到也必须立刻放行，
        // 不能因为"错过回调"就等到超时。
        let (session, task) = makeTask()
        defer { task.cancel() }
        let center = WebSocketOpenCenter()
        center.urlSession(session, webSocketTask: task, didOpenWithProtocol: nil)

        let started = Date()
        try await center.waitOpen(taskIdentifier: task.taskIdentifier, timeout: 3)
        XCTAssertLessThan(Date().timeIntervalSince(started), 1.0)
    }
}
