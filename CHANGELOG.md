# 更新日志

本文件记录 PiMac 的重要变更。格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

说明：PiMac 在首次公开前以私有仓库开发，历史提交集中在同一天完成，因此首个条目按能力域归类，而不是逐条列出提交。`picore` 的版本唯一真源是 `picore/picore/__init__.py` 的 `__version__`（`pyproject.toml`、README badge、`docs/PROTOCOL.md`、macOS 侧 `clientVersion` 全部与之对齐，由 `scripts/check-version.mjs` 守）；`pimac-web` 版本记录在其 `package.json`，独立演进。打包脚本 `deploy/make_app_bundle.sh` 每次打包自动 patch +1 并写回真源，因此未被独立记录的中间版本号（如 0.3.2、0.3.3）只是打包自增，其内容并入下一条变更。

## [Unreleased]

### 新增

- **第六批 · 后台任务（B5 扩展契约，PiCore 本地执行）+ real-pi 自定义 provider**
  - **PiCore**：新增 `picore/picore/tasks.py`（`BackgroundTaskManager`）——项目级后台任务，`argv` 数组直传不经 shell、子进程独立进程组、输出保留 64 KiB 尾部环形缓冲；取消先 SIGTERM、2 秒后 SIGKILL；PiCore 退出时取消运行中任务；内存态（不写 `state.json`，重启清空）；写审计 `task.start` / `task.cancel` / `task.finish`。
  - **HTTP / 事件 / 能力**：新增 `GET /api/tasks`、`POST /api/tasks`、`GET /api/tasks/{id}`、`POST /api/tasks/{id}/cancel`（只读拒绝写操作）；状态变化广播 `event:task.updated`；`hello.ack.capabilities` 增加 `backgroundTasks: true`，schema 同步登记事件枚举与能力字段。
  - **Web**：新增 `web/src/lib/tasks.ts`（类型、命令行拆词 `parseCommandLine`、状态/退出码文案）、`web/src/components/TasksScreen.tsx`（列表 / 输出尾 / 启动 / 取消 / 表单校验）、`http.ts` 请求与 `state/model.ts` 动作（`openTasks` / `loadTasks` / `startBackgroundTask` / `cancelBackgroundTask`，`task.updated` 事件刷新）；顶栏入口仅在 `ack.capabilities.backgroundTasks` 为真时渲染。
  - **macOS**：新增 `TaskModels.swift`（`BackgroundTaskInfo` / `TaskFormat` / `TaskCommandLine`）、`PiCoreHTTPClient` 的 `tasks` / `startTask` / `cancelTask`、`WorkspaceStore` 后台任务状态、`TasksWindowView` 窗口（⌘⇧B）与菜单项（仅 `backgroundTasksAvailable` 时出现，`AppModel` 从 `hello.ack` 取能力）；`PiMacWindowID.tasks`。
  - **real-pi 工作流**：`.github/workflows/real-pi.yml` 增加可选 secret `PI_MODELS_JSON`（自定义 provider 的 models.json 全文，apiKey 可用 `$ENV_NAME` 占位），`test_real_pi.py` 真正使用 `PI_MODEL`（拼 `--model`）。
  - **测试**：新增 `picore/tests/test_tasks.py`（7 例）、`web/tests/tasks.test.ts`（7 例）、`web/tests/model.tasks.test.ts`（9 例）、`web/tests/TasksScreen.test.tsx`（8 例）、`App.shell.test.tsx` 能力门控（2 例）、`macos/Tests/PiMacKitTests/TaskModelsTests.swift`（8 例）；覆盖率水位抬高到语句 / 行 83.66%、分支 82.94%、函数 86.32%（pytest 447 passed + 4 skipped，swift 133，vitest 463 / 32 files）。

- **第五批 · Web 端会话回收站面板（补齐三端入口）**
  - 新增 `web/src/lib/trash.ts`（回收站类型与派生文案：字节/时间格式化、超限原因、清理预览/完成摘要、确认文案）、`web/src/components/TrashScreen.tsx`（统计与限额、超限提示、条目列表、预览结果、清理结果、内联二次确认面板）、顶栏 🗑 按钮与 `AppState` 动作（`openTrash` / `loadTrash` / `previewTrashCollect` / `collectTrash`）。
  - 授权链与 macOS 对齐：`预览清理`（`dryRun=true`，不改磁盘）→ 确认框 → `确认清理`（`dryRun=false`）；没有带可删条目的预览时按钮禁用且状态层拒发请求；只读模式拒绝；真删后重拉列表并落结果；预览失败清预览、真删失败保留预览。
  - 测试：新增 `web/tests/TrashScreen.test.tsx`（13 例）、`web/tests/model.trash.test.ts`（9 例）、`web/tests/trash.test.ts`（12 例）；覆盖率水位抬高到语句 / 行 82.64%、分支 82.45%、函数 85.42%。

- **第四批 · 用量汇总页 / Git 分支切换与提交历史（三端）**
  - **用量汇总**：新增 `picore/picore/usage.py` 只读聚合会话 jsonl 的 assistant `usage`（按本地时区归日，缓存命中率 `cacheRead / (input + cacheRead)`，分母 0 记 `null`，缺时间戳计入 `skipped`），不另建存储；新增 `GET /api/usage/summary?days=`（1–365，默认 30）与 `GET /api/usage/export?days=&format=csv|json`（附件名 `pimac-usage-<endDate>.<fmt>`）；Web 顶栏新增用量按钮与全屏面板（7/30/90 天切换、今日/区间合计/缓存命中率三卡、按模型、按日柱图、导出 CSV/JSON），macOS 新增「用量汇总」窗口（⌘⇧U，导出走 `NSSavePanel`）。
  - **Git 分支与历史**：`workspace.py` 新增 `git_branches` / `git_log` / `git_checkout`（`check-ref-format --branch` 校验并拒绝 `-` 开头，`git switch [-c]`，工作区有未提交改动含未跟踪时返回 409 `GIT_WORKTREE_DIRTY` 且当前分支不变，成功后记审计 `git.checkout`）；新增 `GET /api/git/branches`、`GET /api/git/log`、`POST /api/git/checkout`；Web 改动页签顶部显示当前分支，新增「历史」页签（分支列表、切换、新建并切换、提交历史）；macOS `ChangesView` 增加分支菜单、新建分支弹层与提交历史区。
  - **修复**：`workspace.py` 的 git 子进程统一剔除继承来的 `GIT_*` 环境变量（从 git hook 启动时 `GIT_DIR` / `GIT_INDEX_FILE` 会把子进程里的 git 指回调用方仓库，导致 worktree / checkpoint 失败）；测试辅助 `run_git` 同步隔离。
  - **测试与文档**：新增 `picore/tests/test_usage_summary.py`（3 例）、`picore/tests/test_git_branches.py`（5 例）、`web/tests/UsageScreen.test.tsx`（10 例）、`web/tests/FilesScreen.history.test.tsx`（12 例）、`web/tests/model.usage-git.test.ts`（8 例）、`macos/Tests/PiMacKitTests/GitBranchHistoryTests.swift`（7 例）；覆盖率水位抬高到语句 / 行 81.2%、分支 81.35%、函数 84.27%。

- **第一批 · 崩溃自恢复 / 模型与思考选择 / steer / 系统通知 / 变更操作**
  - **崩溃收尾**：pi 子进程在一轮中途退出时，`supervisor._handle_exit` 清空 `turn` 与待确认工具、`rpc.fail_all`、关闭权限卡并广播 `turn.ended{status:"error", reason:"pi-crashed", error.code:"PI_CRASHED"}`，随后再发 `event:pi.exit`；macOS / Web 均结束流式态并给出「重试本轮」（重发最近一次 `prompt`）。
  - **steer 追加**：运行中发送不再被前端拦截，`sendPrompt` 在流式期间走 `steer`（不打断当前轮），空闲时才开新 turn；Web 输入区流式时显示「追加」+「停止」。
  - **模型 / 思考选择**：三端接入 `get_state`、`get_available_models`、`set_model`、`set_thinking_level`（macOS 菜单、Web 选择器）；`session.state` 新增 `planMode`。
  - **变更操作**：新增 `POST /api/git/stage`、`/api/git/commit`（说明必填）、`/api/git/revert`、`/api/fs/reveal`；macOS `ChangesView` 支持暂存全部 / 提交 / 单文件还原（二次确认）/ 打开与在 Finder 中定位，Web 改动页补齐对应按钮与提交说明输入。
  - **系统通知**：macOS 新增 `SystemNotifier`（`osascript display notification`，避免裸可执行文件下 `UNUserNotificationCenter` 崩溃），在本轮结束 / 需要确认 / 进程崩溃时提醒并更新 Dock 角标；Web 在页面不可见且已授权时发 `Notification`，顶栏提供开启入口。
- **第二批 · 检查点 / 任务级 Plan 模式 / 上下文成本治理 / 会话搜索**
  - **轮次检查点**：每轮 `prompt` 前用临时 `GIT_INDEX_FILE` 在 `refs/pimac/checkpoints/<turnId>` 打快照（不改工作区、不动 HEAD），成功后广播 `event:checkpoint.created`；新增 `GET /api/checkpoints`、`POST /api/checkpoints/restore`（`git checkout <commit> -- .` + 删除快照中不存在的已跟踪文件），macOS 变更页列出检查点并可回退。
  - **任务级 Plan 模式**：WS 新增 `set_plan_mode`（写命令，只读模式拒绝），开启后仅给发给 pi 的 prompt 前置 `PLAN_MODE_PREFIX`，`message.user` 仍广播用户原文；三端显示 Plan 提示条与开关。
  - **上下文 / 成本治理**：Web 解析 `usage.message` / `usage.session`，每条 assistant 消息显示模型与单条用量，输入区显示上下文占用（≥80% 预警）与累计成本，并提供「压缩上下文」入口；新增 `web/src/lib/usage.ts`。
  - **会话搜索与操作**：`GET /api/sessions?keyword=` 三端接入（macOS 侧栏 `.searchable` 防抖、Web 抽屉搜索防抖）；Web 会话抽屉补齐重命名 / 克隆 / 导出 / 删除（二次确认）。
- **第三批 · worktree 并行工作台 / 跨会话收件箱 / 手机端补齐**
  - `POST /api/git/worktrees` 新建工作树并同时 `workspace.register` + `supervisor.register` 成独立项目（独立 pi 进程），macOS 侧栏展示并行工作树并支持新建 / 移除。
  - `GET /api/inbox` 汇总待确认 / 崩溃 / 运行中项目，macOS 侧栏显示待处理数量。
  - Web 手机端补齐会话操作、变更操作、通知与运行态控制；`protocol/fixtures/messages.json` 按 schema 重新生成（56 条）。
- **测试与文档**：新增 `picore/tests/test_workflow_ops.py`（10 例：崩溃收尾、模型/思考/steer 往返、Plan 前缀不改广播原文、git stage/commit/revert、reveal 路径越界拒绝、检查点创建/列表/回退、worktree 登记项目、收件箱汇总）、`web/tests/usage.test.ts`（7 例）与 `macos/Tests/PiMacKitTests/WorkflowModelsTests.swift`（6 例：session.state / get_available_models / 检查点 / 收件箱解码与缺字段容忍）；`docs/PROTOCOL.md` 补 §3.1.2「Plan 模式、检查点与崩溃收尾」与新增路由；`protocol/bridge.schema.json` 新增 `$defs.setPlanMode`、`sessionState.planMode`、`event` 枚举 `checkpoint.created`。

### 修复

- **`cycle_model` / `cycle_thinking_level` 审计 detail 留空**：真实 pi 1.12.0 的两个命令响应 `data` 为 `null`，旧实现直接从 `data.model` / `data.level` 取值，审计日志会写成空字符串或缺少 `modelId` / `provider`。现在先 `_publish_state()` 再记审计：响应没给值时回退到随后 `get_state` 的生效模型与思考等级（响应给了值仍以响应为准）；新增 `picore/tests/test_cycle_audit.py`（2 例，修复前两例均 FAIL：`{'cycle': 'model'}` 缺 `modelId`/`provider`、`{'level': ''}`）。
- **真实 pi 会话 ID 统一（文件名带时间戳前缀 + canonical header id）**：真实 pi 1.x 的会话文件是 `<sessionsRoot>/<cwd-slug>/<timestamp>_<uuid>.jsonl`，而 `get_state.sessionId` 是 header 里的 `id`（uuid）；旧 `SessionStore` 只用文件 stem 当 sessionId，列表返回带时间戳的 stem，与 `switch_session` 的 canonical id / open-session 保护对不上。现改为：
  - `SessionStore.list_sessions` 优先取 header `id`（`sessionId`）作为 canonical session_id（旧扁平布局与 fake_pi 结果不变）。
  - `SessionStore.session_path` 解析顺序：根目录 `<id>.jsonl` → 递归 stem 等于 id 或以 `_<id>` 结尾 → 兜底读 header `sessionId`；转录、改名写回、删除与开关保护共用同一套解析。
  - 新增 `picore/tests/test_session_real_layout.py`（3 例：真实文件名布局列表/路径/转录/改名、无关文件名 header 兜底、open-session 保护）；`test_real_pi.py` 新增 `test_real_pi_picore_session_switch`，在隔离 HOME 中用真实 pi 跑 PiCore Engine，验证 `new_session` 返回新 ID、真实布局列表按 header id 列出、`switch_session` 能切回旧会话且 `state_snapshot().sessionId == runtime.session_id`；`real-pi.yml` 免费契约层一并跑 `picore_session`。
- **真实 pi 控制面契约（`switch_session` / `new_session` / `success:false`）**：新增 `test_real_pi_control_plane_commands` 在本机 pi 1.10.0 实测 `get_state`、`get_available_models`、`get_messages`、`get_session_stats`、`set_thinking_level`、`set_session_name`、`set_model`、`get_fork_messages`、`new_session`、`switch_session`，发现并修复三处真实 pi 契约缺口：
  - `switch_session` 只认 `sessionPath`（会话 `.jsonl` 绝对路径），旧实现传 `sessionId` 必然报 `Cannot read properties of undefined (reading 'startsWith')`；`ProjectRuntime.switch_session` 现在先用 `SessionStore.session_path` 按 `sessionId` 解析文件、不存在报 404 `SESSION_NOT_FOUND`，再发送 `sessionPath`，并返回 `sessionId` 供 WS 结果帧回传。
  - 真实 pi 的 `new_session` 响应 `data` 只有 `{"cancelled": false}`，不带 `sessionId`；`ProjectRuntime.new_session` 取不到时再发 `get_state` 回读并把新 `sessionId` 返回/广播。
  - `RpcClient.request` 此前只把 `type == "error"` 当失败，真实 pi 的 `{"type":"response","success":false,"error":"..."}`（字符串 error）会被当作成功返回；现在统一抛 `RPC_PARSE_ERROR` 并保留 `details.raw`。
  - `fake_pi` 的 `switch_session` 同步改为只认 `sessionPath`；新增 `picore/tests/test_rpc_client.py`（2 例）与 `test_session_branching.py` 的切换会话/缺失会话两例；`real-pi` workflow 免费契约层（`skip_model_turns=true`）一并跑 `control_plane`；`docs/PI_RPC.md` 更新已实测命令状态与参数说明。

### 测试

- **真实 pi 剩余控制面命令覆盖**：`picore/tests/test_real_pi.py` 新增 `test_real_pi_control_plane_session_ops`，在隔离 HOME 的持久化会话（离线构造真实 v3 JSONL）上用真实 pi 1.10.0 验证 `abort`（空闲同步响应）、`cycle_model`、`cycle_thinking_level`、`export_html`（导出 HTML 落盘）、`get_fork_messages` / `fork`、`clone` 成功路径，以及 `compact` 的明确拒绝路径（`success:false, error:"Nothing to compact (session too small)"`）；`test_real_pi_picore_session_switch` 扩展验证 PiCore `export_html` / `clone_session` / `fork_session` 的真实 pi 往返；抽 `_child_env` / `_isolated_home` / `_persisted_session_records` 复用辅助；`real-pi.yml` 免费契约层加跑 `session_ops`；`docs/PI_RPC.md` 同步命令状态。GitHub 免费契约层在 pi 1.12.0 上发现 `cycle_model` 响应 `data` 为 `null`（与 `cycle_thinking_level` 一致），断言改为以随后的 `get_state` 为准；并补 `test_cycle_audit.py` 2 例锁住 PiCore 审计 detail 的状态回退（pytest 463 = 456 passed + 7 skipped）。

### 文档

- 修正过期描述：`AGENTS.md` 与 `docs/PI_RPC.md` 里「pi 版本门禁未落地、全仓无抛出点」已与实现不符（`pi_version.ensure_supported` 已在 `Supervisor.start()` spawn 前拦截），改为准确说明及其放行边界；`README.en.md` 补上用量汇总 / Git 分支与历史 / 回收站入口与最新测试计数（pytest 440、swift 125、vitest 437）。

### 变更

- **本机 pi 升级到 1.10.0**（原 0.74.2）：`docs/PI_RPC.md` 同步记录 1.10.0 真机复测结果——`test_real_pi.py` 3 passed / 1 skipped（权限往返该配置未触发），PiCore 完整链路实测收到 `stream.delta`、`usage.message` / `usage.session`、`turn.ended{reason:"settled"}`；1.10.0 的 `message_update` 已改为 delta-only，PiCore 读取 `assistantMessageEvent.delta` 的路径不受影响。**未改 PiCore / macOS / web 代码**。

## [0.4.4] - 2026-12-31

质量基建收口：把「自动化门禁很厚、但验证从没在真实 pi 和 CI 上真正跑过」这个短板补上。本版不加功能，只让门禁可信。

### 修复

- **`gate-release.sh` 的打包步骤会把版本改脏**：`deploy/make_app_bundle.sh` 默认把 `__init__.py` 的 patch +1 写回（它的正常语义是「打一次包就是一次发版」）。发版门禁里直接调它，等于刚校验完版本一致性就把源文件改成下一个版本——门禁放行，但产物与源文件、与将要打的 tag 三者不一致。改为显式 `--version "$VERSION"`。
- **端口被占时的启动行为不可读**：`picore/picore/__main__.py` 新增 `port_available()`，在打印「PiCore ... 启动中」**之前**预检端口；被占时输出中文「端口 127.0.0.1:NNNN 已被占用，PiCore 没有启动。通常是因为已经有一个 PiMac 在跑；先退出它，或用 --port 换一个端口。」并返回 3。此前 uvicorn 的 startup 只吐一行 `[Errno 48] address already in use`，而上一行日志已宣称"启动中"，用户看到的顺序是「启动中 → 英文 errno → 进程没了」。单实例锁兜不住这条：它锁的是 `base_dir`，换 base_dir / `--no-lock` / 锁残留都到不了锁那一步。预检带 `SO_REUSEADDR`，与 uvicorn/asyncio 的判定对齐，避免上一个实例刚退出时误报。
- **`real-pi` 的「只跑契约层」被凭据检查挡住**：`workflow_dispatch` 传入 `skip_model_turns=true` 时，`creds` step 仍只判断 `PI_PROVIDER_API_KEY` 是否存在，于是 `ready=false`，安装 pi 与跑用例全部跳过——头注释承诺的「免费只跑契约层」这条路，在没配 secret 的仓库上根本不存在。改为 `skip_model_turns=true` 时直接 `ready=true`（契约层不调模型、不需要 key）。2027-01-01 在 GitHub 上首次真跑：`检查是否配了模型凭据` 放行、`真实 pi 回归` 执行、`记录未跑（无凭据）` 正确 skipped，整轮 success（run 52996936565）。

### 新增

- **CI 门禁与本地对齐（`quality.yml`）**：`arch` job 从 `macos-15` 改 `ubuntu-latest`——那四道检查是纯文本扫描 + git 命令，没有平台依赖；原先是"顺手"，代价是 mac runner 排队不可控（2026-12-22 的 `280a188` 因排队 20 分钟被 cancelled，四道门禁在最新提交上一次都没跑过，表现成"CI 红但代码全绿"）。补上缺失的两步 `check-event-coverage.mjs --self-test`、`check-doc-refs.mjs --self-test`，覆盖率改用 `coverage-baseline.mjs --check`（相对 `web/coverage-baseline.json` 回退即失败）。加 `concurrency` 组：同名分支连续 push 取消上一轮，避免 tag 与分支双触发互相排队。
- **`swift test` 的失败会被当成通过**：CI 里 `swift test 2>&1 | grep -E "Executed .* tests"` 的退出码取的是 `grep` 的，而用例失败时输出里仍有 `Executed ... with N failures`，grep 照样成功。改为 build、test 分两步，退出码直接生效。
- **真实 pi 回归入 CI（`.github/workflows/real-pi.yml`）**：每周一 01:00 UTC 定时 + 手动触发，装 `@earendil-works/pi-coding-agent` 后跑 `tests/test_real_pi.py`。需要仓库 secret `PI_PROVIDER_ENV` / `PI_PROVIDER_API_KEY`（可选 `PI_MODEL`）；**未配置时明确 SKIP 并写进 job summary，不假装成功**。之所以不放进每次 push 的门禁：一轮两分钟、要模型 key（计费），塞进反馈回路会让人开始习惯性忽略红叉。
- **发版前门禁（`scripts/gate-release.sh`）**：打 tag 前的唯一入口。比 `check-all.sh` 多三件事——工作树必须干净、`v<版本>` 不能已存在、真机 pi 回归 + 打包自检；探测不到本机 `pi` 时输出明确 SKIP **并置 rc=1**（"这一层没跑"不等于"通过"）。
- **验收探针（`scripts/acceptance-probe.py`）**：把 `docs/HUMAN-ACCEPTANCE.md` 里纯量化的项变成可重复测量——环境快照（含 pi 版本）、冷启动握手耗时（多次采样取中位数）、N 项目并发的进程数与 RSS（`--projects N`）、端口冲突时的报错质量。它驱动 `fake_pi`，报告里明确标注「RSS 代表 PiMac 包装层开销，不含模型推理」，不冒充真机数字。

### 文档

- **README 的「未对真实 `pi` 二进制做过实测」是过时表述**：0.3.1（pi 0.74）与 2026-12-21（pi 1.10.0）已两次真机联调，但两次都是本机手工跑的、不在每次提交的门禁里。改为如实的三段式：已实测两次 → 但日常门禁全跑 fake_pi，验证的是"我们对 pi 的理解" → 真机回归的三条路径（手工 `PIMAC_REAL_PI_BIN`、`gate-release.sh`、`real-pi.yml`）。中英文同步。
- README 的 `check-all.sh` 步骤链顺序与脚本实际顺序不一致（事件名那步被写在 semgrep 之后），按真实顺序重写并补上"版本号一致性"这第一步；同时修掉 §4 里过时的用例数（93 → 101、10 文件 140 → 23 文件 373）。
- `docs/HUMAN-ACCEPTANCE.md` 新增 §0.1：说明探针覆盖了哪一半、剩下哪一半仍是人的活，并明确「27 项动作组里没有任何一项可以因此被替代签字」。

### 测试

- `picore/tests/test_port_conflict.py` 新增 4 例：`port_available` 对空闲/占用端口的判定（含 TIME_WAIT 不误报）、端口被占时 `main()` 返回 3 且日志中文说清「被占 + 怎么办」、**关键回归：不得出现「启动中」**、有实例锁时走锁分支（退出码 2）且不误报成端口问题。日志断言用 `caplog` 而非读 `picore.log`——`configure_logging` 走 `basicConfig`，pytest 已给 root logger 装了 handler 时它是 no-op，文件里什么都不会有。
- 计数更新：pytest `432 passed / 4 skipped`、macOS `Executed 101 tests, 0 failures`、Web `373 passed (23 files)`；真机 pi 回归 `3 passed, 1 skipped`（pi 1.10.0）。
- 新增 `macos/Tests/PiMacKitTests/WebSocketOpenCenterTests.swift`（7 例）与 `BridgeEventsTests.swift`（10 例）：握手闸门的三条出路（didOpen 放行、超时 `WS_OPEN_TIMEOUT`、`didClose`/`detach` 抛 `WS_CLOSED`）与「回调先于等待者」反向时序；`ConnectionState` 的 `isReady` / `isReadOnly`（只认精确的 `readonly`，大小写与空格不算）/ 文案逐 case；`BackoffPolicy` 的抖动上下界、0.05 下限、`attempt<1` 视作第一次、默认值。用真实 `URLSessionWebSocketTask`（不 resume、不发请求）拿 taskIdentifier 再驱动 delegate 回调，不需要 PiCore 在跑。反向自检：把 `WS_CLOSED` 改成 `WS_CLOSE`、把 `mode == "readonly"` 改成 `lowercased() == "readonly"`，对应两条用例各红一次后还原。计数更新：macOS `Executed 118 tests, 0 failures`；`node scripts/check-test-gap.mjs` 缺口 9 → 0（另 7 个在豁免表）。

## [0.4.3] - 2026-12-21

按 `docs/ACCEPTANCE_REPORT.md` 第 0 节（对 `60fbdde` 的复验）继续收口。复验指出 0.4.2 的 `force` 保护把检查点回退改成了「点了就 409、没有确认入口」，该回归在本版修掉；同时补齐手机端检查点 / 工作树入口与三条 P2/P3 一致性问题。

### 修复

- **检查点回退被 `force` 锁死（复验 P1-1）**：409 `GIT_WORKTREE_DIRTY` 现在落成「待确认覆盖」，而不是弹一条错误就结束——macOS `WorkspaceStore.restoreConflict` + `confirmRestoreConflict()`（重试带 `force: true`）、`ChangesView` 二次确认弹窗；Web `model.restoreConflict` + `confirmRestoreOverwrite()`，`FilesScreen` 列出受影响文件（前 5 条 + 溢出计数）。`details` 缺字段时用 `describeRestoreConflict` 归一化（`checkpointId` 取入参兜底、`count` 取 `paths.length`）。
- **未跟踪文件不再算「脏」**：`checkpoint_restore` 的脏判定只认已跟踪文件的改动（过滤 `git status --porcelain` 的 `??` 行）。此前仓库里只要存在未跟踪目录（本项目自己就有 `.workbuddy-ai/`），回退就会永久 409。
- **崩溃通知去重标志未复位（复验 P2-1）**：`turnErrorNotified` 改为在 `turn.started` 与 `turn.ended{status:"done"}` 复位，不再只在 `pi.exit` 末尾复位；否则连续两轮报错时，第二轮通知会被上一轮的标志吞掉。
- **收件箱不自动刷新（复验 P2-2）**：`turn.ended{status:"error"}`、`pi.exit`、检查点回退与重启之后都触发 `refreshInbox()`，崩溃待办与角标不再等下次 bootstrap 才更新。
- **Plan 开关被无关错误回滚（复验 P3-1）**：`pendingPlanMode` 与 `requestId` 绑定，`error` 帧只在 `replyTo` 命中该请求时回滚（`planModeRollbackTarget`），并加 3 秒兜底——runtime 未启动时服务端不广播 `session.state`，待定标记不会一直挂着。
- **ServiceWorker 通知缺 catch（复验 P3-2）**：`showNotification()` 补 `.catch()` 回退到构造函数，权限被撤销时不再留下未处理的 Promise rejection。
- **主动 stop 被误判成崩溃（复验 P3-3）**：`supervisor.stop()` 先把状态收敛成 `stopped`、清 turn，再杀进程（退出回调判崩溃看的是 state）；退出回调同时携带进程代际，`restart()` 时上一代迟到的回调直接丢弃。重启按钮不再附赠一次「pi 进程意外退出」。
- **重启审计记错触发方**：`supervisor.restart(reason=, actor=)` 接受真实 `actor`，`POST /api/runtimes/restart`、`/api/checkpoints/restore`、`/api/git/worktrees*` 均传 `context.device_kind`，手机端操作不再被记成 mac。

### 新增

- **Web 检查点回退入口**：`web/src/lib/http.ts` 新增 `fetchCheckpoints` / `restoreCheckpoint`，`model.ts` 新增 `checkpoints` 状态与 `restoreToCheckpoint` / `confirmRestoreOverwrite` / `dismissRestoreConflict`，`FilesScreen` 新增「检查点」页签（回退二次确认 + 冲突弹层）。
- **Web 并行工作树入口**：`fetchWorktrees` / `fetchWorktreeAdd` / `fetchWorktreeRemove` + `loadWorktrees` / `addWorktree` / `removeWorktree`，「工作树」页签支持新建（分支必填、路径可选）与移除（二次确认）。至此 GAP-3 两端齐平。
- **协议**：错误帧新增可选 `replyTo`（`picore/api/ws.py` 的 `_send_error` 在 `PimacError` 与 `INTERNAL_ERROR` 两处均回填 `requestId`），`docs/PROTOCOL.md` §3.3 同步说明，用于客户端按请求回滚乐观更新。
- **检查点保留策略与手动删除（收口第二批）**：检查点此前只建不删——每轮一个 `refs/pimac/checkpoints/<turnId>`，ref 可达导致对象永不被 `git gc` 回收，且工作树干净时也照打（tree 相同、只有 commit ID 不同的纯冗余）。现在 `workspace.worktree_has_changes()` 让干净轮次直接跳过打点，打完点按 `CHECKPOINT_KEEP_RECENT`（20）+ `CHECKPOINT_KEEP_DAYS`（7 天每天一个）自动 prune（prune 失败只记日志、不影响当轮）；新增 `DELETE /api/checkpoints/{checkpoint_id}?projectId=...`（只 `update-ref -d` 自身 ref，不动工作树与 HEAD；不存在 404、非法 ID 400、只读模式 403），Web「检查点」页签与 macOS「变更」页签各补删除按钮 + 二次确认。
- **Plan 模式持久化（GAP-5 收口）**：`state.json` 新增 `settings.planMode`（`{projectId: bool}`，按项目区分），`Engine.stored_plan_mode()` / `_remember_plan_mode()` 负责读写；`Supervisor` 新建 runtime 时用 seed 初始化 `plan_mode`，`set_plan_mode` 落盘后广播。重启 PiCore 或切项目回来不再退回默认值。模型与思考等级仍以 pi 的 `get_state` 回读为准。
- **`steer` 补齐计划模式前缀（GAP-2 部分收口）**：新增 `PLAN_MODE_STEER_PREFIX`，plan 模式开启时给追加指令前置一段「只更新计划、不要改文件」的短约束（不带 `PLAN_MODE_PREFIX` 的「用户需求如下」）；广播给客户端的 `message.user.text` 仍是用户原话。`steer` 的 `detail` 新增 `planMode`，客户端可据此提示。

### 修复（收口第二批）

- **检查点无上限**：见上条「检查点保留策略」，旧仓库里已堆积的 ref 可用 `DELETE` 或下一次打点后的自动 prune 收掉。
- **`.workbuddy-ai/` 入 `.gitignore`**：本地协作工具残留目录不再出现在 `git status`，也避免它把检查点脏判定搅成「永远有未跟踪文件」。

### 测试

- 新增 `web/tests/checkpoints-worktrees.test.ts`（15 例：http 契约含 `force` 与路径归一、`describeRestoreConflict` 三档兜底、409 → 待确认 → `force` 重试、取消不再发请求、页签惰性加载与切页签清冲突）。
- 新增 `web/tests/model.crash-notify.test.ts`（7 例：崩溃通知去重、`planModeRollbackTarget` 按 `replyTo` 回滚）。
- 新增 `web/tests/model.actions.test.ts`（31 例：暂存/提交/还原/删检查点/工作树/会话/文件浏览/配对的动作层请求形态与失败文案、未连接短路、非 git 仓库专门文案）。
- 新增 Web UI 层测试 8 个文件：`App.shell.test.tsx`、`ChatView.test.tsx`、`ConnectScreen.test.tsx`、`FilesScreen.tabs.test.tsx`、`FilesScreen.checkpoints.test.tsx`、`SessionDrawer.test.tsx`、`main.bootstrap.test.tsx`、`markdown.inline.test.tsx`——此前 `App.tsx` / `FilesScreen.tsx` / `ChatView.tsx` / `SessionDrawer.tsx` / `ConnectScreen.tsx` / `main.tsx` 行覆盖全为 0.00%，P1-1 的二次确认弹窗即便 DOM 断裂门禁也全绿。
- 新增 `macos/Tests/PiMacKitTests/WorkspaceCheckpointConflictTests.swift`（6 例：409 落冲突、确认后带 `force` 重试并清冲突、清冲突不重发、切换项目清冲突、删除走 `DELETE` 且带 `projectId`、删除失败不清列表）。
- `picore/tests/test_workflow_ops.py` 新增 21 例：`commit paths` 收窄与判空、worktree 路径越界与合法路径、检查点脏工作区拒绝、未跟踪文件不算脏、主动 stop 不广播假崩溃、旧代际退出回调被丢弃、inbox `counts` 口径、重启审计 actor、干净工作树跳过打点、保留窗口 prune、非 git 项目 prune noop、`DELETE` 接口 404/400、只读模式拒绝删除、Plan 模式落盘与重启后保持、`steer` 前缀有无两态。
- 当前基线：picore `395 passed / 4 skipped`，macOS `Executed 99 tests, 0 failures`，Web `360 passed (22 files)`，`npm run build` 成功，全部 src 行覆盖 77.87%（0.4.3 前为 68.61%）。

### 新增（收口第三批）

- **模型与思考等级持久化（GAP-5 收口）**：`state.json` 新增 `settings.sessionPrefs`（`{projectId: {provider, modelId, thinkingLevel}}`），`Engine.stored_session_prefs()` / `_remember_session_prefs()` 负责读写；`Supervisor` 新建 runtime 时 seed，`set_model` / `set_thinking_level` 成功后落盘。重启 PiCore 或重新登记项目后，模型与思考等级不再退回默认值；未知模型名在重放时跳过并记审计，不阻塞启动。本次会话内仍以 pi 的 `get_state` 回读值为准。
- **Plan 模式事后校验（GAP-2 收口）**：Plan 模式在 pi 侧只是 prompt 文本前缀，模型仍可能「嘴上答应、手上照改」。新增 `workspace.worktree_change_paths()`（解析 `git status --porcelain`，rename 取箭头后新路径，非 git 返回空集），`supervisor` 在 `prompt` 进 Plan 分支时记下开轮基线，`_finish_turn` 出锁后做差集：有新增路径就广播 `event{event:"plan.violation", payload:{count, paths}}` 并记一条 `action="plan.violation"` 审计。基线里已有的脏文件不算本轮违规；探测回调失败只跳过校验，不影响当轮。
- **检查点回退的未跟踪文件边界（已知问题补提示）**：`checkpoint_restore` 返回值与 `checkpoint.restored` 广播新增 `untrackedCount`（路径不外发、最多 20 条只在 HTTP 返回里），macOS `WorkspaceStore.lastRestoreUntrackedCount` 与 Web `restoreToCheckpoint` 据此提示「另有 N 个未跟踪文件仍在工作区（回退不会删除它们）」，不再让用户以为工作树被完整还原。
- **协议**：`protocol/bridge.schema.json` 的 `event` 枚举补 `checkpoint.deleted` / `checkpoint.restored` / `plan.violation` 三项（此前服务端会发、schema 未收录）；`docs/PROTOCOL.md` 同步说明 Plan 事后校验、`plan.violation` 载荷与 `settings.sessionPrefs` 重放规则。

### 测试（收口第三批）

- `picore/tests/test_workflow_ops.py` 新增 9 例：未跟踪文件不进快照且回退不删（`untracked` / `untrackedCount` 断言）、`checkpoint.restored` 广播带 `untrackedCount`、Plan 模式本轮改动文件上报 `plan.violation`、开轮前已脏的文件不误报、Plan 模式关闭时不校验、`settings.sessionPrefs` 落盘、重启后重放、未知模型跳过重放。
- `web/tests/model.frames.test.ts` 新增 2 例：`plan.violation` 报出被改文件并重拉改动列表、只给数量时也有可读文案；`model.actions.test.ts` 新增「检查点回退」3 例（带未跟踪提示并重拉、无残留时提示简短、409 落 `restoreConflict` 不弹 toast）。
- `macos/Tests/PiMacKitTests/WorkspaceCheckpointConflictTests.swift` 新增 2 例：回退成功后 `lastRestoreUntrackedCount` 落服务端报数、老服务端不带 `untrackedCount` 时回落 0。
- 当前基线：picore `428 passed / 4 skipped`，macOS `Executed 101 tests, 0 failures`，Web `373 passed (23 files)`，`npm run build` 成功，全部 src 语句 79.28% / 分支 81.54% / 函数 83.56% / 行 79.28%。

### 新增（收口第四批）

- **pi 版本门禁（`PI_VERSION_UNSUPPORTED` 落地）**：新增 `picore/picore/pi_version.py`。`Supervisor.start()` 在 spawn 之前把 `resolve_pi_argv()` 的可执行前缀接 `--version` 探一次版本，要求 `>= 0.74` 且主版本 `<= 1`，否则抛 `PI_VERSION_UNSUPPORTED`（503，`details` 带 `version` / `requirement`）、置 `last_error`、记一条 `action="pi.version.reject"` 审计。此前这个错误码只有枚举没有抛出点，版本不匹配时的表现是「对话永远 busy」而不是明确报错。版本串解析不出时放行（包装脚本 / 自编译版很常见），交给 `PI_NOT_FOUND` / `PI_SPAWN_FAILED` 报。
- **协议事件名 ↔ 三端实现校验**：新增 `scripts/check-event-coverage.mjs`（含 `--self-test`），读 `protocol/bridge.schema.json` 的 `event` 枚举，比对 picore / web / macOS 三端的字面量，并把 `agent_end` / `message_start` / `message_end` / `session_created` / `session_switched` 这类服务端内部别名、`agent_ready`（fake_pi 就绪信号，picore 折成 `pi.ready` 广播）登记为例外；`CLIENT_REQUIRED` 里的 9 个事件要求两端都接。接入 `scripts/check-all.sh`。
- **Web 覆盖率加入判定**：`web/scripts/coverage-baseline.mjs` 增 `--check` / `--update`，水位落 `web/coverage-baseline.json`（整体 + `PermissionCard` / `Composer` 两个重点组件，四口径）。`--check` 只拦相对基线的明显回退（整体容差 0.3 个百分点、单组件 1.0），明显升高则提示 `--update`；`check-all.sh` 在覆盖率摘要存在时把该判定计入 rc。不写 istanbul 硬阈值：写死一个数字只会被顺手调低，改动没有 diff 可 review。

### 测试（收口第四批）

- `picore/tests/test_pi_version.py` 新增 24 例：版本串解析（`0.74` / `0.74.1` / `fake-pi 1.0.0 (pi --mode rpc emulator)` / `v2.3.4-beta.1` / 解析不出）、支持面边界（0.73 拒、0.74 放、1.x 放、2.x 拒）、`executable_prefix` 砍掉 `--mode rpc`、`probe_version` 读 fake_pi 输出、探测失败放行、`Supervisor.start()` 在 spawn 前拦住（`spawn_count == 0`、`last_error` 落码、审计有 `pi.version.reject`）、支持版本正常启动并回填 `pi_version`。
- 计数更新：`README.md` / `README.en.md` / `AGENTS.md` / 本文件统一为 pytest `428 passed / 4 skipped`、macOS `Executed 101 tests, 0 failures`、Web `373 passed (23 files)`。

### 已知未闭环

- **GAP-2（剩设计缺口）**：Plan 模式仍是 prompt 文本约束，pi 侧没有原生只读模式；`steer` 前缀与事后校验已补，能做到「改了必报」，但做不到「改了必拒」。
- **发布动作**：仓库至今未打过 tag，0.4.3 的改动全部并在这一个未发布版本段里；打 tag 与版本自增按发布流程另行处理。

## [0.4.2] - 2026-12-21

按 `docs/ACCEPTANCE_REPORT.md`（针对 `3d79123` 的验收报告）逐条核实后修复。报告结论成立：核心链路可用，但存在跨项目串话、发送失败无反馈等用户可见缺陷，且收件箱 / worktree 的手机端入口与崩溃清除入口缺失。

### 修复

- **BUG-1 跨项目串话**：`AppModel` / Web `model.ts` 新增 `lastPromptProjectId`，`canRetryLastTurn` 只在「最近一次 prompt 属于当前项目」时成立，切换项目即清空 `lastPromptText` / `lastPromptProjectId`；避免在 A 项目出错后切到 B 项目，点「重试本轮」把 A 的 prompt 发进 B。
- **BUG-2 steer 失败无反馈**：macOS `sendPrompt` 的 steer 分支改为先本地回显、失败时用新增的 `SessionStore.discardLocalUserMessage(_:)` 撤回（仅允许撤 `local-user-` 前缀），并把原文退回输入框、toast 提示。
- **BUG-3 Web 发送失败无法重试**：`model.ts` 在 prompt / steer 失败时撤销本地回显并点亮 `canRetryLastTurn`；新增 `hasRetryablePrompt()` 统一判断，`retryLastTurn()` 无可用输入时明确拒绝。
- **BUG-4 崩溃双通知**：`turn.ended` error 分支置 `turnErrorNotified`，`pi.exit` 分支据此跳过重复通知，末尾复位；两端一致。
- **BUG-5 `git_commit(paths=...)` 连带提交**：`workspace.git_commit` 在 `paths` 非空时改用 `git commit -m <text> -- <rels>`，判空也改为 `git diff --cached --quiet -- <rels>`，不再把暂存区里其它文件带进提交。
- **BUG-6 检查点回退无冲突保护**：`checkpoint_restore` 新增 `force: bool = False`，工作区不干净时抛 `GIT_WORKTREE_DIRTY`（409，details 带 `checkpointId` / `count` / `paths`）；`POST /api/checkpoints/restore` 透传 `force`。~~macOS 变更页据 409 提示「有未提交改动，确认覆盖后再回退」。~~ **该行的 409 文案当时并未真正实现，变更页只弹一条错误、无法覆盖重试；0.4.3 已补上两端确认入口（见 `[0.4.3]`）。**
- **BUG-7 `worktree_add(path=...)` 路径越界**：自定义路径必须位于项目父目录之下（按 `os.path.realpath` 比较），否则 `BAD_REQUEST`。
- **BUG-8 Web 会话搜索并发覆盖**：`refreshSessions` 用单调递增 `sessionsRequestSeq` 只接受最新一次响应（含 catch 分支），慢网络下旧关键词不再覆盖新结果。
- **BUG-9 Web `setPlanMode` 不回滚**：乐观更新时记 `pendingPlanMode`，收到 `error` 时按它回滚 `planMode`，`session.state` 到达即清空待定标记。
- **BUG-10 macOS 未连接时静默无响应**：`AppModel` 新增 `requireBridge()`，`selectModel` / `cycleModel` / `setThinkingLevel` / `cycleThinkingLevel` 未连接时 toast 提示；`setPlanMode` 失败回滚开关。
- **BUG-11 检查点 label 截断**：`supervisor.prompt` 的 label 由「首行前 80 字」改为「空白折叠后前 120 字」，长标题不再被 `%(subject)` 从换行处截断。
- **BUG-12 收件箱口径**：`GET /api/inbox` 新增 `counts{permissions,crashed,busy}`，`count` 明确为 permissions + crashed，`busy` 仅作状态展示。

### 新增

- **崩溃 runtime 显式重启（GAP-4）**：`supervisor.restart(reason=)` + `POST /api/runtimes/restart`（写命令，`PROJECT_NOT_FOUND` / `AGENT_BUSY` 分别 404 / 409），macOS 侧栏收件箱改为菜单，逐项「重启 <项目>」；Web 顶栏新增崩溃告警条与一键重启按钮。
- **收件箱 Web 入口（GAP-3 部分）**：`web/src/lib/http.ts` 新增 `fetchInbox` / `restartRuntime`，`model.ts` 新增 `inbox` 状态与 `refreshInbox()`，bootstrap 后自动拉取。
- **Web 通知改用 ServiceWorker（GAP-1 部分）**：`notify()` 优先走 `navigator.serviceWorker.getRegistration().showNotification()`，不可用时回退构造函数，改善移动端后台通知不生效的问题。
- **测试**：`test_workflow_ops.py` 新增 7 例（commit paths 收窄与判空、worktree 路径越界与合法路径、检查点脏工作区拒绝、inbox `counts` 口径、崩溃后重启恢复、未知项目重启 404）；`web/tests/inbox.test.ts` 新增 5 例（收件箱整形与缺字段兜底、重启请求形态、`AGENT_BUSY` 抛 ApiError）。当前基线：picore 382 passed / 4 skipped，macOS 93 tests，Web 145 passed。

### 已知未闭环

- **GAP-2**：Plan 模式仍是 prompt 文本约束，非 pi 原生模式。
- **GAP-3 剩余**：Web 端 worktree 工作台入口未实现（收件箱已补）。
- **GAP-5**：Plan 模式 / 模型 / 思考等级不持久化，新会话回到默认值。

## [0.4.1] - 2026-12-10

### 新增

- macOS 设置面板新增「本机 Token」区块：直接读取 `~/Library/Application Support/PiMac/token` 并展示，提供一键复制到剪贴板，免去手动翻文件。token 仍只落在该 0600 文件与环境变量中，不写入 `state.json`、不进日志。

## [0.4.0] - 2026-12-03

### 新增

- **macOS 端「会话回收站」窗口**：独立窗口（菜单「会话回收站…」/ `⌘⇧T` / 侧栏垃圾桶按钮），只读 + 清理。列出 `_trash` 内条目（文件名、完整路径、大小、时间），顶部显示条目数 / 占用 / 最旧 / 最新与当前限额（512 MiB、500 条、30 天），超限时给出橙色提示并说明超的是哪一项。清理链固定为「预览清理（`dryRun`，磁盘无任何变化）→ 二次确认 → 确认清理」，真删按钮在拿到预览结果前保持禁用。新增 `TrashEntry` / `TrashStats` / `TrashCollectResult` 等模型与 `PiCoreHTTPClient.trash()` / `collectTrash()`、`WorkspaceStore.refreshTrash()` / `previewTrashCollect()` / `collectTrash()`、`AppModel` 同名三方法；后端接口与阈值沿用 `GET /api/sessions-trash`、`POST /api/sessions-trash/collect`，**未改后端**。
- 新增 `TrashModelsTests`（6 例）：`items` / `stats` / `collect` 解码；`overLimit` 字段缺失时客户端按限额自行判定（避免旧服务端把超限读成健康）；`dryRun` 缺失时按预览处理（宁可多一次确认，也不把未知结果当成已删除）。

### 变更

- **分享改为本地导出**：`POST /api/sessions/{id}/share` 与 WS `share_session` 默认只把会话 HTML 导出到本机（返回 `path` 与 `uploaded: false`），上传 GitHub secret gist 必须由调用方显式传 `upload: true`。macOS 侧撤掉「分享为 gist（会先导出）」右键项及其调用链（`SessionShareResult`、`PiCoreHTTPClient.shareSession`、`WorkspaceStore.shareSession`、`AppModel.shareSession` 一并删除），导出项提示语改为「导出到本机，自行通过微信 / 邮件发送」。与 `docs/IMPLEMENTATION_PLAN.md` §5「`/share` 不纳入 v0.1 命令面板（与"无第三方中继"冲突）」对齐。
- 新增 `test_share_session_defaults_to_local_export` 与 REST 侧默认导出断言，守住「默认不上传」，避免客户端误调就把会话传到境外。

### 修复

- **重命名后会话列表不刷新**：pi 的 RPC `set_session_name` 只改进程内存态，未 flush 的会话不会落盘（pi 的 `SessionManager._persist` 要求文件里已有 assistant 消息才写盘，否则 `flushed=false`），而列表标题是从 `.jsonl` 读出来的，重命名因此永远显示旧名。修复分两处：① `POST /api/sessions/{id}/rename` 在调用 runtime 后补一次 `SessionStore.append_session_name`，按 pi 官方格式往会话文件末尾追加 `{"type":"session_info","name":...}`，响应新增 `persisted` 字段（`written` 表明是否真的写了盘）；② `SessionStore` 读取侧新增 `_read_tail`（从文件尾向前读、256 KiB 窗口、丢弃被切断的首行），不再只读头部 `_read_head`——真实会话几乎必然超过 20 行，只读头部等于永远看不到重命名。`_apply_session_name` 取尾部**最后一条** `session_info` 覆盖标题，空名称表示清空标题并回落到 sessionId。补充 `tests/test_session_title.py`（6 例）覆盖「头部窗口之外的改名可见」「多条 session_info 后者胜」「空名清空」「无改名保持 sessionId」「短会话头部改名」「回收站文件仍被排除」，`test_session_branching.py` 同步补断言。

### 计划中

- 补齐三端协议一致性的自动交叉校验（目前只有 Python 侧 `test_schema.py` 在守）。
- 提升 Web 组件层测试覆盖，并引入覆盖率门槛。
- 评估签名 / 公证 / DMG 打包，改善「下载即用」体验。

## [0.3.5] - 2026-12-02

### 新增

- **来自手机的消息广播**：新增 `message.user` 帧（`text` / `imageCount` / `origin` / `originLabel` / `at` / `steer`）。服务端先把 `message.user` 广播给全部客户端，再广播 `turn.started`；本机发起的 prompt 由服务端帧接管回显，工作副本据此判定来源（`mac` / `pwa` / `cli` / `api` / `unknown`），配对设备名作为 `originLabel`。macOS 侧非本机来源的消息带 iphone 图标与「我 · 来自手机」标签，同一 `messageId` 幂等合并（`SessionStore.adoptExternalUserMessage`）。
- **控制面命令**：补齐 `control` 命令族（`get_state`、`set_model` / `cycle_model`、`set_thinking_level` / `cycle_thinking_level`、`set_session_name`、`export_html`、`get_session_stats`）与对应广播帧 `session.state` / `session.renamed` / `session.exported`，Web 端 `protocol.ts` 同步并入 `ServerFrame`。
- **Markdown 渲染与回复复制**（0.3.4）：对话区支持 Markdown（流式期间不做逐帧全量解析），回复正文提供复制按钮。

### 修复

- **会话从列表里消失**：会话扫描只认 `sessions/<slug>/<id>.jsonl` 的一种布局，其他布局的项目切回来就看不到会话。改为兼容 `sessions/<slug>/*.jsonl`，按 `id` 递归定位与读取转录；项目列表为空时保留已登记会话并自动恢复（`sessions.py`、`SessionStore`）。
- **界面卡在「处理中」**：`flush` 与 `turn.ended` 改为同锁，避免迟到 delta 把客户端重新置为流式；客户端丢弃 `turn.ended` 之后的迟到增量，并拒绝无 `sessionId` 的转录回包覆盖当前会话。
- 同项目重复选中不再 `reset` 视图（原实现每次点击都清空对话再重拉）。

### 变更

- `protocol/fixtures/messages.json` 按新 schema 重新生成（50 条），与 `bridge.schema.json` 保持一致。
- 打包脚本 `deploy/make_app_bundle.sh` 默认 patch 自动 +0.0.1 并写回 `picore/picore/__init__.py`，`--version` 可手动覆盖且不写回。
- **版本号收口**：`config.py` 的 `SERVER_VERSION` 不再硬编码，改为派生自 `__version__`；Swift 侧两处 `clientVersion` 合并为一个常量。新增 `scripts/check-version.mjs` 把「真源 ↔ 各派生落点」纳入门禁（`check-all.sh` 与 pre-commit 都会跑）。
- CI：macOS runner 由已退役的 `macos-14` 迁到 `macos-15`；web job 的 Node 由 20 升到 22（jsdom 31 / undici 8 用到 Node 22 的 zlib 接口，Node 20 上 vitest 在收集阶段直接崩）。
- e2e：`result` 与 `turn.ended` 的先后顺序按协议不保证，用例改为收到 `result` 再退出（CI 慢 CPU 上曾因两条通道交叉偶发失败）。
- **文档对齐代码**：`docs/PI_RPC.md` 修掉两处会误导人的旧结论——§0 前提不再写「真实 pi 本机不可用、从未实测」（0.3.1 已用 pi 0.74 联调），§2.2 不再写「一轮结束只认 `agent_settled`、这是最高风险的未验证假设」（现已同时认 `agent_end`）；§1 命令表从 7 条补全到 20 条，事件表改成 ✅ 实测 / ⚠️ 仅 `fake_pi` 两档标注。`AGENTS.md` 与两份 README 的用例数改按实测（Python 342 passed + 4 skipped / macOS 81 / web 126），「已知缺口」段重写；`EVENT_TYPES` 补 `agent_end`。

## [0.3.1] - 2026-12-02

### 新增

- **token 用量展示（对齐 pi TUI footer）**：新增 `usage.message` / `usage.session` 两帧。每条 assistant 消息头部显示 `↑输入 ↓输出 R缓存读 W缓存写 $成本` 与模型名；输入框下方状态行显示会话累计与上下文占用（形如 `↑13k ↓77 · 上下文 13k/131k（10.1%）`）。数据直接取 pi 的 `message.usage`，不做二次换算；`contextTokens` 取最近一次请求的 prompt 体量，不是历史累加。
- **自定义 provider：阿里云百炼 Token Plan**（注册表第 22 家）。键名 `BAILIAN_API_KEY` 由 `~/.pi/agent/models.json` 的 `apiKey` 引用环境变量生效，PiMac 只负责注入；探活打 `token-plan.cn-beijing.maas.aliyuncs.com` 的 OpenAI 兼容端点。刻意不收 `BAILIAN_BASE_URL`（pi 读 models.json 的 `baseUrl`，不读环境变量）。
- **错误信息可复制**：统一 `ErrorNotice` 组件，错误文本可选中，并提供「复制」按钮；覆盖对话区、输入框上方与设置页同步失败三处。
- **Enter 即发送**（Shift+Enter 换行），输入框占位文案同步更新。
- 状态行显示本轮进度：`pi 正在思考…（已 12s）` / `正在输出…（已 12s）` / `pi 正在思考或执行工具…（已 20s · 静默 9s）`。

### 修复

- **真实 pi 联调的三处缺口**（此前测试全部跑在 `fake_pi` 替身上，真实 `pi --mode rpc` 从未联调）：
  - **就绪握手**：pi 的 rpc 模式启动后不主动输出任何帧，PiCore 只等 stdout，双方互等到 `spawn_timeout` 后误报 `PL_SPAWN_FAILED: pi 在 20s 内未就绪`。改为 spawn 后主动发一条只读 `get_state`，响应在 `PiProcess` 内部消费（`rpc/process.py`）。
  - **`prompt` / `steer` 字段名**：pi 协议要求 `message`，PiCore 发的是 `text`（`rpc/commands.py`）。
  - **turn 收尾与增量外形**：pi 的末尾是 `turn_end → agent_end`（没有 `agent_settled`，那是 `fake_pi` 自造的），增量在 `assistantMessageEvent.delta` 而不是 `delta`（`rpc/supervisor.py`、`rpc/events.py`）。
- **多轮消息被整段丢弃**：真实 pi 的事件不带 message id，此前统一落成 `message-unknown`；而 `seq` 每轮从 1 重算，客户端按 messageId 记录 `highestSeq` 去重，于是第二轮起的所有增量都被判为重复丢掉（现象：第一条能回，之后发什么都没反应）。改为按轮次生成 `<turnId>-assistant`。
- **界面不刷新的根因**：`AppModel` 只广播自己的 `objectWillChange`，`SessionStore` / `WorkspaceStore` 的变更没有转发，流式增量进了 store 但 SwiftUI 从不重绘（现象：消息发出去了、日志里也有回复，界面静止不动）。`AppModel` 现订阅两个子 store 并转发。
- **流式渲染卡顿**：流式期间不再逐帧做 Markdown 全量解析（原为 O(n²)）、折叠的思考内容不参与布局、自动贴底改为 150ms 节流且不带动画（原实现每帧一次 `withAnimation`，动画在主线程排队叠加）。
- **保存密钥误报「密钥值格式不受支持」**：客户端要求"值必须等于裁剪后的值"，从控制台复制的 key 带尾随换行就被判 `errSecParam`，而服务端本就会 `strip()` 后收下。改为先裁剪再入库，并拒绝内部含控制字符的值。
- 断线恢复后清除过期错误提示，不再出现「已连接」与「连不上」并存。
- provider 探活端点表补充百炼，`PROVIDERS` 由 21 家增至 22 家（文档、README、测试同步）。

### 变更

- `docs/PROTOCOL.md` 与 `protocol/bridge.schema.json` 补充 `usage` 消息族（`usage.message`、`usage.session`）。
- `.gitignore` 收录本机临时产物目录 `temp/`。

## [0.3.0] - 2026-12-01

### 新增

- **测试连接（探活）**：设置面板「API Key」输入框下方新增「测试连接」按钮。输入框有值就用输入值验一次（不写钥匙串），为空则测 PiCore 内存里已存的那个；结果按 `verified` / `rate_limited` / `unauthorized` / `no_models_api` / `unsupported` 等结论分色渲染，并附端点、HTTP 状态码与耗时。
  - 后端：`POST /api/secrets/probe`（`picore/picore/api/http.py`、`app.py` 的 `probe_secret`），由 `picore/picore/probes.py` 覆盖 18 家 provider 的模型列表端点；8 秒超时、响应体截断 64 KiB，不跟随重定向，**只验密钥、不产生模型调用费用**。
  - 判定口径：`verified` / `rate_limited` 视为可用；`unauthorized` / `server_error` / `unreachable` / `blocked` 为失败；`no_models_api` / `unsupported` 明说「判定不了、不等于密钥无效」，不做无证据的结论。
  - 安全：明文只出现在请求体与出站请求头，不进响应体、日志与审计（审计只记键名、结论、状态码）；新增 `SecretStore.probe_value` 只服务于探活，与面向 UI 的 `plain_value` 分工。
  - 客户端：`PiCoreHTTPClient.probeSecret(name:value:)`、`AppModel.probeAPIKey(name:value:)`、`SettingsView` 结果行；输入一改即作废旧结论。
- **测试**：`picore/tests/test_probe.py`（22 项，端点表完整性、各 outcome 判定、认证头摆放、三闸门、明文不落盘）、`macos/Tests/PiMacKitTests/SecretProbeTests.swift`（回执解码 6 项）。
- **文档**：`docs/PROVIDERS.md` 新增「6. 测试连接（探活）」；`README.md` 端点表与安全表补齐 `POST /api/secrets/probe`。

## [0.2.0] - 2026-12-01

首个公开快照。

### 新增

- **PiCore 桥接服务**：把 `pi --mode rpc` 封装成带认证的本地 HTTP + WebSocket 服务，提供会话管理、流式对话、权限审批与文件只读浏览。
- **Provider 注册表**：按 provider 声明区分密钥型与配置型，密钥注入由注册表驱动，新增 provider 不再改散落的判断分支。
- **macOS 原生客户端**：SwiftUI 窗口、会话列表、流式渲染、权限卡片、Diff 查看、设置面板按 provider 注册表渲染、登录项开关、应用图标接入打包链路。
- **手机端 PWA**：连接 PiCore、会话切换、流式对话、权限审批、Diff 与文件只读浏览。
- **协议单一真源**：`protocol/bridge.schema.json` 定义全部消息与字段，三端共用。
- **质量门禁**：`scripts/check-all.sh` 一键跑架构约束、基线增长、重复代码、文档符号引用、安全规则与三端测试。
- **文档**：需求与实现计划、协议说明、Provider 说明、复核清单、人类验收清单。

### 安全

- 子进程环境改为白名单透传，不再整份继承宿主环境变量。
- 令牌按整串比对，不做前缀匹配。
- 会话路径加固，钉住软链逃逸与目录穿越。
- Markdown 链接走协议白名单，补 XSS fixture。
- 配对流程改为按码计数并回收对象，抑制暴力尝试。
- 文件操作走 `_trash` 并统计容量，不做不可逆直删。
- 配置写入原子替换并保留 `.bak`。

### 变更

- 文档中的代码位置引用由行号改为符号名，避免代码改动后锚点失效。
- 仓库移除被误跟踪的 Python 打包生成物，补充 `.gitignore` 规则。

### 已知限制

- 无代码签名与公证，分发产物为 ad-hoc 签名，他人下载后会被 Gatekeeper 拦截，需要手动放行。
- `web/` 单测侧重 `lib/` 与 `state/` 纯逻辑，React 组件覆盖有限且无覆盖率门槛。
- Swift 侧无静态安全规则（semgrep 对 Swift 支持有限），依赖 `swift test` 与架构检查。
- 依赖 `pi` 二进制的存在，需自行安装并确保可执行。
