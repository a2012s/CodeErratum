#!/bin/bash
# 构建「字幕工坊.app」。仅支持 Apple Silicon + macOS 14+。
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
APP="$DIR/字幕工坊.app"
TARGET="${MACOSX_DEPLOYMENT_TARGET:-14.0}"
ARCH="$(uname -m)"

if [ "$ARCH" != "arm64" ]; then
  echo "当前架构：$ARCH。GUI App 仅支持 Apple Silicon，Intel Mac 请直接使用 auto_subtitle.command。"
  exit 1
fi

if ! command -v swiftc >/dev/null 2>&1; then
  echo "未找到 swiftc，请先执行 xcode-select --install。"
  exit 1
fi

echo "清理旧构建..."
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

echo "复制资源..."
cp "$DIR/Info.plist" "$APP/Contents/Info.plist"
cp "$DIR/auto_subtitle.command" "$APP/Contents/Resources/"
cp "$DIR/translate_srt.py" "$APP/Contents/Resources/"
cp "$DIR/asr_precise.py" "$APP/Contents/Resources/"
cp "$DIR/asr_qwen.py" "$APP/Contents/Resources/"
cp "$DIR/asr_cloud.py" "$APP/Contents/Resources/"
cp "$DIR/AppIcon.icns" "$APP/Contents/Resources/"
chmod +x "$APP/Contents/Resources/auto_subtitle.command" "$APP/Contents/Resources/translate_srt.py" "$APP/Contents/Resources/asr_precise.py" "$APP/Contents/Resources/asr_qwen.py" "$APP/Contents/Resources/asr_cloud.py"

echo "编译 SwiftUI App..."
swiftc -O -disable-sandbox -parse-as-library \
  -target "arm64-apple-macosx${TARGET}" \
  -o "$APP/Contents/MacOS/SubtitleStudio" \
  "$DIR/SubtitleStudio.swift"

echo "ad-hoc 签名..."
codesign --force --deep -s - "$APP"

echo "完成：$APP"
echo "打开方式：open \"$APP\""
