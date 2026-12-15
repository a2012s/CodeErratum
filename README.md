# 字幕工坊 Subtitle Studio

一个 macOS 原生 GUI 工具：把**没有中文字幕的日语/韩语影视**自动转成中文字幕。识别与翻译都在本机完成，视频不会上传到任何服务。

核心链路：`ffmpeg` 抽音频 → `whisper.cpp` 语音识别 → `Ollama` 本地大模型翻译 → 输出与视频同名的 `.zh.srt`。

## 功能

- 拖入视频或已有 `.srt`，支持一次拖多个文件
- 自动生成中文字幕，保留字幕编号与时间轴
- 语言可选：自动识别 / 日语 / 韩语
- 翻译模型可选：`qwen3:14b`（质量优先）、`qwen3.5:9b`（速度优先）
- 启动时环境自检：ffmpeg、whisper-cli、Ollama、模型、播放器
- 环境缺失时，一键复制诊断信息给 WorkBuddy 自动配置
- 完成后可在 Finder 中直接定位字幕文件

## 效果边界

根据整片实测，日语音频→中文字幕的端到端语义准确率约 **83–85%**。敬语、专有名词和时间轴建议人工抽查。

macOS 系统自带字幕只支持英语语音生成英文字幕，也不支持把日/韩语音直接翻成中文字幕，所以本项目走本地模型链路。

## 环境要求

- macOS 14 及以上，Apple Silicon（M 系列）芯片
- Xcode Command Line Tools
- Homebrew
- ffmpeg
- whisper.cpp（提供 `whisper-cli`）
- Ollama，并拉取翻译模型
- 可选播放器：IINA / VLC / mpv / Infuse

Intel Mac 可直接用命令行脚本 `auto_subtitle.command`，GUI App 当前仅编译 arm64。

## 安装依赖

```bash
# Xcode Command Line Tools（如已安装可跳过）
xcode-select --install

# Homebrew 依赖
brew install ffmpeg whisper-cpp
brew install --cask ollama

# 启动 Ollama 并拉取翻译模型
open -a Ollama
ollama pull qwen3:14b

# 下载 whisper 语音模型（国内建议用 hf-mirror）
mkdir -p ~/.cache/whisper
curl -L -o ~/.cache/whisper/ggml-large-v3-turbo.bin \
  https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo.bin
```

模型体积：`ggml-large-v3-turbo` 约 1.6GB，`qwen3:14b` 约 9GB。请预留足够磁盘空间。

## 构建 App

```bash
git clone https://gitee.com/a2012swjj/subtitle-studio.git
cd subtitle-studio
./build_app.sh
open "字幕工坊.app"
```

构建脚本会生成 `字幕工坊.app`，内置脚本副本和图标，并做 ad-hoc 签名。首次打开若被 Gatekeeper 拦截，右键 → 打开即可。

## 使用

1. 打开「字幕工坊」
2. 等待顶部环境检查显示“环境就绪”
3. 把视频文件拖进窗口，或点击“选择文件”
4. 生成完成后，字幕保存在视频同目录：`电影名.zh.srt`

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
OLLAMA_MODEL=qwen3:14b   # 翻译模型
SUB_BATCH=30             # 每批翻译的字幕条数
```

示例：

```bash
SUB_LANG=ja ./auto_subtitle.command 电影.mkv
```

## 目录结构

```text
.
├── SubtitleStudio.swift     # macOS GUI 源码（SwiftUI + AppKit）
├── Info.plist               # App 配置
├── AppIcon.icns             # 应用图标
├── auto_subtitle.command    # 一键流水线：抽音频 → 识别 → 翻译
├── translate_srt.py         # SRT 翻译模块，调用本机 Ollama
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
