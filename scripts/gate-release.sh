#!/usr/bin/env bash
# 发版前门禁：打 tag 之前的唯一入口，把"人类验收里能自动化的部分"固化下来
#
# 和 scripts/check-all.sh 的分工：
#   check-all.sh    每次提交后跑（gate-l0.sh 调它），要快，全部用 fake_pi
#   gate-release.sh 打 tag 前跑，可以慢（含真 pi 回归 + 打包自检），一次到位
#
# 为什么真 pi 回归不放进 check-all.sh：一轮要两分钟（真实模型调用），
# 每次 commit 都跑会把反馈周期拉垮，人就会开始习惯性忽略门禁——比不跑更糟。
#
# 用法：
#   bash scripts/gate-release.sh                 # 全量：门禁 + 真 pi + 打包
#   bash scripts/gate-release.sh --skip-bundle   # 不打包（CI/无签名环境）
#   bash scripts/gate-release.sh --skip-real-pi  # 不跑真 pi（明确知道自己在干什么时）
#
# 退出码：0 全部通过 / 1 有失败项 / 2 前置条件不满足（工作树脏、版本未对齐）
set -uo pipefail
cd "$(dirname "$0")/.."

SKIP_BUNDLE=0
SKIP_REAL_PI=0
for arg in "$@"; do
  case "$arg" in
    --skip-bundle) SKIP_BUNDLE=1 ;;
    --skip-real-pi) SKIP_REAL_PI=1 ;;
    *) echo "未知参数：$arg"; exit 2 ;;
  esac
done

rc=0
step() { echo; echo "== $1 =="; shift; "$@" || rc=1; }

# pi 与 rollup 都需要真 node 运行时；Marvis 内置 node 的 ABI 对不上（见 check-all.sh）
NODE_PREFIX=/opt/homebrew/bin
if [ -x "$NODE_PREFIX/node" ]; then
  case ":$PATH:" in
    *":$NODE_PREFIX:"*) ;;
    *) export PATH="$NODE_PREFIX:$PATH" ;;
  esac
fi

VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' picore/picore/__init__.py)
echo "发版前门禁：PiMac $VERSION"

# ---- 前置：工作树必须干净 ------------------------------------------------
# 打 tag 的对象必须是别人能复现的那个 commit。带着未提交改动打 tag，
# 等于给 tag 附了一份只在你自己机器上存在的内容。
if [ -n "$(git status --porcelain)" ]; then
  echo "✗ 工作树有未提交改动，先提交再发版："
  git status --short
  exit 2
fi
echo "✓ 工作树干净（HEAD $(git rev-parse --short HEAD)）"

# ---- 前置：版本号已经全仓对齐 --------------------------------------------
step "版本号一致性" node scripts/check-version.mjs
[ $rc -eq 0 ] || { echo "✗ 版本号未对齐，先改完再发版"; exit 2; }

# ---- 前置：这个版本还没有 tag --------------------------------------------
if git rev-parse -q --verify "refs/tags/v${VERSION}" >/dev/null; then
  echo "✗ v${VERSION} 已存在（指向 $(git rev-list -n1 "v${VERSION}" | cut -c1-7)）"
  echo "  已经打过这个 tag 就不能复用；先升版本号。"
  exit 2
fi
echo "✓ v${VERSION} 尚未打过"

# ---- 1. 全量门禁 ---------------------------------------------------------
step "全量门禁（check-all.sh）" bash scripts/check-all.sh

# ---- 2. 真实 pi 回归 -----------------------------------------------------
# 全部自动化用例都跑在 fake_pi 上，验证的是"我们对 pi 的理解"而不是"pi 的真实行为"。
# 发版前必须至少跑一次真的，否则版本漂移（agent_settled 那次就是）只有用户能发现。
REAL_PI=""
for candidate in "$NODE_PREFIX/pi" "$(command -v pi 2>/dev/null || true)"; do
  if [ -n "$candidate" ] && [ -x "$candidate" ]; then REAL_PI="$candidate"; break; fi
done

if [ "$SKIP_REAL_PI" -eq 1 ]; then
  echo
  echo "== 真实 pi 回归 =="
  echo "SKIP（--skip-real-pi）：本次发版没有经过真实 pi 验证，"
  echo "     请在 CHANGELOG 里写明，别让读者以为跑过。"
elif [ -z "$REAL_PI" ]; then
  echo
  echo "== 真实 pi 回归 =="
  echo "SKIP：本机找不到 pi 可执行文件（找过 $NODE_PREFIX/pi 与 PATH）。"
  echo "      装一个：npm i -g @earendil-works/pi-coding-agent"
  echo "      —— 这一层没跑，不代表通过；发版说明里要如实写。"
  rc=1
else
  echo
  echo "== 真实 pi 回归（${REAL_PI}，$( "$REAL_PI" --version 2>/dev/null | head -1 )） =="
  # PATH 里已有 node 前缀；真 pi 需要模型凭据，跑不起来会 skip 而不是红
  ( cd picore && PIMAC_REAL_PI_BIN="$REAL_PI" \
      .venv/bin/python -m pytest -o addopts="" -q -p no:warnings tests/test_real_pi.py 2>&1 | tail -3 ) || rc=1
fi

# ---- 3. 打包自检 ---------------------------------------------------------
# 打包是发版动作里唯一"产物能不能用"的直接证据：plutil -lint 能抓到 Info.plist
# 结构错误，ad-hoc 签名能抓到 bundle 内文件被动过。没有签名身份也要打一次。
if [ "$SKIP_BUNDLE" -eq 1 ]; then
  echo
  echo "== 打包自检 =="
  echo "SKIP（--skip-bundle）"
else
  # 必须显式传 --version：make_app_bundle.sh 默认会把 __init__.py 的 patch +1 写回源文件
  # （它的正常用法是"打一次包就是一次发版"）。在发版门禁里那么做，等于刚校验完版本一致性
  # 就把版本改脏了——门禁通过、但源文件的版本已经不是被校验的那个。
  step "打包自检（ad-hoc 签名）" bash deploy/make_app_bundle.sh --version "$VERSION"
fi

echo
if [ $rc -eq 0 ]; then
  echo "发版门禁通过：可以打 v${VERSION}"
  echo "  git tag -a v${VERSION} -m \"PiMac ${VERSION}\""
  echo "  git push origin v${VERSION}"
else
  echo "发版门禁未通过：不要打 tag，先处理上面标 ✗ 的项"
fi
exit $rc