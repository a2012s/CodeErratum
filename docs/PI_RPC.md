# pi RPC / CLI 能力核对表

本表回答一件事：**PiMac 依赖的每一项 pi 能力，到底验证过没有、没验证的话降级成什么**。

评审 B4 指出"至少 7 处 FR 依赖未验证 pi RPC 能力"。本文逐条对齐，不写"应该能用"。

---

## 0. 验证前提（必须先看清这一节）

| 项目 | 事实 |
|---|---|
| 真实 `pi` 二进制 | **已四次联调**：0.3.1 用 pi 0.74 跑通 `pi --mode rpc`，据此修正了就绪握手、`prompt`/`steer` 字段名、turn 收尾（`turn_end` → `agent_end`）与增量外形（`assistantMessageEvent.delta`）四处，见 `CHANGELOG.md` 的 0.3.1 条目。2026-12-21 升级到 pi 1.10.0 后重跑真机回归与 PiCore 完整链路：就绪握手（冷启动 0.2–0.35s）、`prompt` 流式增量、turn 收尾（`turn.ended{reason:"settled"}`）、`usage.message` / `usage.session` 均正常。2027-01-01 GitHub Actions `real-pi` workflow 在 pi 1.12.0 上用自定义百炼 provider（`PI_MODELS_JSON`）再次全量跑通，结果 3 passed / 1 skipped。2027-01-02 新增真实 pi 控制面用例（`test_real_pi_control_plane_commands`，覆盖 `get_state` / `get_available_models` / `get_messages` / `get_session_stats` / 思考等级 / 会话命名 / `set_model` / `get_fork_messages` / `new_session` / `switch_session`），在本机 pi 1.10.0 实测通过，并发现并修复两处契约缺口：`switch_session` 只认 `sessionPath`（会话 `.jsonl` 绝对路径），`new_session` 响应不含 `sessionId`（需 `get_state` 回读）。同日另一组在隔离 HOME 的持久化会话上实测 `abort`（空闲响应）/ `cycle_model` / `cycle_thinking_level` / `export_html` / `fork` / `clone` 成功路径与 `compact` 拒绝路径，并扩展 PiCore 集成用例覆盖 `export_html` / `clone_session` / `fork_session`；GitHub 免费契约层在 pi 1.12.0 上发现 `cycle_model` 响应 `data` 同样是 `null`，用例改为以随后 `get_state` 为准；PiCore 的 `cycle_model` / `cycle_thinking_level` 审计 detail 也改为响应为空时回退 `get_state` 状态（`test_cycle_audit.py` 锁住）。本机 `pi` 现为 1.10.0（`/opt/homebrew/bin/pi`）；重跑真机回归见 `picore/tests/test_real_pi.py`（`PIMAC_REAL_PI_BIN` 存在时才跑，默认 skip）与 §6 |
| 因此 | §1 / §2 用两档标注证据强度：**✅** = 真实 pi 实测结论（0.74 / 1.10.0 / 1.12.0）；**⚠️** = 只有 `picore/fake_pi/fake_pi.py`（RPC 模拟器）一条证据链，真机未逐条核过。别把 ⚠️ 读成"已验证" |
| 探测机制 | `Engine.pi_version()`（`picore/picore/app.py`）执行 `pi --version`，5s 超时，取首行；失败返回 `None`，`/health` 的 `piAvailable` 为 `false` |
| 启动命令 | 固定 `pi --mode rpc`（`picore/picore/config.py`），`PI_BIN` 可覆盖；指向 `.py` 脚本时用当前解释器执行（`config.py`） |
| 就绪判定 | 首条合法 JSON 行或 `agent_ready`；20s 未就绪 → `PI_SPAWN_FAILED`（`picore/picore/rpc/process.py` 模块注释、`process.py` `wait_ready`） |

结论先说：**主链路（就绪握手、`prompt` / `steer` 字段名、流式增量外形、turn 收尾）与常用控制面命令（状态/模型清单/统计/思考等级/命名/新建与切换会话）已按真实 pi 实测修正**（0.74 首测、1.10.0 复测、1.12.0 CI 再验主链路），不再是纯 PRD 假设；但命令与事件表里仍有 ⚠️ 项只有 `fake_pi` 一条证据链。换 pi 版本或首次接入其他机器时，按 §6 逐项核对，任何一项对不上都会体现在命令/事件映射层。

---

## 1. 命令核对表（PiCore → pi）

七条命令 + 一条权限回传，全部在 `picore/picore/rpc/commands.py` 构造：

| 命令 | 构造（`commands.py`） | 调用点（`supervisor.py`） | 期望 pi 回应 | 等待方式 | 状态 |
|---|---|---|---|---|---|
| `get_state` | `build_get_state`（握手处内联同形帧，`rpc/process.py`） | `ProjectRuntime.get_state`、spawn 后握手 | 同步 `result`，证明进程活着 | `request`（握手帧由 `PiProcess` 内部消费） | ✅ pi 0.74 实测（0.3.1 修的就是这条：pi 启动后不主动吐帧） |
| `prompt` | `build_prompt` | `ProjectRuntime.prompt` | 无同步响应，靠事件流（`agent_start` … `turn_end` → `agent_end`） | `rpc.fire` | ✅ pi 0.74 实测（字段名是 `message`，不是 `text`） |
| `steer` | `build_steer` | `ProjectRuntime.steer` | 同上，追加到进行中的 turn | `fire` | ✅ pi 0.74 实测（同上字段名） |
| `abort` | `build_abort` | `ProjectRuntime.abort` | 以 `turn_end` → `agent_end` 收尾 | `fire` | ✅ pi 1.10.0 实测（空闲会话返回 `success:true`；运行中轮次中止仍未压测） |
| `get_messages` | `build_get_messages` | `ProjectRuntime.get_messages` | 同步响应 `data.messages` 数组 | `request`（30s 超时） | ✅ pi 1.10.0 实测 |
| `new_session` | `build_new_session` | `ProjectRuntime.new_session` | 同步响应（真实 pi `data` 只有 `cancelled`，`sessionId` 需 `get_state` 回读；PiCore 已兜底回读并返回/广播） | `request` | ✅ pi 1.10.0 实测 |
| `switch_session` | `build_switch_session` | `ProjectRuntime.switch_session` | 同步响应；请求参数是 `sessionPath`（会话 `.jsonl` 绝对路径），PiCore 按 `sessionId` 经 `SessionStore` 解析，文件不存在报 `SESSION_NOT_FOUND` | `request` | ✅ pi 1.10.0 实测（传 `sessionId` 会报 `startsWith` 异常） |
| `compact` | `build_compact` | `ProjectRuntime.compact` | 同步响应；空/过小会话返回 `success:false` + 错误字符串 | `request` | ⚠️ 拒绝路径已实测（`Nothing to compact`）；成功压缩需长上下文模型轮次，未测 |
| `get_available_models` | `build_get_available_models` | `ProjectRuntime.available_models` | 同步响应 `data.models` 数组 | `request` | ✅ pi 1.10.0 实测 |
| `set_model` | `build_set_model` | `ProjectRuntime.set_model` | 同步响应 + `session.state` 广播 | `request` | ✅ pi 1.10.0 实测（同当前模型设置） |
| `cycle_model` | `build_cycle_model` | `ProjectRuntime.cycle_model` | 同步响应（1.10.0 `data.model`；1.12.0 `data:null`）+ `session.state` 广播 | `request` | ✅ pi 1.10.0 / 1.12.0 实测（状态以 `get_state` 为准） |
| `set_thinking_level` | `build_set_thinking_level` | `ProjectRuntime.set_thinking_level` | 同步响应 + `session.state` 广播 | `request` | ✅ pi 1.10.0 实测 |
| `cycle_thinking_level` | `build_cycle_thinking_level` | `ProjectRuntime.cycle_thinking_level` | 同步响应（`data:null`）+ `session.state` 广播 | `request` | ✅ pi 1.10.0 实测（最新等级以 `get_state` 为准） |
| `set_session_name` | `build_set_session_name` | `ProjectRuntime.set_session_name` | 同步响应（真实 pi 先发 `session_info_changed` 事件）+ `session.renamed` 广播；PiCore 另补写 `session_info` 落盘 | `request` | ✅ pi 1.10.0 实测 |
| `export_html` | `build_export_html` | `ProjectRuntime.export_html` | 同步响应 `data.path`（持久化会话导出到 `outputPath`；空会话 `success:false`） | `request` | ✅ pi 1.10.0 实测 |
| `get_session_stats` | `build_get_session_stats` | `ProjectRuntime.session_stats` | 同步响应（统计数字，含 `tokens` / `contextUsage`） | `request` | ✅ pi 1.10.0 实测 |
| `get_fork_messages` | `build_get_fork_messages` | `ProjectRuntime.fork_messages` | 同步响应 `data.messages` 数组 | `request` | ✅ pi 1.10.0 实测 |
| `fork` | `build_fork` | `ProjectRuntime.fork_session` | 同步响应并切到新会话（空/无效 `entryId` 返回 `success:false`） | `request` | ✅ pi 1.10.0 实测 |
| `clone` | `build_clone` | `ProjectRuntime.clone_session` | 同步响应并切到新会话（未落盘/刚 fork 的会话返回 `success:false`） | `request` | ✅ pi 1.10.0 实测 |
| `extension_ui_response` | `build_ui_response` | `ProjectRuntime.deliver_permission` | 无同步响应 | `fire` | ⚠️ 仅 fake_pi |

控制面命令（`get_available_models` 起到 `clone`）是 0.3.5 补的，macOS 会话菜单与设置页在用。它们的超时与错误码路径同其他 `request` 命令，没有单独的兜底分支。

### 1.1 响应识别的兜底设计

`is_response`（`commands.py`）不依赖 pi 的单一响应类型名，而是三条并列判据：

1. `type ∈ RESPONSE_TYPES = {"result", "response", "reply", "ack"}`（`commands.py`）；
2. `type.endswith("_result")`；
3. 消息体里出现 `"result"` 字段。

并且 `type ∈ EVENT_TYPES`（`commands.py`）时一律**不算**响应，避免事件被误判成响应而提前唤醒等待者。`type == "error"` 且带 `id` 也算响应（`commands.py` 分支），使 `request` 能抛 `RPC_PARSE_ERROR` 而不是死等 30s。

这条兜底是为"响应形状不保证"准备的：pi 0.74 的同步响应走第 1 条判据（`type == "result"`）即可命中；换版本、换命令时只要形状能被三条里任意一条击中，配对仍然成立。

另外，`RpcClient.request` 除了 `type == "error"`，也把真实 pi 的 `{"type":"response","success":false,"error":"..."}` 当失败抛 `RPC_PARSE_ERROR`（`error` 可能是字符串，会保留到 `details.raw`）。此前只看 `type`，真实 pi 拒绝命令（例如空会话 `export_html` 返回 `Nothing to export yet`）会被当成成功返回。

### 1.2 参数形态与真机核对点

| 核对项 | 当前实现 | 若 pi 不接受时的降级 |
|---|---|---|
| 图片字段名 | `images: [{mime, data, name?}]`（`commands.py` `prepare_images`） | 单张 >4MB 抛 `FILE_TOO_LARGE`；>2048px 只记 warning 不强缩（`commands.py`、`commands.py`）——若 pi 拒收大图，客户端先缩，服务端不兜底转码 |
| 单轮并发 | `prompt` 时已有 turn → `AGENT_BUSY`（`supervisor.py`） | 不支持并行多轮；只能 `steer` 追加或 `abort` |
| `sessionId` 字段位置 | `_extract_session_id`（`supervisor.py`）从响应多个候选键里找；`new_session` 取不到时再发一次 `get_state` 回读真实 `sessionId` | 回读也取不到就保留原 `sessionId` |
| 会话文件与 sessionId 口径 | 真实 pi 文件名 `<timestamp>_<uuid>.jsonl`，`get_state.sessionId` 是 header 的 `id`；`SessionStore` 列表取 header id，路径解析支持 `_<id>` 后缀与 header 兜底（`sessions.py`） | 找不到返回原扁平候选路径，由调用方报 `SESSION_NOT_FOUND` |
| `switch_session` 参数名 | 真实 pi 只认 `sessionPath`（会话 `.jsonl` 绝对路径）；PiCore 用 `SessionStore.session_path(session_id)` 解析后发送，文件不存在报 `SESSION_NOT_FOUND`（404） | 无降级：参数名不对真实 pi 会返回 `success:false`（`reading 'startsWith'`），旧实现正是如此 |

---

## 2. 事件核对表（pi → PiCore）

`EVENT_TYPES`（`commands.py`）声明 12 个事件（0.3.5 补了 `agent_end`），实际消费情况：

| 事件 | 消费位置 | 转成 Bridge 消息 | 状态 |
|---|---|---|---|
| `agent_start` | `supervisor.py` | `event`（`event="agent_start"`），同时状态置 busy | ✅ pi 0.74 实测（0.3.1 联调时观察到） |
| `message_update` | `supervisor.py` → `events.extract_delta`（`events.py`） | `stream.delta`（合批后） | ✅ pi 0.74 实测（增量在 `assistantMessageEvent.delta`） |
| `tool_execution_start` / `_update` / `_end` | `supervisor.py`（`startswith("tool_execution")`） | `event`（`tool_execution_<phase>`，带 `toolCallId/name/args/result/error`） | ⚠️ 仅 fake_pi（start/end 已发，中间 update 未覆盖） |
| `extension_ui_request` | `supervisor.py` `_open_permission` | `ui.request`（四类 payload）或 `event(ui.unsupported)` | ⚠️ 仅 fake_pi（四型可强制） |
| `session_created` | `supervisor.py` | `session.created` | ⚠️ 仅 fake_pi |
| `session_switched` | `supervisor.py` | `session.switched` | ⚠️ 仅 fake_pi |
| `agent_settled` / `agent_end` | `supervisor.py` `_handle_message` → `_finish_turn` | `turn.ended` | ✅ pi 0.74 实测：真机末尾是 `turn_end` → `agent_end`，**没有** `agent_settled`（那是 fake_pi 自造的）；pi 1.10.0 复测末尾为 `turn_end` → `agent_end` → `agent_settled`，实测 `turn.ended{reason:"settled"}`。两者都认 |
| `message_start` / `message_end` | `message_end` → `_publish_message_usage` + `normalize_event`；`message_start` 仍落兜底 | `usage.message` / `event` | ✅ `message_end` 的 usage 已按真机对齐（0.3.1）；`message_start` 仅兜底 |

### 2.1 增量文本的提取

`extract_delta`（`events.py`）与 `DELTA_KIND_MAP`（`events.py`）：delta 类型名可能是 `text_delta` / `text`（→ text）、`thinking_delta` / `thinking` / `reasoning`（→ thinking）、`tool_delta` / `tool`（→ tool）。**真实 pi 0.74 的增量在 `assistantMessageEvent.delta`，不是顶层 `delta`**——这条是按真机实测补的（0.3.1）。pi 1.10.0 起 `message_update` 改为 delta-only（去掉累计 `message` 与 `assistantMessageEvent.partial`），读取路径不变。messageId 缺失时 `_message_id`（`events.py`）依次尝试 `messageId` / `message_id` / `id`；真机事件不带 message id，改由 `_turn_scoped_message_id`（`supervisor.py`）按轮次生成 `<turnId>-assistant`，否则客户端按 messageId 记 seq 去重时，第二轮起会被整段误判为重复丢掉。

- 若 pi 的增量类型名不在映射表：该条 `message_update` 被**丢弃**（`supervisor.py` `if delta is None: return`），前端表现为"这段没有流式输出，但 turn 会正常结束"。这是明确的降级行为，不是丢消息 bug。
- 若 pi 一次性给整段而非增量：`stream` 仍会按 24ms/20 字符切片（`config.py`、`config.py`），seq 语义不受影响。

### 2.2 turn 生命周期

- 一轮结束认 `agent_settled` **或** `agent_end`（`supervisor.py` `_handle_message`）。fake_pi 发前者；真实 pi 0.74 的末尾是 `turn_end` → `agent_end`，**没有** `agent_settled`，只认前者会让真机上的 turn 永远停在 busy、`AGENT_BUSY` 锁死后续 `prompt`——0.3.1 修的就是这条。pi 1.10.0 起末尾同时发 `agent_end` 与 `agent_settled`（复测 `turn.ended{reason:"settled"}`），两种行为都被覆盖。
- `agent_end` 带整份 messages，顺手算出会话级累计用量（`_publish_session_usage`，口径同 pi footer）。
- `turn_end` 本身不单独消费，落到 `normalize_event` 兜底成 `event` 帧，前端忽略，不影响收尾。
- `abort` 之后同样以 `turn_end` → `agent_end` 收尾；两者都没来则依赖 `abort` 分支自身的状态处理。

---

## 3. 未验证项与降级策略（对应评审 B4 的 7 处依赖）

| # | 依赖的 FR / 能力 | 用到的 pi 能力 | 未验证点 | 当前降级 / 兜底 |
|---|---|---|---|---|
| 1 | FR-201 流式对话 | `message_update` 增量 | 增量字段名、增量粒度 | 类型名不匹配则该帧丢弃；整段也可被切片；`stream.ring_size`=8192 支持补发 |
| 2 | FR-202 中止 | `abort` + `turn_end` / `agent_end` | `abort` 后是否必发收尾事件（真机已认出 `agent_end`，但 abort 路径未专门压测） | 未发则 UI 停在"运行中"，用户可再次 abort；服务端不伪造 `turn.ended`（避免假结束） |
| 3 | FR-301 会话切换 | `new_session` / `switch_session` 同步响应 | 已由真实 pi 1.10.0 用例覆盖：`new_session` 响应不带 `sessionId`（回读 `get_state`）；`switch_session` 必须传 `sessionPath` | `_extract_session_id` 多键兜底 + `get_state` 回读；会话文件不存在返回 `SESSION_NOT_FOUND` |
| 4 | FR-302 历史消息 | `get_messages` | 返回体结构（消息数组位置） | 原样透传给客户端 `messages.result`，不在服务端重组；前端按 schema 宽松解析 |
| 5 | FR-303 压缩 | `compact` | 是否存在该命令、响应形态 | 命令照发；若 pi 返回 `error`，`request` 抛 `RPC_PARSE_ERROR` 并把 pi 的错误文本透出 |
| 6 | FR-401~406 权限确认 | `extension_ui_request` / `extension_ui_response` | 事件字段名（`method`/`kind`/`uiType`）、回答字段名 | 三字段都试；四类 kind 归一化；无法归一化 → `event(ui.unsupported)` + 审计，不静默吞 |
| 7 | FR-501~504 文件与变更浏览 | **不依赖 pi**（PiCore 自实现 `/fs/*`、`/git/*`） | — | 无 pi 依赖，已由 pytest 覆盖；`git` 不可用时 `gitAvailable=false` |

**pi 版本门禁已落地**（原「只有枚举、无抛出点」已闭环）：`picore/picore/pi_version.py` 的 `probe_version` / `is_supported` / `ensure_supported` 在 `Supervisor.start()` spawn 之前执行，要求 `>= 0.74` 且主版本 `<= 1`，不支持则抛 503 `PI_VERSION_UNSUPPORTED`（`details` 带 `version` / `requirement`），同时写 `last_error` 与 `action="pi.version.reject"` 审计；`pi --version` 解析不出时放行（交给 `PI_NOT_FOUND` / `PI_SPAWN_FAILED`）。

除上表外，还有一项**已声明但未落地**：

| 项 | 事实 | 影响 |
|---|---|---|
| 后台任务（PRD 标 P0 的扩展契约） | 无对应 pi RPC 命令（真实 pi 1.x 不提供） | 改由 PiCore 本地扩展契约实现：`/api/tasks` + `event:task.updated`，不依赖 pi RPC；见 `docs/PROTOCOL.md` §1.3 与 `docs/REVIEW_FIXES.md` B5 |

---

## 4. fake_pi 覆盖范围

`picore/fake_pi/fake_pi.py` 是当前**唯一的 pi 替身**（行数随改动变化，别在文档里写死），pytest 通过 `picore/tests/conftest.py` 的 `PI_BIN` 指向它（`conftest.py` 中 `monkeypatch.setenv("PI_BIN", fake_pi_path())`）。

### 4.1 已覆盖的命令与事件

| 类别 | 覆盖内容 |
|---|---|
| 命令 | 已覆盖全部 20 条：`prompt`、`steer`、`abort`、`get_messages`、`new_session`、`switch_session`、`compact`、`get_state`、`get_available_models`、`set_model`、`cycle_model`、`set_thinking_level`、`cycle_thinking_level`、`set_session_name`、`export_html`、`get_session_stats`、`get_fork_messages`、`fork`、`clone`、`extension_ui_response` |
| 事件 | `agent_start`、`message_update`（逐片）、`tool_execution_start/end`、`extension_ui_request`、`session_created`、`session_switched`、`agent_settled`。**注意**：真实 pi 的收尾是 `turn_end` → `agent_end`，fake 用 `agent_settled` 模拟，服务端两种都认（§2.2） |
| 对话框 | 四类可强制：`FAKE_PI_UI_METHOD=select\|confirm\|input\|editor`（`fake_pi.py`） |
| 会话落盘 | `FAKE_PI_SESSION_DIR`，默认 `<cwd>/.fake-pi-sessions`，写 `.jsonl` |
| 版本 | `FAKE_PI_VERSION`，默认 `fake-pi 1.0.0 (pi --mode rpc emulator)` |

### 4.2 故障注入（`FAKE_PI_MODE`）

| 模式 | 行为 | 用于验证 |
|---|---|---|
| `normal` | 正常跑完一轮 | 主链路、e2e |
| `crash` | 就绪前退出 | `PI_SPAWN_FAILED` / `PI_CRASHED` 与重连提示 |
| `no_ready` | 保持沉默不就绪 | 20s 就绪超时 |
| `garbage` | 输出非 JSON 行 | `RPC_PARSE_ERROR` 与日志降噪 |
| `exit_mid_turn` | 收到 prompt 后中途崩 | turn 中断、`turn.ended(status=error)` |
| `flood` | 大量帧冲击 | 发送队列背压（`ClientConnection` maxsize=2048） |
| `hang_turn` | 永不 settle | `AGENT_BUSY`、客户端静默看门狗、`abort` 路径 |

### 4.3 fake_pi 未覆盖（因此完全无验证）

- `tool_execution_update`（中间更新帧）；
- `turn_end`（真实 pi 有，fake 不发，直接跳到 `agent_settled`）；
- `message_start` / `message_end`（只有 `message_update`）；
- 真实 pi 的错误响应结构（fake 的错误体是自造的）；
- 图片输入的真实处理（fake 只回显数量）；
- 真实 `.jsonl` 会话文件格式（fake 写的是简化结构）。

---

## 5. 依赖不满足时的整体降级

| 场景 | 表现 | 用户可见提示 |
|---|---|---|
| 未安装 pi（`PI_BIN` 无效） | `Engine` 启动时告警（`app.py`），`/health` `piAvailable=false` | 首页提示"未找到 pi 可执行文件（PI_BIN=...）"；建项目/对话返回 `PI_NOT_FOUND` |
| pi 启动失败 | `PI_SPAWN_FAILED`（503） | 提示检查 pi 安装与 `--mode rpc` 支持 |
| pi 中途崩溃 | `PI_CRASHED`（502），turn 以 `status=error` 结束 | 顶部横幅"pi 进程已退出"，可一键重试 |
| pi 不响应某请求 | `RPC_TIMEOUT`（504，默认 30s，`config.py` `rpc_timeout`） | 请求级错误提示，不影响其他会话 |
| 版本不匹配 | 仅展示版本号，不拦截 | 无提示（已知缺口） |

---

## 6. 换真实 pi 时的核对清单

拿到真实 `pi`（已实测版本：0.74、1.10.0）后，按下面顺序核对，每步都有明确的"通过判据"，任何一条失败就在 §1/§2 表里把对应项标为"已证伪"并调整映射层：

1. `pi --version` 首行可解析 → `GET /health` 的 `piVersion` 非 `null`。
2. `pi --mode rpc` 启动后 20s 内输出首条合法 JSON 行 → `POST /projects` 后首轮对话不报 `PI_SPAWN_FAILED`。
3. 发 `prompt` 后依次收到 `agent_start` → 若干 `message_update` → `turn_end` → `agent_end`（fake_pi 走到的是 `agent_settled`）→ 前端流式文本连续、`turn.ended` 出现。
4. 核对 `message_update` 的增量字段名是否落在 `DELTA_KIND_MAP`（`events.py`）内；不在就补映射，并同步 `protocol/bridge.schema.json`。
5. 发 `get_messages` / `new_session` / `switch_session` / `compact`，确认响应能被 `is_response`（`commands.py`）识别且 30s 内返回。
6. 触发一次权限询问，确认四类 kind 都能归一化（`events.py`），且回答后 pi 能继续执行。
7. 检查 `<sessions_root>/*.jsonl` 真实格式与 `picore/picore/sessions.py` 的读取假设是否一致。
8. 全部通过后，把本文件 §1、§2 里仍是 ⚠️ 的项逐个改成 ✅ 并注明 pi 版本；升级 pi 大版本后重跑一遍。

---

## 7. 与 PRD 的对应

| PRD 位置 | 本表对应 |
|---|---|
| §7.2 pi 命令集 | §1 命令核对表 |
| §7.3.2 消息族 | §2 事件核对表 |
| §8.4 权限确认中心 | §3 第 6 项 |
| §11.3 兼容性（pi 锁定 1.x） | §3 末「pi 版本门禁已落地」说明 |
| 评审 B4 | §3 全表；`docs/REVIEW_FIXES.md` B4 条目 |
| 评审附录 B | 本文件 |
*（内容由AI生成，仅供参考）*
