# PiMac 实现计划（依据 PRD v1.0 + 评审意见）

## 0. 本文件的作用

把 `PiMac-需求文档-v1.0.md`（下称 PRD）与评审意见落地为可执行的工程规格。
凡 PRD 与评审意见冲突处，**以评审意见为准**（见第 4 节"评审修正对照"）。
凡 PRD 未定义处，本文件给出补充定义，实现与文档必须同步更新。

## 1. 组件与目录

```
PiMac/
├── docs/
│   ├── IMPLEMENTATION_PLAN.md      本文件
│   ├── PROTOCOL.md                 Bridge 协议字段级定义（由 protocol/bridge.schema.json 生成）
│   └── PI_RPC.md                   pi RPC 能力核对表（含未验证项标记）
├── protocol/
│   └── bridge.schema.json          JSON Schema 单一真源，Swift / TS / Python 均由此校验
├── picore/                         PiCore（Python 3.11 + FastAPI + uvicorn）
│   ├── pyproject.toml
│   ├── picore/
│   │   ├── __main__.py             入口：参数解析、单实例锁、启动 uvicorn
│   │   ├── config.py               state.json 读写（原子替换 + .bak 回退）
│   │   ├── security.py             token 常数时间比较、本地判定、Origin 白名单、CSP 响应头
│   │   ├── pairing.py              一次性配对码（128bit / 5min / 首用即废）+ 4 位校验码
│   │   ├── devices.py              DeviceRecord 持久化与 token 吊销（补 PRD 遗漏）
│   │   ├── rpc/
│   │   │   ├── process.py          pi 子进程 spawn / 半行解析 / stdin 队列背压 / stderr 采集
│   │   │   ├── supervisor.py       每项目一个 supervisor、崩溃 1s 内检测、setpgid 进程组终止
│   │   │   ├── commands.py         prompt / steer / abort / get_messages / new_session / ...
│   │   │   └── events.py           事件归一化（agent_start / message_update / tool_execution_* / ...）
│   │   ├── sessions.py             .jsonl 扫描（排除 _trash）、列表、trash、导出
│   │   ├── workspace.py            项目注册、git diff/status、目录树、文件读取（realpath 校验）
│   │   ├── permissions.py          extension_ui_request 配对算法、超时关闭、四种对话框
│   │   ├── translate/
│   │   │   ├── commands.json       命令翻译查表（≥30 条规则）
│   │   │   └── translate.py        匹配 + 未识别原样返回
│   │   ├── stream.py               16–33ms / ≥20 字符合批、seq 编号、lastSeq 补发
│   │   ├── api/
│   │   │   ├── http.py             /api/* 路由（含 403 本地限制）
│   │   │   ├── ws.py               /ws Bridge WebSocket（hello 握手、Origin 校验）
│   │   │   └── static.py           PWA 静态资源（no-store 策略）
│   │   └── errors.py               错误码表（PRD 第 13 章，一处定义）
│   ├── fake_pi/                    测试替身：流式、工具调用、阻塞式权限对话框、历史重建
│   └── tests/                      pytest：协议、安全、路径逃逸、配对、崩溃检测
├── macos/                          PiMac.app（SwiftUI，SPM 可 swift build）
│   ├── Package.swift
│   ├── Sources/
│   │   ├── PiMacKit/               共享协议模型 + BridgeClient + 领域层（无 UI 依赖）
│   │   │   ├── Model/              Project / SessionSummary / ToolRunGroup / PermissionRequest ...
│   │   │   ├── Transport/          BridgeClient(URLSessionWebSocketTask)、重连退避、lastSeq
│   │   │   └── Domain/             SessionStore / PermissionCenter / WorkspaceStore / ConfigStore
│   │   └── PiMacApp/               SwiftUI 视图层（不得持 Pipe / Process）
│   └── Resources/                  commands.json、扩展兼容矩阵等
├── web/                            手机端 PWA（React 19 + Vite + TS）
├── deploy/
│   ├── dev.pimac.core.plist        launchd（SMAppService 优先，plist 作兜底）
│   └── build.sh                    构建脚本（swift build / npm build / 打包 DMG 占位）
└── README.md                       含"能做什么 / 不能做什么 / 安全边界"
```

## 2. 实现铁律（来自 PRD §7.1 与评审）

1. 视图层不得直接持有进程对象或 Pipe；一律经领域层。
2. 转录权威数据是磁盘 `.jsonl`，界面重建必须走 `get_messages`。
3. 所有配置写入走"临时文件 + 原子替换"，并保留 `.bak`。
4. 所有路径校验在 PiCore 侧完成（`realpath` + 项目根前缀），前端只做辅助。
5. 权限选项**逐字呈现**，默认选中项必须最保守。
6. 执行类请求（prompt / shell / 打开项目）必须在服务端判定只读模式并拒绝，而非只灰化按钮。
7. 任何直连命令（`git worktree remove`、`pi install`、`/bash`、kill）都必须登记到权限中心的审计日志，不得静默执行（修 B9）。

## 3. 里程碑与本轮范围

| 阶段 | 内容 | 本轮 |
|---|---|---|
| M1 协议地基 | PiCore spawn pi、Bridge 握手、prompt/流式/get_messages、fake_pi、崩溃检测 | ✅ 必须 |
| M2 可用工作台 | 项目/会话侧栏、流式对话、工具折叠、时间分隔、命令面板 | ✅ 必须 |
| M3 安全与洞察 | 权限中心（四类对话框 + 翻译表 + 超时）、Changes/Files、路径安全 | ✅ 必须 |
| M4 手机端 | PWA、配对（修正后链路）、会话浏览、发指令/停止、审批、只读 diff、重连补发 | ✅ 骨架 + 主链路 |
| M5 收尾分发 | 会话树、worktree、模型配置、通知、签名公证 | ⬜ 后续 |
| P1/P2 | 通知、菜单栏、多窗口、扩展管理面板 | ⬜ 后续 |

v0.1 交付判定：`picore` 单测通过；`swift build` 通过且 App 能连本地 PiCore 展示会话与流式回复；PWA 能配对并在浏览器完成一轮对话；README 写清安全边界。

## 4. 评审修正对照（必须体现）

| 编号 | 评审问题 | 实现要求 |
|---|---|---|
| B1 | 配对流程与"仅本机"冲突 | 配对分两段：**扫码发起**由手机侧持有一次性码 → 手机把 `code + 4 位校验码` 提交到 `/api/pair/confirm`；PiCore 在 **Mac App（本机 WS 客户端）** 侧弹确认，只有本机 WS 会话能批准。代理头一律视为非本机（`X-Forwarded-For`/`Forwarded`/`X-Real-IP`/`Tailscale-User-Login`）。`tailscale serve` 场景必须先走 `tailscale whois` 判定，否则配对不可用需在文档明示。 |
| B2 | Bridge 协议无字段级定义 | `protocol/bridge.schema.json` 定义全部消息族与四种 `ui.request` payload（`select` 含 `options[]` 与 `defaultIndex`，`confirm` 含 `default`，`input` 含 `placeholder/secret`，`editor` 含 `initialText/language`），双端由此校验。 |
| B3 | pi 启动参数未规范 | 固定：`pi --mode rpc`（cwd = 项目路径）；进程组 `start_new_session=True`；就绪判定 = 收到首条合法 JSON 行或 `agent_ready`，超时 20s 记 `PI_SPAWN_FAILED`；退出码与 stderr 前 20 行入日志；kill 走 `os.killpg`。 |
| B4 | 7 处 FR 依赖未验证 RPC | `docs/PI_RPC.md` 标明"已验证 / 未验证 / 不可用"；未验证项在功能上做**运行期探测 + 降级**（如 `capabilities` 不含即隐藏入口），不得硬依赖。 |
| B5 | 后台任务 P0 但契约未定 | 已按扩展契约落地在 PiCore 侧：`/api/tasks` + `event:task.updated`，由 `hello.ack.capabilities.backgroundTasks` 门控 UI 入口；不依赖 pi RPC，生命周期随 PiCore 进程。 |
| B6 | KaTeX 与无 WebView 冲突 | v0.1 数学公式降级为等宽纯文本（`$...$` 原样显示），在 README 标注；接入 Swift 渲染器前不承诺 KaTeX 覆盖。 |
| B7 | 平台层空白 | launchd：优先 `SMAppService`（SMAppService.agent），`KeepAlive` 改为 `{SuccessfulExit=false}` 以避免无法退出；沙箱：v0.1 不开 App Sandbox（需访问项目与 pi），在 README 说明理由；TCC：首次访问受保护目录时引导授权。 |
| B8 | API Key 矛盾 | 只存 Keychain 引用；PiCore 通过**受限环境变量注入 + 子进程环境**传递，不落日志、不进 state.json；界面只显示 `已配置 / 未配置`。 |
| B9 | 直连命令绕过权限 | `git worktree remove` / `pi install` / `/bash` / kill 全部经 `audit` 模块记录（时间、命令、发起端、结果），并在 UI 变更历史中可见。 |

## 5. 其他必改项

- 交叉引用：错误码表指向本文档第 13 章；`custom()` 说明指向 FR-406；命令翻译表指向 FR-403；删除 FR-105 中对不存在的 FR-604 的引用（改为"P1 全文索引，未实现"）。
- `/share` 不纳入 v0.1 命令面板（与"无第三方中继"冲突）。**已落地（0.3.5 后）**：`POST /api/sessions/{id}/share` 与 WS `share_session` 默认只导出到本机，`upload: true` 才上传 gist；macOS 右键菜单撤掉 gist 入口，只保留「导出为 HTML…」。
- 形态 C（公网暴露）在代码中**不提供配置入口**，仅在文档说明风险。
- "断网功能完整"改为"断网时本地会话与查看功能可用，包管理与更新不可用"。
- `⌘⇧N` 新窗口标 P2，不依赖 P1 能力。
- 配置生效：推理档位立即生效（运行期 RPC 探测成功时），压缩设置明确"下次重启生效"。
- `~/.pi/agent` 写操作只允许 `AGENTS.md` / `APPEND_SYSTEM.md` / `settings.json`（原子写 + `.bak`），其余只读。
- AC-1204 改为：停止后 5s 未结束**弹询问**，用户不响应则保持"等待用户决定"状态并在 UI 明示（不自动强杀）。
- 会话文件路径统一为 `~/.pi/agent/sessions/*.jsonl`（不使用 `~/.pi/agent/*.jsonl`）。
- PWA 不复用 React 组件跨端，只共享协议与交互规则。

## 6. 已知环境约束

- 本机 `pi` 未在 PATH 中：PiCore 必须支持 `PI_BIN` 环境变量与手动指定路径，并在缺失时给出 `PI_NOT_FOUND` 引导；开发/测试使用 `fake_pi`（一个 Python 脚本，模拟 pi --mode rpc 的 JSONL 协议）。
- Swift 6.4 / Xcode 27，用 SPM 构建（不依赖 .xcodeproj，便于 CI 与命令行验证）。
*（内容由AI生成，仅供参考）*
