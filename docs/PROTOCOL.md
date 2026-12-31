# PiMac Bridge 协议 v1.0

本文是机器可读定义 `protocol/bridge.schema.json` 的**文字说明**，面向实现者与排查者。

- 真源：`protocol/bridge.schema.json`（`x-protocol-version = "1.0"`、`x-protocol-major = 1`）。本文与 schema 冲突时以 schema 为准，并应提 PR 修正本文。
- 服务端常量：`picore/picore/config.py` 的 `PROTOCOL_VERSION = "1.0"` 与 `SERVER_VERSION`；后者不在 `config.py` 里另写字面量，而是派生自 `picore/picore/__init__.py` 的 `__version__`（当前 `0.4.4`，打包脚本每次 patch +1 写回该文件）。
- 一致性门禁：`picore/tests/test_schema.py` 校验 schema 中每条消息都能被服务端归一化接收，`picore/tests/test_security_config.py` 校验错误码枚举与 schema 的 `errorCode` 枚举逐字一致。
- 客户端实现参照：macOS 侧 `macos/Sources/PiMacKit/Transport/BridgeClient.swift`，Web 侧 `web/src/bridge/client.ts` 与 `web/src/protocol.ts`。

---

## 1. 传输与端点

| 项目 | 取值 | 实现位置 |
|---|---|---|
| WebSocket | `GET /api/ws?token=<token>`（同源，无子路径） | `picore/picore/api/ws.py` |
| HTTP API | 前缀 `/api`，路由清单见 §1.3 | `picore/picore/api/http.py` |
| 自检页与静态资源 | `GET /`、`/manifest.webmanifest`、`/sw.js`、`/static/<path>` | `picore/picore/api/static.py` |
| 编码 | 单条 JSON 对象（非 JSON-RPC 批量数组），UTF-8 | `picore/picore/api/ws.py:_parse` |

### 1.1 鉴权

Token 提取顺序（`picore/picore/api/auth.py` `extract_token`）：

1. `Authorization: Bearer <token>`
2. `X-PiMac-Token: <token>`（大小写两种拼写都接受）
3. query string `?token=<token>`

Token 校验顺序（`picore/picore/api/auth.py` `_resolve`）：

1. 先按**设备 token** 校验（`DeviceRegistry.verify`，`picore/picore/devices.py`，常数时间比较，跳过已吊销设备）；
2. 再按**静态 token** 校验（`security.constant_time_equals`，`picore/picore/security.py`）；
3. 无 token 时：仅当 `Settings.readonly` 为真且未配置静态 token，才允许匿名只读连接（`token_source="anonymous"`），否则抛 `AUTH_MISSING_TOKEN`；
4. token 存在但不匹配任何来源 → `AUTH_BAD_TOKEN`。

`authenticate_http`（`picore/picore/api/auth.py`）与 `authenticate_ws`（`picore/picore/api/auth.py`）共用同一 `_resolve`，因此 HTTP 与 WS 的认证口径一致（该一致性由 `picore/tests/test_pairing_devices.py` 覆盖）。

### 1.2 Origin 校验

`security.check_origin`（`picore/picore/security.py`）语义：

- 无 `Origin` 头 → 通过（原生客户端不带 Origin，由 token 兜底）；
- `Origin: null` → 拒绝，抛 `ORIGIN_REJECTED`；
- 默认只允许本机同端口来源，可通过 `Settings.allowed_origins` 追加。

### 1.3 HTTP 路由清单

| 方法 | 路径 | 鉴权 | 说明 |
|---|---|---|---|
| GET | `/health` | 无 | 健康检查（`http.py`） |
| GET | `/status` | token | 服务端状态（`http.py`） |
| POST | `/pair/new` | token + 本机 | 见 §7（`http.py`） |
| POST | `/pair/claim` | 一次性 code | 见 §7（`http.py`） |
| GET | `/pair/status/{pairing_id}` | 无 | 见 §7（`http.py`） |
| POST | `/pair/approve` | token + 本机 | 见 §7（`http.py`） |
| POST | `/pair/deny` | token + 本机 | `http.py` |
| GET | `/pair/pending` | token + 本机 | `http.py` |
| GET | `/devices` | token | `http.py` |
| POST | `/devices/{device_id}/revoke` | token | `http.py` |
| GET/POST | `/projects` | token | `http.py` / `http.py` |
| GET | `/sessions`、`/sessions/{id}`、`/sessions-trash` | token | `http.py` / `236` / `262` |
| POST | `/sessions/{id}/rename`、`/export`、`/fork`、`/clone`、`/delete` | token | `http.py`（手机端补齐会话操作） |
| GET | `/fs/list`、`/fs/file`、`/fs/excluded` | token | `http.py` / `271` / `285` |
| POST | `/fs/reveal` | token | 在 Finder 中定位/打开文件（`http.py`） |
| GET | `/git/changes`、`/git/diff`、`/git/worktrees` | token | `http.py` / `294` / `303` |
| POST | `/git/worktrees`、`/git/worktrees/remove` | token | 新建工作树会同时登记为新项目 + 独立 pi 进程（`http.py`） |
| POST | `/git/stage`、`/git/commit`、`/git/revert` | token | 暂存 / 提交 / 还原单文件（`http.py`） |
| GET | `/git/branches`、`/git/log` | token | 当前分支 / HEAD、分支列表与最近提交历史（`limit` 默认 20，上限 100）（`http.py`） |
| POST | `/git/checkout` | token | 切换或新建分支（body：`projectId`、`branch`、`create`）；工作区脏（含未跟踪）返回 409 `GIT_WORKTREE_DIRTY`（`details` 含 `branch` / `count` / `paths`），非法 / 不存在 / 重复新建返回 `BAD_REQUEST`；只读模式拒绝（`http.py`） |
| GET | `/usage/summary` | token | 聚合会话 jsonl 的 assistant 用量：`days`（1–365，默认 30）内 `today` / `range` / `byDay` / `byModel` 与 `scan` 信息（`usage.py`） |
| GET | `/usage/export` | token | 同上导出的附件（`format=csv\|json`，`Content-Disposition` 文件名 `pimac-usage-<endDate>.<fmt>`）（`http.py`） |
| GET | `/tasks` | token | 后台任务列表（可选 `projectId` 过滤；按开始时间倒序，`outputTail` 截断 2000 字符）（`tasks.py`） |
| POST | `/tasks` | token | 启动后台任务（body：`projectId`、`title` 可选、`argv` 字符串数组；argv 直传不经 shell；只读拒绝；写审计 `task.start`）（`http.py`） |
| GET | `/tasks/{task_id}` | token | 单个后台任务详情（输出尾最多 64 KiB）；不存在返回 404 `NOT_FOUND`（`tasks.py`） |
| POST | `/tasks/{task_id}/cancel` | token | 取消运行中任务：向进程组发 SIGTERM，2 秒后未退 SIGKILL；写审计 `task.cancel`；只读拒绝（`http.py`） |
| GET | `/checkpoints`、POST `/checkpoints/restore`、DELETE `/checkpoints/{checkpoint_id}` | token | 轮次检查点列表 / 回退 / 删除（`http.py`） |
| GET | `/inbox` | token | 跨会话待处理汇总（待确认 / 崩溃 / 运行中）（`http.py`） |
| GET | `/permissions` | token | `http.py` |
| POST | `/permissions/{permission_id}/answer` | token | `http.py` |
| POST | `/permissions/{permission_id}/close` | token | `http.py` |
| GET | `/audit` | token | `http.py` |
| GET | `/translate/rules`、POST `/translate` | token | `http.py` / `346` |

---

## 2. hello 握手与版本协商

### 2.1 首帧必须是 hello

服务端接受连接后**先鉴权再 accept**：鉴权失败时先 `accept()`、发一帧 `error`、再以 `4401` 关闭（`picore/picore/api/ws.py`）。这样做的原因是握手早期 `_sender_loop` 尚未消费队列，若走队列发错误帧会被取消，客户端表现为"连上了但一直没响应"。

`accept` 之后，服务端在 **15 秒**内等待首帧文本（`picore/picore/api/ws.py`）。超时或非 JSON、或 `type != "hello"` → `BAD_REQUEST` 并以 `4400` 关闭（`ws.py`，经 `_reject`，`ws.py`）。

### 2.2 hello 字段

`schema.$defs.hello` 要求 `type`、`id`、`protocolVersion`、`clientKind`：

| 字段 | 类型 | 必填 | 服务端实际处理 |
|---|---|---|---|
| `type` | `"hello"` | 是 | 强制校验（`ws.py`） |
| `id` | string | 是（schema） | 原样回填到 `hello.ack.id`（`ws.py`） |
| `protocolVersion` | string | 是（schema） | **为空则跳过版本校验**；非空则只比较主版本（`ws.py`） |
| `clientKind` | `"mac" \| "phone" \| "pwa" \| "test"` | 是（schema） | 缺失时按 `"unknown"` 记录，不拒绝（`ws.py`） |
| `deviceId` | string | 否 | 仅记录 |
| `clientVersion` | string | 否 | 仅记录 |
| `capabilities` | `{string: bool}` | 否 | 仅记录，用于客户端自描述 |
| `lastSeq` | `{messageId: int}` | 否 | 断点续传入口，见 §4.3 |
| `turnId` | string | 否 | 不传时补发使用 runtime 当前 turn |

### 2.3 版本协商规则

- 协商粒度是**主版本**：`_major(client_protocol) != PROTOCOL_MAJOR`（`ws.py`，`PROTOCOL_MAJOR = "1"` 见 `ws.py`）。`1.0`、`1.3` 均视为兼容，`2.0` 不兼容。
- 不兼容 → `PROTOCOL_VERSION_UNSUPPORTED`（HTTP 映射 400），`details` 带 `{"client": ..., "server": "1.0"}`，随后 `4400` 关闭。
- 服务端**不做**向下/向上兼容转换：主版本不同直接拒绝，由客户端提示升级。

### 2.4 hello.ack

成功响应（`ws.py`）：

| 字段 | 说明 |
|---|---|
| `type` | 固定 `"hello.ack"` |
| `id` | 回显 hello 的 `id` |
| `serverVersion` | `SERVER_VERSION`，当前 `0.4.4`（派生自 `picore/__init__.py` 的 `__version__`） |
| `protocolVersion` | `PROTOCOL_VERSION`，当前 `1.0` |
| `piVersion` | 探测到的 pi 版本；未安装为 `null` |
| `mode` | `"full"` 或 `"readonly"`（由 `Settings.readonly` 决定） |
| `clientKind` | 回显或 `"unknown"` |
| `capabilities` | 服务端能力开关，见下 |
| `ts` | 服务端时间戳（秒，浮点） |

服务端能力集合 `SERVER_CAPABILITIES`（`ws.py`）固定为 `session`、`turn`、`stream`、`ui`、`fs`、`git`、`backgroundTasks` 七项，均为 `true`。客户端只在 `backgroundTasks` 为真时显示后台任务入口（B5「UI 入口仅在探测到扩展时出现」）。

客户端侧握手超时为 **10 秒**（`macos/Sources/PiMacKit/Transport/BridgeClient.swift`）。超时后客户端置 `handshakeTimedOut = true` 并唤醒挂起的 ack 等待者（`BridgeClient.swift`），避免"连接成功但永不 ack"导致重连停摆。

---

## 3. 消息族

`protocol/bridge.schema.json` 的 `x-message-families` 定义了 14 个族：

| 族 | 消息 |
|---|---|
| handshake | `hello`、`hello.ack`、`ping`、`pong` |
| stream | `stream.delta`、`stream.resend` |
| usage | `usage.message`、`usage.session` |
| turn | `turn.started`、`turn.ended` |
| session | `session.created`、`session.switched`、`session.compacted`、`session.deleted`、`session.list`、`messages.result` |
| ui | `ui.request`、`ui.response`、`ui.resolved` |
| event | `event` |
| fs | `fs.list.result`、`fs.file.result` |
| cfg | `cfg.updated` |
| sys | `sys.health`、`error` |
| pair | `pair.approve`、`pair.pending`、`pair.approved` |
| result | `result` |
| control | `get_state`、`get_available_models`、`set_model`、`cycle_model`、`set_thinking_level`、`cycle_thinking_level`、`set_plan_mode`、`set_session_name`、`export_html`、`get_session_stats` |
| message | `message.user` |

### 3.1 客户端 → 服务端请求与响应映射

`_dispatch`（`picore/picore/api/ws.py`）实现如下：

| 请求 `type` | 必带 `projectId` | 只读模式拦截 | 响应 |
|---|---|---|---|
| `ping` | 否 | 否 | `pong`（`ws.py`） |
| `sys.health` | 否 | 否 | `sys.health`（`ws.py`） |
| `prompt` | 是 | 是 | `result`，`action="prompt"`，含 `turnId`（`ws.py`） |
| `steer` | 是 | 是 | `result`，`action="steer"`，含 `requestId`（`ws.py`） |
| `abort` | 是 | 是 | `result`，`action="abort"`（`ws.py`） |
| `get_messages` | 是 | 否 | `messages.result`（`ws.py`） |
| `new_session` | 是 | 是 | `result`，含 `sessionId`（`ws.py`） |
| `switch_session` | 是 | 是 | `result`，含 `sessionId`（`ws.py`） |
| `compact` | 是 | 是 | `result`，`action="compact"`（`ws.py`） |
| `stream.resend` | 是 | 否 | `stream.resend`（`ws.py`） |
| `ui.response` | 是 | 否 | `result`，`action="ui.response"`（`ws.py`） |
| `get_state` | 是 | 否 | `session.state`（`ws.py`） |
| `get_available_models` | 是 | 否 | `result`，`action="get_available_models"`（`ws.py`） |
| `set_model` | 是 | 是 | `session.state`（`ws.py`） |
| `cycle_model` | 是 | 是 | `session.state`（`ws.py`） |
| `set_thinking_level` | 是 | 是 | `session.state`（`ws.py`） |
| `cycle_thinking_level` | 是 | 是 | `session.state`（`ws.py`） |
| `set_plan_mode` | 是 | 是 | `result`，`action="set_plan_mode"`，含 `planMode`（`ws.py`） |
| `set_session_name` | 是 | 是 | `session.renamed`（`ws.py`） |
| `export_html` | 是 | 是 | `session.exported`（`ws.py`） |
| `get_session_stats` | 是 | 否 | `result`，`action="get_session_stats"`（`ws.py`） |

规则：

- 除 `ping` / `sys.health` 外，缺 `projectId` → `BAD_REQUEST`（`ws.py`）。
- 只读模式下 `prompt` / `steer` / `abort` / `new_session` / `switch_session` / `compact` 六类一律抛 `READ_ONLY_MODE`（`ws.py`）。这是**服务端拒绝**，不是前端灰化按钮。
- 未知 `type` → `BAD_REQUEST`，`details.type` 给出原值（`ws.py`）。
- 所有响应帧统一带 `replyTo`（= 请求 `id`）、`id`、`ts`，若请求带 `projectId` 则回填（`ws.py`）。

### 3.1.1 用户消息广播（`message.user`）

`prompt` / `steer` 落进 pi 之前，PiCore 先向**该项目所有连接**广播一条 `message.user`，再发 `turn.started`
（`supervisor.py` 的 `prompt` / `steer`）。pi 自己不会把 prompt 文本回推，所以这条广播是"谁在说话"的唯一来源：

- 字段：`type`、`id`、`projectId`、`turnId`、`messageId`、`sessionId`、`text`（≤20000 字）、`imageCount`、`origin`、`originLabel`、`at`；`steer` 为 `true` 时表示这是打断当前轮次追加的补充指令（此时 `messageId` 取请求 `id`）。
- `origin` 取值：`mac` / `pwa` / `cli` / `api` / `unknown`（`supervisor.py` `MESSAGE_ORIGINS`）。
- `originLabel` 是给界面看的展示名，默认「本机」「手机」「终端」「接口」「未知来源」；配对设备可用设备名覆盖（`normalize_origin`）。仅配对设备（device token）才采用设备名——静态 token 的身份占位名是 `local`，取来展示会变成「来自 local」。
- 判定顺序（`ws.py` `_origin_of`）：`hello.clientKind` → 已配对设备（判 `pwa`）→ 静态 token / 本机直连（判 `mac`）→ 其余判 `api`。
- 客户端约定：**本机回显与服务端广播会重复**，收到 `origin="mac"` 且与自己刚发出的文本相同时，应以 `messageId` 接管本地回显而不是再追加一条（Mac 侧 `SessionStore.adoptExternalUserMessage`、web 侧 `applyIncomingUserMessage`）。

### 3.2 兼容别名

`TYPE_ALIASES`（`ws.py`）接受驼峰写法：`getMessages → get_messages`、`newSession → new_session`、`switchSession → switch_session`。仅为兼容早期客户端，新代码应使用下划线形式。

### 3.3 错误帧

`{"type": "error", "id": <新生成>, "error": {"code", "message", "details"?, "retryable"?}, "ts", "replyTo"?}`（`ws.py`）。`error.code` 取值见 §6。

`replyTo` 为**可选**字段：命令处理失败时会带上触发它的请求 `id`，客户端据此把错误归属到具体请求。没有它，客户端只能按"最近一次乐观更新"猜，会把无关请求的错误误算到当前操作上（典型症状：Plan 开关被别的请求的 error 打回）。握手期鉴权失败的 error 帧没有对应请求，因此不带 `replyTo`。

---

## 4. seq 语义与补发规则

### 4.1 seq 的作用域与生成

- 作用域是三元组 `(projectId, turnId, messageId)`，每条 assistant 消息独立计数（`picore/picore/stream.py` `StreamAggregator._state`）。
- 从 **1** 开始，每次真正发出 `stream.delta` 时自增 1（`stream.py` `_emit`），不跳号、不复用。
- 合批阈值：每 **24ms** 或累积 **≥20 字符**冲刷一帧（`picore/picore/config.py`、`config.py`）；`agent_settled` 与流结束时强制 `flush`，保证尾巴不丢。
- `stream.delta` 字段：`type`、`id`、`projectId`、`turnId`、`messageId`、`seq`、`text`、`kind`（`text` / `thinking` / `tool`）。
- 每消息保留最近 **8192** 条片段（`config.py` `stream_ring_size`，`_state` 以该值构造 `deque(maxlen=...)`），超出后淘汰最旧片段。

### 4.1.1 用量帧（`usage.message` / `usage.session`）

pi 的 assistant 消息自带 `usage`（`input` / `output` / `cacheRead` / `cacheWrite` / `totalTokens` / `cost`），
这正是它 TUI footer 上 `↑12k ↓3k R8k $0.012 6.7%/131k` 的数据来源。PiCore 不改口径，只做广播：

- `message_end`（role=assistant）→ `usage.message`：`messageId`、`model`、`provider`、`stopReason`、`usage`、`contextWindow`；
- `agent_end` → `usage.session`：`usage`（含 `requests`）、`contextTokens`、`contextPercent`、`contextWindow`、`model`。

`contextTokens` 取**最近一条 assistant 请求**的 `input + cacheRead + cacheWrite`，表示"当前上下文占用"而非历史累加；
`contextPercent = contextTokens / contextWindow`，窗口未知时为 `0`。两帧都是快照通知，客户端**不得**自行累加：
重连、压缩、续接之后服务端会重算并覆盖。

### 3.1.2 Plan 模式、检查点与崩溃收尾

- **任务级 Plan 模式**：`set_plan_mode{projectId, enabled}` 改 runtime 开关（`supervisor.py` `set_plan_mode`）并**落盘**到
  `state.json` 的 `settings.planMode`（`{projectId: bool}`，按项目区分；重启 PiCore 后新建 runtime 时用它初始化），
  `session.state` 回带 `planMode`。开启后，`prompt` 真正发给 pi 的文本前置一段只读约束前缀（`PLAN_MODE_PREFIX`），
  `steer` 追加的是短前缀 `PLAN_MODE_STEER_PREFIX`（同样声明「只更新计划、不要改文件」，但不带「用户需求如下」），
  避免 turn 中途追加的指令绕过计划模式。两条路径下广播给客户端的 `message.user.text` 都仍是用户原始输入，不会把前缀展示出来。
  模型与思考等级由 PiCore 落盘到 `settings.sessionPrefs`（`{projectId: {provider, modelId, thinkingLevel}}`），
  runtime 启动握手后重放给 pi，失败只记审计；本次会话内仍以 pi 的 `get_state` 回读值为准。
  前缀只是文本约束，pi 侧没有原生只读模式，因此 PiCore 在每轮结束时补一道**事后校验**：
  记住开轮前的工作树改动路径做基线，`turn.ended` 之后（锁外跑 `git status`）与新状态做差集，
  有新增就广播 `event{event:"plan.violation", turnId, payload:{count, paths}}` 并记一条
  `action="plan.violation"` 的审计（`result="error"`）。`paths` 最多 10 条，客户端据此提示
  「计划模式本轮改了哪些文件」，并重拉改动列表；基线里已有的脏文件不算本轮违规。
- **轮次检查点**：每轮 `prompt` 开始前，PiCore 用临时 `GIT_INDEX_FILE` 在 `refs/pimac/checkpoints/<turnId>` 下打一个快照
  （不改工作区、不动 HEAD），成功后广播 `event{event:"checkpoint.created", turnId, payload:{checkpointId, commit, label, ...}}`。
  `GET /api/checkpoints` 列出快照；`POST /api/checkpoints/restore` 用 `git checkout <commit> -- .` 加删除快照中不存在的已跟踪文件完成回退。
  `DELETE /api/checkpoints/{checkpoint_id}?projectId=...` 只删 `refs/pimac/checkpoints/<id>` 这个 ref（不动对象、不碰工作区与 HEAD），
  返回 `{projectId, checkpointId, deleted: true}`（只删自身 ref，不带 `removed` 数量）；ref 不存在时 `404 NOT_FOUND`，只读模式 `409 READ_ONLY_MODE`。
  保留策略：工作树干净（`git status --porcelain` 为空）时**不打点**（tree 与上一轮相同的 commit 纯冗余）；
  打点后按 `CHECKPOINT_KEEP_RECENT`（最近 20 个）与 `CHECKPOINT_KEEP_DAYS`（最近 7 天每天留最新一个）自动 prune，
  避免每轮一个 ref 让对象永不被 `git gc` 回收。prune 失败只记日志，不影响当轮对话。
  回退是破坏性操作：`body.force=false`（默认）且工作区不干净时返回 `409 GIT_WORKTREE_DIRTY`，
  `details` 带 `checkpointId` / `count` / `paths`，客户端需二次确认后再带 `force=true` 重发。
  回退成功返回 `{projectId, checkpointId, commit, removed, untracked, untrackedCount, changes}`：
  未跟踪文件（`??`）不进检查点、回退也不删，客户端必须按 `untrackedCount` 提示「另有 N 个未跟踪文件仍在工作区」，
  否则用户会以为工作树已完全回到快照那一刻。`checkpoint.restored` 广播只带 `untrackedCount`（路径不外发）。
- **崩溃收尾与显式重启**：pi 子进程在一轮中途退出时，`supervisor._handle_exit` 会清空 `turn` / 待确认工具、`rpc.fail_all`、关闭权限卡，
  并在持锁 flush 流之后广播 `turn.ended{status:"error", reason:"pi-crashed", error:{code:"PI_CRASHED"}}`，随后再发 `event{event:"pi.exit"}`。
  客户端据此结束流式态并允许「重试本轮」（重发最近一次 `prompt`）。
  崩溃的 runtime 不必靠发消息唤醒：`POST /api/runtimes/restart{projectId}` 会 stop 后重新 `ensure_started`，
  返回该 runtime 的最新状态（与收件箱里的 runtime 结构同构）；项目不存在 `404 PROJECT_NOT_FOUND`，
  正在 `busy` / `starting` 时 `409 AGENT_BUSY`，只读模式 `409 READ_ONLY_MODE`。
- **跨会话收件箱**：`GET /api/inbox` 汇总待确认权限、崩溃 runtime 与运行中 runtime。
  `count = counts.permissions + counts.crashed`（`counts.busy` 只作状态展示，不参与「待处理」计数），
  客户端文案应以 `count` 为准，需要分项时读 `counts`。

### 4.2 客户端三条义务

`stream.resend` 的 docstring（`stream.py` `resend`）把语义写成三条契约，客户端与 PiCore 共同遵守：

1. `lastSeq` 是客户端**连续到手**的最大 seq（不是收到的最大值）。`lastSeq < n` 意味着 `lastSeq+1..n` 全部缺失。
2. 客户端对**同 seq 覆盖写**、不追加；因此补发与已到片段重叠也不会产生重复文本。
3. 服务端 `truncated=true` 表示 ring 已淘汰缺口之前的片段，开头无法补齐，客户端必须提示"开头缺失"，不得当作完整正文。

对应实现：

- Web：`web/src/lib/ledger.ts`（`accept` 同 seq 覆盖写，`rebuild` 按 seq 升序合并同 kind 连续片段）；
- macOS：`macos/Sources/PiMacKit` 的 `SessionStore` 维护 `messageId → 最大 seq` 与片段台账；
- 传输层不拼文本：`web/src/bridge/client.ts` 收到 `stream.resend` 原样交给状态层，避免"传输层与状态层各拼一次"导致重复。

### 4.3 两条补发路径

**路径 A：hello.lastSeq 被动补发（重连即补）**

触发条件（`picore/picore/api/ws.py`）：

1. hello 带 `projectId`；
2. `lastSeq` 是非空 `dict`；
3. 该 `projectId` 已有 runtime（`supervisor.find`）；
4. 能解析出 `turnId`：优先 hello 的 `turnId`，否则取 runtime 当前 turn。

满足则服务端在 `hello.ack` **之后**把 `stream.resend` 帧逐条推入发送队列（`ws.py` → `stream.resend_for_last_seqs`），一帧一消息。

**路径 B：客户端主动请求**

请求 `{"type": "stream.resend", "projectId", "turnId"?, "messageId", "lastSeq"? | "fromSeq"?}`：

- `turnId` 缺失时取 runtime 当前 turn；`turnId` 与 `messageId` 任一为空 → `BAD_REQUEST`（`ws.py`）；
- `fromSeq = int(lastSeq or fromSeq or 0)`（`ws.py`），即两个字段名等价，优先 `lastSeq`；
- 响应 `stream.resend`：`fromSeq` 回显客户端给的值，`deltas` 为 `seq >= fromSeq+1` 的片段，按 seq 升序，最多 1000 条（`stream.py` `resend` 的 `limit`）；
- `truncated` 判定：`ring[0].seq > fromSeq+1`（`stream.py`）。

### 4.4 客户端断线判定

macOS 侧静默看门狗在服务端无响应约 **43 秒**时触发重连（`BridgeClient` 心跳+静默阈值）；Web 侧在 `web/src/bridge/client.ts` 内以心跳+重连退避实现，重连时携带 `lastSeq`（`client.ts` 的 `lastSeq()` 回调）并在 UI 提示"已重连，正在按 lastSeq 补发缺口"。

---

## 5. 四类 ui 对话框

### 5.1 归一化来源

pi 侧发来的是 `extension_ui_request`，PiCore 统一归一化为 `ui.request`（`picore/picore/rpc/events.py` `normalize_ui_request`）：

- `kind` 可能来自 `method`、`kind`、`uiType` 任意字段（小写化）；
- `kind` 为空或等于 `permission` 时（老版本把权限确认与选择统一叫 permission），按"有无 `options`"推断：有 → `select`，无 → `confirm`（`events.py`）；
- `kind` 仍不在 `UI_KINDS = {select, confirm, input, editor}`（`events.py`）内，或 `select` 拿不到任何合法 option → `normalize_ui_request` 返回 `None`（`events.py`、`events.py`），服务端不发 `ui.request`，改发 `event` 且 `event="ui.unsupported"`，同时写审计（`picore/picore/rpc/supervisor.py` `_open_permission`）。

### 5.2 四种 payload

| kind | payload 关键字段（schema） | 客户端呈现要求 |
|---|---|---|
| `select` | `options[]`（`value` / `label`? / `description`?）、`defaultIndex`? | 选项**逐字呈现**，不得改写命令文本；默认选中必须是最保守项 |
| `confirm` | `default`（bool） | 默认值取最保守（拒绝/否） |
| `input` | `placeholder`?、`secret`? | `secret=true` 时输入内容不回显 |
| `editor` | `initialText`?、`language`? | 多行编辑，等宽字体 |

`ui.request` 公共字段：`permissionId`、`projectId`、`turnId`?、`messageId`?、`createdAt`、`deadlineAt`、`payload`，可选 `explain`（命令翻译结果，`select` 对话框本身不含命令内容时用它给人话，见 §5.5）。

### 5.3 生命周期

```
pending ──answer──▶ answered
   │                   │
   ├──close/close_turn─┴─▶ closed
   └──超时───────────────▶ expired
```

- 默认超时 `ui_request_timeout = 120.0` 秒（`picore/picore/config.py`），到点由 housekeeping 置 `expired` 并广播 `ui.resolved`。
- `answer`（`picore/picore/permissions.py`）：状态非 `pending` 时抛 `UI_REQUEST_CLOSED`（`permissions.py`），因此**重复作答必然失败**——客户端必须先去重。
- `close_turn`（`permissions.py`）：turn 结束时关闭该 turn 下全部 pending 卡。
- `to_dict()` 恒为 `type="ui.request"`，`to_resolved()` 恒为 `type="ui.resolved"`，因此同一对象在开卡与销卡时类型不同，客户端不能按 `id` 混用。

### 5.4 幂等要求（同一 permissionId 重复投递）

服务端双保险：

1. `_open_permission` 先查 `permissions.find(permission_id)`，命中即 `return`，不建卡、不广播（`supervisor.py`，注释："同一 permissionId 已在册：只投递一次，重复事件不再建卡、不再广播。"）；
2. `PermissionCenter.open` 本身也幂等：命中已有记录直接返回既有对象，且**不触发** `on_open` 回调（`permissions.py`）。

客户端同样必须去重：macOS `PermissionCenter` 按 `permissionId` 全局去重；Web `AppModel` 收到 `ui.request` 先判断是否已跟踪，仅首次入列才触发自动作答。

### 5.5 作答

客户端发 `ui.response`：

```json
{"type": "ui.response", "id": "...", "projectId": "...", "permissionId": "perm_...", "answer": {"value": "...", "index": 0, "text": "...", "cancelled": false}}
```

服务端兼容两种形态：带 `answer` 对象，或平铺 `value` / `index` / `text` / `cancelled`（`ws.py`）。服务端 `permissions.answer()` 校验决策合法性（`validate_decision`，逐字比对选项 value），随后 `runtime.deliver_permission` 把 `extension_ui_response` 写回 pi 子进程，并广播 `ui.resolved`。

---

## 6. 错误码

枚举定义唯一处：`picore/picore/errors.py`（`ErrorCode`）。HTTP 映射见 `errors.py`（`HTTP_STATUS`）。

| 错误码 | HTTP | 语义 / 触发点 |
|---|---|---|
| `PI_NOT_FOUND` | 503 | `PI_BIN` 不可执行 |
| `PI_VERSION_UNSUPPORTED` | 503 | `pi --version` 首行解析出的版本超出支持面（要求 `>= 0.74` 且主版本 `<= 1`），在 spawn 之前由 `pi_version.ensure_supported` 抛出，`details` 带 `version` / `requirement`，并记一条 `action="pi.version.reject"` 审计；版本串解析不出时放行（交给 `PI_NOT_FOUND` / `PI_SPAWN_FAILED`） |
| `PI_SPAWN_FAILED` | 503 | 20s 内未就绪（`picore/picore/rpc/process.py`） |
| `PI_CRASHED` | 502 | 子进程异常退出 |
| `RPC_PARSE_ERROR` | 502 | pi 输出非 JSON 行；或 WS 收到非 JSON 对象 |
| `RPC_TIMEOUT` | 504 | 等 pi 响应超时（`rpc_timeout`，默认 30s） |
| `RPC_BACKPRESSURE` | 429 | stdin 队列满（`stdin_queue_size`，默认 256） |
| `SESSION_FILE_LOCKED` | 409 | `.jsonl` 被占用 |
| `SESSION_NOT_FOUND` | 404 | 会话不存在或已进 `_trash` |
| `AUTH_MISSING_TOKEN` | 401 | 非只读模式且无 token |
| `AUTH_BAD_TOKEN` | 401 | token 不匹配任何来源 |
| `ORIGIN_REJECTED` | 403 | Origin 校验失败（含 `Origin: null`） |
| `PAIR_EXPIRED` | 410 | 配对码过期 / 已消费 / 超过批准窗口 |
| `PAIR_NOT_LOCAL` | 403 | 配对接口非本机（`details.reason="proxy-headers"` 表示因代理头被拒） |
| `PAIR_BAD_CODE` | 403 | 一次性码无效 |
| `PAIR_VERIFY_MISMATCH` | 403 | 4 位校验码错误（超 5 次作废） |
| `PATH_ESCAPE` | 403 | 路径越出项目根（`security.ensure_within`） |
| `FILE_TOO_LARGE` | 413 | 超过 `max_file_bytes`（默认 2MB） |
| `GIT_NOT_REPO` | 409 | 非 git 仓库 |
| `GIT_WORKTREE_DIRTY` | 409 | worktree 有未提交改动 |
| `EXTENSION_UNSUPPORTED` | 501 | 扩展能力不可用 |
| `AGENT_BUSY` | 409 | 上一轮未结束 |
| `READ_ONLY_MODE` | 403 | 只读模式拒绝执行类请求 |
| `UI_REQUEST_EXPIRED` | 410 | 权限卡已超时 |
| `UI_REQUEST_INVALID` | 400 | 决策不合法（选项 value 不匹配） |
| `UI_REQUEST_NOT_FOUND` | 404 | permissionId 不存在 |
| `UI_REQUEST_CLOSED` | 409 | 已作答/已关闭后重复作答 |
| `UI_REQUEST_UNSUPPORTED` | 400 | kind 无法归一化 |
| `PROJECT_NOT_FOUND` | 404 | `projectId` 未登记 |
| `WS_UNAUTHORIZED` | 401 | WS 层鉴权失败（兼容保留） |
| `PROTOCOL_VERSION_UNSUPPORTED` | 400 | 主版本不一致 |
| `BAD_REQUEST` | 400 | 参数缺失 / 未知消息类型 |
| `NOT_FOUND` | 404 | 兜底 404 |
| `INTERNAL_ERROR` | 500 | 未捕获异常 |

约定：`error.details` 是排障用附加信息，客户端只依据 `error.code` 做分支，**不得**解析 `message` 文本。

---

## 7. 配对链路：pair/new | claim | approve

### 7.1 三端点职责边界

| 端点 | 谁调用 | 服务端守卫 | 请求体 | 响应 | 实现 |
|---|---|---|---|---|---|
| `POST /pair/new` | Mac App | **token + 本机** | `{deviceName?}` | `{pairingId, code, expiresAt, createdAt, qrPayload}` | `http.py` |
| `POST /pair/claim` | 手机 / PWA | 仅凭一次性 `code`（**无 token、无本机校验**） | `{code, deviceName?, deviceKind?}` | `{pairingId, verifyCode, deadlineAt}` | `http.py` |
| `GET /pair/status/{pairing_id}` | 手机 / PWA | 无 | — | 见 §7.3 | `http.py` |
| `POST /pair/approve` | Mac App | **token + 本机** | `{pairingId, verifyCode?}` | `{pairingId, state, deviceId}` | `http.py` |

职责边界要点：

- **发起与批准只能在本机做**：`/pair/new`、`/pair/approve`、`/pair/deny`、`/pair/pending` 走 `authenticate_http` + `require_local`（`http.py`、`http.py`），即"谁能在 Mac 面前操作，谁才能批准设备"。这解决了评审 B1 的"配对流程与配对接口只对本机开放冲突"。
- **手机侧只做领取**：`/pair/claim` 不需要 token（手机此时还没有 token），凭 128bit `code` 换取 `pairingId + 4 位 verifyCode`，并把 `pair.pending` 广播给本机已连接的 Mac App（`http.py`）。
- **一次一码**：`claim` 首用即失效（`picore/picore/pairing.py`），重复 claim 抛 `PAIR_BAD_CODE`。
- **批准窗口 5 秒**：`pair_approve_window = 5.0`（`config.py`），`verifyCode` 错误最多 5 次，超限作废；码本身 TTL `pairing_ttl = 300.0` 秒（`config.py`）。

### 7.2 状态机

`Pairing.state ∈ {created, claimed, approved, denied, expired, consumed}`（`picore/picore/pairing.py`）。`to_public()` 不含 `code` 与 `token`，避免明文泄露到列表接口。

### 7.3 token 一次性交付

`GET /pair/status/{id}`（`pairing.py`）：

- `state="claimed"` → 返回 `verifyCode` 与 `expiresAt`，供手机显示 4 位校验码；
- `state="approved"` 且未交付过 → 返回 `token`、`deviceId`，**同时**把 `token_delivered` 置真、`token` 置空、`state` 改为 `consumed`。因此第二次查询拿不到 token，明文 token 只在第一次响应里出现一次，且不落 `state.json`（`Settings.SENSITIVE_STATE_KEYS` 见 `picore/picore/config.py`）。
- device token 形态：`secrets.token_urlsafe(32)` ⇒ 43 字符（`picore/picore/devices.py`），落盘只存 `sha256` 摘要（`devices.py` `register`）。

### 7.4 代理头判定（B1 核心）

`picore/picore/security.py`：

```python
PROXY_HEADERS = ("x-forwarded-for", "forwarded", "x-real-ip", "tailscale-user-login")   # security.py 的 PROXY_HEADERS

def request_is_local(host, headers, local_hosts) -> bool:                                 # security.py 的 request_is_local
    if has_proxy_headers(headers):
        return False          # 只要出现任一代理头，一律按"非本机"
    return is_local_host(host, local_hosts)
```

- `is_local_host` 接受 `127.0.0.0/8`、`::1`、`::ffff:127.0.0.1`，并剥离 IPv6 方括号。
- `require_local`（`auth.py`）在拒绝对带代理头的请求时，`details.reason = "proxy-headers"`；否则 `reason = "not-local"`，两者都映射 `PAIR_NOT_LOCAL`(403)。
- `uvicorn` 以 `proxy_headers=False` 启动（`picore/picore/__main__.py`），避免 uvicorn 自行改写客户端地址造成"看起来是本机"。
- **`tailscale serve` 场景**：由于 `Tailscale-User-Login` 属于 `PROXY_HEADERS`，经 tailscale 反代访问时 `/pair/*` 必然被判非本机，配对不可用。这是设计选择（宁可拒绝，不可误判），手机侧配对应走 §7.1 的 `claim`（不经 Mac 的 HTTP 端口），或在 Mac 本机完成批准。

### 7.5 与评审建议的偏差（如实记录）

评审 B1 建议"`claim` 仅 tailnet 内 + 一次性 code"。当前实现中 `/pair/claim` 与 `/pair/status/{id}` **未**做来源限制，仅有一次性 128bit code + 5 秒批准窗口 + 4 位校验码 5 次上限作为防护，批准动作仍锁死在本机。补偿措施与风险说明见 `docs/REVIEW_FIXES.md` B1 条目。

---

## 8. 客户端实现对照

| 能力 | macOS | Web (PWA) |
|---|---|---|
| 握手与重连 | `macos/Sources/PiMacKit/Transport/BridgeClient.swift` | `web/src/bridge/client.ts` |
| 协议类型 | `macos/Sources/PiMacKit/Model/BridgeModels.swift`、`BridgeMessages.swift` | `web/src/protocol.ts` |
| seq 台账与重建 | `SessionStore`（`macos/Sources/PiMacKit/Domain`） | `web/src/lib/ledger.ts` |
| 权限卡去重 | `macos/Sources/PiMacKit/Domain/PermissionCenter.swift` | `web/src/state/`（`AppModel`） |
| token 与地址 | `macos/Sources/PiMacKit/Transport/BridgeConfiguration.swift` | `web/src/lib/http.ts` |

macOS token 解析优先级：`PIMAC_TOKEN` > `PIMAC_TOKEN_FILE` > `<baseDir>/token`（`BridgeConfiguration.swift`）；Web 端 token 由用户在页面粘贴，存 `sessionStorage`，不落 localStorage。

---

## 9. 变更流程

1. 任何字段变更**先改** `protocol/bridge.schema.json`，协议字段只允许在 schema 中定义一次（`AGENTS.md` 铁律）。
2. 跑 `cd picore && .venv/bin/python -m pytest -q`（含 `test_schema.py` 的 schema↔实现一致性校验）。
3. 破坏性变更提升 `x-protocol-major` 与 `PROTOCOL_MAJOR`（`picore/picore/api/ws.py`），并同步 `PROTOCOL_VERSION`（`picore/picore/config.py`）。
4. 同步本文档与两端类型定义；两端均编译通过后提交。
*（内容由AI生成，仅供参考）*
