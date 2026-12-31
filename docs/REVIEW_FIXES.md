# 评审意见落地对照表（B1–B9 与其余必改项）

本文件把评审意见中的 9 个阻断项（B1–B9）与其余必改项，逐条映射到仓库中的真实文件与行号。

核对口径：

- 行号以本文件落盘时的仓库内容为准（`picore` 版本 0.1.0，`PROTOCOL_VERSION="1.0"`，见 `picore/picore/config.py:24-25`）。
- 「已落地」= 能在源码中定位到对应实现；「部分落地」= 有实现但未覆盖评审要求的全部内容；「未落地」= 仓库中不存在对应实现。
- 只记录代码事实，不评价修复质量。残留风险单独列出。
- 复核方式见文末 §5。

## 1. 阻断项总表

| 编号 | 评审要求 | 状态 | 主要证据 |
|---|---|---|---|
| B1 | 配对必须拆成两段式，不得单请求换 token；配对接口只接受本机直连 | 已落地（实现为三段式，超出两段式要求） | `picore/picore/api/http.py:98,119,149,167,145,182`；`picore/picore/api/auth.py:102`；`picore/picore/security.py:14,32` |
| B2 | 协议必须有字段级定义，不能只有散文描述 | 已落地 | `protocol/bridge.schema.json`；`docs/PROTOCOL.md`；`picore/tests/test_schema.py` |
| B3 | pi 进程启动方式必须固定并写进规范，异常有明确错误码 | 已落地 | `picore/picore/config.py:136,142,145,154`；`picore/picore/rpc/process.py:50,111,124`；`picore/picore/rpc/supervisor.py:357` |
| B4 | 未经真实 pi 验证的 RPC 必须标注并给出降级策略 | 已落地 | `docs/PI_RPC.md` §1–§6 |
| B5 | 后台任务能力必须标注为「扩展可用」，不得当作 v1 能力 | **已落地（扩展契约）** | PiCore 本地后台任务 + `backgroundTasks` 能力门控，不依赖 pi RPC；详见 §2 B5 |
| B6 | 数学公式不得引入重型渲染，KaTeX 需降级为等宽 | 已落地 | `macos/Sources/PiMacKit/Model/ChatModels.swift:183`；`macos/Sources/PiMacApp/Views/ConversationView.swift:271`；`web/src/lib/markdown.tsx:2,9` |
| B7 | 常驻与系统集成：launchd 常驻须用 `KeepAlive.SuccessfulExit=false`，优先 SMAppService | 已落地（SMAppService 优先 + plist 兜底） | `macos/Sources/PiMacApp/Support/LoginItemController.swift:54,58`；`macos/Sources/PiMacApp/Views/SettingsView.swift:167`；`deploy/dev.pimac.core.plist`；`deploy/make_app_bundle.sh:167,220` |
| B8 | API Key 只存 Keychain 引用，状态文件不得落明文，注入必须受限 | 已落地 | `picore/picore/secrets.py:72,120,157`；`picore/picore/api/http.py:371,382,389`；`picore/picore/rpc/supervisor.py:119`；`macos/Sources/PiMacKit/Support/KeychainStore.swift:170,184`；`macos/Sources/PiMacApp/Views/SettingsView.swift:167` |
| B9 | 本地直连命令必须走审计，不得拼接 shell | 已落地 | `picore/picore/workspace.py:92`；`picore/picore/audit.py:74`；`picore/picore/translate/translate.py:20,24,211` |

统计：已落地 8 项（B1、B2、B3、B4、B6、B7、B8、B9），部分落地 0 项，未落地 1 项（B5）。

## 2. 逐条证据

### B1 配对拆两段式 + 只接受本机直连

评审要求：不得用「一个请求就换到 token」的方式配对；配对链路只允许本机直连，代理转发来的请求必须拒绝。

实际实现（`picore/picore/api/http.py`）：

| 步骤 | 路由 | 位置 | 本机校验 |
|---|---|---|---|
| 1 创建配对码 | `POST /pair/new` | `:98`（函数 `:99`） | `authenticate_http` `:100` + `require_local` `:101` |
| 2 手机认领 | `POST /pair/claim` | `:119`（函数 `:120`） | 无鉴权（认领端此时尚无 token） |
| 3 查询进度 | `GET /pair/status/{pairing_id}` | `:145`（函数 `:146`） | **无鉴权** |
| 4 本机批准 | `POST /pair/approve` | `:149`（函数 `:150`） | `authenticate_http` `:151` + `require_local` `:152` |
| 5 本机拒绝 | `POST /pair/deny` | `:167`（函数 `:168`） | `authenticate_http` `:169` + `require_local` `:170` |
| 6 待批列表 | `GET /pair/pending` | `:182` | `authenticate_http` `:184` + `require_local` `:185` |

三段式落点：创建（`/pair/new`）与批准（`/pair/approve`）分离，中间插入手机侧 `claim` 生成 4 位 `verifyCode`（`picore/picore/api/http.py:135`），本机 `approve` 时才产出发 token（`:153` 调用 `engine.pairing.approve`，`:165` 返回 `deviceId`）；`token` 在 `status` 中被消费一次（`picore/picore/pairing.py:188` 的 `status`，状态经 `created → claimed → approved → consumed`）。因此不存在「单请求即换 token」的路径。

本机判定链：`require_local`（`picore/picore/api/auth.py:102`）先调 `has_proxy_headers`（`picore/picore/security.py:32`），命中代理头即抛 `PAIR_NOT_LOCAL`（`auth.py:107`），再校验对端地址是否为回环（`auth.py:111`）。代理头清单在 `picore/picore/security.py:14`（`x-forwarded-for` / `forwarded` / `x-real-ip` / `tailscale-user-login`）。服务端同时以 `uvicorn.Config(proxy_headers=False)` 启动（`picore/picore/__main__.py`），避免框架自行改写对端地址。

设备侧：token 经 `hash_token` 存储（`picore/picore/devices.py:16`），`verify`（`:103`）比对哈希；`DeviceRegistry._persist`（`:80`）写状态文件。

残留风险：`/pair/status/{pairing_id}` 不做本机校验也不做 token 校验，仅依赖 `pairingId` 不可猜；`/pair/claim` 未按评审建议限制「仅 tailnet 内」可达。

### B2 协议字段级定义

- `protocol/bridge.schema.json`：`$id` = `https://pimac.local/schemas/bridge.schema.json`，`title` = `PiMac Bridge Protocol v1`，`$defs` 共 47 项，其中 `$defs.errorCode.enum` 共 34 个错误码。
- `docs/PROTOCOL.md`：405 行，逐帧说明 `hello` / `hello.ack` / `stream.*` / `ui.*` / `error` 等信封字段。
- 测试：`picore/tests/test_schema.py`（7 个用例），校验 schema 与实现枚举一致。

代码侧对应：`picore/picore/api/ws.py:22`（`SERVER_CAPABILITIES`）、`:31`（`PROTOCOL_MAJOR = "1"`）、`:35`（`TYPE_ALIASES` 兼容驼峰旧名）、`:147`（`hello.ack` 组装）、`:154`（`capabilities` 下发）、`:136`（主版本不匹配抛 `PROTOCOL_VERSION_UNSUPPORTED`）。

### B3 pi 启动规范

- 固定命令：`picore/picore/config.py:136` 注释即「B3：固定 `pi --mode rpc`，cwd 由 supervisor 传入项目路径」；`.py` 入口以当前解释器执行（`:142`）。
- 找不到二进制：`PI_NOT_FOUND`（`config.py:145`、`:154`）。
- 就绪超时：`ready_timeout: float = 20.0`（`picore/picore/rpc/process.py:50`），未就绪抛 `PI_SPAWN_FAILED`（`:111`），等待逻辑在 `wait_ready`（`:124`）；模块头注释 `process.py:1-5` 写明固定命令、cwd、`start_new_session=True`、JSONL 半行解析、就绪信号、20s 超时。
- 非法输出：`supervisor.py:357` 的 `_handle_invalid`。
- 路径越界：`picore/picore/security.py:99` 的 `ensure_within`，调用点 `picore/picore/sessions.py:127,145`。

### B4 未验证 RPC 降级

`docs/PI_RPC.md`（182 行）包含：§1 命令核对表、§2 事件核对表、§3 未验证项与降级策略、§4 `fake_pi` 覆盖范围、§6 真机接入核对清单。核心事实：本机 `which pi` 无输出，真实 pi 二进制不可用，全部结论来自 `picore/fake_pi/fake_pi.py` 模拟器；文档明确标注这批结论未经真实 pi 1.x 实测。

### B5 后台任务（已落地：PiCore 本地扩展契约）

评审要求：后台任务/长任务能力若未纳入 v1，必须标注为「扩展可用」，不得出现在 v1 承诺里。

仓库现状：真实 pi 1.x 的 RPC 仍没有后台任务命令与事件（`picore/picore/rpc/commands.py` 保持 8 条命令不变），因此把契约落在 PiCore 侧，并以能力字段门控 UI：

- `picore/picore/tasks.py` 的 `BackgroundTaskManager`：项目级后台任务，`argv` 数组直传不经 shell、子进程独立会话组、输出保留 64 KiB 尾部环形缓冲；取消按进程组先 SIGTERM 再 SIGKILL；PiCore 退出时统一取消运行中任务；生命周期跟随 PiCore 进程（不写 state.json，重启清空）。
- HTTP：`GET /api/tasks`、`POST /api/tasks`、`GET /api/tasks/{id}`、`POST /api/tasks/{id}/cancel`（只读模式拒绝写操作；写审计 `task.start` / `task.cancel` / `task.finish`）。
- 事件：状态变化广播 `event:task.updated`（payload 带截断输出尾），schema 事件枚举已登记。
- 能力门控：`hello.ack.capabilities.backgroundTasks` 为真时，Web 顶栏与 macOS 菜单才显示后台任务入口（Web `TasksScreen`、macOS `TasksWindowView`，⌘⇧B）。

结论：既能满足「不承诺」的语义，但**没有形成显式标注**——`README.md` 与 `docs/PROTOCOL.md` 均未把该能力写为「扩展可用」。故本项按「未落地」记录，本次在 `README.md` §2「不能做什么」中补上该标注。

### B6 KaTeX 降级为等宽

- `macos/Sources/PiMacKit/Model/ChatModels.swift:183`：注释「`$...$` / `$$...$$` 数学公式**不解析**，降级为等宽纯文本（v0.1 不引入 KaTeX）」。
- `macos/Sources/PiMacApp/Views/ConversationView.swift:271`：同口径注释与渲染分支。
- `web/src/lib/markdown.tsx:2`（零依赖、零 KaTeX、零 WebView）、`:9`（等宽原文，不做排版）。

### B7 常驻与系统集成（已落地：SMAppService 优先 + launchd 兜底）

评审要求：优先 `SMAppService` 注册登录项；launchd 常驻必须用 `KeepAlive.SuccessfulExit=false`；失败不得静默。

**登录项（应用侧，SMAppService 优先）**

- `macos/Sources/PiMacApp/Support/LoginItemController.swift:29`：`fallbackPlist = "deploy/dev.pimac.core.plist"`（兜底模板路径）。
- 同文件 `:32` `fallbackHint`：给出可直接复制的兜底命令（`sed` 替换 `__REPO_ROOT__` / `__HOME__` 后写入 `~/Library/LaunchAgents/`，再 `launchctl bootstrap gui/$(id -u) ...`），并说明该 plist 只常驻 Python 核心服务、不替代应用登录项。
- 同文件 `:43` `isBundled`：只有 `Bundle.main.bundlePath` 以 `.app` 结尾且 `bundleIdentifier` 非空才允许注册；`swift run` 裸二进制走 `:74` `unbundledStatus` 明确报错并提示先打包。
- 同文件 `:48` `currentStatus()` 读取 `SMAppService.mainApp.status`；`:54` `setEnabled(_:)` 内 `:58` 调 `SMAppService.mainApp.register()`、`:60` 调 `unregister()`；抛错时 `:64` 原样带出 `error.localizedDescription` 返回 `.failed`。
- 同文件 `:81` `map(_:)` 把 `.notRegistered` → 未注册、`.requiresApproval` → 需审批、`.notFound` → 失败并提示重新打包；`.enabled` 才算真正生效。
- `macos/Sources/PiMacApp/AppModel.swift:395` `refreshLaunchAtLogin()`、`:400` `setLaunchAtLogin(_:)`、`:405` `openLoginItemsSettings()`、`:409` `apply(_:)`：三种异常态（需审批 / 失败 / 未打包）都写入 `launchAtLoginDetail` 并在界面展示，**不存在静默失败分支**。
- `macos/Sources/PiMacApp/Views/SettingsView.swift:167` `startupSection`：`Toggle`「登录 macOS 时自动启动 PiMac」+「登录项待系统批准」提示 + 等宽兜底命令文本 + 「打开登录项设置」「重新检查」按钮；`:42` 挂进设置面板，`:53` 打开面板时 `refreshLaunchAtLogin()`。

**应用打包（可双击运行的 .app）**

- `deploy/make_app_bundle.sh`：`swift build -c release --product PiMacApp` 后组装 `Contents/MacOS/PiMac`、`Contents/Resources/`、`Contents/Info.plist`；`:167` `CFBundleIdentifier = com.pimac.app`，`:102` 版本号取自 `picore/picore/__init__.py:21`；`:202` `plutil -lint` 校验、`:208` 校验关键字段、`:220` `codesign --force --deep --sign -`（ad-hoc）、`:236` 安装后再验一次、`:241` 打印产物绝对路径。
- 幂等与失败语义：在 `macos/.build/app/.PiMac.app.stage.$$` 组装，校验通过才替换旧 bundle；失败保留旧产物并 `exit 1`（实测 `--bogus` 返回 2，不可写目录返回 1）。

**实测记录（本机 macOS 27.2.1 / arm64 / ad-hoc 签名）**

- 打包：`bash deploy/make_app_bundle.sh` 产出 `macos/.build/app/PiMac.app`；`plutil -lint` 回 `Info.plist: OK`；`codesign -dv` 显示 `Identifier=com.pimac.app`、`Signature=adhoc`、`Format=app bundle with Mach-O thin (arm64)`、`Info.plist entries=12`；`open` 后进程存在（`pgrep -fl "PiMac.app/Contents/MacOS/PiMac"` 命中）。
- 登录项：从 `.app` 启动 → 菜单「设置…」（⌘,）→ 勾选「登录 macOS 时自动启动 PiMac」，界面文案变为「已登记为登录项：下次登录 macOS 时自动启动 PiMac。可在「系统设置 > 通用 > 登录项」中查看或关闭。」；取消勾选回到「未登记登录项：PiMac 不会随开机启动。」——即 `register()` / `unregister()` 均真实生效，非静态文案。
- 首次登记前该系统版本返回 `.notFound`，界面按 `:81` `map` 显示「系统尚未登记该 App 的登录项…点击开关会重新尝试注册」；点击开关后即转 `.enabled`，符合「不静默失败 + 给出下一步」的要求。

**launchd 兜底（核心服务常驻）**

- `deploy/dev.pimac.core.plist:41` `Label=dev.pimac.core`；`:44` `ProgramArguments` 指向 `__REPO_ROOT__/picore/.venv/bin/python -m picore`；`:61`–`:64` `KeepAlive` 用 `SuccessfulExit=false`（正常退出不重启、异常退出才重启）；文件头 `:6`–`:21` 注释写明 SMAppService 为优先路径、本 plist 为兜底。
- 该 plist 只覆盖 Python 核心服务，不替代 macOS 应用的登录项注册。

**残余限制（环境性，非实现缺失）**

- 本机 `security find-identity -v -p codesigning` 为 **0 个有效身份**，因此只能 ad-hoc 签名：`.app` 可在本机双击运行、也能注册 SMAppService，但**不能做正式签名与 notarytool 公证、不能装订票据**，产物不可分发给其他机器（Gatekeeper 会拦截）。正式分发见 `deploy/build.sh` 末尾清单。
- ad-hoc 签名下，少数 macOS 版本可能把登录项判为需审批（`.requiresApproval`）或不完整（`.notFound`）；两种情形界面上都有明确文案与兜底命令，不会静默。
- 后台任务通知（`UNUserNotification`）仍未接入，评审将其归入 B5 扩展能力范围，不在 B7 承诺内。

### B8 API Key 只存引用 + 受限注入（已落地）

评审要求：密钥只存 Keychain 引用、状态文件不落明文、子进程注入必须受限。

**服务端（PiCore 只存内存、不回明文、不落盘）**

- `picore/picore/secrets.py:28` `ALLOWED_EXACT = {ANTHROPIC_API_KEY, OPENAI_API_KEY}`、`:31` `ALLOWED_PREFIXES`（同前缀 `*_API_KEY` 变体）、`:34` `KEY_SUFFIX`；`:72` `class SecretStore` 线程安全纯内存实现：`:120` `set`、`:129` `delete`、`:143` `env`、`:148` `names`、`:157` `masked_hint`（只回 `***` + 尾 4 位）、`:164` `snapshot`。
- 非法键名在 `:94` 抛出，错误信息只列出允许的键名，不回显传入值（`:104`–`:116` 分别拒绝非字符串、空值、含控制字符的输入）。
- `picore/picore/api/http.py:371` `@router.put("/secrets")`（内部 `:378` `require_local` + `:379` `require_writable` + `:380` `store_secret`）；`:382` `@router.get("/secrets")`（`:384` `require_local`，`:385` 注释「只回键名 + 尾 4 位掩码，永不回明文」）；`:389` `@router.delete("/secrets/{name}")`（`:395` `require_local` + `:396` `require_writable` + `:397` `remove_secret`）。三条路由均叠加 token 认证。
- `picore/picore/app.py:205` `store_secret`、`:230` `remove_secret`、`:253` `secret_snapshot`：写操作落审计（只记 actor、键名、结果、错误码），不记明文。
- `picore/picore/rpc/supervisor.py:119` `injected_secrets()`（只返回白名单键）、`:136` `_env()` 在 `:142` `env.update(self.injected_secrets())`，即密钥只在 spawn 子进程时进入其环境，不进 PiCore 自身状态文件。
- 状态文件脱敏：`picore/picore/config.py:33` `SENSITIVE_STATE_KEYS`，`:215` 序列化时过滤。
- 用例：`picore/tests/test_secrets.py` 25 条（白名单/掩码/删除/注入/不落盘）。

**客户端（Keychain 存引用，界面只显示掩码）**

- `macos/Sources/PiMacKit/Support/KeychainStore.swift:170` `service = "com.pimac.apikey"`；`:184` `save`、`:196` `load`、`:205` `delete`、`:214` `listKeys`；`:41` `KeychainOutcome` 与 `:55` `degradedReason` 把 `errSecMissingEntitlement` / `errSecInteractionNotAllowed` 等系统错误转为可展示文本而非崩溃。
- `macos/Sources/PiMacKit/Model/HTTPModels.swift`：`SecretSummary` / `SecretsPayload` / `SecretMutationPayload` 三模型；`macos/Sources/PiMacKit/Transport/PiCoreHTTPClient.swift`：`pushSecret` / `secrets()` / `deleteSecret`。
- `macos/Sources/PiMacApp/AppModel.swift:291` `knownAPIKeyNames`、`:294` `syncSecrets()`、`:316` `refreshSecretStatuses()`、`:342` `saveAPIKey(name:value:)`、`:372` `deleteAPIKey(name:)`：先写 Keychain，再推服务端；界面状态只保留掩码与键名。
- `macos/Sources/PiMacApp/Views/SettingsView.swift:81` `keyList`（已配置列表，只显示掩码）、`:120` `editor`（新增/替换输入框，不做回填）、`:209` `footnote`（`:216` 显示钥匙串 service、`:217` 说明注入方式与「GET 只回尾 4 位」）。
- 用例：`macos/Tests/PiMacKitTests/KeychainStoreTests.swift` 13 条（含钥匙串不可用时的降级路径）。

### B9 直连命令走审计、不拼 shell

- 不拼 shell：`picore/picore/workspace.py:92` `_run` 的 docstring 明写「argv 直传、不经过 shell（B9）」，实现为 `subprocess.run(list(argv), ...)`，无 `shell=True`。
- 审计落盘：`picore/picore/audit.py:74` 的 `record(actor, argv, result, detail)`，写 `logs/audit.log`（JSONL）；调用点遍布配对/会话/权限/工作区各路由（如 `http.py:105,124,156`）。
- 命令风险识别：`picore/picore/translate/translate.py:20`（`RULES_PATH = commands.json`）、`:24`（`RISK_ORDER = {"unknown":0,"low":1,"medium":2,"high":3}`）、`:211`（`translate_command`）；规则表 `picore/picore/translate/commands.json` 共 41 条规则，`redirect-overwrite` 等覆盖写风险在 `translate.py:194-197` 被提升为 `medium`。

## 3. 其余必改项

| 必改项 | 归属 | 状态 | 证据 |
|---|---|---|---|
| 配对两段式 | B1 | 已落地（实现为三段式） | 见 §2 B1 |
| 协议字段级定义 | B2 | 已落地 | `protocol/bridge.schema.json` 47 个 `$defs` / 34 个错误码 |
| pi 启动规范 | B3 | 已落地 | `config.py:136`、`process.py:50` |
| 未验证 RPC 降级 | B4 | 已落地 | `docs/PI_RPC.md` |
| 后台任务标扩展可用 | B5 | 未落地（本次在 README 补标注） | 见 §2 B5 |
| KaTeX 降级等宽 | B6 | 已落地 | `ChatModels.swift:183` 等 |
| launchd 与 KeepAlive | B7 | 已落地（SMAppService 注册登录项 + `deploy/dev.pimac.core.plist` 兜底；仅 ad-hoc 签名，无法公证） | 见 §2 B7 |
| API Key 只存 Keychain 引用并受限注入 | B8 | 已落地（Keychain 存引用 + 服务端内存 + 白名单注入） | 见 §2 B8 |
| 直连命令走审计 | B9 | 已落地 | `workspace.py:92`、`audit.py:74` |

## 4. 本次交付新增文件

| 文件 | 作用 |
|---|---|
| `deploy/dev.pimac.core.plist` | launchd 常驻 picore 核心服务，`KeepAlive.SuccessfulExit=false`；注释说明 SMAppService 优先 |
| `deploy/make_app_bundle.sh` | 从 `swift build -c release` 产物组装 `PiMac.app`（Info.plist + ad-hoc 签名），幂等、失败非零退出、打印产物绝对路径（B7） |
| `macos/Sources/PiMacApp/Support/LoginItemController.swift` | `SMAppService.mainApp` 登录项注册/状态映射，需审批与失败都回传原因 + launchd 兜底命令（B7） |
| `macos/Sources/PiMacApp/Views/SettingsView.swift` | 设置面板：API Key（只显示掩码）+「开机自动启动」开关（B7/B8） |
| `macos/Sources/PiMacKit/Support/KeychainStore.swift` | 密钥只存系统钥匙串，service 固定 `com.pimac.apikey`，系统错误降级不崩溃（B8） |
| `picore/picore/secrets.py` | 纯内存 `SecretStore`：白名单键名、掩码、删除、注入快照（B8） |
| `deploy/build.sh` | 串起 picore venv 安装、`swift build`、web build；签名/公证/DMG 标注为待完成 |
| `README.md` | 能做什么 / 不能做什么 / 安全边界 / 验收命令 / 目录结构 |

## 5. 复核方式

以下命令均在本仓库根目录下执行。**注意：本节用例数是 0.1.x 当时的实测值，已过期**；最新口径见 `AGENTS.md`「提交前必跑」与 `README.md`「验收」，不要拿本节数字当现状。

```bash
# 1) Python 核心：133 个用例
cd picore && .venv/bin/python -m pytest -p no:cacheprovider

# 2) macOS 客户端：swift build + 38 个用例
cd macos && swift test

# 3) 打包 PiMac.app（B7）：组装 + plutil + ad-hoc 签名，末尾打印 .app 绝对路径
bash deploy/make_app_bundle.sh   # 在仓库根目录执行

# 4) Web 端到端冒烟（需 Chrome，PATH 前置 Homebrew 规避系统 node 的 hardened runtime）
cd web && PATH=/opt/homebrew/bin:$PATH node scripts/e2e-smoke.mjs

# 5) 三端全量门禁（架构约束 + 基线 + 重复代码 + 上述三端）
bash scripts/check-all.sh
```

打包产物自检（B7）：

```bash
plutil -lint macos/.build/app/PiMac.app/Contents/Info.plist   # Info.plist: OK
codesign -dv macos/.build/app/PiMac.app 2>&1 | head -6         # Signature=adhoc / TeamIdentifier=not set
open macos/.build/app/PiMac.app                                # 双击等价：能拉起进程
pgrep -fl "PiMac.app/Contents/MacOS/PiMac"
```

以行号复核任一证据点：

```bash
cd /path/to/PiMac   # 换成你的本地仓库路径
sed -n '98,120p;145,172p;182,186p' picore/picore/api/http.py   # B1 路由与本机校验
sed -n '99,112p' picore/picore/api/auth.py                     # B1 require_local
sed -n '14,35p' picore/picore/security.py                      # B1 代理头
sed -n '136,156p' picore/picore/config.py                      # B3 pi 启动
sed -n '88,100p' picore/picore/workspace.py                    # B9 argv 直传
sed -n '180,186p' macos/Sources/PiMacKit/Model/ChatModels.swift # B6 KaTeX 降级
sed -n '371,398p' picore/picore/api/http.py                    # B8 /api/secrets 三端点
sed -n '28,35p;120,170p' picore/picore/secrets.py              # B8 白名单与掩码
sed -n '119,145p' picore/picore/rpc/supervisor.py              # B8 白名单注入
sed -n '165,215p' macos/Sources/PiMacKit/Support/KeychainStore.swift  # B8 Keychain
sed -n '43,70p;81,95p' macos/Sources/PiMacApp/Support/LoginItemController.swift  # B7 登录项
sed -n '160,215p' deploy/make_app_bundle.sh                    # B7 Info.plist 与签名
```
*（内容由AI生成，仅供参考）*
