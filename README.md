# PiMac

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](./LICENSE)
[![Platform](https://img.shields.io/badge/platform-macOS%2014%2B-lightgrey.svg)](./macos/Package.swift)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](./picore/pyproject.toml)
[![Version](https://img.shields.io/badge/version-0.4.4-blue.svg)](./CHANGELOG.md)

[English](./README.en.md) | 简体中文

把 `pi --mode rpc` 这个命令行 Agent 包装成**只在本机可达**的 HTTP / WebSocket 桥，并配一个 macOS 原生壳与一个 Web PWA。
三端共用一份字段级协议（`protocol/bridge.schema.json`），Python 侧是唯一的协议出口。

> 这是面向开发者的本地工具，不是开箱即用的成品：需要自行安装 `pi` 可执行文件，并且当前产物只有 ad-hoc 签名（详见 [docs/DISTRIBUTION.md](./docs/DISTRIBUTION.md)）。

---

## 1. 能做什么

### picore（Python 核心服务，`picore/`）

下表路径**均以 `/api` 为前缀**（WebSocket 是 `/api/ws`；根路径 `/` 与 `/static/*` 由内置静态托管提供，见本节末）。

| 能力 | 入口 | 说明 |
|---|---|---|
| 健康与版本 | `GET /api/health`（免 token）、`GET /api/status`（需 token） | `health` 返回 `status` / `serverVersion` / `protocolVersion` / `mode` / `piBin` / `piAvailable` / `piVersion` / `gitAvailable` / `projects`（计数）/ `sessions`（计数）/ `connections` / `uptime` / `sessionsRoot`；`/status` 在同样字段上把 `projects` 换成运行态列表，另附 `registries` / `pendingPermissions` / `auth` |
| 设备配对 | `POST /api/pair/new`、`/pair/claim`、`/pair/approve`、`/pair/deny`、`GET /api/pair/status/{id}`、`/pair/pending` | 三段式：本机创建配对码 → 手机 claim 出 4 位校验码 → 本机 approve 才发 device token |
| 设备管理 | `GET /api/devices`、`POST /api/devices/{id}/revoke` | token 只存 sha256 摘要（`devices.py` 的 `hash_token`），列表不返回明文 |
| 项目 | `GET /api/projects`、`POST /api/projects` | 项目清单与登记，项目目录即 `pi` 子进程的 cwd |
| 会话 | `GET /api/sessions`、`GET /api/sessions/{id}`、`POST /api/sessions/{id}/delete`、`GET /api/sessions-trash`、`POST /api/sessions-trash/collect` | 会话文件落在 sessions 根目录（`ensure_within` 校验）；删除**只是移入 `_trash` 的软删除**；真正的物理清理由 `collect` 负责，支持 `dryRun` 预览，默认上限 30 天 / 500 条 / 512 MiB（`sessions.py` 的 `TRASH_MAX_AGE_DAYS` / `TRASH_MAX_ENTRIES` / `TRASH_MAX_BYTES`），超限时 `GET /api/sessions-trash` 返回的 `stats.overLimit` 为真 |
| 流式对话 | `WS /api/ws` | 首帧必须 `hello`，服务端回 `hello.ack`（含 `capabilities`）；`stream.delta` 带 `seq`，断线用 `stream.resend` 按 `lastSeq` 续传 |
| 权限卡片 | `GET /api/permissions`、`POST /api/permissions/{id}/answer`、`/close` + `ui.request` / `ui.resolved` 推送 | 同一 `permissionId` 重复到达只复用既有卡片，不重复投递 |
| 模型密钥与 provider | `PUT /api/secrets`、`GET /api/secrets`、`DELETE /api/secrets/{name}`、`POST /api/secrets/probe`、`GET /api/providers` | 22 家 provider 的注册表（`providers.py` 的 `PROVIDERS`，含 1 家自定义 provider：阿里云百炼 Token Plan）；密钥型只回尾 4 位掩码，配置型回明文；`probe` 对单个键发一次只读请求验真伪（`probes.py`），不落盘、不计费。详见 §5.1 |
| 文件浏览 | `GET /api/fs/list`、`/fs/file`、`/fs/excluded` | 单文件上限 2MB（`max_file_bytes`），越界路径拒绝 |
| Git | `GET /api/git/changes`、`/git/diff`、`/git/worktrees`、`/git/branches`、`/git/log`、`POST /api/git/worktrees/remove`、`POST /api/git/checkout` | diff 行数上限 3000（`max_diff_lines`），git 子命令白名单；`checkout` 支持切换或新建分支，工作区有未提交改动（含未跟踪）时返回 409 `GIT_WORKTREE_DIRTY` 拒绝切换 |
| 用量汇总 | `GET /api/usage/summary`、`GET /api/usage/export` | 只读聚合会话 jsonl 的 assistant `usage`（不另建存储，`usage.py`）：今日 / 最近 N 天（1–365 天，默认 30）合计、按模型 / 按日拆分、缓存命中率 `cacheRead / (input + cacheRead)`；`export` 输出 CSV / JSON 附件 |
| 后台任务（B5 扩展） | `GET /api/tasks`、`POST /api/tasks`、`GET /api/tasks/{id}`、`POST /api/tasks/{id}/cancel` + `event:task.updated` | PiCore 本地扩展契约（`tasks.py`，不依赖 pi RPC）：`argv` 数组直传不经 shell、子进程独立进程组、输出保留尾部 64 KiB；取消先 SIGTERM 再 SIGKILL；只读模式拒绝启动/取消；生命周期随 PiCore 进程（重启清空）；UI 入口受 `hello.ack.capabilities.backgroundTasks` 门控 |
| 命令风险识别 | `GET /api/translate/rules`、`POST /api/translate` | 41 条规则表（`picore/picore/translate/commands.json`），输出风险等级与理由，**不执行命令** |
| 审计 | `GET /api/audit` | 每条敏感动作写 `logs/audit.log`（JSONL）：时间、argv、发起端、结果 |

服务端同时也是一台静态文件服务器（`api/static.py`）：`picore/picore/static/` 里有构建产物时，`/`、`/index.html`、`/manifest.webmanifest`、`/sw.js` 优先送 `web/dist` 的内容，`/static/*`、`/assets/*`（Vite 产物）、`/icons/*`（PWA 图标）按同名前缀托管；目录不存在或缺对应文件时才回落到内置自检页，所以 PWA 可以先挂在这台本机服务上装到手机桌面，不必另起前端服务。产物同步用 `bash deploy/sync_pwa.sh`（`--skip-build` 只同步不构建，`--clean` 摘掉产物），同步后需重启 picore 才生效。

### macOS 原生壳（`macos/`）

- `PiMacKit`：纯逻辑包（`BridgeClient` / `SessionStore` / `PermissionCenter` / `WorkspaceStore`），不 import SwiftUI，`swift test` 毫秒级反馈。
- `PiMacApp`：SwiftUI 视图（会话、文件、变更、命令面板、权限卡片、设置面板）。
- 设置面板（菜单「设置…」/ ⌘,）：API Key 只存钥匙串并推给本机 PiCore、「开机自动启动」走 `SMAppService`，失败或需审批时给提示与 launchd 兜底命令（详见 §5）。
- 后台任务窗口（菜单「后台任务…」/ ⌘⇧B，仅在 `hello.ack.capabilities.backgroundTasks=true` 时出现）：列出任务状态 / 退出码 / 输出尾，可启动与取消；窗口本身不碰进程，全部经 PiCore `/api/tasks`。
- 会话回收站窗口（菜单「会话回收站…」/ ⌘⇧T / 侧栏垃圾桶按钮）：只读 + 清理。列出 `_trash` 条目与条目数 / 占用 / 最旧 / 最新，超限时提示超的是哪一项；清理链是「预览（`dryRun`，磁盘无变化）→ 二次确认 → 确认清理」，拿不到预览结果时真删按钮保持禁用。
- 断线重连按 `messageId → 最大 seq` 维护台账，`stream.resend` 按 seq 升序重建正文，避免重复拼接与丢前缀。

### Web PWA（`web/`）

- React + Vite，零依赖 Markdown 渲染（零 KaTeX、零 WebView），`web/src/bridge/client.ts` 复用同一份 WS 协议。
- 界面：连接页（`ConnectScreen`）、对话流（`ChatView` / `Composer`）、会话抽屉、文件、用量面板、会话回收站面板（`TrashScreen`）、后台任务面板（`TasksScreen`，受 `capabilities.backgroundTasks` 门控）、权限卡片、只读模式横幅；模型选择在 `hooks/useModel.ts`，网络错误统一在 `state/model.ts` 归一化。
- 单测在 `web/tests/`（Vitest + Testing Library，jsdom 环境，10 个文件 140 个用例）：断线台账按 seq 重建、Markdown 与链接安全、协议样例、权限卡片、输入框（含 steer 追加 / 模型思考 / Plan / 重试 / 上下文预警）与用量格式化。
- 可装成 PWA：`public/manifest.webmanifest` + `public/sw.js`，构建产物既可自己 `npm run dev`，也可由 picore 静态托管（`bash deploy/sync_pwa.sh` 同步到 `picore/picore/static/` 后重启后端，手机用 `http://<Mac局域网IP>:8787/` 打开）。注意 PWA 的 service worker 只在安全上下文（HTTPS 或 localhost）注册，手机经局域网 http 访问时页面可用、离线壳不生效，需要完整 PWA 能力得走 HTTPS 入口。

---

## 2. 不能做什么

以下都是**已知且有意保留**的边界，不要当 bug 提：

1. **后台任务是 PiCore 本地扩展契约，不是 pi RPC 能力**。真实 pi 1.x 仍只有 prompt / steer / abort / get_messages / new_session / switch_session / compact / extension_ui_response（见 `picore/picore/rpc/commands.py`），所以后台任务由 `picore/picore/tasks.py` 直接管理子进程并经 `/api/tasks` + `event:task.updated` 暴露：`argv` 直传不经 shell、输出只保留尾部 64 KiB、任务列表为内存态（PiCore 重启即清空、不续跑），UI 入口只在 `capabilities.backgroundTasks` 为真时出现。同理，会话删除只是移入 `_trash`，物理清理由 `POST /api/sessions-trash/collect` 手动触发（默认 `dryRun` 可先预览），没有定时任务、不会自动清理；macOS 端提供「会话回收站」窗口（`⌘⇧T`，见「macOS 原生壳」），Web 端顶栏 🗑 按钮打开同款回收站面板（`TrashScreen`），两端都是预览 → 二次确认 → 清理这条授权链；超过 30 天 / 500 条 / 512 MiB 时只把 `stats.overLimit` 置真，不会自动删。
2. **`pi` 需自行安装，本项目不附带也不分发它**。PiMac 在运行期以 `pi --mode rpc` 调用你本机已安装的 `pi`，仓库内只有纯 Python 的协议模拟器 `picore/fake_pi/`。`pi` 的使用与许可以其上游为准（见 [docs/DEPENDENCIES.md](./docs/DEPENDENCIES.md) §6）。真实 `pi` 已两次实测（0.74 首测，据此修正了就绪握手、`prompt` / `steer` 字段名、turn 收尾与增量外形；1.10.0 复测通过），但**这两次都是本机手工跑的，不在每次提交的自动门禁里**：日常 `bash scripts/check-all.sh` 全部跑在 `picore/fake_pi/fake_pi.py`（模拟器，可用 `FAKE_PI_MODE` 注入 crash / no_ready / garbage / hang_turn / flood / exit_mid_turn）上，验证的是「我们对 pi 的理解」，不是「pi 的真实行为」。真机回归有三条路径：① `PIMAC_REAL_PI_BIN=/path/to/pi .venv/bin/python -m pytest tests/test_real_pi.py`（覆盖握手 / prompt 流式 / get_messages / 权限往返）；② 打 tag 前跑 `bash scripts/gate-release.sh`，它会自动探测本机 `pi` 并跑回归，探测不到就明确 SKIP 而不是假装通过；③ `.github/workflows/real-pi.yml`（每周定时 + 手动触发，需配 `PI_PROVIDER_API_KEY` secret，会产生模型调用费用）。换 pi 版本或首次接入其他机器时，仍须按 `docs/PI_RPC.md` §6 逐项核对。
3. **数学公式不渲染**。`$...$` / `$$...$$` 一律降级为等宽纯文本（macOS `ChatModels.swift` 的 `MarkdownLite`、`ConversationView.swift` 的 `segmentView`，Web `markdown.tsx`），不引入 KaTeX。
4. **不提供正式签名 / 公证 / DMG**。`deploy/make_app_bundle.sh` 可产出本机可双击运行的 `PiMac.app`，但只能用 ad-hoc 签名（`codesign --force --deep -s -`）；本机 `security find-identity -v -p codesigning` 为 0 个有效身份，因此**无法做开发者签名、notarytool 公证与票据装订**，产物不能分发给其他机器。DMG 打包仍是待完成项。别人下载后会被 Gatekeeper 拦截，三种实际使用方式与补齐正式分发的步骤见 [docs/DISTRIBUTION.md](./docs/DISTRIBUTION.md)。
5. **登录项与密钥存储已实现，但受签名条件限制**。登录项走 `SMAppService.mainApp.register()`（`macos/Sources/PiMacApp/Support/LoginItemController.swift`），ad-hoc 签名下少数系统版本会判为「需审批」或「未找到」，此时设置界面给出明确提示与 `deploy/dev.pimac.core.plist` 的 launchd 兜底命令；API Key 只存系统钥匙串（`macos/Sources/PiMacKit/Support/KeychainStore.swift`），服务端只留内存。
6. **不面向公网**。服务默认只绑 `127.0.0.1`，配对接口只接受本机直连；不提供 TLS、不做多用户、不做远程暴露。
7. **不做跨设备同步**。会话、设备、审计全部落在本机 `base_dir` 下。

---

## 3. 安全边界

**威胁模型一句话**：这里防的是「网络侧的其他人」与「手机端未配对设备」，**不防同一登录用户下的其他进程**——同用户进程本来就能读 `base_dir`（`state.json` 已过滤敏感键、`logs/audit.log` 含 argv 但不含密钥）并直连 `127.0.0.1`。要不要接受这一点由你自己判断，判据见 `docs/HUMAN-ACCEPTANCE.md` 的 SM-01。

| 边界 | 实现位置 |
|---|---|
| 除 `GET /api/health` 外，所有 HTTP 接口需 token（`authorization` / `X-PiMac-Token` / query `token`） | `picore/picore/api/auth.py` 的 `extract_token`、`authenticate_http` |
| WS 握手同样走 token 校验，首帧必须 `hello`，否则 `BAD_REQUEST` | `picore/picore/api/ws.py`、`auth.py` 的 `authenticate_ws` |
| 配对接口只接受本机直连：命中任何代理头即拒绝（`PAIR_NOT_LOCAL`） | `auth.py` 的 `require_local`、`security.py` 的 `PROXY_HEADERS` / `has_proxy_headers` |
| 服务端以 `proxy_headers=False` 启动，不信任 `X-Forwarded-*` | `picore/picore/__main__.py` |
| device token 只存 SHA-256 摘要，状态文件不落明文 | `devices.py` 的 `hash_token`、`DeviceRegistry._persist` |
| 状态文件序列化过滤 `token` / `deviceToken` / `apiKey` 等敏感键 | `config.py` 的 `SENSITIVE_STATE_KEYS`、`StateStore.save` |
| `pi` 子进程**不全量继承宿主环境**：只透传最小可用系统集（`PATH` / `HOME` / `TMPDIR` / `LANG` 等），其余按键名丢弃并把丢弃的键名（不含值）写日志 | `envpolicy.py` 的 `PASSTHROUGH_EXACT` / `PASSTHROUGH_PREFIXES` / `build_child_env` / `describe_dropped`，调用点 `rpc/process.py` 的 `_log` |
| 模型密钥注入只认 `providers.py` 的 `PROVIDERS` 注册表：精确键名 + `<FAMILY>_<X>_API_KEY` 变体（键名格式与长度校验），云账号凭据（`AWS_*` / `CLOUDFLARE_*`）默认关闭，需 `PIMAC_ALLOW_CLOUD_CREDENTIALS` 显式打开 | `providers.py` 的 `PROVIDERS` / `resolve` / `cloud_enabled`、`supervisor.py` 的 `injected_secrets`、`_env` |
| 模型密钥客户端只存系统钥匙串（service `com.pimac.apikey`），界面只显示尾 4 位掩码 | `KeychainStore.swift` 的 `service`、`save(name:value:)` |
| `/api/secrets` 四端点叠 `require_local` + token：`GET` 只回键名与 `***尾4位`，永不回明文；`probe` 的明文只出现在请求体与出站请求头，响应体、日志、审计只留键名/结论/状态码 | `http.py` 的 `put_secret` / `list_secrets` / `delete_secret` / `probe_secret`、`secrets.py` 的 `SecretStore.set` / `masked_hint` / `probe_value`、`probes.py` 的 `run_probe` |
| 密钥只保存在 PiCore 进程内存，不写状态文件、不进审计 | `secrets.py` 的 `SecretStore`、`config.py` 的 `SENSITIVE_STATE_KEYS`、`StateStore.save` |
| 文件路径必须落在项目根内，越界抛错 | `security.py` 的 `ensure_within`，调用点 `sessions.py` 的 `session_path` / `list_sessions` |
| 本地命令 argv 直传、不经过 shell，凭空拼接即视为缺陷 | `workspace.py` 的 `_run`（argv 直传不去 shell） |
| 敏感动作逐条审计（配对、启停、写文件、git 变更、命令翻译） | `audit.py` 的 `AuditLog.record`，落 `logs/audit.log` |
| 命令风险分级不执行：只给等级与理由 | `translate/translate.py` 的 `RISK_ORDER`、`translate_command` |
| 只读模式：`--readonly` 下写操作被 `require_writable` 拒绝 | `auth.py` 的 `require_writable` |
| 单实例：`picore.lock` 抢占，避免两个守护进程共用 base_dir | `picore/picore/__main__.py` |

---

## 4. 验收命令

四条真实验收命令，均在仓库根目录下执行：

```bash
# 1) Python 核心（463 个用例：456 通过 + 7 跳过；跳过的 7 个是需要真 pi 的 test_real_pi）
cd picore && .venv/bin/python -m pytest -p no:cacheprovider

# 2) macOS 客户端（133 个用例）
cd macos && swift test

# 3) Web 单测（32 个测试文件、463 个用例）
cd web && npm test

# 4) Web 端到端冒烟（需 Chrome；PATH 前置 Homebrew 以规避系统 node 的 hardened runtime）
cd web && PATH=/opt/homebrew/bin:$PATH node scripts/e2e-smoke.mjs
```

补充：

- 三端一起跑：`bash scripts/check-all.sh`，依次是版本号一致性（`check-version.mjs`，真源是 `picore/picore/__init__.py`）→ 架构约束（`check-arch.mjs --strict`）→ 协议样例未漂移（`gen-protocol-fixtures.mjs --check`）→ 协议事件名 ↔ 三端实现（`check-event-coverage.mjs --self-test`）→ 文档引用（`check-doc-refs.mjs --self-test`，含 49 份文档、120 处符号引用）→ 基线只减不增（`check-baseline-growth.mjs`）→ 重复代码报告（`check-dup.mjs --report-only`）→ semgrep 安全规则（只拦 ERROR 级；未安装 semgrep 时该步 rc=1）→ pytest → `swift build` + `swift test` → `tsc --noEmit` → `vitest run` → 覆盖率基线判定（`web/scripts/coverage-baseline.mjs --check`，相对 `web/coverage-baseline.json` 回退即失败）。
- 发版前门禁：`bash scripts/gate-release.sh`，比 `check-all.sh` 多三件事——工作树必须干净、`v<版本>` 不能已存在、真机 pi 回归（探测不到 pi 会明确 SKIP 并让 rc=1，不会假装通过）+ 打包自检。打 tag 前跑这一条就够。
- 验收探针：`picore/.venv/bin/python scripts/acceptance-probe.py --md 2>/dev/null` 输出一份量化报告（环境快照、冷启动握手耗时、N 项目并发 RSS、端口冲突时的报错质量），把 `docs/HUMAN-ACCEPTANCE.md` 里能自动化的那几项变成可重复测量；它用 `fake_pi` 起子进程，所以 RSS 代表 PiMac 包装层开销，不含模型推理。
- 打包 `PiMac.app`：`bash deploy/make_app_bundle.sh`（组装 + `plutil -lint` + ad-hoc 签名，末尾打印绝对路径），细节见 §5.3。
- Web 冒烟可单跑场景：`node scripts/e2e-smoke.mjs --only pair` / `--only reconnect` / `--only readonly` / `--only rw`；工作目录默认 `${TMPDIR}/pimac-web-e2e`，产物默认 `${WORK}/artifacts`。
- 最近一次实测（2027-01-01）：pytest `456 passed, 7 skipped`；`swift test` `Executed 133 tests, 0 failures`；`vitest run` `463 passed (32 files)`；真机 pi 回归 `3 passed, 1 skipped`（pi 1.10.0）；`node scripts/check-arch.mjs --diff`、`check-baseline-growth.mjs`、`check-doc-refs.mjs`、`check-version.mjs`、`gen-protocol-fixtures.mjs --check`、`check-event-coverage.mjs` 全绿。

---

## 5. API Key 配置与 PiMac.app 打包

### 5.1 配置模型密钥（B8）

- **设置入口**：macOS 应用菜单「设置…」（快捷键 ⌘,）打开设置面板 →「API Key」区域。面板打开时先拉 `GET /api/providers` 拿 provider 注册表（`refreshProviderCatalog`），再 `syncSecrets()` 同步服务端状态，已配置项只显示掩码。
- **provider 清单由服务端决定**：可配置的键名来自 `picore/picore/providers.py` 的 `PROVIDERS` 注册表（Anthropic / OpenAI / Azure OpenAI / DeepSeek / Gemini / Groq / Cerebras / xAI / Fireworks / Together / OpenRouter / Vercel AI Gateway / ZAI / Mistral / MiniMax / Moonshot / OpenCode / Kimi / 小米 MiMo / Cloudflare / Bedrock），客户端不再硬编码两家；后端不可用时退化为 Anthropic + OpenAI 的最小兜底集。清单与注入范围见 `docs/PROVIDERS.md`。
- **密钥型 vs 配置型**：注册表里每个键带 `kind`。`*_API_KEY` / OAuth token 属 `secret`（写钥匙串、只回尾 4 位）；`*_BASE_URL` / region / 部署映射等属 `config`（不敏感，回明文，界面上用普通输入框）。
- **只存 Keychain**：输入后先写系统钥匙串（service 固定 `com.pimac.apikey`，`macos/Sources/PiMacKit/Support/KeychainStore.swift` 的 `service`、`save(name:value:)`），再把同一个值 `PUT /api/secrets` 推给本机 PiCore；应用不写明文配置、不回填输入框。钥匙串不可用（`errSecMissingEntitlement` / `errSecInteractionNotAllowed`）时给出降级提示，不崩溃。
- **服务端仅内存**：`picore/picore/secrets.py` 的 `SecretStore` 是纯内存表，进程重启即失效，需要重新推送；不写状态文件、不写审计日志明文（`config.py` 的 `SENSITIVE_STATE_KEYS`、`StateStore.save` 仍对敏感键脱敏）。
- **只回尾 4 位掩码**：`GET /api/secrets` 仅返回键名与 `***` + 末 4 位（例如 `***9876`），`secrets.py` 的 `masked_hint` 负责生成；界面与 HTTP 响应都不会出现明文。替换与删除在同一面板完成（`DELETE /api/secrets/{name}`）。
- **注入范围受限**：只有 spawn `pi` 子进程时，注册表内的键才进入该子进程环境（`supervisor.py` 的 `injected_secrets`）；PiCore 自身环境与其它进程不受影响。注意 `OPENAI_BASE_URL` 不在注册表内——真实 `pi` 不读它，第三方兼容端点需要在 `models.json` 里定义 provider（见 `docs/PROVIDERS.md`）。
- 四个端点都叠了 token 认证 + `require_local`（只接受本机直连），命中任何代理头即 403；路径补脚本或 CI 场景可直接走 HTTP：

```bash
# token 由 picore 首次启动生成，写入 base_dir/token（默认 ~/Library/Application Support/PiMac/token，权限 0600）
TOKEN=$(cat "$HOME/Library/Application Support/PiMac/token")
curl -s -X PUT http://127.0.0.1:8787/api/secrets \
  -H "X-PiMac-Token: $TOKEN" -H 'content-type: application/json' \
  -d '{"name":"ANTHROPIC_API_KEY","value":"sk-ant-..."}'                   # 回 {"name":..., "masked":"***9876"}
curl -s http://127.0.0.1:8787/api/secrets -H "X-PiMac-Token: $TOKEN"       # 只回掩码
curl -s -X DELETE http://127.0.0.1:8787/api/secrets/ANTHROPIC_API_KEY -H "X-PiMac-Token: $TOKEN"   # config 型回明文，不掩码
curl -s -X POST http://127.0.0.1:8787/api/secrets/probe \
  -H "X-PiMac-Token: $TOKEN" -H 'content-type: application/json' \
  -d '{"name":"OPENAI_API_KEY","value":"sk-..."}'                          # 探活：value 省略则测内存里已存的值
curl -s http://127.0.0.1:8787/api/providers -H "X-PiMac-Token: $TOKEN"      # 可配置键名清单（含 kind）
```

- **测试连接（探活）**：设置面板输入框下方有「测试连接」按钮（`SettingsView.swift` 的 `probe()` → `AppModel.probeAPIKey(name:value:)` → `PiCoreHTTPClient.probeSecret(name:value:)`）。它向 `POST /api/secrets/probe` 发一次请求，由后端 `probes.py` 对目标 provider 的模型列表端点发一次 `GET`（8 秒超时、响应体截断 64 KiB）：**只验密钥，不产生模型调用费用**。输入框有值就用输入值（此时不写钥匙串），为空则测 PiCore 内存里已存的那个。

### 5.2 开机自动启动（B7）

- 开关位置：设置面板「开机自动启动」→「登录 macOS 时自动启动 PiMac」。
- 实现：`SMAppService.mainApp.register()` / `unregister()`（`macos/Sources/PiMacApp/Support/LoginItemController.swift` 的 `setEnabled`），注册后可在「系统设置 > 通用 > 登录项」中看到并关闭。
- **必须从 .app 启动**：`swift run PiMacApp` 是裸二进制，`Bundle.main` 无 `.app` 后缀，开关会明确提示「先打包」，不会静默失败。
- **需审批**：ad-hoc 签名下系统可能返回 `.requiresApproval`，界面显示「登录项待系统批准」并提供「打开登录项设置」按钮；点击后到系统设置里手动允许即可。
- **兜底**：若 `register()` 抛错或长期待审批，界面给出可复制的 launchd 兜底命令——把 `deploy/dev.pimac.core.plist` 里的 `__REPO_ROOT__` / `__HOME__` 替换后装进 `~/Library/LaunchAgents/`，再 `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/dev.pimac.core.plist`。该 plist 只常驻 Python 核心服务（`KeepAlive.SuccessfulExit=false`），不替代应用登录项。
- 本机实测（macOS 27.2.1 / ad-hoc）：勾选后文案变「已登记为登录项…」，取消勾选回到「未登记登录项…」，即真实 register/unregister；登记前若系统返回 `.notFound`，界面提示「点击开关会重新尝试注册」。

### 5.3 打包可双击运行的 PiMac.app（B7）

```bash
cd /path/to/PiMac                     # 换成你的本地仓库路径
bash deploy/make_app_bundle.sh          # 组装 + plutil 校验 + ad-hoc 签名，末尾打印产物绝对路径

bash deploy/make_app_bundle.sh --help   # 查看 --skip-build / --output / --version
bash deploy/make_app_bundle.sh --skip-build            # 复用已有 release 产物，只重新组装
bash deploy/make_app_bundle.sh --output ~/Applications  # 换输出目录（目录内产出 PiMac.app）
```

产物默认落在 `macos/.build/app/PiMac.app`，自检与运行：

```bash
plutil -lint macos/.build/app/PiMac.app/Contents/Info.plist    # Info.plist: OK
codesign -dv macos/.build/app/PiMac.app 2>&1 | head -6          # Signature=adhoc / TeamIdentifier=not set
open macos/.build/app/PiMac.app                                 # 双击等价
```

脚本语义：幂等（重复执行覆盖同一产物，先在 `macos/.build/app/.PiMac.app.stage.$$` 组装，校验通过才替换，失败保留旧 bundle）、失败非零退出（参数错误 2，构建/签名/校验失败 1）、`Info.plist` 关键字段为 `CFBundleIdentifier=com.pimac.app`、`CFBundleExecutable=PiMac`、`LSMinimumSystemVersion=14.0`、`NSHighResolutionCapable=true`、`LSApplicationCategoryType=public.app-category.developer-tools`。签名是 `codesign --force --deep --sign -`，仅 ad-hoc，不可分发。

---

## 6. 快速开始

```bash
# 1. 起 picore（首次会打印 token，可用 --print-token 重取）
cd picore
python3 -m venv .venv && .venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m picore --port 8787 --print-token

# 2. 无真实 pi 时用模拟器
PI_BIN="$(pwd)/fake_pi/fake_pi.py" .venv/bin/python -m picore --port 8787

# 3. 起 Web 前端
cd ../web && npm ci && npm run dev
```

macOS 客户端：`cd macos && swift build && swift run PiMacApp`（首次需在应用内填入 base URL 与 token，或直接给环境变量 `PIMAC_BASE_URL` / `PIMAC_TOKEN`，也可用 `PIMAC_TOKEN_FILE` 指向 `base_dir/token`；服务端侧认 `PIMAC_PORT` / `PIMAC_BASE_DIR` / `PI_BIN`，见 `macos/Sources/PiMacKit/Transport/BridgeConfiguration.swift` 与 `picore/picore/config.py`）。

---

## 7. 目录结构

```
PiMac/
├── picore/                     Python 核心服务（fastapi + uvicorn）
│   ├── picore/
│   │   ├── __main__.py         CLI 入口：--host/--port/--base-dir/--pi-bin/--readonly/--print-token/--log-level
│   │   ├── app.py              Engine 装配、tick 循环、health
│   │   ├── config.py           Settings、state.json（原子写 + .bak，过滤敏感键）、pi 启动规范（B3）
│   │   ├── security.py         代理头、回环判定、Origin、ensure_within、redact
│   │   ├── envpolicy.py        子进程环境白名单（PASSTHROUGH_EXACT / PASSTHROUGH_PREFIXES / build_child_env）
│   │   ├── providers.py        provider 注册表（22 家，键名解析与云凭据开关；含自定义 provider）
│   │   ├── errors.py           错误码与统一错误响应
│   │   ├── audit.py            审计日志（JSONL）
│   │   ├── api/                http.py（路由）/ ws.py（WS）/ auth.py（token 与 require_local）/ static.py（静态托管）
│   │   ├── rpc/                process.py（子进程）/ supervisor.py（项目运行时）/ commands.py / events.py
│   │   ├── translate/          translate.py + commands.json（41 条风险规则）
│   │   ├── devices.py          设备注册表（token 哈希）
│   │   ├── pairing.py          配对状态机
│   │   ├── permissions.py      权限卡片生命周期
│   │   ├── sessions.py         会话存储与 _trash 回收站（512 MiB / 500 条 / 30 天上限）
│   │   ├── secrets.py          模型密钥内存表（注册表白名单 + 掩码，B8）
│   │   ├── stream.py           流式片段与下标
│   │   └── workspace.py        文件浏览 / git / 命令审计（B9）
│   ├── fake_pi/fake_pi.py      pi --mode rpc 模拟器（`FAKE_PI_MODE` 可注入 6 种故障，默认 normal）
│   ├── tests/                  conftest + e2e_ws / env_policy / pairing_devices / pairing_recycle / providers /
│   │                           real_pi / schema / schema_fixtures / secrets / security_config / stream_sessions /
│   │                           translate / trash_api / trash_collect
│   └── pyproject.toml
├── macos/                      Swift 客户端（SwiftPM，macOS 14+）
│   ├── Sources/PiMacKit/       Domain（PermissionCenter / SessionStore / WorkspaceStore）、Model（BridgeMessages /
│   │                           BridgeModels / ChatModels / HTTPModels / PermissionModels）、Support（JSONValue /
│   │                           KeychainStore（B8）/ PiLog / WebSocketOpenCenter）、Transport（BridgeClient /
│   │                           BridgeConfiguration / BridgeEvents / PiCoreHTTPClient）
│   ├── Sources/PiMacApp/       SwiftUI 壳：AppModel / PiMacApp / Views（Conversation / Files / Changes /
│   │                           PermissionCard / Settings / CommandPalette / Root）/ Support/LoginItemController（B7）
│   ├── Sources/PiMacSmoke/     冒烟入口 main.swift
│   └── Tests/PiMacKitTests/    DomainTests / KeychainStoreTests / ProtocolFixtureTests / UsageModelsTests / WorkflowModelsTests
├── web/                        React + Vite PWA
│   ├── src/                    App.tsx / main.tsx / bridge/client.ts / components/ / lib/（connection / http /
│   │                           ledger / markdown / safeHref / usage）/ hooks/useModel.ts / state/model.ts / protocol.ts / styles.css
│   ├── tests/                  Composer / PermissionCard / connection / ledger / markdown / markdown.links /
│   │                           protocol-fixture / safeHref / transcript / usage（+ setup.ts），共 140 个用例
│   ├── public/                 manifest.webmanifest / sw.js / icons/
│   └── scripts/                e2e-smoke.mjs（Puppeteer）/ coverage-baseline.mjs
├── protocol/bridge.schema.json 协议字段级定义（67 个 $defs，34 个错误码）
├── scripts/                    check-all.sh / check-arch.mjs / check-baseline-growth.mjs / check-dup.mjs /
│                               check-doc-refs.mjs / gen-protocol-fixtures.mjs / git-hooks
├── deploy/                     make_app_bundle.sh（组装 PiMac.app，B7）/ dev.pimac.core.plist（launchd 兜底）/ build.sh（三端构建）
├── docs/                       PROTOCOL.md / PI_RPC.md / REVIEW_FIXES.md / IMPLEMENTATION_PLAN.md / constraints.md 等 9 份
├── semgrep/pi-guard.yml        自定义安全规则（check-all 里只拦 ERROR 级）
├── design/logo/                图标源文件（三端图标由此导出）
└── .github/                    workflows/quality.yml + ISSUE_TEMPLATE/ + pull_request_template.md
```

---

## 8. 文档索引

| 文档 | 内容 |
|---|---|
| `README.en.md` | 本文件的英文版（内容与中文版对齐） |
| `docs/PROTOCOL.md` | 逐帧协议说明（信封、握手、流式、权限、错误码），行号指向实现 |
| `docs/PI_RPC.md` | `pi --mode rpc` 命令/事件核对表、未验证项与降级策略、真机接入清单 |
| `docs/REVIEW_FIXES.md` | 评审 B1–B9 与其余必改项 → 真实文件:行号 的落地对照（含「未落地」标注） |
| `docs/IMPLEMENTATION_PLAN.md` | 分层与规则真源 |
| `docs/constraints.md` | 质量约束为什么存在、怎么被脚本机械保证 |
| `docs/PROVIDERS.md` | provider 注册表：密钥型与配置型的区分、可注入键名清单 |
| `docs/HUMAN-ACCEPTANCE.md` | 27 项机器测不了、必须人工过一遍的验收动作 |
| `docs/DEPENDENCIES.md` | 各端依赖许可证盘点、与 MIT 的兼容性结论、`pi` 二进制的许可边界 |
| `docs/DISTRIBUTION.md` | 签名 / 公证 / DMG 现状，别人下载被 Gatekeeper 拦时怎么处理 |
| `CONTRIBUTING.md` | 环境准备、提交前必跑门禁、自答四问、PR 约定 |
| `SECURITY.md` | `pi --mode rpc` 桥的安全边界，以及哪些情况不算漏洞 |
| `CHANGELOG.md` | 版本变更记录（Keep a Changelog 格式） |
| `CODE_OF_CONDUCT.md` | 贡献者行为准则 |
| `AGENTS.md` | 工程约束入口：每条都对应一条会失败的机器检查 |

---

## 9. 参与贡献

欢迎 issue 与 PR。开工前请读 [CONTRIBUTING.md](./CONTRIBUTING.md)：里面有环境准备、`bash scripts/check-all.sh` 全量门禁、以及提交前必须自答的四个问题。

安全相关问题请走 [SECURITY.md](./SECURITY.md) 的私有通道，不要开公开 issue。

## 10. 许可证

本项目以 [MIT 许可证](./LICENSE) 发布，Copyright (c) 2026 a2012s。

所有直接依赖均为 MIT / BSD-3-Clause / Apache-2.0 / PSF-2.0 等宽松许可，无 copyleft 依赖，详见 [docs/DEPENDENCIES.md](./docs/DEPENDENCIES.md)。`pi` 二进制不在本仓库内、不随本项目分发，其许可由上游决定。
