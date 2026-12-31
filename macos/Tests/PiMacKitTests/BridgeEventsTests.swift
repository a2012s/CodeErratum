import Foundation
import XCTest
@testable import PiMacKit

/// `BridgeEvents.swift` 里的两块纯逻辑：连接态文案（`ConnectionState`）与退避（`BackoffPolicy`）。
/// 退避的增长与封顶已由 `DomainTests` 的 `BackoffAndConfigTests` 覆盖，这里只补它没测到的
/// 抖动边界、下限夹取与默认值；连接态则逐个 case 钉住 `isReady` / `isReadOnly` / 文案。
///
/// `isReadOnly` 值得单独测：界面按它决定写操作按钮能不能点，`mode` 不是 `readonly` 时
/// 任何"近似匹配"（例如大小写、前缀）都会在只读模式下放行写操作。
final class BridgeEventsTests: XCTestCase {

    // MARK: - ConnectionState

    func testIsReadyOnlyForReady() {
        let ready = ConnectionState.ready(mode: "writable", serverVersion: "0.4.4", protocolVersion: "1")
        XCTAssertTrue(ready.isReady)

        let others: [ConnectionState] = [
            .idle,
            .connecting,
            .handshaking,
            .waiting(attempt: 1, retryIn: 2),
            .stopped(reason: "退出"),
        ]
        for state in others {
            XCTAssertFalse(state.isReady, "\(state) 不应算已连接")
        }
    }

    func testIsReadOnlyOnlyForExactReadonlyMode() {
        XCTAssertTrue(ConnectionState.ready(mode: "readonly", serverVersion: "0.4.4", protocolVersion: "1").isReadOnly)
        XCTAssertFalse(ConnectionState.ready(mode: "writable", serverVersion: "0.4.4", protocolVersion: "1").isReadOnly)
        // 近似值不算：大小写不同、带前后缀都不是协议里那个字符串
        XCTAssertFalse(ConnectionState.ready(mode: "ReadOnly", serverVersion: "0.4.4", protocolVersion: "1").isReadOnly)
        XCTAssertFalse(ConnectionState.ready(mode: "readonly ", serverVersion: "0.4.4", protocolVersion: "1").isReadOnly)
        // 未连接时不能声称只读
        XCTAssertFalse(ConnectionState.idle.isReadOnly)
        XCTAssertFalse(ConnectionState.stopped(reason: "x").isReadOnly)
    }

    func testReadyLabelCarriesVersionAndMode() {
        let writable = ConnectionState.ready(mode: "writable", serverVersion: "0.4.4", protocolVersion: "1")
        XCTAssertEqual(writable.label, "已连接 PiCore 0.4.4 · 协议 1 · 可写")
        let readonly = ConnectionState.ready(mode: "readonly", serverVersion: "0.4.4", protocolVersion: "1")
        XCTAssertEqual(readonly.label, "已连接 PiCore 0.4.4 · 协议 1 · 只读")
        XCTAssertEqual(writable.shortLabel, "已连接")
    }

    func testWaitingLabelShowsAttemptAndRetryDelay() {
        let state = ConnectionState.waiting(attempt: 3, retryIn: 2.5)
        XCTAssertEqual(state.label, "断线重连中（第 3 次，2.5s 后重试）")
        XCTAssertEqual(state.shortLabel, "重连中")
    }

    func testOtherLabels() {
        XCTAssertEqual(ConnectionState.idle.label, "未连接")
        XCTAssertEqual(ConnectionState.idle.shortLabel, "未连接")
        XCTAssertEqual(ConnectionState.connecting.shortLabel, "连接中")
        XCTAssertEqual(ConnectionState.handshaking.shortLabel, "连接中")
        XCTAssertEqual(ConnectionState.stopped(reason: "用户退出").label, "已停止：用户退出")
        XCTAssertEqual(ConnectionState.stopped(reason: "用户退出").shortLabel, "已停止")
    }

    // MARK: - BackoffPolicy 未覆盖的边界

    func testJitterStaysWithinBounds() {
        let policy = BackoffPolicy(initial: 1, multiplier: 2, maximum: 10, jitter: 0.2)
        // random 取端点：下界 capped*(1-jitter)、上界 capped*(1+jitter)
        let low = policy.delay(forAttempt: 1, random: { 0 })
        let high = policy.delay(forAttempt: 1, random: { 1 })
        XCTAssertEqual(low, 0.8, accuracy: 0.0001)
        XCTAssertEqual(high, 1.2, accuracy: 0.0001)

        // 封顶之后再抖，也不得超过 maximum*(1+jitter) 或跌破 maximum*(1-jitter)
        let cappedLow = policy.delay(forAttempt: 20, random: { 0 })
        let cappedHigh = policy.delay(forAttempt: 20, random: { 1 })
        XCTAssertEqual(cappedLow, 8.0, accuracy: 0.0001)
        XCTAssertEqual(cappedHigh, 12.0, accuracy: 0.0001)
    }

    func testJitterNeverReturnsUnderFiftyMilliseconds() {
        // 抖动把值压到 0.05 以下时夹回 0.05：重试不能变成"立刻疯狂重连"
        let policy = BackoffPolicy(initial: 0.01, multiplier: 1, maximum: 1, jitter: 0.5)
        let delay = policy.delay(forAttempt: 1, random: { 0 })
        XCTAssertEqual(delay, 0.05, accuracy: 0.00001)
    }

    func testZeroJitterIsDeterministicAndUnclamped() {
        // jitter 为 0 时不走下限夹取分支（保持原值，避免把小 initial 偷偷放大）
        let policy = BackoffPolicy(initial: 0.01, multiplier: 2, maximum: 1, jitter: 0)
        XCTAssertEqual(policy.delay(forAttempt: 1, random: { 1 }), 0.01, accuracy: 0.00001)
        XCTAssertEqual(policy.delay(forAttempt: 2, random: { 0 }), 0.02, accuracy: 0.00001)
    }

    func testAttemptBelowOneIsTreatedAsFirstAttempt() {
        let policy = BackoffPolicy(initial: 0.5, multiplier: 3, maximum: 30, jitter: 0)
        XCTAssertEqual(policy.delay(forAttempt: 0), 0.5)
        XCTAssertEqual(policy.delay(forAttempt: -5), 0.5)
    }

    func testDefaultPolicyValues() {
        let policy = BackoffPolicy.default
        XCTAssertEqual(policy.initial, 0.5)
        XCTAssertEqual(policy.multiplier, 1.8)
        XCTAssertEqual(policy.maximum, 10)
        XCTAssertEqual(policy.jitter, 0.2)
        XCTAssertEqual(policy.maxAttempts, 0, "默认无限重试")
    }
}
