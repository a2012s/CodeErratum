# PiMac 三批效率能力验收报告

- 日期：2026-12-21
- 验收对象：commit `3d79123`（feat(workflow): 三批效率能力）
- 验收范围：`picore/`（Python 后端）、`macos/`（SwiftUI 客户端）、`web/`（PWA 手机端）
- 验收方式：阅读三端实现与协议定义，交叉核对调用链；运行全量测试与仓库门禁；对关键边界做静态推理。
- 行号说明：文中 `:123` 形式的行号锚点均对应 commit `3d79123`，仅用于本次验收定位；符号名引用与行号无关。
- 总体结论：**核心链路可用，但存在 3 个需要在下一个补丁修掉的实际 bug（其中 1 个跨项目串话影响两端），以及若干功能未闭环项。** 不建议在修掉 P1 之前把「崩溃自恢复 / 重试本轮」当作已验收通过。

> **复验提示**：本报告主体针对 `3d79123`。后续提交 `60fbdde`（0.4.2）按报告做了修复，最新代码的复验结论见第 0 节；第 1～6 节保留为当时的验收快照。

---

## 0. 复验：0.4.2 修复提交（commit `60fbdde`，最新 HEAD）

- 复验方式：逐项核对 12 项修复的实际代码；运行三端全量测试与仓库门禁；对 `git commit -- <pathspec>` 行为做独立实验；对关键边界做静态推理。
- 当前基线：picore `382 passed / 4 skipped`、macOS `93 passed`、Web `145 passed`；`check-arch --diff`、`check-baseline-growth`、`check-doc-refs`、`check-version`、`gen-protocol-fixtures --check` 全绿。
- **结论**：12 项中 9 项已闭环，2 项实现有边缘缺陷，**1 项（BUG-6）只改了服务端、前端没接上，构成新的 P1 回归**。另有 2 项 P2、3 项 P3 需跟进；原报告的 GAP-2 / GAP-3（Web worktree）/ GAP-5 仍未闭环。

### 0.1 修复逐项复核

| 编号 | 结论 | 依据 |
|---|---|---|
| BUG-1 跨项目串话 | 通过 | 两端新增 `lastPromptProjectId`，`hasRetryablePrompt()` 校验归属，切项目即清空。 |
| BUG-2 macOS steer 失败 | 通过 | `SessionStore.discardLocalUserMessage()` 只撤 `local-user-` 前缀消息，失败退回输入框并 toast。 |
| BUG-3 Web 发送失败 | 通过 | prompt / steer 失败均撤本地回显；空闲分支点亮 `canRetryLastTurn()`，Composer 在返回 false 时保留草稿。 |
| BUG-4 崩溃双通知 | **部分** | 去重标志 `turnErrorNotified` 只在 `pi.exit` 复位，见 0.2 的 P2-1。 |
| BUG-5 `git_commit(paths)` | 通过 | 改用 `git commit -m <text> -- <rels>`；独立实验确认只提交指定路径，暂存区其它文件保持 staged。 |
| BUG-6 检查点回退保护 | **回归** | 服务端 `force` 已实现，但 macOS 客户端与 UI 都没传，见 0.2 的 P1-1。 |
| BUG-7 worktree 路径 | 通过 | 自定义路径按 `realpath` 限定在项目父目录之下。 |
| BUG-8 会话搜索竞态 | 通过 | `sessionsRequestSeq` 只接受最新响应，catch 分支同样过滤。 |
| BUG-9 Plan 开关回滚 | **部分** | 任意 `error` 帧都会回滚，见 0.2 的 P3-1。 |
| BUG-10 macOS 未连接静默 | 通过 | `requireBridge()` 统一 toast，`setPlanMode()` 失败回滚。 |
| BUG-11 检查点 label | 通过 | 空白折叠后取 120 字符。 |
| BUG-12 收件箱口径 | 通过 | 新增 `counts`，`count` 明确为 permissions + crashed。 |

### 0.2 新发现的问题

#### P1-1：检查点回退在常见脏工作区上必然失败（BUG-6 的修复只做了服务端）

- **证据**：`picore/picore/api/http.py` 的 `CheckpointRestoreBody` 增加了 `force`，`picore/picore/workspace.py` 的 `checkpoint_restore()` 在无 `force` 且 `git status --porcelain` 非空时抛 `GIT_WORKTREE_DIRTY`（409）。但 `macos/Sources/PiMacKit/Transport/PiCoreHTTPClient.swift` 的 `restoreCheckpoint()` 请求体仍只有 `projectId` / `checkpointId`，`macos/Sources/PiMacKit/Domain/WorkspaceStore.swift` 的 `restoreCheckpoint()` 与 `macos/Sources/PiMacApp/Views/ChangesView.swift` 的确认弹窗也没有 409 后重试的路径。Web 端没有检查点回退入口。
- **影响**：`git status --porcelain` 把未跟踪文件也算脏（当前仓库就有 `?? .workbuddy-ai/`）。用户点「恢复」→ 服务端 409 → 只有一条错误 toast，没有任何办法确认覆盖。**该功能在 0.4.2 上实际不可用**，而 CHANGELOG 声称 macOS 变更页已据 409 提示并重试，与实现不符。
- **建议**：HTTP client 与 store 的 `restoreCheckpoint()` 增加 `force` 参数；409 时弹「有未提交改动，确认覆盖」并带 `force=true` 重试。另建议服务端只把已跟踪文件的改动算脏，避免未跟踪文件让回退永远不可用。补一条从 UI 动作到 409 重试的测试。

#### P2-1：崩溃/出错去重标志不会在正常轮次后复位

- **证据**：`web/src/state/model.ts` 与 `macos/Sources/PiMacApp/AppModel.swift` 中 `turnErrorNotified` 只在 `turn.ended` 的 error 分支置 true、在 `pi.exit` 分支复位。一次**非崩溃**的 `turn.ended{status:"error"}`（pi 还活着）会把标志永久留在 true。
- **影响**：之后若 pi 在空闲态意外退出，两端都会因为 `!turnErrorNotified` 不成立而**吞掉**「PiMac 进程崩溃」通知。通知去重本身是对的，但复位点不对。
- **建议**：在 `turn.started` 和 `turn.ended` 的 done 分支复位；或改成记录 turnId，仅在 `pi.exit` 对应的 turnId 一致时跳过。

#### P2-2：收件箱与崩溃告警不会实时刷新

- **证据**：Web 的 `refreshInbox()` 只在 bootstrap 与重启成功后调用；macOS 的 `refreshInbox()` 只在 `refreshAll()` 与重启成功后调用。两端 `handlePiExit` / `pi.exit` 处理都没有触发刷新。
- **影响**：会话运行中崩溃时，新加的「收件箱 N 项待处理」和 Web 顶栏「重启」按钮都不会出现，用户必须手动刷新或重启 App 才能看到。GAP-4 新增的入口因此在实际崩溃场景下不可达。
- **建议**：`pi.exit` / `turn.ended(error)` 后延迟刷新一次 inbox，或给 `/api/inbox` 加 10～15 秒轮询（仅页面可见时）。

#### P3-1：Web Plan 开关会被无关错误帧回滚

- **证据**：`web/src/state/model.ts` 的 `error` 分支只要 `pendingPlanMode !== null` 就回滚。服务端 `set_plan_mode` 在 runtime 未启动时不会发布 `session.state`，待定标记会一直挂着。
- **影响**：打开 Plan 后被服务端接受但没收到状态帧，随后任何无关 error（例如 prompt 失败）会把开关翻回关闭，界面与服务端不一致。
- **建议**：`pendingPlanMode` 与具体 requestId 绑定，或超时兜底；`error` 帧携带关联 id 时只回滚对应请求。

#### P3-2 / P3-3：边缘一致性

- `web/src/state/model.ts` 的 `notify()` 走 `registration.showNotification()` 时没有 `.catch()`，权限被撤销时会产生未处理的 Promise rejection；桌面回退路径有 try/catch，应统一。
- `picore/picore/rpc/supervisor.py` 的 `restart()` 审计写死 `actor="mac"`，Web 触发也记成 mac；且对 `ready` runtime 调用时 `stop()` 可能让进程监控误报一次 `pi.exit`（当前 UI 只对 crashed 开放，暂不可达）。

### 0.3 复验后的待完善清单

1. **P1**：把 `force` 贯通到 macOS 检查点回退 UI，并补 409 重试（0.2 P1-1）。
2. **P2**：修正通知去重标志复位点；让 inbox 在崩溃后自动刷新。
3. **P3**：Plan 开关回滚按请求关联；SW 通知补 catch；重启审计 actor 取真实设备类型。
4. **原 GAP 未闭环**：GAP-2（Plan 非 pi 原生、steer 绕过前缀）、GAP-3 剩余（Web worktree 入口）、GAP-5（选择项不持久化）；新增 Web 检查点回退入口缺失。
5. **测试缺口**：`turnErrorNotified`、`pendingPlanMode`、`force` 的 UI 链路都没有自动化测试；`web/tests/inbox.test.ts` 只覆盖 HTTP 整形。

### 0.4 复验结论

0.4.2 修复了原报告中的跨项目串话、发送失败无反馈等主要问题，但**检查点回退被 `force` 保护改成了实际不可用**，这是需要立即补的回归。修掉 P1-1、P2-1、P2-2 后，三批能力才算真正可交付验收。

### 0.5 本轮处置（0.4.3）与逐条回应

针对 0.3 的 5 条清单，处置如下。

| 清单项 | 状态 | 落点 |
|---|---|---|
| 1. P1 把 `force` 贯通到 macOS UI + 409 重试 | 已闭环（两端） | macOS `WorkspaceStore.restoreConflict` / `confirmRestoreConflict()` + `ChangesView` 二次确认弹窗；Web `model.restoreConflict` / `confirmRestoreOverwrite()` + `FilesScreen`「检查点」页签 |
| 2. P2 通知去重标志复位点 | 已闭环 | `turnErrorNotified` 在 `turn.started` 与 `turn.ended{status:"done"}` 复位 |
| 3. P2 inbox 崩溃后自动刷新 | 已闭环 | `turn.ended{error}`、`pi.exit`、检查点回退、重启后均 `refreshInbox()` |
| 4. P3 Plan 开关按请求回滚 | 已闭环 | 错误帧新增 `replyTo`；`planModeRollbackTarget` 只在 `replyTo` 命中时回滚，另加 3 秒兜底 |
| 5. P3 SW 通知 catch / 重启审计 actor | 已闭环 | `showNotification()` 补 `.catch()` 回退构造；`restart(actor=)` 接受真实设备类型，4 处路由传 `context.device_kind` |
| 6. GAP-3 剩余（Web worktree 入口） | 已闭环 | `FilesScreen`「工作树」页签（新建 / 移除） |
| 7. 新增缺口：Web 检查点回退入口 | 已闭环 | 同上「检查点」页签 |
| 8. 测试缺口（`turnErrorNotified` / `pendingPlanMode` / `force` 链路） | 已闭环 | 见下表新增用例 |

#### 0.5.1 本轮新发现并已修：主动 `stop` 被记成崩溃（P3-3 实际可达）

原报告把 0.2 P3-3 的后半段标注为「当前 UI 只对 crashed 开放，暂不可达」。实测不成立：`POST /api/runtimes/restart` 对 `ready` runtime 走的就是 `stop()` → `ensure_started()`，而 `stop()` 当时先杀进程、后置 `stopped`，退出回调在这段窗口里读到 `ready`，会按崩溃收尾——广播一条 `turn.ended{status:"error", reason:"pi-crashed"}` 与 `pi.exit`，两端随后弹出「pi 进程意外退出」。**一次正常重启会附赠一次崩溃提示**，且 `PiProcess.stop()` 只保证自己看到进程退出，读线程回调可能更晚，`restart()` 已换新进程时同样会误判。

修复分两层：

1. `stop()` 先把 `state` 收敛成 `stopped` 并清 `turn` / `pending_tools`，再杀进程。
2. 退出回调携带进程代际（`start()` 自增），`_handle_exit` 丢弃非当前代际的回调；真退出（同代）仍按崩溃处理。

本轮新增用例：

| 文件 | 数量 | 覆盖 |
|---|---|---|
| `web/tests/checkpoints-worktrees.test.ts` | 15 | `force` 透传、路径归一、409 → 待确认 → 重试、取消不重发、页签惰性加载 |
| `web/tests/model.crash-notify.test.ts` | 7 | 崩溃通知去重、`planModeRollbackTarget` 按 `replyTo` 回滚 |
| `macos/Tests/PiMacKitTests/WorkspaceCheckpointConflictTests.swift` | 4 | 409 落冲突、确认带 `force` 重试、清冲突不重发、切项目清冲突 |
| `picore/tests/test_workflow_ops.py` | +9 | 含「主动 stop 不广播假崩溃」「旧代际回调被丢弃且同代仍判崩溃」 |

#### 0.5.2 本轮实测基线

| 项目 | 命令 | 结果 |
|---|---|---|
| Python 核心 | `env -u BAILIAN_API_KEY python -m pytest -o addopts="" -q` | 387 passed / 4 skipped |
| macOS | `swift test` | Executed 97 tests, 0 failures |
| Web | `npx vitest run` | 167 passed（13 文件） |
| Web 构建 | `npm run build` | 成功 |
| 门禁 | `check-arch --diff`、`check-baseline-growth`、`check-doc-refs`、`check-version`、`gen-protocol-fixtures --check`、`check-all.sh` | 全部通过 |

#### 0.5.3 仍未闭环

1. **GAP-2**：Plan 模式仍是 prompt 文本约束，不是 pi 原生。~~`steer` 不带前缀~~ **0.6 已补 `steer` 短前缀**，剩下的是「pi 侧原生只读模式」这一设计缺口。
2. **GAP-5**：~~Plan 模式 / 模型 / 思考等级不持久化~~ **Plan 模式 0.6 已落盘**；模型与思考等级仍以 pi 的 `get_state` 回读为准，PiCore 侧不落盘。
3. **公开前待办**：`.workbuddy-ai/` ~~仍未跟踪未纳入提交~~ **0.6 已纳入 `.gitignore`**。

结论：0.1 的 P1-1、P2-1、P2-2 与 0.2 的三条 P3 均已闭环，检查点回退在两端都可用了（含未提交改动时的确认覆盖），Web 侧检查点 / 工作树入口补齐，三批能力可以进入验收。

### 0.6 本轮处置（0.4.3 收口第二批）与逐条回应

0.5 只回应了缺陷清单，检查点**只建不删**这个真实缺陷当时被记为「非本批范围」。本轮把 0.5 遗留的 6 项一次做完：

| 清单项 | 状态 | 落点 |
|---|---|---|
| 1. 检查点保留策略（真实缺陷） | 已闭环 | `workspace.py` 新增 `worktree_has_changes` / `checkpoint_prune` / `checkpoint_delete` 与 `CHECKPOINT_KEEP_RECENT=20` / `CHECKPOINT_KEEP_DAYS=7`；`app.py` 的 `_checkpoint_for_turn` 改为「工作树干净则跳过」+ 打点后 prune；新增 `DELETE /api/checkpoints/{checkpoint_id}` |
| 2. 检查点可手动删除（三端入口） | 已闭环 | Web `fetchCheckpointDelete` + `model.deleteCheckpoint` + `FilesScreen` 删除确认态；macOS `PiCoreHTTPClient.deleteCheckpoint` / `WorkspaceStore.deleteCheckpoint` / `AppModel.deleteCheckpoint` + `ChangesView` 删除按钮与二次确认 |
| 3. Web UI 层测试缺口 | 已闭环 | 新增 8 个测试文件（`App.shell` / `ChatView` / `ConnectScreen` / `FilesScreen.tabs` / `FilesScreen.checkpoints` / `SessionDrawer` / `main.bootstrap` / `markdown.inline`）+ `model.actions` 动作层；全部 src 行覆盖 68.61% → 77.87% |
| 4. GAP-5 Plan 模式持久化 | 已闭环 | `state.json` 的 `settings.planMode`（`{projectId: bool}`）+ `Engine.stored_plan_mode` / `_remember_plan_mode`，`Supervisor` 注册时 seed、`set_plan_mode` 落盘 |
| 5. GAP-2 `steer` 前缀 | 已闭环（部分） | 新增 `PLAN_MODE_STEER_PREFIX`，仅 plan_mode 为真时前置；广播的 `message.user.text` 仍为用户原话 |
| 6. `.workbuddy-ai/` 清理 | 已闭环 | `.gitignore` 追加 `.workbuddy-ai/` |

#### 0.6.1 检查点为什么会单调膨胀

`_checkpoint_for_turn` 原先的注释就是「每轮 prompt 前打工作树检查点」，实现也照做，但全仓没有任何 prune / 上限 / 删除路径：`grep checkpoint_prune|checkpoint_clean` 无结果，协议层只有 `GET /checkpoints` 与 `POST /checkpoints/restore`。两个后果：

1. 每轮一个 `refs/pimac/checkpoints/<turnId>`，ref 可达 → 对应对象永远进不了 `git gc`，仓库只增不减；
2. 工作树干净时也照打，产出的 commit 与上一轮 tree 完全相同、只有 commit ID 不同，是纯冗余。

现在两刀都做了：干净跳过 + 保留窗口（最近 20 个 + 最近 7 天每天一个）。回退语义不变——检查点记的是「本轮开始前的工作树」，工作树干净意味着与上一检查点 tree 相同，跳过不会造成「本来能回退却回退不了」。

#### 0.6.2 本轮新增用例

| 文件 | 数量 | 覆盖 |
|---|---|---|
| `web/tests/model.actions.test.ts` | 31 | 暂存 / 提交 / 还原 / 删除检查点 / 工作树 / 会话 / 文件浏览 / 配对的动作层请求形态、失败文案、未连接短路 |
| `web/tests/App.shell.test.tsx` 等 8 个 UI 测试文件 | — | 首屏挂载、聊天渲染与截断、连接表单、文件/改动/检查点/工作树四页签、会话抽屉、SW 注册、行内 Markdown |
| `macos/Tests/PiMacKitTests/WorkspaceCheckpointConflictTests.swift` | +2 | 删除走 `DELETE` 且带 `projectId`；删除失败不清列表 |
| `picore/tests/test_workflow_ops.py` | +12 | 干净跳过打点、保留窗口 prune、非 git 项目 prune noop、`DELETE` 接口与 404/400、只读模式拒绝删除、Plan 持久化与 `steer` 前缀 |

#### 0.6.3 本轮实测基线

| 项目 | 命令 | 结果 |
|---|---|---|
| Python 核心 | `env -u BAILIAN_API_KEY python -m pytest -o addopts="" -q` | 395 passed / 4 skipped |
| macOS | `swift test` | Executed 99 tests, 0 failures |
| Web | `npx vitest run` | 360 passed（22 文件） |
| Web 类型与构建 | `npx tsc --noEmit`、`npm run build` | 均通过 |
| Web 覆盖率 | `vitest run --coverage` | 全部 src 语句 77.87% / 分支 81.29% / 函数 82.8% / 行 77.87% |
| 门禁 | `check-all.sh`（含 self-test、文档引用、基线、重复代码、安全规则、版本、协议夹具） | 全部通过 |

### 0.7 本轮处置（0.4.3 收口第三批）与逐条回应

0.6 收口后剩下的三项都是「已有实现边界」而非新缺陷：GAP-2 的 pi 原生只读模式、GAP-5 的模型与思考等级、检查点回退对未跟踪文件的语义。本轮把能落地的一次做完：

| 清单项 | 状态 | 落点 |
|---|---|---|
| 1. GAP-5 模型与思考等级持久化 | 已闭环 | `state.json` 的 `settings.sessionPrefs`（`{projectId: {provider, modelId, thinkingLevel}}`）+ `Engine.stored_session_prefs` / `_remember_session_prefs`，`Supervisor` 注册时 seed、`set_model` / `set_thinking_level` 成功后落盘；未知模型重放时跳过并记审计 |
| 2. GAP-2 Plan 模式事后校验 | 已闭环（补强） | `workspace.worktree_change_paths` + `supervisor._plan_paths` / `_check_plan_violation`：开轮记基线，`_finish_turn` 出锁后做差集，有新增就广播 `plan.violation` 并记审计 |
| 3. 检查点回退的未跟踪文件边界 | 已闭环（改为如实提示） | `checkpoint_restore` 返回 `untracked` / `untrackedCount`，`checkpoint.restored` 广播带 `untrackedCount`；macOS `lastRestoreUntrackedCount` + `restoreToast`、Web `restoreToCheckpoint` 分支文案 |
| 4. 协议枚举缺项 | 已闭环 | `bridge.schema.json` 的 `event` 枚举补 `checkpoint.deleted` / `checkpoint.restored` / `plan.violation`；`docs/PROTOCOL.md` 同步 |

#### 0.7.1 为什么 Plan 模式要加事后校验

Plan 模式的实现方式是把 `PLAN_MODE_PREFIX` 前置到发给 pi 的 prompt 里（`steer` 走短前缀），pi 侧没有任何「只读」开关。也就是说模型完全可能口头答应「我不改文件」，实际照样 `write`。这类违约在旧实现下**完全静默**：客户端只看到一段正常完成的回复，工作树却被改掉了。

本轮补的是「改了必报」：开轮前 `git status --porcelain` 记一份路径基线，`turn.ended` 之后在锁外再跑一次，差集非空就广播 `plan.violation` + 记审计 + 两端 toast 并重拉改动列表。基线里原本就脏的文件不算本轮违规，避免把用户自己的未提交改动诬赖给这一轮。做不到「改了必拒」——那需要 pi 暴露原生只读模式，属于上游依赖。

#### 0.7.2 本轮新增用例

| 文件 | 数量 | 覆盖 |
|---|---|---|
| `picore/tests/test_workflow_ops.py` | +9 | 未跟踪文件不进快照且回退不删（`untracked` / `untrackedCount`）、`checkpoint.restored` 广播带 `untrackedCount`、Plan 违反上报 `plan.violation`、开轮前已脏不误报、Plan 关闭不校验、`sessionPrefs` 落盘 / 重放 / 未知模型跳过 |
| `web/tests/model.frames.test.ts` | +2 | `plan.violation` 报出被改文件并重拉改动列表、只给数量时文案仍可读 |
| `web/tests/model.actions.test.ts` | +3 | 检查点回退带未跟踪提示并重拉改动与列表、无残留时提示简短、409 落 `restoreConflict` 不弹 toast |
| `macos/Tests/PiMacKitTests/WorkspaceCheckpointConflictTests.swift` | +2 | 回退成功后 `lastRestoreUntrackedCount` 落服务端报数；老服务端不带 `untrackedCount` 时回落 0 |

#### 0.7.3 本轮实测基线

| 项目 | 命令 | 结果 |
|---|---|---|
| Python 核心 | `env -u BAILIAN_API_KEY .venv/bin/python -m pytest -o addopts="" -q` | 428 passed / 4 skipped |
| macOS | `swift build`、`swift test` | 构建通过；Executed 101 tests, 0 failures |
| Web | `npx vitest run` | 373 passed（23 文件） |
| Web 类型与构建 | `npx tsc --noEmit` | 通过 |
| Web 覆盖率 | `vitest run --coverage` | 全部 src 语句 79.28% / 分支 81.54% / 函数 83.56% / 行 79.28% |
| 门禁 | `bash scripts/check-all.sh` | 全部通过（含 self-test、文档引用 47 份 / 116 处符号、基线未增长、重复代码 113 文件、安全规则、版本、协议夹具、三端测试） |

### 0.8 本轮处置（0.4.3 收口第四批）与逐条回应

0.7 之后剩下的不是缺陷，而是「门禁本身漏掉的层」。本轮补的是**能被机器守住的地方**，而不是继续加功能：

| 清单项 | 状态 | 落点 |
|---|---|---|
| 1. `PI_VERSION_UNSUPPORTED` 只有枚举、没有抛出点 | 已闭环 | 新增 `picore/picore/pi_version.py`：`probe_version` / `is_supported` / `ensure_supported`，`Supervisor.start()` 在 spawn **之前**过门禁；不支持则 503 + `last_error` + `action="pi.version.reject"` 审计 |
| 2. schema 事件枚举与三端字面量之间没有约束 | 已闭环 | 新增 `scripts/check-event-coverage.mjs`（含 `--self-test`），比对 `bridge.schema.json` 的 `event` 枚举与 picore / web / macos 三端字面量，接入 `check-all.sh` |
| 3. Web 覆盖率「只出基线、不判成败」 | 已闭环（改为相对回退即失败） | `web/scripts/coverage-baseline.mjs` 增 `--check` / `--update`，水位存 `web/coverage-baseline.json`，`check-all.sh` 计入 rc |
| 4. 文档里的测试计数与实测脱节 | 已闭环 | `README.md` / `README.en.md` / `AGENTS.md` / `CHANGELOG.md` / 本报告统一为 pytest 428 / macOS 101 / web 373 |

#### 0.8.1 为什么版本门禁要保守

本仓对 pi 的所有假设（`get_state` 握手、`agent_settled` / `agent_end` 双认、`--mode rpc` 的事件形态）都是按 **0.74** 实测写下来的。换一个形态不同的 pi，故障不会报错，而是**表现成「对话永远 busy」**——那条 `agent_settled` 改名成 `agent_end` 的坑就是这么翻出来的。

所以门禁写成：`>= 0.74` 且主版本 `<= 1` 才放行；**版本串解析不出就放行**（包装脚本、自编译版的版本串千奇百怪，凭一条正则解不出就拒绝启动，误伤面远大于收益，这类情况交给 `PI_NOT_FOUND` / `PI_SPAWN_FAILED` 报）。探测方式是把 `resolve_pi_argv()` 返回的 `--mode rpc` 段砍掉再跑 `--version`，否则真实 pi 会先按 rpc 模式起来。

#### 0.8.2 为什么覆盖率不写死阈值

istanbul 式硬阈值在这个仓里只会被顺手调低——它是「一个数字」，改了没有 diff 可看。改成把实测值存进 `web/coverage-baseline.json` 当水位，`--check` 只拦「相对上次基线明显回退」（整体 0.3 个百分点、单组件 1.0 个百分点），想抬高水位必须显式 `--update` 并让基线文件的 diff 进 review。整体与单组件容差分开，是因为几十行的组件改两行分支比例就跳一档，卡 0.3 会天天红。

#### 0.8.3 本轮新增用例

| 文件 | 数量 | 覆盖 |
|---|---|---|
| `picore/tests/test_pi_version.py` | +24 | 版本串解析（含 `fake-pi 1.0.0 (...)` 前缀形态、`v2.3.4-beta.1`、解析不出）、支持面边界（0.73 拒 / 0.74 放 / 1.x 放 / 2.x 拒）、`executable_prefix` 砍掉 `--mode rpc`、探测失败放行、`Supervisor.start()` 真的在 spawn 前拦住（`spawn_count == 0`、`last_error` 落码、审计有记录）、支持版本正常启动并回填 `pi_version` |
| `macos/Tests/PiMacKitTests/WorkspaceCheckpointConflictTests.swift` | +2 | 见 0.7.2（本批一并提交） |

---

### 0.9 本轮处置（0.4.4）：把门禁本身变得可信

0.8 之后剩下的问题不在代码里，而在「验证到底有没有跑过」这件事上。本轮不加功能，只动门禁与文档：

| 清单项 | 状态 | 落点 |
|---|---|---|
| 1. CI 的 `arch` job 排队被 cancel，最新提交上四道门禁没跑过 | 已闭环 | `quality.yml` 的 `arch` → `gates`，改跑 `ubuntu-latest`（纯文本扫描 + git，无平台依赖）；加 `concurrency` 取消同名分支的上一轮 |
| 2. CI 缺两步、覆盖率不判定 | 已闭环 | 补 `check-event-coverage.mjs --self-test`、`check-doc-refs.mjs --self-test`；覆盖率换 `coverage-baseline.mjs --check` |
| 3. `swift test | grep` 会吞掉失败 | 已闭环 | build、test 分两步，退出码直接生效 |
| 4. 真 pi 回归永远只有「手工跑过」 | 部分闭环 | 新增 `real-pi.yml`（每周定时 + 手动，需 secret，未配则明确 SKIP）与 `scripts/gate-release.sh`（本地发版前强制，探测不到 pi 置 rc=1） |
| 5. HUMAN-ACCEPTANCE 的量化项全靠人手工采样 | 部分闭环 | 新增 `scripts/acceptance-probe.py`，并把边界写进 `docs/HUMAN-ACCEPTANCE.md` §0.1 |
| 6. 端口被占时的启动体验（本轮探针的副产物） | 已闭环 | `__main__.py` 的 `port_available()` + 中文可行动报错 + `picore/tests/test_port_conflict.py` 4 例 |

#### 0.9.1 为什么 arch job 换平台要单独说

`arch` job 原本跑在 `macos-15`，理由是「顺手」。2026-12-22 推送 `280a188` 时它启动后排队 20 分钟、连 `checkout` 都没跑就被 cancelled——四个 job 里 `picore` / `swift` / `web` / `semgrep` 全部 success，只有它没跑过，run 的结论却是 failure。这种「红得不明不白」最消耗信任：人看两次就开始不看了。

那四道检查（版本一致性、架构约束、基线未增长、重复代码）本质是文本扫描加 `git` 命令，没有一行依赖 macOS。换成 `ubuntu-latest` 既去掉了排队风险，也顺带把「CI 里为什么要有 mac」这个理由收敛到只有 `swift` 一个。

#### 0.9.2 为什么真 pi 回归不塞进每次 push

会让人开始习惯性忽略门禁。真 pi 一轮两分钟、要模型 key、按量计费，塞进每 commit 的回路里，结果是大家学会了对红叉视而不见——比没有这道门禁更糟。所以拆成三层：日常 `check-all.sh`（fake_pi，快）、打 tag 前 `gate-release.sh`（真 pi + 打包，慢但只在关键节点）、每周 `real-pi.yml`（发现上游漂移）。

三层都如实区分「跑过」与「没跑」：`gate-release.sh` 找不到 pi 时置 rc=1 而不是静默跳过，`real-pi.yml` 没配 secret 时写进 job summary 说明本轮未执行。

#### 0.9.3 本轮新增用例

| 文件 | 数量 | 覆盖 |
|---|---|---|
| `picore/tests/test_port_conflict.py` | +4 | `port_available` 空闲/占用判定（TIME_WAIT 不误报）、端口被占返回 3 且中文报错含解决路径、**不含误导性的「启动中」**、实例锁分支不受影响 |

#### 0.9.4 0.4.4 实测基线

| 项目 | 命令 | 结果 |
|---|---|---|
| Python 核心 | `env -u BAILIAN_API_KEY .venv/bin/python -m pytest -o addopts="" -q` | 432 passed / 4 skipped |
| macOS | `swift build`、`swift test` | 构建通过；Executed 101 tests, 0 failures |
| Web | `npx vitest run` | 373 passed（23 文件） |
| **真实 pi** | `PIMAC_REAL_PI_BIN=/opt/homebrew/bin/pi pytest tests/test_real_pi.py` | 3 passed / 1 skipped（pi 1.10.0，123s） |
| 验收探针 | `scripts/acceptance-probe.py --projects 3` / `--projects 5` | 冷启动中位数 74.9–130.8 ms；3 项目并发全部启动 175.8–434.9 ms，合计 RSS 47.4–48.0 MB；5 项目并发 575.9 ms，合计 79.4 MB |
| 门禁 | `bash scripts/check-all.sh` | 全部通过 |
| **发版门禁（端到端）** | `bash scripts/gate-release.sh` | 首次完整跑通，退出 0，结论「可以打 v0.4.4」；打包后工作树仍干净、版本仍 0.4.4 |

两点关于这些数字的说明：

- **探针数值有跨次波动，不要当固定指标引用。** 同一台机器同一版本，3 项目冷启动中位数可以从 74.9 ms 变到 130.8 ms，并发启动总耗时从 175.8 ms 变到 434.9 ms，取决于当时负载。用途是「同一时刻的横向比较与异常发现」，不是 SLO 基准；RSS 只含 PiMac 包装层，不含模型推理。
- **`gate-release.sh` 要求工作树干净**（它要能证明「打出来的包对应某一棵树」）。工作树有未提交改动时会直接退出 2，这是设计行为，不是故障。真 pi 一段约 2 分钟且要模型凭据；缺 `pi` 时它会把结果标成 SKIP 并置 `rc=1`，不会假装通过。

---

## 1. 验收环境与结果

| 项目 | 命令 | 结果 |
|---|---|---|
| Python 核心 | `env -u BAILIAN_API_KEY .venv/bin/python -m pytest -q` | 375 passed / 4 skipped |
| macOS | `swift test --disable-sandbox` | 93 passed / 0 failed |
| Web | `npx tsc --noEmit && npx vitest run` | 140 passed（10 文件） |
| Web 构建 | `npm run build` | 成功 |
| 架构 / 基线 / 文档引用 | `check-arch --diff`、`check-baseline-growth`、`check-doc-refs` | 通过 |
| 版本 / 协议样例 | `check-version.mjs`、`gen-protocol-fixtures.mjs --check` | 通过（56 条样例） |
| 安全 | `semgrep --config semgrep/pi-guard.yml --severity ERROR --error --quiet` | 通过 |
| 提交后门禁 | `git commit` 触发的 L0 自检 | 通过 |

说明：pytest 必须 `env -u BAILIAN_API_KEY` 运行；宿主环境变量会污染 `tests/test_secrets.py`（15 failed），这是既有问题，与本次改动无关。

---

## 2. 三批需求逐项验收

| 批次 | 需求 | 状态 | 说明 |
|---|---|---|---|
| 1 | 崩溃自恢复 | **部分通过** | 服务端收尾完整；但两端「重试本轮」有跨项目串话（BUG-1），Web 发送失败无法重试（BUG-3） |
| 1 | 模型/思考选择 | 通过 | 三端均接入 `get_available_models` / `set_model` / `set_thinking_level`，有解码测试 |
| 1 | steer 追加 | **部分通过** | 服务端与 Web 可用；macOS 发送失败无用户可见反馈（BUG-2） |
| 1 | 系统通知 | **部分通过** | macOS 可用；Web 移动端因浏览器限制实际收不到（GAP-1） |
| 1 | 变更操作（打开/还原/提交） | 通过 | 三端接线完整，服务器路径校验与审计齐全；`git_commit(paths)` 有语义缺陷（BUG-5，当前 UI 未触发） |
| 2 | 检查点回退 | **部分通过** | 创建/列表/回退链路可用；服务端无未提交改动冲突保护（BUG-6） |
| 2 | 任务级 Plan 模式 | **部分通过** | 开关与前缀生效；`steer` 绕过前缀，且模型可能不遵守文本约束（GAP-2） |
| 2 | 上下文/成本治理 | 通过 | 三端解析 `usage.message` / `usage.session`，Web 有 ≥80% 预警与 `usage.test.ts` |
| 2 | 会话搜索 | 通过 | 三端接入关键词过滤；Web 并发请求有竞态（BUG-8） |
| 3 | worktree 并行工作台 | **部分通过** | macOS 可用；Web 端未实现（GAP-3）；服务端 path 参数无根校验（BUG-7） |
| 3 | 跨会话收件箱 | **部分通过** | macOS 仅显示数量；Web 未实现（GAP-3）；崩溃状态无清除入口（GAP-4） |
| 3 | 手机端补齐 | **部分通过** | 会话操作/变更/运行态控制已补；worktree、收件箱、通知未补齐（GAP-1/3） |

---

## 3. Bug 清单

### P1 —— 建议在下一个补丁修复

#### BUG-1：跨项目切换后「重试本轮」会发送上一个项目的 prompt（两端）

- **证据**
  - `macos/Sources/PiMacApp/AppModel.swift` 的 `AppModel` 私有属性 `lastPromptText`（在 `sendPrompt()` 中赋值） 定义 `lastPromptText`；`:964` 空闲分支赋值；`:903-920` `selectProject` 清理了 `sessionState/availableModels/planMode/canRetryLastTurn`，**没有清 `lastPromptText`**；`:244`、`:371` 又用 `lastPromptText != nil` 设置 `canRetryLastTurn`。
  - `web/src/state/model.ts` 的 `lastPromptText` 定义 `lastPromptText`；`:1002` 赋值；`:866-890` `selectProject` 的 `patch({...})` 同样遗漏；`:443`、`:660` 用它设置 `canRetryLastTurn`。
- **复现**：项目 A 发一轮 prompt → 切换到项目 B → 项目 B 的 pi 崩溃或本轮出错 → 出现「重试本轮」→ 点击，实际把 A 的 prompt 发给 B。
- **影响**：跨项目内容串话，可能把 A 项目的指令（含路径、密钥相关上下文）在 B 项目执行。
- **建议**：两端 `selectProject` 的清理分支都加上 `lastPromptText = nil` / `this.lastPromptText = null`；并为 `lastPromptText` 附带 `projectId`，重试时校验归属，双保险。

#### BUG-2：macOS 端 steer 发送失败后，输入被清空且没有任何反馈

- **证据**：`macos/Sources/PiMacApp/AppModel.swift` 的 `sendPrompt()`（steer 分支）——streaming 分支先 `composerText = ""`、`sessions.appendUserPrompt(text)`，随后 `bridge.steer` 失败只写 `lastError`，既不 `toast`、也不恢复输入或提供重试。对比同方法空闲分支（`:961-973`）有 `sessions.failTurn(...)` 和 `canRetryLastTurn = true`。
- **影响**：用户以为追加指令已发出，实际服务端没收到，界面表现为「消息发了没反应」。
- **建议**：失败时恢复 `composerText` 或移除刚追加的本地条目，并给出 `toast`；与 Web 端 `sendPrompt` 的 steer 失败分支（`:995-1001`）对齐。

#### BUG-3：Web 端 prompt/steer 发送失败后本地回显不撤销，且无法重试

- **证据**：`web/src/state/model.ts` 的 `sendPrompt()`——两个分支都先 `patch({ entries: [...entries, entry], sending: true })`，失败时只 `patch({ sending: false })` + toast；空闲分支失败时还保持 `canRetryLastTurn: false`（`:1008`）。
- **影响**：连接断开时用户看到一条“已发送”的用户消息，没有回应，也没有「重试本轮」入口，只能手动重新输入。
- **建议**：发送失败时移除刚追加的本地条目（按 `entry.key`），并设置 `canRetryLastTurn = true`；保留 `lastPromptText`。

### P2 —— 建议排期修复

#### BUG-4：崩溃时双通知 / 双错误提示

- **证据**：服务端 `_handle_exit` 先广播 `turn.ended{status:"error",reason:"pi-crashed"}` 再广播 `event:pi.exit`。Web 的 `turn.ended`（`:443-445`）和 `pi.exit`（`:652-664`）都调用 `toast` + `notify`；macOS 的 `.turnEnded`（`:244-248`）与 `handlePiExit`（`:364-375`）同样重复。
- **影响**：用户连续收到两条系统通知，降低可信度。
- **建议**：`pi.exit` 分支只补状态收尾，若 `reason == "pi-crashed"` 则跳过通知；或统一在 `turn.ended` 处理，`pi.exit` 只记录 `lastError`。

#### BUG-5：`git_commit(paths=...)` 会提交暂存区里的其他文件

- **证据**：`picore/picore/workspace.py` 的 `WorkspaceService.git_commit`，注释写「`paths` 非空时先只暂存这些路径再提交」，但实现是 `git add -A -- paths` 后直接 `git commit -m text`（不带 `-- paths` 或临时 index）。若暂存区已有其他文件（用户点过「暂存全部」），会被一并提交。
- **影响**：当前三端 UI 都不传 `paths`，所以暂不可达；但 API 契约与注释不符，后续加「只提交选中文件」时会直接踩坑。同时 `staged.get("count", 0) == 0` 判断用的是工作区改动数，不是暂存区改动数，检查不精确。
- **建议**：要么修正注释为「提交当前暂存区」，要么用临时 `GIT_INDEX_FILE` 只构建指定路径的树来提交；检查改用 `git diff --cached --quiet`。

#### BUG-6：检查点回退是破坏性操作，服务端无冲突保护

- **证据**：`picore/picore/workspace.py` 的 `WorkspaceService.checkpoint_restore` 直接 `git checkout <commit> -- .` 并 `git rm` 多余文件，会覆盖工作区已跟踪文件的未提交改动；只有 UI 层二次确认，HTTP API 直接调用无保护。
- **影响**：调用方绕过 UI 或 UI 确认失效时可能丢失未提交工作。
- **建议**：回退前检查 `git status --porcelain`，有未提交改动时要求显式 `force: true`，或自动先打一个「回退前」检查点再执行。

#### BUG-7：`worktree_add(path=...)` 未限制路径范围

- **证据**：`picore/picore/workspace.py` 的 `WorkspaceService.worktree_add` 只检查「不能落在主工作树内部」和「目标已存在」，用户可传任意路径（如 `/tmp/xxx` 或别的仓库目录）并在那里创建 worktree。
- **影响**：配合 `POST /api/git/worktrees` 可在非预期目录创建目录并登记为项目，属于越权写入面（虽仍需 token）。
- **建议**：默认路径固定为 `<项目父目录>/<项目名>-<分支>`；自定义路径时要求位于项目父目录之下并做 `realpath` 前缀校验。

#### BUG-8：Web 会话搜索存在并发覆盖

- **证据**：`web/src/state/model.ts` 的 `refreshSessions()` 的 `refreshSessions()` 无请求序号/取消机制；`SessionDrawer` 虽有 250ms 防抖，但慢网络下先发出的旧请求可能后返回并覆盖新关键词的结果。
- **影响**：搜索结果显示过期列表。
- **建议**：为 `refreshSessions` 加单调递增的 requestId，只接受最新响应；或复用 AbortController。

### P3 —— 体验/一致性问题

- **BUG-9**：`web/src/state/model.ts` 的 `setPlanMode()` 的 `setPlanMode` 乐观更新 `planMode`，但服务端在非只读拒绝（如非法 projectId）时只回 `error`，前端不会回滚开关。
- **BUG-10**：macOS `AppModel.setPlanMode`（`:473-481`）和 `cycleThinkingLevel`（`:450-458`）在 bridge 未连接时静默 return，无 toast；Web 端有明确提示。
- **BUG-11**：`picore/picore/rpc/supervisor.py` 的 `prompt()`（`first_line`） 检查点 label 取 prompt 首行前 80 字符，长标题在 `checkpoint_list` 的 `%(subject)` 中会被截断；UI 无完整 label 查看入口。
- **BUG-12**：`GET /api/inbox` 的 `count` 只含待确认权限和崩溃 runtime，不含 busy；UI 文案「N 项待处理」不会因正在运行的任务增加，口径需文档明确。

---

## 4. 待完善功能

### GAP-1：Web 手机端系统通知实际不生效

`web/src/state/model.ts` 的 `notify()` 用 `new Notification(...)`，而 iOS Safari / 多数移动浏览器要求 Service Worker 的 `registration.showNotification()`；代码在 catch 里静默吞掉。`App.tsx` 顶栏仍提供「开启通知」按钮，用户授权后依旧收不到。需要改用 Service Worker 通知通道，或在不支持时隐藏入口并给出说明。

### GAP-2：Plan 模式是 prompt 文本约束，不是 pi 原生模式

`picore/picore/rpc/supervisor.py` 的 `PLAN_MODE_PREFIX` 的 `PLAN_MODE_PREFIX` 只前置在 `prompt()` 里（`:360-361`），`steer()` 不带前缀；模型是否遵守完全取决于提示词遵循能力。任务级 Plan 模式若要做成强约束，需要 pi 侧原生支持或工具层白名单（Plan 期间拒绝写类工具）。

### GAP-3：第三批的 worktree 与收件箱没有 Web 端入口

- worktree：仅 macOS 有新建/移除/侧栏展示；Web 的 `lib/http.ts` 只有 `fetchGitStage/Commit/Revert/Reveal`，没有 worktree 端点封装，UI 也无入口。
- 收件箱：仅 macOS 侧栏显示数量；Web 未消费 `GET /api/inbox`。
- 这两项是「手机端补齐」的直接缺口。

### GAP-4：崩溃状态没有显式清除入口

pi 崩溃后 runtime 状态保持 `crashed`，直到下一轮 `prompt()` 触发 `ensure_started()` 才重启。`/api/inbox` 会一直显示该项，用户只能靠发消息来「清理」，没有「重启该 runtime」按钮。

### GAP-5：Plan 模式 / 模型与思考选择不持久化

三者都只存在 PiCore runtime 内存态（`set_plan_mode` 注释明确「不改 pi 配置」），PiCore 重启后回到默认。对「任务级」语义可接受，但若期望跨重启保留，需要落到项目级配置并走原子替换 + `.bak`（见 AGENTS.md 第 8 条）。

### GAP-6：测试覆盖缺口

- Web 新增的 `SessionDrawer`、`FilesScreen` 没有组件测试；新增的会话搜索/变更操作/检查点恢复只靠模型层与人工点击。
- Swift 侧新增的模型/思考/Plan/worktree/检查点 UI 没有自动化（只有 `WorkflowModelsTests` 6 例解码测试）；`AGENTS.md` 已把这一点列为已知缺口。
- 协议一致性仍只有单侧报警（schema ↔ fixtures 有硬门禁，schema ↔ 三端实现靠 Python 侧测试），新增 `set_plan_mode` 的三端逐字段一致性没有交叉断言。

---

## 5. 建议修复顺序

1. **BUG-1**（两端 `selectProject` 清 `lastPromptText`，并给重试加项目归属校验）—— 防止跨项目串话，影响面最大。
2. **BUG-2 / BUG-3**（发送失败的反馈与本地回显回滚）—— 直接影响「steer 追加」和「崩溃自恢复」的可用性。
3. **BUG-4**（崩溃双通知去重）—— 小改动，明显改善体验。
4. **BUG-5 / BUG-6 / BUG-7**（后端 git 与 worktree 边界）—— API 契约与安全面，可在下个迭代处理。
5. **GAP-1 / GAP-3**（手机端通知与 worktree/收件箱入口）—— 属于第三批未闭环范围，建议单独排期。
6. **GAP-6**（测试补齐）—— 随上述修复同步补测试，避免回归。

---

## 6. 验收结论

三批能力的**主干链路已经打通并有自动化测试支撑**：崩溃收尾、steer、模型/思考、变更操作、检查点、Plan 模式、用量与搜索、worktree 登记、收件箱汇总均能在三端找到完整调用链，门禁与 L0 自检全绿。

但「可用」不等于「可交付验收」：P1 的 3 个 bug 会导致跨项目串话和用户可见的“发了没反应”；第三批的手机端通知、worktree、收件箱仍未闭环。建议按第 5 节顺序修复 P1 后重新验收核心链路，再把 GAP-1/3 作为独立迭代完成。
