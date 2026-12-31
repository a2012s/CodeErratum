# 人类验收清单（HUMAN-ACCEPTANCE）

> 基线：`ee46ab8`　生成日期：2026-12-01
> 用途：把「AI 测不了、只能由人判断」的事项从自动化测试里剥离出来，逐项人工验收。
> 使用方式：完成一项就把 `□` 改成 `☑`，并在该行末尾补日期（如 `☑ 2026-12-03`）。
> 范围说明：README §2 自述的 7 条已知边界全部属实，另补 3 条（`LSMinimumSystemVersion=14.0` 仅在 27.2.1 上验证过、`logs/audit.log` 不轮转、`KeychainStore` 单测全部走内存 mock）。展开为 6 类共 27 条可勾选动作组：20 条 `[现在]`、7 条 `[v2]`。
> 标注含义：`[现在]` 表示当前版本就要验；`[v2]` 表示可推迟到 v2 再验。

## 0. 总览

| 分类 | 编号范围 | 条数 | 现在必验 | v2 |
|---|---|---|---|---|
| 1. 真实环境兼容性 | RC-01 ~ RC-05 | 5 | 4 | 1 |
| 2. 安全模型的现实匹配度 | SM-01 ~ SM-05 | 5 | 3 | 2 |
| 3. 并发与时序 | CT-01 ~ CT-04 | 4 | 3 | 1 |
| 4. 人机交互与体验 | UX-01 ~ UX-05 | 5 | 4 | 1 |
| 5. 性能与资源 | PF-01 ~ PF-04 | 4 | 3 | 1 |
| 6. 分发与合规 | DC-01 ~ DC-04 | 4 | 3 | 1 |
| **合计** | | **27 项动作组** | **20** | **7** |

### 0.1 已被脚本覆盖的部分（半自动，不能替代人工签字）

`scripts/acceptance-probe.py` 把下面这些**纯量化**的项变成了可重复测量，跑一条命令
`picore/.venv/bin/python scripts/acceptance-probe.py --md` 就能出报告。它覆盖的是
「测量手段」这一半，**判断标准仍然要人定**（例如"15.8 MB/进程"算不算可接受）。

| 对应编号 | 探针覆盖到的部分 | 仍然需要人做的部分 |
|---|---|---|
| RC-01 | 环境快照：OS / Python / Node / Swift / **pi 版本** / git 一次列全 | 换机器、换 pi 版本后的功能是否仍正确（那要真机跑一轮） |
| CT-04 | N 个项目并发的进程数、全部启动耗时、单进程与合计 RSS（`--projects N` 可调） | 真实项目各发一轮时的 CPU 曲线、是否互相阻塞——探针用 `fake_pi`，不含模型推理 |
| PF-01 | 冷启动握手耗时中位数（多次采样）、多进程 RSS 基线 | 2 小时真实长会话的增长曲线（要真人挂机） |
| — | 端口冲突时的报错质量（退出码、是否中文说清「被占 + 怎么办」、是否出现误导性的「启动中」） | 无（这一项已完全自动化，并已固化为 `picore/tests/test_port_conflict.py`） |

**注意探针的边界**：它起的子进程是 `picore/fake_pi`，所以 RSS 代表"PiMac 包装层的开销"，
不代表用户真实对话时的内存峰值。上表只是把**测量**这一半自动化了，**27 项动作组里没有任何一项
可以因此被替代签字**——连 CT-04 也还差"真实项目各发一轮时的 CPU 曲线"那一半；而"另一台机器试
`/pair/claim`""lldb 读内存"这类，本质上只有人能回答。探针的价值在于：人做判定时不必再手工采样。

### 0.2 当前实测基线（2027-01-01，macOS 27.3 / pi 1.10.0）

| 项 | 实测值 | 复现命令 |
|---|---|---|
| 冷启动到 ready | 中位数 75.3 ms（68.2–83.1 ms，n=3） | `picore/.venv/bin/python scripts/acceptance-probe.py --md` |
| 3 项目并发启动 | 全部启动 404.5 ms；单进程 RSS 15.7 / 15.9 / 15.7 MB；合计 47.3 MB | 同上 |
| 端口冲突报错质量 | 退出码 3，中文说清「被占 + 怎么办」，无「启动中」误导日志 | 同上 |
| 真 pi 四臂（借 `pi` 自带登录态，未用 env key） | 3 passed / 1 skipped（权限往返未触发 `ui.request`），122 s，pi 1.10.0 | `PIMAC_REAL_PI_BIN=$(which pi) picore/.venv/bin/python -m pytest -o addopts="" -q picore/tests/test_real_pi.py -k "reaches_ready or get_messages"` |
| quality 门禁（GitHub 真跑） | 提交 `fe6faee` 五个 job 全 success：gates / semgrep / picore / swift / web | Actions run 52996023547 |

这组数字只代表"那台机器、那次运行"。换机器或换 `pi` 版本都要重跑，判定标准仍由人定——这里固定的是采样，不是结论。

---

## 1. 真实环境兼容性

| 编号 | 事项 | 为什么 AI 测不了 | AI 能提供的替代证据 | 人类验收动作（可勾选） | 责任归属 |
|---|---|---|---|---|---|
| RC-01 [现在] | 真实 `pi` 二进制 RPC 互通（握手/流式/权限往返） | `test_real_pi.py` 默认 skip（需 `PIMAC_REAL_PI_BIN`）；fake_pi 是被测方自己写的模拟器，等于自己判自己。**2027-01-01 更新**：本机已有 `pi` 1.10.0（`/opt/homebrew/bin/pi`），契约两臂已实测通过，流式与权限往返仍缺模型凭据 | `test_real_pi.py` 四个骨架已就位（`PIMAC_REAL_PI_BIN` 触发）；`docs/PI_RPC.md` §6 核对表 | ☑ 2027-01-01 四臂跑通：3 passed / 1 skipped（权限往返该 `pi` 配置未触发 `ui.request`，用例允许 skip 不判失败），pi 1.10.0，122 s；□ 把真机 stdout JSONL 存为 `protocol/fixtures/real_pi_*.jsonl` 供日后比对 | picore 维护者 |
| RC-02 [现在] | 真实 macOS 版本跨度（`LSMinimumSystemVersion=14.0`，实测仅 27.2.1） | 只有一台机器；AI 无法启动 14/15/26 虚拟机也不应替你做 | 打包脚本 `deploy/make_app_bundle.sh` 幂等可复现；`plutil -lint` 与 `codesign -dv` 输出可归档为基线 | □ 在至少一个非 27.x 系统（或 VM）双击 `PiMac.app`，记录启动是否报 `LSMinimumSystemVersion`/框架缺失 | macOS 端维护者 |
| RC-03 [现在] | 真实钥匙串 ACL 行为（ad-hoc 每次重签 cdhash 变化） | `KeychainStoreTests.swift` 全部注入 in-memory backend，从未调用真实 `SecItemAdd`；钥匙串需解锁态与真实签名身份 | 测试里已把「写入被拒（errSecAuthFailed 类）」建模成 backend 分支；`kSecAttrAccessibleWhenUnlocked` 语义可在文档写死 | □ 打包一次 → 保存 API Key → 重新打包再启动，确认是否弹「允许访问钥匙串」或旧条目失效；□ 锁屏状态下读取 Key，确认失败提示可理解 | macOS 端维护者 |
| RC-04 [现在] | 登录项 `SMAppService.mainApp` 在 ad-hoc 下的状态分布 | `.requiresApproval` / `.notFound` 只是 README 记录的一次观察；状态取决于系统版本与签名，AI 无法枚举 | `LoginItemController` 已把 `.failed/.requiresApproval` 显式外露不吞错；`deploy/dev.pimac.core.plist` 有 launchd 兜底 | □ 在 macOS 27.2 开关一次登录项，确认文案在「已登记/待系统批准/未找到」间正确变化；□ 重启后确认状态持久（未登记不复活） | macOS 端维护者 |
| RC-05 [v2] | 真实手机浏览器 PWA（iOS Safari / Android Chrome 版本差异） | 需要真机与真实浏览器；AI 只能跑 Node 下的 e2e | `web/e2e-smoke.mjs` 四场景（token+prompt、pair、readonly、reconnect）可在真机浏览器手动重放 | □ 用 iPhone Safari 与 Android Chrome 各完成一次配对+一轮对话+一次断网重连 | Web 端维护者 |

## 2. 安全模型的现实匹配度

| 编号 | 事项 | 为什么 AI 测不了 | AI 能提供的替代证据 | 人类验收动作（可勾选） | 责任归属 |
|---|---|---|---|---|---|
| SM-01 [现在] | 威胁模型是否成立：同用户恶意进程可读 `state.json`/`logs/`、可直连 127.0.0.1 | 这是风险接受判断，不是事实判断；README §3 未声明「同用户进程不在威胁模型内」 | 可列出具体暴露面清单（`base_dir` 布局、`/api/status` 无 token 返回内容、审计日志含 argv）；已确认 `state.json` 过滤敏感键 | □ 明确写下威胁模型一句话（谁在防御范围外）并进 README；□ 亲自 `cat` 一次 `state.json` 与 `logs/audit.log`，确认无明文密钥后签字接受 | 安全评审（本人） |
| SM-02 [现在] | token 走 URL query 的现实泄露路径（浏览器历史、代理日志、Referer） | 代码层「接受 query token」可断言，但现实中会不会被记录到第三方无法自动验证 | `extract_token` 的三条来源路径（Authorization/`X-PiMac-Token`/query）已明确；可在文档写死「仅 WS 首连可用 query」 | □ 在 Chrome 里用 `?token=` 连一次，检查历史记录与「开发者工具→网络→Referer」是否把 token 带出；□ 决定是否禁用 query 来源 | picore 维护者 |
| SM-03 [现在] | `/pair/claim` 与 `/pair/status/{id}` 未做来源限制（B1 残留风险） | 这是「是否可接受」的取舍，测试能证明「未限制」，不能证明「是否安全」 | `docs/REVIEW_FIXES.md:51` 已写明残留风险与补偿措施（128bit code、5 秒批准窗、4 位校验码 5 次上限） | □ 在另一台机器（同网段）尝试无 token 调 `/pair/claim`，确认拿不到可用凭据后决定是否接受；□ 决定接受则把结论写进 README | 安全评审（本人） |
| SM-04 [v2] | 同用户进程 attach 自身进程读内存中 secret | 需 lldb/`task_for_pid` 实测，且涉及 SIP 状态，AI 不应代你执行 | 可指出 secret 只存内存、不落盘（`secrets.py` + `SENSITIVE_STATE_KEYS`），并给出「重启即失效」的事实 | □ 用 `lldb -p <picore pid>` 尝试读 `SecretStore`，确认是否需要额外授权；□ 结论写进威胁模型 | picore 维护者 |
| SM-05 [v2] | 注入白名单绕过（`ANTHROPIC_BASE_URL` 类变量、argv 注入）在真实 pi 下的危害 | 需要真实 pi 的客户端行为才能判断危害边界；白名单本身已被单测钉住 | `test_env_policy.py` 用真实子进程快照证明确实不继承宿主变量；`_is_injectable` 白名单有正反例 | □ 真实 pi 下把 `ANTHROPIC_BASE_URL` 指到本地抓包代理，确认密钥是否被发往非预期地址 | picore 维护者 |

## 3. 并发与时序

| 编号 | 事项 | 为什么 AI 测不了 | AI 能提供的替代证据 | 人类验收动作（可勾选） | 责任归属 |
|---|---|---|---|---|---|
| CT-01 [现在] | 同一 project 两个客户端同时发 prompt（单 pi 进程内并发 turn） | 真实 pi 是否支持并发 turn 未知，fake_pi 不模拟该语义 | 可指明进程模型：一 project 一 `PiProcess`（`supervisor.py` 的 `ProjectRuntime`），同 project 多客户端共享；`ui.request` 去重有测试 | □ 手机 PWA 与 macOS App 同时对一个 project 发 prompt，观察是否串话/丢 delta/权限卡片错投 | picore 维护者 |
| CT-02 [现在] | 断线重连在真实网络抖动下的重放（WiFi→有线、合盖唤醒） | e2e 的 reconnect 是进程内伪造断线，不产生真实 TCP 半开与系统休眠 | `test_stream_sessions.py` 已钉死 `fromSeq` 语义与 `truncated` 标记；web 侧 `ledger.test.ts` 钉死按 seq 重建 | □ 长回答中切换网络并合盖 30 秒，确认界面无重复文本、无空洞；□ 观察 `stream.resend` 是否置 `truncated` 且 UI 有提示 | Web 端维护者 |
| CT-03 [现在] | 子进程在 turn 中途退出的清理时序 | fake_pi 有 `FAKE_PI_MODE=exit_mid_turn/crash`，但没有任何用例消费该模式；真实崩溃时的「turn 收尾 + 会话落盘 + 进程回收」顺序无法自动判对错 | fake_pi 注入开关已就位（README §2.2 列出 6 种模式），可一键起重放 | □ `FAKE_PI_MODE=exit_mid_turn` 起一次，人工确认：turn 以 `error/failed` 收尾、界面不留转圈、`pgrep` 无残留进程、`.jsonl` 完整 | picore 维护者 |
| CT-04 [v2] | 多项目并行多进程的资源竞争与端口/状态争用 | 需要同时开 N 个真项目，AI 只能开 fake | **进程数与 RSS 已由 `scripts/acceptance-probe.py --projects N` 量化**（只差真项目的 CPU 曲线）；进程模型一 project 一进程已明确 | □ 同时开 3 个真实项目各发一轮，观察 CPU/内存曲线与是否互相阻塞 | picore 维护者 |

## 4. 人机交互与体验

| 编号 | 事项 | 为什么 AI 测不了 | AI 能提供的替代证据 | 人类验收动作（可勾选） | 责任归属 |
|---|---|---|---|---|---|
| UX-01 [现在] | 错误提示是否可理解（20+ 错误码到人话的映射） | 可理解性是主观判断；`PermissionCard.test.tsx` 只能断言文本存在，不能断言「用户看懂」 | 可导出错误码全量清单与现有 UI 文案对照表（含 `READ_ONLY_MODE`、`PATH_ESCAPE`、`AUTH_BAD_TOKEN`） | □ 逐条制造 6 类错误（无 token、路径逃逸、只读、配对过期、pi 缺失、协议不兼容），记录每条文案是否让你知道下一步做什么 | Web + macOS 端维护者 |
| UX-02 [现在] | 只读模式是否会被误操作绕过（`PI_WEB_TOKEN=off` 下界面仍可点写操作） | 服务端拒绝有测试，但「界面是否先置灰、报错后是否引导」属体验判断 | `api/http.py` 9 处 `require_writable` 与 WS 6 类消息的拒绝点已定位，可给出「哪些按钮会撞墙」的映射 | □ 只读模式下逐个点：新建项目、删会话、保存 Key、git worktree 删除、权限应答，确认每个都给出「只读」而非泛化失败 | Web 端维护者 |
| UX-03 [现在] | 数学公式降级为等宽纯文本后的可读性 | 需人眼判断；无 KaTeX 是既定取舍 | 降级点已定位三处（`ChatModels.swift` 的公式降级点、`ConversationView.swift` 的公式渲染分支、`markdown.tsx` 的导入段），可生成一份含长公式/矩阵/行内公式的样例会话 | □ 用一份含 `$$...$$` 长公式的会话，确认等宽下是否仍可读、是否撑破气泡、是否可复制 | Web + macOS 端维护者 |
| UX-04 [现在] | 配对流程真实手感（输码 + 5 秒批准窗口） | 5 秒窗口在自动化里是 fake clock，真实人操作是否来得及只有人能答 | `pairing.py` 的 ttl/approve_window 参数化已就绪，可给出窗口时间轴图 | □ 用真手机从扫码/输码到本机点「批准」完整走 3 次，记录是否超时、超时提示是否说得清 | Web 端维护者 |
| UX-05 [v2] | 长会话滚动与流式输出视觉抖动 | 属视觉判断，JSDOM 测不到合成层与滚动锚定 | 前端 ledger 重建逻辑有单测，可保证「数据正确」这一半 | □ 开一个 500+ 消息的会话，滚到中部再触发流式输出，确认不跳位、不闪 | Web 端维护者 |

## 5. 性能与资源

| 编号 | 事项 | 为什么 AI 测不了 | AI 能提供的替代证据 | 人类验收动作（可勾选） | 责任归属 |
|---|---|---|---|---|---|
| PF-01 [现在] | 长会话内存上界（PiCore 单进程 + 前端 ledger + 8192 块 ring） | 需真实时间与真实长会话才能看出增长曲线；单测只能给瞬时快照 | 可给出三段内存构成清单（`StreamAggregator` ring、`AuditLog._memory` 上限 1000、前端 ledger），并标注各自上限 | □ 连开 2 小时真实会话，每 15 分钟记一次 `ps -o rss` 与浏览器内存，确认曲线收敛而非线性上涨 | picore 维护者 |
| PF-02 [现在] | `logs/audit.log` 无轮转、无上限 | 增长是累积效应，测试看不到；`audit.py` 只对内存列表设了 `memory_limit=1000`，文件是纯 append | 已确认无 rotate 代码（`grep rotat` 零命中）；可写一个只读统计脚本给出「每 1000 次操作约多少 KB」的换算 | □ 查看当前 `logs/audit.log` 大小并估每日操作量；□ 决定「加轮转」还是「文档写明需手动清理」，写进 README | picore 维护者 |
| PF-03 [现在] | resend 缓冲窗口是否够（8192 块 × 20 字符 ≈ 160KB） | 「真实长回答有多长」取决于真实 pi 与真实使用；本地只有 fake 输出 | 默认值已确认（`stream.py` 的 `StreamAggregator` 默认值：`interval_ms=24`、`max_chars=20`、`ring_size=8192`），可给出「约多少字符后断线开头补不回来」的算术 | □ 让真实 pi 输出一段 50K+ 字符回答，中途断线，确认恢复后开头是否缺失、`truncated` 是否提示到位 | picore 维护者 |
| PF-04 [v2] | 单文件 2MB / 消息 8MB / diff 3000 行上限是否匹配真实项目 | 需要真实大仓库与大 diff | 上限常量已定位（`config.py` 的三处上限常量），可列出超限时的错误码与提示 | □ 在真实大仓库里打开一个 5MB 文件与一个 3000+ 行 diff，确认报错清晰且不卡死 | picore 维护者 |

## 6. 分发与合规

| 编号 | 事项 | 为什么 AI 测不了 | AI 能提供的替代证据 | 人类验收动作（可勾选） | 责任归属 |
|---|---|---|---|---|---|
| DC-01 [现在] | 无开发者签名 / 公证 / DMG，产物不可分发 | 本机 `security find-identity` 为 0 个有效身份，AI 无法获得证书 | `deploy/make_app_bundle.sh` 可复现 ad-hoc 产物；`deploy/build.sh` 的签名/公证待办段 已把「签名/公证/装订/DMG」四步写成待完成清单（含 `notarytool`/`stapler`/`hdiutil` 命令） | □ 决定 v1 是否只做本机自用并写进 README；□ 若需分发，先去 Apple Developer 取证书再做一次完整 notary 流程 | 发布负责人 |
| DC-02 [现在] | 隐私与权限申报（无 `PrivacyInfo.xcprivacy`、无 entitlements、`Info.plist` 无任何 `UsageDescription`） | 是否构成合规缺失取决于分发形态（自用/内测/上架），AI 无法替你定性 | `Info.plist` 12 个键可完整列出（无 `NS*UsageDescription`、无沙箱）；`find` 确认无 `.entitlements` 与 `PrivacyInfo.xcprivacy` | □ 决定分发形态后，找一份对应清单逐项打勾（读文件系统、执行子进程、网络访问）；□ 自用则写「非分发版本，无隐私申报」进 README | 发布负责人 |
| DC-03 [现在] | 干净机器首次运行的 Gatekeeper 体验 | ad-hoc 签名在「别人机器」的表现无法在本机复现（本机已信任自己） | 可给出预期提示形态与解除命令（`xattr -d com.apple.quarantine`），并标明这是绕过而非修复 | □ 在另一台 Mac（或新建用户）下载 `PiMac.app` 双击，记录被拦时的文案与是否需要手动放行 | 发布负责人 |
| DC-04 [v2] | 第三方依赖与 pi 二进制的许可证合规 | 需人工核对许可证文本与分发方式 | 可导出依赖树（`package.json` / `pyproject.toml`）成清单，标注各自 license 字段 | □ 逐项核对 license 是否允许你的分发形态；□ 若分发，确认 `pi` 二进制的再分发许可 | 发布负责人 |

---

## 7. 禁止事项：看起来像测试、实际只产生虚假信心的做法

| 做法 | 为什么是虚假信心 |
|---|---|
| 跑通 `fake_pi` 就声称「pi 兼容性已验证」 | fake_pi 是按本项目预期写的模拟器，它通过只证明「实现与自己一致」，不证明与真实二进制一致；真实 pi 的字段名、时序、错误码差异它一概不产生 |
| 给 UX 文案写断言（如 `PermissionCard.test.tsx` 断言某段文本存在、`test_secrets` 的 `test_put_then_get_never_returns_plaintext` 断言 `"secret.set" in audit_log`） | 断言的是「字符串出现过」，与「用户看得懂、知道下一步」零相关；文案改好改坏都不影响绿 |
| 用固定 `sleep` 覆盖时序（重连、5 秒批准窗口、流式节流） | sleep 只证明「等够了就过」，真实竞态窗口随机器负载浮动；机器慢一点就漏，快一点就假绿 |
| 用 in-memory backend 测 `KeychainStore` 然后声称钥匙串已验证 | 现有 `KeychainStoreTests` 全部注入内存后端，真正会出问题的 `SecItemAdd` 被拒（ad-hoc 签名下最常见）恰好被完全绕开 |
| 在 CI/Linux 容器里跑 macOS 相关测试并声称覆盖登录项/钥匙串 | 容器里既无 `SMAppService` 也无钥匙串，相关分支要么被 mock、要么被 skip，绿只是「未执行」的另一种说法 |
| 用覆盖率数字替代真机跑 | 覆盖率只说明行被执行，不说明环境正确；`test_real_pi.py` 默认 skip 也会让真机相关代码显示为「已测」范围之外，但没人看那个洞 |
| ad-hoc 签名打包成功就声称「可分发性已验证」 | ad-hoc 只保证本机自签名完整，Gatekeeper 判定、公证票据、他人机器下载后的拦截全都不在其证明范围内 |
| 把 `assert errors == []`、`assert True`、`assert x is not None` 一类写成「线程安全/健壮性」测试 | 这类断言只证明「没抛异常」，任何实现删减都通过；实测把 `secrets.py` 11 处锁全删，全量 219 项仍全绿 |
| 用「多跑几遍 e2e 都过了」代替并发验证 | 重复跑同一路径只增加同一结果的采样次数，不增加并发交错形态；真正的双客户端并发（CT-01）一次都没进入过 |

---

## 8. 建议顺序

本项目为单人开发，表中角色即本人。建议按「picore 维护者 → macOS 端维护者 → Web 端维护者 → 发布负责人 → 安全评审」顺序自审；安全评审（SM-01 / SM-03）与发布（DC-01 / DC-02）两组不要在同一轮自评，隔一天再看更容易发现问题。

## 9. 与自动化测试的关系

- 本清单**不替代**测试，也不被测试替代：`picore` 侧 `pytest` 与 `macos` 侧 `swift test` 负责「实现是否自洽」，本清单负责「在真实环境下是否成立」。
- 任何一项在本清单里未勾选，就不应在对外说明里写成「已验证」。
- 新增已知边界时，优先补进本文件对应分类，再同步 README §2。
*（内容由AI生成，仅供参考）*
