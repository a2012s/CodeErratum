# 字幕工坊 Subtitle Studio

一个 macOS 原生 GUI 工具：把**没有中文字幕的日语/韩语影视**自动转成中文字幕。语音识别可选**本地引擎**（Qwen3-ASR / Whisper 双引擎，全程离线）或**云端引擎**（qwen-audio-3.0-asr-flash，准确度更高，音频会上传）；翻译可选本地 Ollama 或在线大模型 API。选择本地后端时视频与字幕不会离开本机；选择云端/在线后端时音频或字幕文本会发送给对应服务商。

核心链路：`ffmpeg` 抽音频 → 语音识别（本地 `Qwen3-ASR-1.7B` / `whisper.cpp`，或云端 `qwen-audio-3.0-asr-flash`）→ 保存原语言 `.srt` → 翻译（本地 Ollama / 在线 OpenAI 兼容 API）→ 输出与视频同名的 `.zh.srt`。

仓库镜像：[Gitee](https://gitee.com/a2012swjj/subtitle-studio) · [GitHub](https://github.com/a2012s/subtitle-studio)（两边同步，内容一致）

## 功能

- 拖入视频或已有 `.srt`，支持一次拖多个文件
- 自动生成中文字幕，保留字幕编号与时间轴
- **语音识别三引擎**：
  - **云端 `qwen-audio-3.0-asr-flash`（v1.5.0，准确度最高）**：日语人名、同音词、专有名词识别明显更稳，断句自然；音频按 240 秒切段上传，字级时间戳还原字幕。复用「API 设置」里的 Base URL 与 Key，无需下载任何模型。约 ¥0.00022/秒（≈ ¥0.79/小时）。**音频会上传到你配置的服务商**。
  - **本地 Qwen3-ASR-1.7B**（默认优先）：阿里通义开源，Apache-2.0，非 Whisper 架构，Apple Silicon MLX 本地推理；未安装其运行环境时自动回退 Whisper large-v3。
  - **本地 Whisper large-v3**：离线可用，无需 API。
  - 可在「环境检查」面板切换，命令行用 `ASR_BACKEND=auto|qwen|whisper|cloud`
- 识别完成后先保存一份原语言字幕（如 `电影名.ja.srt` / `电影名.ko.srt`），再输出中文 `电影名.zh.srt`；可用 `SUB_KEEP_ORIG=0` 关闭
- 语言可选：自动识别 / 日语 / 韩语
- **翻译后端可选**：本地 Ollama（`qwen3:14b` / `qwen3.5:9b`）或在线 OpenAI 兼容 API
- 在线 API 内置服务商预设（DeepSeek / OpenAI / 通义千问 / 智谱 / Moonshot / 硅基流动），也可自定义任意兼容接口
- **GUI 内「测试连接」按钮**：发一个极小请求验证 API 是否接通，显示服务商返回的原文与错误码
- 密钥只写入本机 `UserDefaults`，不上传
- 启动时环境自检随翻译后端切换：在线模式不再要求 Ollama
- 环境缺失时，一键复制诊断信息给 WorkBuddy 自动配置
- **运行日志可复制**：支持选中文字 ⌘C、右上角「复制日志」一键复制全部、右键复制单行
- **翻译过程实时显示中文**：每批翻译完成后，日志按 `#编号 原文：…` / `#编号 中文：…` 成对输出，并标注本批范围（如 `译文 1-30/47`）
- 单窗口运行，重复拖入/用 App 打开文件不会重复启动任务
- 完成后可在 Finder 中直接定位字幕文件

## 效果边界

根据整片实测，日语音频→中文字幕的端到端语义准确率约 **83–85%**。敬语、专有名词和时间轴建议人工抽查。

**云端引擎（v1.5.0，推荐追求准确度时用）**：`qwen-audio-3.0-asr-flash`。在低码率影视音源整片实测中，对人名、同音词、专有名词的识别明显优于两个本地引擎——本地引擎在人名、同音词、固定搭配上出现的多处误识，云端均可正确还原；断句也更接近自然语句。整片（2 小时 16 分）切 35 段全部成功，约 ¥1.8。缺点是需联网、音频会上传，且依赖服务商开通该音频模型。

**Qwen3-ASR 本地模型（v1.4.0）**：除 Whisper 外新增 Qwen3-ASR-1.7B + Qwen3-ForcedAligner-0.6B，全程本机推理。实测对比：

- 同一批素材上两者**各有胜负，不是全面碾压**：Qwen3-ASR 在部分口语、同音词和拟声表达上比 Whisper large-v3 更贴近原意，Whisper 在另一些词上又更准；两者都会出现听错、把词写成同音字的情况，低码率音源上差异属于错误分布不同。
- 整片（2 小时 16 分，低码率影视音源）：Qwen3-ASR 分 530 块识别，纯识别约 **5 分钟**（M4，本机实测，Whisper large-v3 约 13 分钟）；输出合入短语气词后 929 条字幕，最长单条 **5.9 秒**、无跨分钟（Whisper 版 863 条、最长 28.5 秒）。
- Qwen3-ASR 需要额外下载约 4.3GB 模型（`~/.cache/qwen3-asr/`）；不装也能继续用 Whisper。

**识别精度与重复幻觉**：影片里出现长时间无对白或纯背景音乐时，Whisper 可能循环输出同一句无意义字幕（实测曾连续输出数百条相同内容）。默认使用完整版 `large-v3` 模型（比 `large-v3-turbo` 日语识别更准），配合 **Silero VAD** 与 `-mc 0`（不携带上文）、`-sns`；翻译前还会把连续 4 条及以上完全相同的字幕合并为 1 条作为兜底（可用 `SUB_DEDUPE_MIN` 调整）。

**时间轴修正（v1.3.1）**：`whisper-cli` 内置 `--vad` 直接处理整片时，长音频会漏检中后段对白，且 VAD 拼接音频后时间映射会在长静音处把下一句的开始时间错标到上一句结尾，出现单条字幕持续几分钟、与说话对不上的问题。现在改为：每 120 秒分块检测人声（`whisper-vad-speech-segments`）→ 合并全片说话区间 → 只拼接人声区间交给 `whisper-cli` 一次性识别 → 按人声区间把时间映射回原时间轴并限制每条字幕在对应区间内。

翻译提示词会把原文当作「可能有同音误识别、断句过碎」的 ASR 结果，要求模型结合上下文推测真实含义再翻；在线翻译后端建议使用非 flash 的较强模型，轻量模型在断句多、口语密集的片子上容易翻偏。

另外，低码率或低质量音源本身信息损失较大，个别同音、近音词容易被误识别成别的词，属于素材上限。

macOS 系统自带字幕只支持英语语音生成英文字幕，也不支持把日/韩语音直接翻成中文字幕，所以本项目走本地模型链路。

## 环境要求

- macOS 14 及以上，Apple Silicon（M 系列）芯片
- Xcode Command Line Tools
- Homebrew
- ffmpeg
- **选择云端识别（`ASR_BACKEND=cloud`）时**：无需 whisper.cpp / 语音模型 / VAD 模型，只需下方「在线」API 配置（复用同一份 Base URL 与 Key）
- **选择本地识别时**才需要：
  - whisper.cpp（提供 `whisper-cli` 与 `whisper-vad-speech-segments`，需支持 `--vad`，建议 1.9 及以上）
  - whisper 语音模型 `ggml-large-v3`（约 3.1GB，高精度；使用 Qwen3-ASR 时可暂不下载）
  - VAD 语音检测模型 `ggml-silero-v5.1.2`（约 0.9MB，用于跳过无对白片段、抑制循环幻觉）
- **推荐可选**：Qwen3-ASR 本地识别（Python 3.10+ / Apple Silicon）
  - `mlx-qwen3-asr[aligner]`（含日语/韩语分词对齐依赖）
  - 模型 `Qwen3-ASR-1.7B-8bit`（约 2.5GB）与 `Qwen3-ForcedAligner-0.6B`（约 1.8GB），首次识别自动从 ModelScope 下载到 `~/.cache/qwen3-asr/`
- 翻译后端二选一：
  - **本地**：Ollama + 翻译模型
  - **在线**：任意 OpenAI 兼容 `/chat/completions` 接口 + API Key（无需 Ollama）
- 可选播放器：IINA / VLC / mpv / Infuse

Intel Mac 可直接用命令行脚本 `auto_subtitle.command`，GUI App 当前仅编译 arm64。

## 安装依赖

```bash
# Xcode Command Line Tools（如已安装可跳过）
xcode-select --install

# Homebrew 依赖
brew install ffmpeg whisper-cpp
brew install --cask ollama

# 推荐：安装 Qwen3-ASR 本地识别运行时（日语/韩语更准；需 Python 3.10+）
uv tool install "mlx-qwen3-asr[aligner]"    # 没有 uv 可用：pip3 install "mlx-qwen3-asr[aligner]"

# 本地翻译后端：启动 Ollama 并拉取翻译模型（选在线 API 可跳过这几行）
open -a Ollama
ollama pull qwen3:14b

# 下载 whisper 语音模型与 VAD 模型（国内建议用 hf-mirror）
mkdir -p ~/.cache/whisper
curl -L -o ~/.cache/whisper/ggml-large-v3.bin \
  https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/ggml-large-v3.bin
curl -L -o ~/.cache/whisper/ggml-silero-v5.1.2.bin \
  https://hf-mirror.com/ggml-org/whisper-vad/resolve/main/ggml-silero-v5.1.2.bin
```

> 两个模型缺失时，命令行脚本首次运行也会自动下载；GUI 版把 `ggml-silero-v5.1.2.bin` 列为必需环境项。

> Qwen3-ASR 的模型无需手动下载：首次识别时会自动从 ModelScope 拉取到 `~/.cache/qwen3-asr/Qwen3-ASR-1.7B-8bit/` 与 `~/.cache/qwen3-asr/Qwen3-ForcedAligner-0.6B/`；也可手动执行 `python3 asr_qwen.py --download` 预先下载（约 4.3GB）。

模型体积：`ggml-large-v3` 约 3.1GB，`Qwen3-ASR-1.7B` 约 2.5GB + 对齐模型 1.8GB，`qwen3:14b` 约 9GB。选在线 API 时不需要本地翻译大模型；装了 Qwen3-ASR 时甚至不需要 Whisper 语音模型。

## 配置在线大模型 API

在 App 顶部点「API 设置」：

1. 「翻译后端」选 **在线 API**
2. 从「服务商预设」选一家（或选「自定义」），会自动填好 Base URL 和推荐模型名
3. 填入该服务商的 API Key
4. 点 **测试连接**：成功会显示服务商返回的模型名和回复；失败会显示 HTTP 状态码与错误内容
5. 点「完成」保存，回到主界面即可看到策略已切换

任何兼容 OpenAI `/chat/completions` 的服务都能用，包括自建网关。连接测试用的是一次约 16 token 的最小请求，测试本身基本不产生费用。

命令行方式等价配置：

```bash
TRANSLATE_BACKEND=openai \
LLM_BASE_URL=https://api.deepseek.com/v1 \
LLM_API_KEY=你的密钥 \
LLM_MODEL=deepseek-chat \
./auto_subtitle.command 电影.mkv
```

可选项：`LLM_TIMEOUT`（秒，默认 120）。预设只用于填写方便，可随时手动改成任意兼容地址。

## 下载发行版（无需编译）

[Gitee Releases](https://gitee.com/a2012swjj/subtitle-studio/releases) 提供编译好的 App：

- 直接下载（v1.5.0）：[Gitee](https://gitee.com/a2012swjj/subtitle-studio/releases/download/v1.5.0/SubtitleStudio-1.5.0-macos-arm64.zip) · [GitHub](https://github.com/a2012s/subtitle-studio/releases/download/v1.5.0/SubtitleStudio-1.5.0-macos-arm64.zip)
- 适用：**Apple Silicon（M 系列）+ macOS 14 及以上**
- Intel Mac 请下载源码后用命令行脚本，GUI 版当前只编译 arm64

安装步骤：

1. 下载 zip 并解压，得到 `SubtitleStudio.app`
2. 拖进「应用程序」文件夹
3. **首次打开**：按住 Control 点击图标 → 选择「打开」→ 在弹出的对话框中再点「打开」

> 为什么不能直接双击？发行版用的是 ad-hoc 签名，没有 Apple Developer ID 公证，macOS Gatekeeper 会拦截首次启动。右键打开只需做一次，之后可正常双击。若右键菜单没有「打开」，在终端执行：
>
> ```bash
> xattr -cr /Applications/SubtitleStudio.app
> ```
>
> 想彻底去掉这个提示，需要加入 Apple Developer Program（年费）并用 Developer ID 签名 + 公证。

下载后按所选识别引擎准备环境：选择**云端识别**只需 ffmpeg + 在「API 设置」填好服务商 Base URL 与 Key（无需本地模型）；选择**本地识别**需按上面的「安装依赖」准备 ffmpeg、whisper-cli，推荐再装 `mlx-qwen3-asr[aligner]`（模型首次识别自动下载）。翻译后端可选本地 Ollama 或在线 API。App 启动时会按当前引擎自检并提示缺什么。

## 从源码构建 App

```bash
git clone https://gitee.com/a2012swjj/subtitle-studio.git
cd subtitle-studio
./build_app.sh
open "字幕工坊.app"
```

构建脚本会生成 `字幕工坊.app`，内置脚本副本和图标，并做 ad-hoc 签名。首次打开若被 Gatekeeper 拦截，右键 → 打开即可。

## 使用

1. 打开「字幕工坊」
2. 等待顶部环境检查显示“环境就绪”（点「环境检查」可在详情面板底部切换语音识别引擎：自动优先 Qwen3-ASR / 仅 Qwen3-ASR / 仅 Whisper / 云端最准）。选云端后只需在「API 设置」填好 Base URL 与 Key，无需本地模型；注意音频会上传。
3. 把视频文件拖进窗口，或点击“选择文件”
4. 运行日志区会实时滚动：语音识别阶段显示带时间轴的原文片段；翻译阶段按批显示对照结果：

   ```text
   译文 1-30/47
   #1 原文：こんにちは、はじめまして。
   #1 中文：你好，初次见面。
   ```

5. 日志支持直接选中复制，也可点右上角「复制日志」一键复制全部，或右键某一行单独复制
6. 生成完成后，字幕保存在视频同目录：`电影名.zh.srt`（中文）与 `电影名.ja.srt`（原语言）

播放器兼容性：

- **IINA / mpv**：通常自动加载同名字幕
- **VLC**：可能需要在 `字幕 → 添加字幕文件` 手动加载
- **Infuse / Kodi / Plex / Jellyfin**：一般自动识别
- **QuickTime**：不支持外挂 `.srt`，需用其他播放器或用 Subler 封装进视频

如果自动加载失败，把 `电影名.zh.srt` 改名为 `电影名.srt`，或直接把字幕拖进播放窗口。

## 可调环境变量

命令行脚本支持以下环境变量，GUI 中对应为下拉选项：

```bash
SUB_LANG=ja              # ja / ko / auto
ASR_BACKEND=auto         # auto（装了 Qwen3-ASR 就用）/ qwen / whisper / cloud
QWEN_ASR_MODEL=~/.cache/qwen3-asr/Qwen3-ASR-1.7B-8bit
QWEN_ASR_ALIGNER=~/.cache/qwen3-asr/Qwen3-ForcedAligner-0.6B
QWEN_ASR_CHUNK=25        # Qwen3-ASR 每块最长秒数
QWEN_ASR_PY=             # 指定装有 mlx_qwen3_asr 的 Python（默认自动探测）
SUB_BATCH=30             # 每批翻译的字幕条数
SUB_DEDUPE_MIN=4         # 连续重复>=N 条相同字幕合并为 1 条；0 关闭
SUB_KEEP_ORIG=1          # 同时输出原语言 .srt；0 关闭
SUB_ASR_ONLY=1           # 只识别并输出原语言 .srt，跳过翻译

# 本地 Ollama 后端
TRANSLATE_BACKEND=ollama
OLLAMA_HOST=http://127.0.0.1:11434
OLLAMA_MODEL=qwen3:14b

# 在线 API 后端（云端识别与在线翻译共用 LLM_BASE_URL / LLM_API_KEY）
TRANSLATE_BACKEND=openai
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_API_KEY=你的密钥
LLM_MODEL=deepseek-chat
LLM_TIMEOUT=120          # 秒

# 云端识别（ASR_BACKEND=cloud 时生效；Base URL / Key 默认复用上面两项）
ASR_CLOUD_BASE_URL=       # 可选，DashScope generation 端点；留空则从 LLM_BASE_URL 的域名自动推导
ASR_CLOUD_API_KEY=        # 可选，单独指定识别密钥；留空则用 LLM_API_KEY
ASR_CLOUD_MODEL=qwen-audio-3.0-asr-flash
ASR_CLOUD_SEG=240         # 每段秒数（上限 300，默认 240）
```

示例：

```bash
SUB_LANG=ja ./auto_subtitle.command 电影.mkv
TRANSLATE_BACKEND=openai LLM_BASE_URL=https://api.openai.com/v1 \
  LLM_API_KEY=sk-xxx LLM_MODEL=gpt-4o-mini ./auto_subtitle.command 电影.mkv

# 云端识别 + 在线翻译（最准，音频会上传；Key 与 Base URL 复用）：
ASR_BACKEND=cloud TRANSLATE_BACKEND=openai \
  LLM_BASE_URL=https://你的服务商域名/compatible-mode/v1 \
  LLM_API_KEY=sk-xxx LLM_MODEL=你的模型名 ./auto_subtitle.command 电影.mkv
```

## 目录结构

```text
.
├── SubtitleStudio.swift     # macOS GUI 源码（SwiftUI + AppKit）
├── Info.plist               # App 配置
├── AppIcon.icns             # 应用图标
├── auto_subtitle.command    # 一键流水线：抽音频 → 识别 → 保存原文 SRT → 翻译
├── asr_cloud.py             # 云端识别（v1.5.0）：DashScope 音频识别 + 字级时间戳还原 SRT，复用 API 配置
├── asr_qwen.py              # Qwen3-ASR-1.7B 本地识别：VAD 分段 + MLX 推理 + 强制对齐 + 原时间轴映射
├── asr_precise.py           # Whisper 识别模块：分块 VAD 去静音 + 原时间轴映射
├── translate_srt.py         # SRT 翻译模块，支持 Ollama 与 OpenAI 兼容 API，含 --test 连接测试
├── build_app.sh             # 构建 .app
├── LICENSE                  # MIT
└── README.md
```

## 环境自检与 WorkBuddy

App 启动时会检查必需环境。如果有缺失，会阻止运行并弹出详情面板，提供两个按钮：

- **复制给 WorkBuddy**：复制包含系统信息、检查结果和修复建议的提示词，粘贴给 WorkBuddy 即可让它在本机执行安装与验证
- **复制安装命令**：复制按缺失项生成的 shell 命令

## License

MIT © 2026 jie
