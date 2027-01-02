# PiMac 工程约束

本文件是 agent 的入口规则，**不是文档**：里面每一条都对应一条会失败的检查。
违反约束时不要改规则、不要加豁免、不要 `--no-verify`，先看成败原因。

需求与目录意图的真源是 `docs/IMPLEMENTATION_PLAN.md`（尤其 §2「实现铁律」）。本文件只是把其中可机检的部分变成了脚本。

## 必须遵守

1. **视图层不碰进程**：`macos/Sources/PiMacApp/**` 不得出现 `Process(` / `Pipe(` / `killpg`。进程由 PiCore 侧管。
2. **PiMacKit 不碰 UI**：`macos/Sources/PiMacKit/**` 不得 `import SwiftUI` / `AppKit`。Kit 必须能靠 `swift test` 在无窗口环境下验证。
3. **核心逻辑不碰 HTTP 框架**：`picore/picore/**`（除 `api/`、`app.py`、`__main__.py`）不得 `import fastapi`，也不得反向 `from .api import ...`。依赖方向只能是 api → core。
4. **前端传输只在 state 层收口**：`web/src/components/**`、`web/src/hooks/**` 不得 import `bridge/*` 或 `lib/http`；网络错误归一化在 `state/model.ts` 之外不做。
5. **lib 是叶子**：`web/src/lib/**` 不得反向 import `state/` / `hooks/` / `components/`。
6. **协议字段只有一处定义**：`protocol/bridge.schema.json`。新增消息或字段先改 schema，再改三端；不得在 Swift/TS/Python 里各写一份字段名。
7. **路径校验在服务端**：前端只做辅助，`realpath` + 项目根前缀判定必须在 PiCore。
8. **配置写入走原子替换 + `.bak`**：直接覆盖 `state.json` 或 `~/.pi/agent/settings.json` 属于 bug。
9. **venv 只能用系统解释器建**：`picore/.venv` 曾软链到 agent 运行时的版本化目录（10508），运行时升级后整个目录消失，pytest 直接报 `No such file or directory`。重建用 `cd picore && /opt/homebrew/bin/python3.11 -m venv .venv && ./.venv/bin/python -m pip install -e '.[dev]'`。
10. **不得放宽架构基线**：`scripts/arch-baseline.json` 是棘轮基线，只许减少。想加条目请先解释为什么不能改代码。
    > 现状：该文件**当前不存在**——`scripts/check-arch.mjs` 用 `fs.existsSync` 判断，缺失即按空基线 `{}` 处理，所以 `--strict` 全绿。这是"还没有存量违规"的记录形式，不是"文件内容为空"。不要因为找不到文件就新建一个空 JSON：一旦落盘，`check-baseline-growth.mjs` 就会把它当成既成基线。
11. **版本号只有一个真源**：`picore/picore/__init__.py` 的 `__version__`。其余落点（`pyproject.toml`、两份 README 的 badge、`docs/PROTOCOL.md`、Swift `BridgeConfiguration.clientVersion`）都是派生，`config.py` 与 `BridgeClient.swift` **不得**出现第二个版本字面量。改版本跑 `node scripts/check-version.mjs`，不要手改多处。

## 提交前必跑

```bash
node scripts/check-version.mjs            # 版本号派生落点与真源一致
node scripts/check-arch.mjs --diff        # 只查本次改动 + 未跟踪文件（秒级）
node scripts/check-baseline-growth.mjs    # 基线只许减少
node scripts/check-dup.mjs --report-only  # 重复代码（初期只报告）
node scripts/check-test-gap.mjs            # 测试缺口：哪些源文件在测试里没被直接引用（只报告）
semgrep --config semgrep/pi-guard.yml --severity ERROR --error --quiet   # 安全规则，只拦 ERROR
```

`--warning` 不是合法参数（exit 2），别用它来放宽。"只拦 ERROR" 只能是 `--severity ERROR --error`；想把规则调成 WARNING 来让门禁变绿，等于改判据，不允许。

按语言各跑一次，改哪端跑哪端（三端都动就都跑）：

```bash
cd picore && .venv/bin/python -m pytest -q          # 463 个用例（456 passed + 7 skipped），全绿
cd macos && swift build && swift test               # 133 个用例
cd web && npx tsc --noEmit && npx vitest run        # 463 个单测 / 32 个文件
```

## L0 自检闭环（commit 后自动跑全量）

`scripts/git-hooks/post-commit` 在每次提交后跑 `bash scripts/check-all.sh`（版本号一致性、架构、协议 fixtures、文档引用、基线、semgrep、pytest、swift test、tsc、vitest，约 45 秒）。没全绿就 `git reset --soft HEAD~1` 把这次提交撤掉，改动全部留在暂存区，修好重新 commit 会自动再跑一遍——"跑全量"从此不靠人记得，而是每次提交必然发生。

- **被回滚不是事故，是正常回路**：脚本会打印日志路径，照着改，再提交。
- `PIMAC_SKIP_L0=1 git commit ...` 只等于"跳过验证"，不等于"通过验证"；真用了要在提交说明里写清为什么。
- **rebase 进行中、以及合并提交（多 parent）不做自动回滚**，只报错：这两类 HEAD 一动就容易把别人的工作拆散。别指望 hook 帮你收尾，自己处理完再提交。
- 生效前提是 `git config core.hooksPath scripts/git-hooks`（当前仓库已配置；换机器 clone 后要重新设一次）。

## 答四问

改完必须回答，不要写「已检查没问题」这种空话：

1. **复用**：这段逻辑仓库里有没有现成的？复用了哪个（写路径），没有为什么不复用一个新抽象。
2. **架构假设**：你假设了谁负责什么？如果上游行为变了，这条假设会不会静默失效。
3. **破坏性变更**：签名/返回语义/错误码有没有变，调用点都改了吗（`grep` 证据）。
4. **最可能失败路径**：哪一步最容易在真实环境不成立（缺 pi 二进制、tailscale、TCC、端口占用……），失败时用户看到什么。

## 已知缺口（不要假装有覆盖）

- **测试缺口当前为 0**：`node scripts/check-test-gap.mjs` 报 0 个未覆盖源文件——`WebSocketOpenCenter`（握手闸门三条出路）与 `BridgeEvents`（连接态文案、退避抖动边界）已补直接测试共 17 例；另 7 个纯数据模型/薄封装在 `scripts/test-gap-allow.json` 里写明「谁替它验的」。数量以实跑为准，别把这里当常数；口径见 `docs/AI_QUALITY_RULES.md` §2。
- **Web 组件覆盖仍不厚**：`web/tests/` 32 个文件 463 个用例，`lib/` 与 `state/` 的纯逻辑已较密，UI 层覆盖首屏、聊天渲染、连接表单、文件/改动/检查点/工作树四页签、会话抽屉、行内 Markdown、用量面板、回收站与后台任务面板；但 sheet 内二级交互仍有盲区，且只出覆盖率报告、不设 thresholds 门槛。
- **Swift 侧只有 `swift test`（133 个用例）+ 架构检查**：没有 semgrep 规则（semgrep 对 Swift 支持差）。视图层行为（含侧栏右键菜单、各类 sheet）靠人工点击验证，没有 UI 自动化。
- **协议一致性只是单侧报警**：`schema ↔ fixtures` 有硬门禁（`scripts/gen-protocol-fixtures.mjs --check`，CI 与 `check-all.sh` 都跑）；但 `schema ↔ 三端实现` 仍靠 Python 侧 `test_schema.py` / `test_schema_fixtures.py` 与三端各自的 fixture 契约测试，没有"三端对同一 fixture 输出逐字段一致"的交叉断言。**已评估不做**：文本比对误报率高（157 个必填字段实例里 TS 缺 10、Swift 缺 5，逐条查都是合法省略——`clientKind` 在 `client.ts` 字面量里、`setPlanMode.enabled` 是函数参数），行为级比对要三端各自导出规范化 JSON（Swift 需模型补 `Encodable`、TS 需运行时归一化层），成本远高于收益。理由与数据见 `docs/AI_QUALITY_RULES.md` §4。
- **pi 真机覆盖有限**：`picore/tests/test_real_pi.py` 默认 skip（需 `PIMAC_REAL_PI_BIN`）。0.3.1 用 pi 0.74 联调过主链路（就绪、`prompt`/`steer`、增量、turn 收尾）；2027-01-01 GitHub Actions `real-pi` workflow 用 pi 1.12.0 + 百炼自定义 provider（`PI_MODELS_JSON`）跑通全量，结果 3 passed / 1 skipped（权限往返该配置未触发故 skip）；2027-01-02 新增控制面用例、会话操作用例（`test_real_pi_control_plane_session_ops`）与本机 PiCore 集成用例（`test_real_pi_picore_session_switch`）在 pi 1.10.0 实测覆盖 `get_state` / `get_available_models` / `get_messages` / `get_session_stats` / 思考等级 / 会话命名 / `set_model` / `get_fork_messages` / `new_session` / `switch_session` / `abort`（空闲）/ `cycle_model` / `cycle_thinking_level` / `export_html` / `fork` / `clone`，以及 `compact` 拒绝路径（并修正 `switch_session` 必须传 `sessionPath`、`new_session` 需回读 `sessionId`，统一真实 pi 会话 header id 与文件名布局）；仍只有 `fake_pi` 证据链的主要是 `compact` 成功压缩（需长上下文模型轮次）、`extension_ui_response`（依赖触发权限）与多数事件，逐项状态见 `docs/PI_RPC.md` 的 ✅ / ⚠️ 标注。
- **pi 版本门禁已落地，但只对可解析版本生效**：`Supervisor.start()` spawn 前走 `pi_version.ensure_supported`（`>= 0.74` 且主版本 `<= 1`，不支持则 503 `PI_VERSION_UNSUPPORTED` 并写 `last_error` 与审计）；`pi --version` 解析不出（包装脚本、自编译版）时**放行**，交给 `PI_NOT_FOUND` / `PI_SPAWN_FAILED` 报；真实 pi 已实测 0.74、1.10.0（本机）与 1.12.0（CI）。
- **后台任务为 PiCore 本地扩展契约（B5）**：真实 pi 1.x 仍无后台任务 RPC，因此由 `picore/picore/tasks.py` 直接管理子进程（argv 直传不经 shell，输出只留尾部 64 KiB，生命周期随 PiCore 进程、重启清空），经 `/api/tasks` 与 `event:task.updated` 暴露；UI 入口受 `hello.ack.capabilities.backgroundTasks` 门控。
- **打包与分发没闭环**：本机无代码签名身份，只能 ad-hoc 签名，不能正式签名 / 公证 / 出 DMG，「下载即用」未成立。
- **CI 有分支保护，且已强制 PR**：main 已设保护——必需检查 `gates` / `semgrep` / `picore` / `swift` / `web`、禁止强推、禁止删分支、`enforce_admins=true`，并已启用 Require a pull request（`required_approving_review_count=0`），管理员也不能直接 push main。改法：从 main 切功能分支 → commit（post-commit 自动跑 L0）→ push 分支 → 开 PR → 等 5 个 check 全绿 → merge。合并后本地 `git checkout main && git pull`。本地门禁仍是 pre-commit + `bash scripts/check-all.sh`。

## 靠人守的部分（写不成检查，但比检查更贵）

上面 1–11 条全部有脚本兜底。还有三件事没有检查能兜，只能靠流程，接任务前先读 `docs/AI_QUALITY_RULES.md`：

1. **改动前定验收**：目标 / 不做 / 可观测入口 / 断言位置 / 初始态 / 失败长什么样，六项里后三项必须填到具体文件与用例名。填不出来说明还没想清楚，先别写代码。
2. **新断言必须红过一次**：改坏实现跑红，保留 FAIL 行才算验过；只绿过一次的用例不算证据。
3. **规则会过期**：模型换代后做消融测试，挡不住的错就删规则，并在 `CHANGELOG.md` 留痕，别只增不减。

