#!/usr/bin/env bash
# 三端门禁一键跑：任何一步失败即退出非零
set -uo pipefail
cd "$(dirname "$0")/.."
rc=0
step() { echo "== $1 =="; shift; "$@" || rc=1; }

# 优先用 homebrew 的 node：npx vitest 会去加载 rollup 的原生二进制，而 Marvis 内置
# 的 node 运行时加载它会 ERR_DLOPEN_FAILED（进程内嵌、ABI 对不上），现场看起来就是
# "web 单测莫名崩了"。认准一个真实 node 就前置到 PATH；找不到就明说，别让人对着
# dlopen 报错猜半天。
NODE_PREFIX=/opt/homebrew/bin
if [ -x "$NODE_PREFIX/node" ]; then
  case ":$PATH:" in
    *":$NODE_PREFIX:"*) ;;
    *) export PATH="$NODE_PREFIX:$PATH" ;;
  esac
else
  echo "✗ 没找到 $NODE_PREFIX/node —— rollup 原生二进制需要真实 node 运行时。"
  echo "  装一个：brew install node（或把 NODE_PREFIX 指到已有的 node 目录）"
  echo "  当前 PATH 里的 node：$(command -v node || echo '无')"
  rc=1
fi

# venv 可能因为 agent 运行时升级而失效（软链指向版本化目录），这里先明确报错，
# 否则 pytest 那一步只会吐出 "No such file or directory"，看不出是环境问题
if [ ! -x picore/.venv/bin/python ]; then
  echo "✗ picore/.venv 不可用（解释器软链失效）。重建：cd picore && /opt/homebrew/bin/python3.11 -m venv .venv && ./.venv/bin/python -m pip install -e '.[dev]'"
  rc=1
fi

step "版本号一致性（真源 picore/__init__.py）" node scripts/check-version.mjs
step "架构约束（strict，无基线兜底）" node scripts/check-arch.mjs --strict
# 协议样例必须与 protocol/bridge.schema.json 同步：三端契约测试都读这份文件，
# 漂移了就得重生成，否则三端会一起"绿着错"
step "协议样例与 schema 同步" node scripts/gen-protocol-fixtures.mjs --check
# 三端都靠字符串字面量分派事件，schema 与字面量之间没有类型约束：新增事件没人接、
# 或某端把事件名拼错，都会静默失效。这一步把三端字面量与 schema 枚举对齐（含脚本自检）
step "协议事件名 ↔ 三端实现" bash -c 'node scripts/check-event-coverage.mjs --self-test >/dev/null && node scripts/check-event-coverage.mjs' 
# 文档里的行号锚点代码一动就错，改成符号名后由这个脚本守住（--self-test 顺带证明规则没失效）
step "文档引用（符号名 + 规则自检）" node scripts/check-doc-refs.mjs --self-test
step "基线只许减少" node scripts/check-baseline-growth.mjs
step "重复代码（仅报告）" node scripts/check-dup.mjs --report-only
# 覆盖率会被入口与装配代码抬起来，看不出"哪块根本没人碰"。这一步报出「测试里一次都没
# 被直接引用的源文件」，只报告不阻断：口径与局限见 docs/AI_QUALITY_RULES.md §2。
# 放在这里而不是只写进 AGENTS.md，是因为"记得跑"等于不跑——L0 是 commit 后必然发生的那一层。
step "测试缺口（仅报告）" node scripts/check-test-gap.mjs
if command -v semgrep >/dev/null 2>&1; then
  step "安全规则（只拦 ERROR）" semgrep --config semgrep/pi-guard.yml --severity ERROR --error --quiet
else
  echo "== 安全规则（只拦 ERROR） =="; echo "SKIP：未安装 semgrep（brew install semgrep）——这一层没跑，不代表通过"; rc=1
fi
# -o addopts="" 覆盖 pyproject 里的 -q：两个 -q 叠成 -qq 会把 "N passed" 汇总行吞掉，
# 现场只剩一堆 warning，看不出到底跑了多少用例
step "picore pytest" bash -c 'cd picore && .venv/bin/python -m pytest -o addopts="" -q 2>&1 | grep -E "passed|failed" | tail -1'
step "macos swift test" bash -c 'cd macos && swift build 2>&1 | tail -1 && swift test 2>&1 | grep -E "Executed .* tests" | tail -1'
step "web typecheck" bash -c 'cd web && npx tsc --noEmit && echo "tsc 通过"'
# vitest 的退出码就是测试结论，不要再靠 grep 判定——grep 只在"有 Tests 行"时成功，
# 1 个失败也是"有 Tests 行"，会把失败当通过放过去
step "web 单测" bash -c 'cd web && out=$(npx vitest run 2>&1) || { echo "$out" | tail -25; exit 1; }; echo "$out" | grep -E "Tests .*passed"'

# 覆盖率：不设 istanbul 式硬阈值（写死了只会被人顺手调低），改由 coverage-baseline.mjs
# 把实测水位存进 web/coverage-baseline.json，--check 只拦"相对上次基线明显回退"。
# 但"没跑出来"和"跑了但低"是两件事，前者要显式说一声，否则会被当成 0% 基线。
# 日志不能放在 coverage/ 里：v8 reporter 开跑前会清空 reportsDirectory，
# 重定向进去的文件会先被 unlink（症状就是"跑完了却找不到日志"）。
COVERAGE_LOG="${TMPDIR:-/tmp}/pimac-vitest-coverage.log"
echo "== web 覆盖率（判定见末尾基线比对） =="
mkdir -p web/coverage
if (cd web && npx vitest run --coverage > "${COVERAGE_LOG}" 2>&1); then
  # 变量一律写 ${} —— 后面紧邻全角标点时 $VAR 会被 bash 当成名字的一部分
  grep -E "All files|PermissionCard|Composer" "${COVERAGE_LOG}" || echo "（报告里没找到汇总行，看 ${COVERAGE_LOG}）"
else
  echo "注意：覆盖率没跑出来（多半是测试失败），详见 ${COVERAGE_LOG} —— 这一层不计入 rc"
fi

echo
echo "— 覆盖率基线（语句 / 分支 / 函数 / 行） —"
if [ -f web/coverage/coverage-summary.json ]; then
  node web/scripts/coverage-baseline.mjs
  # 摘要存在 = 覆盖率真跑出来了：此时"明显回退"要拦人；摘要缺失只提示、不计 rc
  node web/scripts/coverage-baseline.mjs --check || rc=1
else
  echo "（覆盖率摘要缺失，基线未取到）"
fi

# 结论放在最后：覆盖率判定也计入 rc，先报"全部通过"再 exit 1 会误导
[ $rc -eq 0 ] && echo "全部通过" || echo "有步骤失败"
exit $rc
