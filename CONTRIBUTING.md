# 参与 CodeErratum

欢迎任何形式的参与：报 bug、提需求、改代码、写文档、跑一遍然后告诉我哪里不对。

## 最有用的三件事

按价值排序，不是按工作量排序：

1. **报一条「这条 finding 是错的」**。附上产生它的 diff 和 `erratumReview.md`。审查工具的失败模式是它唯一值得研究的东西，一条假阳性比十个 star 有用。
2. **报「装不上 / 跑不起来」**。附 Python 版本、操作系统、完整报错。Windows 上的路径与编码问题尤其缺样本。
3. **改代码**。先开 issue 说清楚要改什么，避免大改之后方向不一致。

## 开发环境

```bash
git clone git@github.com:a2012s/CodeErratum.git
cd CodeErratum
uv sync --extra dev          # 或 python3.11 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/codeerratum --version
```

想要桌面窗口再加 `--extra desktop`（只多一个 `pywebview`，不装 Chromium）。

## 提交前必须通过

```bash
# 1. 全量测试。--basetemp 必须放仓库外，原因见下。
.venv/bin/python -m pytest -q --basetemp=/tmp/ce_pytest -p no:cacheprovider

# 2. lint 与格式，查全仓库而不只是 src tests（CI 就是这样跑的）
.venv/bin/ruff check .
.venv/bin/ruff format --check .
```

**基线是 0 失败。** 当前基线写在 [AGENTS.md](AGENTS.md) 里，改动前后都应以它为准；如果你看到一个失败，那是回归，不是「既有问题」。

### 两个必须遵守的坑

- **`--basetemp` 不能放在仓库内。** 放在仓库内会让 pytest 的临时目录落进 git 工作树，`resolve_git_root` / `is_git_repo` 向上找到项目根，导致 5 个测试假失败。这条曾经被误记成「既有基线失败」写进文档，害了好几轮。
- **新测试要能先失败。** 先写断言、在旧实现上确认它确实红（`ImportError` / `AssertionError`），再写实现。一个从来没红过的测试不能证明任何事。

## 代码约定

- Python ≥ 3.11，行宽 100，`ruff` 的 `E F I UP B` 规则集
- 类型标注优先；`pydantic` 模型用于跨模块契约，不要在模块之间传裸 dict
- 对外部输入的假设要写进断言：锚点要校验、文件名要规范化、行号要夹紧
- 中文注释可以，但**代码标识符、日志 key、错误码用英文**
- 提交信息用 `feat:` / `fix:` / `docs:` / `refactor:` / `test:` 前缀，正文说清「为什么」，不用写「怎么改的」——diff 自己会说

## 桌面应用打包（改到打包相关代码时）

```bash
.venv/bin/python packaging/build.py     # 产物在 dist/
bash packaging/install.sh               # 安装到 /Applications，含 selftest
```

不要用 `ditto` 原地覆盖已存在的 `.app`：PyInstaller bundle 就是它自己的归档，原地覆盖会让运行中的实例读到撕裂归档。

## 审查规则与提示词（想改「模型该报什么」的地方）

- 视角与判定标准：`src/codeerratum/prompts/`
- 单元切分与锚点：`src/codeerratum/ingest/git.py`
- finding 校验与聚合：`src/codeerratum/review/`
- 改这些之前先读 [AGENTS.md](AGENTS.md)，里面记了哪些坑已经踩过

## 行为准则

一件事：讨论技术，不评价人。对代码可以很严格，对人不行。
