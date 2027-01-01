# CodeErratum

**English** | [简体中文](README.zh-CN.md)

[![CI](https://github.com/a2012s/CodeErratum/actions/workflows/ci.yml/badge.svg)](https://github.com/a2012s/CodeErratum/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/a2012s/CodeErratum?color=purple)](https://github.com/a2012s/CodeErratum/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

**An errata sheet for code written by AI.**

It reads a git diff and writes an `erratumReview.md` — not a list of comments for humans to skim, but a **work order another coding agent can execute directly**: exact location, expected behaviour, a concrete fix, an acceptance command.

| The pain | What CodeErratum does about it |
|---|---|
| Your agent says "LGTM" on code it just wrote for you | A *different* model family, blind to who wrote it, hunts for defects in the same diff |
| Review output is prose you have to interpret | A work order with exact anchor, expected behaviour, a concrete fix, and an acceptance command — another agent executes it as-is |
| Two reviewers agree, and both are wrong | Heterogeneous models cross-check; an author-blind falsifier must attack every finding with a counter-example, or the finding dies |
| Nobody knows whether the reviewer is any good | Every human verdict is recorded; seeded-bug recall, false-kill rate and acceptance rate drive which model sits where |
| Comments land on lines that shifted | Anchors are validated against the diff revision's blob; a mismatch is rejected, never posted |
| Setup starts with "get an API key" | Zero-config delegation: your existing coding agent's own model does the review — no key, no endpoint |

<p align="center"><img src="docs/seeded-bug-demo.gif" alt="Seeded-bug experiment: 2 planted bugs, falsifier kills 5 false positives, acceptance-rate dashboard" width="640"></p>

*The GIF above is a real run: 2 bugs planted (a hallucinated API + silent data loss), both caught; the falsifier tore down 5 false positives with counter-examples; human verdicts recorded at 50% acceptance. Reproduce it yourself: [`demo/seeded-bugs/`](demo/seeded-bugs/).*

**The review layer that measures itself.** Every AI review tool can find bugs. Almost none can answer *how good is the reviewing?* Heterogeneous models run against the same diff, an author-blind falsifier tries to tear every finding down, every human verdict is recorded — and the acceptance rate feeds back into which model sits where. You don't just get a review; you get evidence of whether the review deserves your trust.

> Formerly known as `reviewCodeAgent` / `CrossCheck` / `Erratum`. The name was checked against the PyPI, npm and GitHub registries — none taken. Fallback name: `Snag`.

## The one goal (phase 1)

> Hand `erratumReview.md` to Claude Code / Cursor / Cline as-is, and it fixes the code without asking a single follow-up question.

Success criterion: sample 10 findings at random; at least 7 must be executed correctly by a downstream agent with no clarification.

## Status

- **Phases 1–7 implemented and tested** (full regression suite + real-HTTP end-to-end + CI)
- Commands: `review` (write the work order) / `delegate-prepare` + `delegate-commit` (zero-config review driven by the host agent's own model) / `pr` (post to a pull request) / `pr-collect` (read maintainer verdicts back off a PR) / `docs` (module map + signature drift) / `mcp` (stdio server for coding agents) / `ui` (local web UI) / `desktop` / `triage` (list findings awaiting a verdict) / `accept` / `reject` / `reconcile` (collect execution outcomes) / `resume` (continue a run without re-paying) / `eval` (offline scoring) / `suggest-rules` (rejection patterns → candidate rules) / `regress` (accepted bugs → regression cases & rules) / `escape` + `escape-close` (escaped defect ledger & closure) / `stats` / `compare`
- Written in Python ≥3.11; symbol-level review for Python, file-level for everything else; any OpenAI-compatible provider (cloud or local); `correctness` lens
- Three review modes: `quick` (single model) / `dual` (two models + falsification) / `committee` (three models)
- No Docker. Three environment variables get a single model running — including a local Ollama endpoint; multi-model uses one JSON config

## Install

Install it as a tool — one command, no clone:

```bash
uv tool install git+https://github.com/a2012s/CodeErratum@v0.8.6
codeerratum --version
```

Working on the code instead:

```bash
git clone git@github.com:a2012s/CodeErratum.git
cd CodeErratum
uv sync --extra dev
uv run codeerratum --version
```

Without uv, the equivalent:

```bash
python3.11 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/codeerratum --version
```

> Not on PyPI yet — `pip install codeerratum` will not work today.
>
> For the desktop window, add the extra: `uv sync --extra dev --extra desktop` (one dependency, `pywebview`; no Chromium). Prebuilt macOS / Windows bundles are attached to [the latest release](https://github.com/a2012s/CodeErratum/releases/latest).

## Configuration

The CLI does **not** load `.env` on its own; export the variables into your shell:

```bash
cp .env.example .env && vi .env     # fill in BASE_URL / API_KEY / MODEL
set -a && source .env && set +a
```

A single model needs three variables. Heterogeneous multi-model uses `CODEERRATUM_MODELS` (JSON) plus `CODEERRATUM_MODE` — see below.

## Usage

Run it **inside the repository under review**, not inside this project's directory:

```bash
cd /path/to/your-repo
codeerratum review --diff HEAD~1 -o erratumReview.md
```

`--diff` takes any git revspec: `HEAD~1`, `HEAD~3..HEAD`, `main...feature`, a raw commit sha. For local uncommitted work use `--diff HEAD` (staged and unstaged together); brand-new files must be `git add`-ed first, but never committed. A repository with no commits yet (fresh `git init`, or a codebase copied in without history) has no `HEAD`, so pass the empty tree `4b825dc642cb6eb9a060e54bf8d69288fbee4904` as `--diff` to treat every staged file as an addition — that splits into hundreds of units, so batch it per folder with `--path`. Add `--path src/api` to review only that folder's changes (no `git add` needed for tracked files). The unit count is decided automatically by default (`AUTO_UNIT_BUDGET=60`); `--max-units 0` means every unit, a positive number is taken literally, and the UI caps it at 500. The `erratumReview.md` lands in the root of the reviewed repo; trace artifacts go to `.codeerratum/runs/<run_id>/`. Docs/config/i18n units, test files and formatting-only hunks (added == removed ignoring whitespace) are skipped by default and counted separately in the report notes; pass `--include-non-code` to review them.

> Reviewing a revision that is **not checked out** (e.g. `main...feature`): sources, excerpts and anchor checks all read the diff revision's git blob, so no checkout is needed. Only files whose blob is unavailable (e.g. uncommitted working-tree edits) fall back to the working tree; a mismatch there skips the file and is listed in the run's coverage notes.

## Zero-cost self-check

```bash
uv run pytest -q                     # expect the full suite to pass
```

To exercise the whole pipeline without spending tokens, use the bundled fake model endpoint (always returns one fixed finding):

```bash
uv run python scripts/mock_server.py          # terminal A, listens on 127.0.0.1:8899

# terminal B, inside any repo with at least 2 commits
CODEERRATUM_BASE_URL=http://127.0.0.1:8899/v1 CODEERRATUM_API_KEY=x \
CODEERRATUM_MODEL=mock codeerratum review --diff HEAD~1 -o erratumReview.md
```

## Quick start

With three environment variables set, it is one command:

```bash
export CODEERRATUM_BASE_URL=https://api.example.com/v1
export CODEERRATUM_API_KEY=sk-...          # may be empty for local endpoints
export CODEERRATUM_MODEL=your-model-id
codeerratum review --diff HEAD~1 -o erratumReview.md
```

Two heterogeneous models (dual — the core of phase 3). At least two distinct `model_id`s, plus an optional third to act as falsifier (committee needs three). Two versions from the same vendor count as two reviewers:

```bash
export CODEERRATUM_MODELS='[
  {"model_id":"gpt-4o-2024-08-06","base_url":"https://api.openai.com/v1","api_key":"sk-...","family":"openai"},
  {"model_id":"claude-3-5-sonnet","base_url":"https://api.anthropic.com/v1","api_key":"sk-...","family":"anthropic"},
  {"model_id":"deepseek-chat","base_url":"https://api.deepseek.com/v1","api_key":"sk-...","family":"deepseek"}
]'
export CODEERRATUM_MODE=dual
codeerratum review --diff HEAD~1 -o erratumReview.md
```

The pinned `model_id` is the heterogeneity test: `qwen3.8-flash` and `qwen4-max-preview` are two reviewers even though they share a vendor, because versions have different emphases. Duplicate `model_id`s are rejected. `family` is only a display/report label (derived from the id prefix when blank) and never gates reviewer selection. The falsification round prefers a spare model not used as a reviewer; without one, reviewers cross-falsify findings they did not assert. When the falsifier answers `insufficient_context`, it is retried once with **larger context**: definitions of symbols the claim names or the enclosing code calls, looked up by name across the repo, plus a window around the cited line for non-Python files (HTML/JS) that have no parsed enclosing symbol — both calls' tokens land in one ledger row and the retry's verdict replaces the abstain. The same defect re-reported at another line of the same file (claim and detail both highly consistent) is merged into one finding. If a model wrote the code, pass `--author-model <model_id>` to keep it out of the reviewer seats (design invariant #1). The falsification round is gated to `high_risk` by default — P0/P1, or P2 in a security/memory-safety category; P3 is treated as off even when its category is security/memory-safety; adjust with `--falsify-scope off|high_risk|all` or `CODEERRATUM_FALSIFY_SCOPE`. On the 15-PR AACR batch falsification burned 54% of all tokens for +0.7pp precision while costing 8 true bugs, so low-severity unique findings are no longer falsified by default. `quick` is a true single-model run: the old tiered two-stage flow (light scan + strong verification) now requires `--tiered`; keep `--mode dual` for high-risk directories or pre-release. Each model can also carry a hard output cap (`"max_tokens": 800`) that binds the first request and the truncation repair retry — useful for chatty models. Separately, `--context-depth off|callees|signatures|full` (or `CODEERRATUM_CONTEXT_DEPTH` / `context_depth` in `config.json`, default `off`) adds repository context to the review prompt: `callees` looks up the definitions of up to 3 functions the changed code calls (same directory first, then import/include-resolved files, filename matches, the same top-level tree, the rest of the repo, capped at 700 scanned files; 45 lines and 8k chars total), `signatures` instead gives ~6-line signatures of up to 6 definitions (shape without bodies, same 8k cap), and `full` also includes snippets of test files that reference the changed symbol. The block is marked non-citable and anchor validation still accepts only the reviewed file; on the 15-PR AACR batch 47/61 units gained context for ~19.5k extra tokens.

Hand the resulting `erratumReview.md` to Claude Code / Cursor / Cline. Every run leaves traceable artifacts in `.codeerratum/runs/<run_id>/` (`input.diff`, `units.json`, `calls.json`, `findings.json`, `static_diags.json`); the feedback database sits in the same directory and never pollutes your working tree.

A real artifact, without spending a token, is in [`examples/sample-review.md`](examples/sample-review.md) — the format is genuine, the content comes from the bundled fake endpoint.

In dual mode the report splits into three sections: **unique findings** (reported by only one model — the most valuable part) / **conflicts** (models disagree, awaiting a human call) / **consensus**.

### Project rules (optional)

Tell the reviewer what this project has already decided, so it stops flagging settled questions:

```bash
codeerratum review --diff HEAD~1 --rules project-rules.md
# or drop the flag entirely — .codeerratum/rules.md is discovered automatically
```

```markdown
<!-- .codeerratum/rules.md -->
- No type hints in this repo; missing annotations are not a finding.
- The f-string cost in the logger is a deliberate trade-off; do not report it.
```

Rules are **appended, never substituted**. They land in a `<house_rules>` block between the hard rules and the output contract, and the prompt states that a project rule loses to a hard rule on conflict. That ordering is not cosmetic: a substituted system prompt lets a rule ask for longer `claim` values or non-verbatim snippets, and the anchor check would then discard every finding — producing a clean, empty report that reads exactly like "no bugs found".

The cap is 4000 characters; anything longer is truncated and the truncation is stated in the report. The rules actually used are recorded as a 12-char sha256 in both `erratumReview.md` and `findings.json`, so when two runs over the same diff disagree you can tell whether the prompt changed. The falsification round deliberately does **not** receive project rules — a falsifier that has absorbed your conventions stops being an independent check.

Feedback after a review: list what is waiting first — `codeerratum triage` orders open findings by severity (`--status`, `--severity`, `--run`, `--offset`, `--json`) — then `codeerratum accept <finding_id>`, `codeerratum reject <finding_id> --reason "..."`, `codeerratum stats` for the acceptance rate, `codeerratum compare` for per-model unique-finding counts and measured profiles. An ambiguous id prefix now makes `accept`/`reject` fail with the matching ids instead of silently taking the first one. To close the loop without retyping, `codeerratum reconcile erratumReview.md` reads the executor's filled `执行结果` table back into the same database (`已修复`/`部分修复` become accepted, `误报`/`不适用`/`跳过` become rejected, unresolved rows stay open). Use `--dry-run` to inspect the mapping first. Every command resolves to the same database from any subdirectory of the repo.

### Cost, checkpoints and reuse

`max_units` caps how many units get reviewed (default cap 60; for big PRs pass both
`--max-units` and `--token-budget`); `--token-budget` caps how many tokens are
spent (or `CODEERRATUM_TOKEN_BUDGET`). `--whitespace keep|eol|change|all` drops
formatting-only noise from the diff before units are built (`keep` by default; CLI, Web and
MCP all accept it). `eol` ignores trailing spaces, `change` and `all` ignore more — but every
mode steps down to `eol` for indentation-sensitive files (Python, YAML, Ruby, Makefile, …),
because `-w` and even `-b` erase leading indentation, which is syntax there. Before the first
paid call the run writes
`runs/<id>/estimate.json` — unit count, seats, input characters, projected tokens — and a
projection that already exceeds the budget is said out loud rather than discovered when the
report turns out to be half a report. Crossing the budget mid-run fuses the review through
the same partial-report path a manual **Stop** uses, and the report says which of the two it
was plus how much budget was left.

A killed process no longer voids the batch: the ledger is checkpointed per unit (default:
every 3 new units or 45 seconds — `CODEERRATUM_CHECKPOINT_UNITS` /
`CODEERRATUM_CHECKPOINT_SECONDS`), and `codeerratum resume <run_id>` replays the finished
units from the ledger, reviews only the rest with the original seats, and keeps the same
run id and artifact paths.

Unchanged code is not re-billed either. The unit cache keys on the **request actually sent**
(model + messages + schema + temperature + max_tokens), so a byte-identical prompt replays
the stored reply; `convert_findings` and anchor verification still run every time, so reuse
never bypasses the trust checks. Cached completions are marked and carry zero usage, so token
totals stay honest. `CODEERRATUM_UNIT_CACHE=0` disables it.

### Static evidence

The `known facts` block in a work order comes from tools, not from the model: `ruff` +
`mypy` for Python (`mypy` ships as a dependency, so type facts are on by default), `tsc` +
`eslint` for TypeScript / JavaScript
(`.ts/.tsx/.js/.jsx/.mjs/.cjs`). Both prefer repo-local binaries (`node_modules/.bin`) over
`PATH` and degrade when neither exists — never `npm install`, never the network,
never a failed review. A missing tool is named in the report notes, so an empty
`static_diags.json` is not mistaken for clean code; `mypy`'s cache directory lives under
the system temp dir and never leaves `.mypy_cache` in your repository. A repository
without `package.json` does not start the TS path at all,
and because `tsc` compiles the whole project its output is memoised per repository behind a
repository-level lock: parallel units queue instead of spawning N compilers.

## Web UI (optional)

```bash
codeerratum ui                      # serves http://127.0.0.1:8765/ and opens a tab
codeerratum ui --port 9000 --no-browser
```

![CodeErratum web UI](https://raw.githubusercontent.com/a2012s/CodeErratum/main/docs/ui.png)

The docs drawer is the same server, one click away — module map and signature drift without a build step:

![CodeErratum docs drawer](https://raw.githubusercontent.com/a2012s/CodeErratum/main/docs/docs.png)

Standard library only — no FastAPI, no bundler, no `node_modules`. The install story stays "three environment variables and you're done", and the UI adds what a terminal can't show: the three zones side by side, evidence strength per finding, the falsification trail, and accept/reject buttons that write straight into `feedback.db`.

Pick the diff range, path filter, mode, unit cap and author model in the left panel; the run history below it reopens any past run. The unit cap is a select — *auto*, *every unit*, or a number — and the number is clamped to **1–500** on the server; the progress log says exactly what happened (`上限 900 超出范围（最多 500 个审查单元），已按 500 执行`), so a value is never changed behind your back. `--max-units 0` on the CLI means every unit. The header switches between **中文 and English** (Chinese by default); the choice lives in localStorage and survives reloads and restarts. It is not just chrome: the page sends `X-Lang`, so SSE progress lines, errors and status text come back in the same language (the server keeps the language per thread, so two tabs can disagree). The `erratumReview.md` skeleton and notices archived in older runs stay in the language they were generated in. For CLI and MCP runs set `CODEERRATUM_LANG=en`. It binds loopback only, rejects non-loopback Hosts (DNS rebinding), and requires a same-origin `Origin` on every POST, so a random web page cannot trigger a paid review through your browser.

Pressing **Run review** expands a **live progress log** (SSE): diff splitting, each model's per-unit review, falsification and report writing stream in line by line — no more staring at a spinner while a single model call can take tens of seconds. The progress panel is **sticky** within the sidebar, so scrolling the run history never pushes it out of view; the log is 300px tall by default with a drag handle at its bottom to resize (double-click resets), and the vertical **splitter** between the sidebar and the report lets you widen the log when lines wrap too much. Both sizes persist in localStorage. Log lines are coloured by importance: phases blue, warnings / insufficient context / refuted amber, confirmed and overall completion green, failures and timeouts bold red; routine per-unit lines stay grey. Falsification lines show the full claim instead of a half-cut prefix. The failure reason is retained in `GET /api/review/status` under `error` and shown in every tab (local paths are redacted before sending). Progress rides a same-origin `POST /api/review/stream`; the terminal frame closes the connection. Bad input and lock contention still return real 400/409 responses rather than masquerading as stream errors.

Only one review runs at a time process-wide: pressing **Run review** while one is active shows "审查中…" and follows its progress instead of erroring. Every tab polls `GET /api/review/status`, so the button and log reflect the server's real work even if the review was started in another tab or its originating browser connection was dropped; a lost 409 race becomes "track the winner." The **Stop review** button in the progress header can cancel a running review at any time: the signal reaches into the asyncio loop and cancels in-flight model requests (no waiting for a 30-second call to finish), ending in a `cancelled` state with no error dialog and no half-written report. Any tab can stop the same run.

When a review finishes, the progress panel reports **token usage**: input / output / cached totals plus per-model call counts and subtotals. The numbers come from the usage already recorded on each model call; the last run's totals are also in `GET /api/review/status` for cost reconciliation.

The header's **Switch repo** button points the running UI at any local git repository. Three ways in: click **Browse local…** to open the native folder picker (running in this local process — a browser page cannot read a directory dialog's absolute path), drag a folder onto the window (matched by name against recent repos and a bounded home-directory search), or paste an absolute path (`~` works). A subdirectory snaps up to the git root; config resolution is project `.codeerratum/config.json` → user default `~/.codeerratum/config.json` → environment, so a newly added project inherits your last saved roster unless it has saved one of its own. Switching is refused while a review runs (artifacts are keyed to the repo path), and all three routes require the same same-origin Origin / Host guard. The drawer shows the current repo path; **Open current repo folder** reveals that directory in the OS file manager (Finder / Explorer / xdg-open). It only opens the server-resolved git root — the page cannot supply an arbitrary path — and failures surface in a copyable dialog.

### Desktop window (optional)

If you would rather not keep a browser tab around, run it as a local window:

```bash
uv pip install -e '.[desktop]'   # optional pywebview extra; drives the system WebView, no Chromium
codeerratum desktop --no-repo
```

`desktop` starts the same server and the same UI; it only hands `http://127.0.0.1:<random port>/` to the system WebView (WKWebView on macOS, WebView2 on Windows, WebKitGTK on Linux). The window has to load that loopback URL directly — `file://` or a custom protocol will not do. The server's same-origin check requires `Origin` to equal the loopback `Host`, so any other origin gets a 403 on every POST and the review button silently does nothing.

`--no-repo` starts with nothing preselected: the window opens on the project overview and restores the list from `~/.codeerratum/projects.json`. A desktop app has no meaningful working directory — launched from an app bundle, the cwd is usually `/` — so requiring a git repo there cannot work.

Closing the window stops the server and releases the port. `--parent-pid <pid>` watches the process that launched us and exits within about two seconds of it disappearing — a crash would otherwise leave an orphan holding a paid review nobody will read. SIGTERM / SIGINT are dequeued by a dedicated `sigwait` thread, so they still close the window when the main thread is stuck inside the platform event loop.

The four launcher-facing flags work with `ui` as well:

| Flag | Purpose |
|---|---|
| `--no-repo` | Start with an empty project list; no git repo required |
| `--port 0` | Let the OS pick a port instead of fighting over 8765 |
| `--print-port` | Print `PORT=<n>` on stdout once bound |
| `--parent-pid <pid>` | Exit when that process disappears |

#### Building a double-clickable app

```bash
uv sync --extra desktop --extra pack
uv run python packaging/build.py           # produces dist/CodeErratum.app
uv run python packaging/build.py --clean   # wipe build/ and start over
```

macOS gets `dist/CodeErratum.app`; Windows and Linux get a `dist/CodeErratum/` folder. It is onedir, not onefile:
onefile unpacks itself to a temp directory on every launch (a multi-second cold start) and looks like a dropper to
antivirus. Expect 60–90 MB, most of it the Python runtime rather than this project.

The important step is `--selftest`. `src/codeerratum/prompts/*.md` is read only when a review actually starts, so
forgetting it in the bundle **does not stop the app from launching** — it fails after someone has spent tokens.
The build therefore runs the frozen `CodeErratum --selftest`, which checks `static/`, `prompts/` and `webview` inside
the bundle, and fails the build if any of them is missing.

A double-clicked app has cwd `/`, so the entry point forces `--no-repo` (unless `--repo` is passed explicitly) and
opens on the project overview. There is no terminal in a windowed build: startup failures go to
`~/.codeerratum/desktop.log` (rotated at 1 MB) and raise a native alert.

Signing is ad-hoc (`codesign -s -`), enough to run on the machine that built it. Shipping to someone else needs a
Developer ID plus `notarytool`, or Gatekeeper blocks the first launch. The icon is generated from
`packaging/icon/icon-1024.png` into `CodeErratum.icns` (Dock) and `CodeErratum.ico` (Explorer/taskbar); both are
wired into the spec, so replacing the artwork means replacing those two files.

The bundle is **single-architecture**: whichever architecture the Python that built it has (`arm64` or `x86_64` on
macOS), not universal2. Building for an Intel Mac means building on one, or under a universal2 Python.

#### Windows builds

PyInstaller does not cross-compile: a `.exe` can only be produced on Windows, a `.app` only on macOS.

1. **GitHub Actions** — `.github/workflows/build.yml` runs `windows-latest` and `macos-latest`. *Run workflow*
   yields `CodeErratum-windows-x64.zip`, which is unpack-and-run (no installer); a `v*` tag attaches both to a
   draft release.
2. **Locally on Windows 11** — `uv sync --extra desktop --extra pack` then `uv run python packaging/build.py`;
   the app lands in `dist\CodeErratum\`, and `CodeErratum.exe` sits at its root.

Two Windows-only traps the spec already handles: pywebview ships `WebView2Loader.dll` and
`Microsoft.Web.WebView2.Core.dll` inside its own package and loads them by path, so
`collect_data_files("webview")` is required (without it the icon flashes and no window appears); and `--selftest`
imports `webview.platforms.edgechromium`, because `import webview` succeeds even when pythonnet/.NET is missing.
Win11 includes the WebView2 runtime; Win10 may need it installed once.

### Multiple projects (tabs)

`/` is now a project shell: one tab ("便签") per project, each embedding the full single-project UI, plus an **Overview** that lays every project's status, current progress and token usage out as cards.

- **Add** by absolute path, the native folder picker, or by dropping a folder anywhere in the window (a drop inside a project tab is forwarded to the shell). A subdirectory snaps up to its git root.
- **Isolation**: each project keeps its own `.codeerratum/config.json`, `feedback.db`, run archive and review lock (a project that never saved one reads the user-level default roster); `/p/<slug>/api/*` only touches that project, while root `/api/*` still points at the first one for compatibility.
- **Persistence**: the list lives in `~/.codeerratum/projects.json` and is restored on restart; paths that no longer exist are skipped silently. Removing a project only removes the entry, never disk data.
- **Concurrency**: at most 2 projects run a review at once by default (`--max-parallel`), because every project already fans out to N models — unbounded parallelism hits rate limits instead of finishing faster. Extra projects show **排队中** and can be cancelled from the card or the tab.
- **Disconnects**: closing or reloading any tab never aborts a review; it finishes server-side and the tab or overview picks the result up.
- Inside a project tab the **Switch repo** button becomes **Project overview**: the tab is pinned to one slug, so switching repos there would desync the two.

The header's **Config** button shows the active mode and model endpoints and lets you edit them. Saving writes the project's `.codeerratum/config.json` (mode 0600) and, unless you untick the box, also refreshes the user-level `~/.codeerratum/config.json` (file 0600, directory 0700) so newly added projects inherit the roster. Both layers take precedence over environment variables and survive a restart — the CLI and MCP read the same chain, and the drawer says which file answered. API keys are never echoed to the browser; leave the key field blank to keep the stored value.

Each model row has a **Check** button (plus **Check all**): it sends one minimal chat request (`max_tokens=1`, no retry, 10s timeout) to verify the endpoint is reachable, the key is accepted, and the model id resolves. A green tick shows the latency; a red cross explains why (401/403 auth, 404 endpoint/id, 429 rate limit, timeout). Editing any field clears the previous result. Checks are read-only, never echo the key, and require the same same-origin guard.

### Posting to a pull request

```bash
codeerratum pr                        # dry run: prints exactly what would be posted
GITHUB_TOKEN=... codeerratum pr --post
```

Inline comments cap at five, each on a line that is genuinely part of the diff. GitHub
rejects the *entire* review when one comment points outside it, so a finding that cannot be
placed goes into the summary table instead of taking the other four down with it. Re-running
on the same commit does not repost — the summary carries a hidden marker and the poster
checks before writing.

In Actions, use the bundled [`action.yml`](action.yml); the example workflow is
[`docs/github-action.yml`](docs/github-action.yml). Two things bite here: `fetch-depth: 0`
is required (a shallow clone cannot see the merge base), and fork PRs have no secrets — the
sample skips them explicitly rather than failing red on every outside contribution.
Set `fail-on-blocking: true` to make the check fail (exit 2) when the blocking
section is non-empty; the default is comment-only.

#### Evidence gate (opt-in)

The work order opens with a **门禁摘要**: a *blocking* section and an *advisory* section.
A finding is blocking only when it is P0/P1 **and** carries a `static_diag` hard evidence
item **and** has an executable acceptance command. Evidence strength already influenced
ranking; this is the step that turns it into disposition.

```bash
codeerratum review --fail-on-blocking   # exit 2 when the blocking section is non-empty
codeerratum pr --fail-on-blocking       # comment first, then exit 2 on a gate hit
```

Exit 2 means "a blocking item exists", never "the review broke" (that is exit 1).
The blocking section is never truncated: the render cap that limits advisory findings to ten
does not apply to gate items, because a gate that depends on how many rows we printed would
pass a run with a hard static diagnostic.

A compiler error on a changed line becomes a work order even when no model mentioned it:
`tsc`/`eslint` **errors** that no finding covers are synthesized into a `origin="static"`
finding with the tool's message as evidence and the tool command as acceptance. Only errors
on lines added by this diff qualify, so pre-existing repo errors do not flood the report;
warnings stay advisory (P2). Tool-synthesized findings carry no `source_models` and are
excluded from model precision/recall in `eval`, reported separately as `static_findings`.
**The reviewer does not block a merge by itself** —
it emits a signal for a PR check or a downstream coding agent to enforce. Turn the flag on in
the job that should own that decision; leave it off when you only want the report.

### Feedback closure and escape defect rate

```bash
codeerratum regress                                        # preview regression cards for accepted findings
codeerratum regress --write --tests-dir tests/regressions --append-rules
codeerratum escape --claim "NULL deref in prod" --source prod
codeerratum escape-close <id> --regression tests/test_regression_...py
```

`suggest-rules` mines *rejected* findings (false positives) into prompt rules. `regress`
closes the opposite direction: human-accepted true positives become append-only, idempotent
regression cards under `.codeerratum/regressions.md`, optional `pytest.skip` skeletons
(existing files are never overwritten — the skeleton is not closure until you add a real
assertion), and candidate house rules for repeated (scope, category) patterns. `escape`
records a real defect discovered outside the review loop (prod / test / user), and
`escape-close` links the new rule or regression case that closes it. `stats` then reports
the **escape defect rate** (escaped / known true defects) with a Wilson 95% CI and a
small-sample warning. The denominator only contains observable defects and counts a
finding linked from both sides once, so this is a lower bound, not an absolute miss rate.

### Offline scoring and the nightly curve

```bash
codeerratum eval --seeded demo/seeded-bugs/bugs.json --json
codeerratum eval --missed-export missed.jsonl     # accepted verdicts → miss samples
codeerratum eval --missed missed.jsonl --json      # are those defects covered now?
```

`--seeded` scores recall/precision against known defects. `--missed-export` turns an
accepted finding reported by only one seated model into a miss sample for every other
seat; `--missed` scores a later batch against that corpus. These samples are weaker than
a seeded manifest — use them to grow the denominator, not as ground truth.

The two-bug seeded fixture is too small to rank review quality. For a real external
denominator use [AACR-Bench](https://github.com/alibaba/aacr-bench) (151 PRs, 944
expert-verified comments, 10 languages):

```bash
codeerratum eval --aacr v2 --json     # downloads once, caches outside the repo
codeerratum eval --aacr-manifest bugs.json --json
```

The dataset is fetched from GitHub's API (huggingface.co is unreachable on some
networks) and never vendored here. Read the output carefully: the positive-only
manifest makes **precision an upper bound**; only recall is directly comparable.

**First external reading (2026-12-03):** a 7-PR pilot (25 anchored labels, delegation
mode with the host agent as reviewer) scored **recall 12% (3/25)** and **precision ≤
37.5% (3/8)**. Small, self-run and mode-specific — a starting point, not a ranking
against published numbers.

[`.github/workflows/seeded.yml`](.github/workflows/seeded.yml) runs the fixture **nightly**,
not per PR: a seeded score requires a real (paid) review with model credentials. It needs
one repository secret, `SEEDED_MODEL_CONFIG`, holding the pinned roster JSON. Only model
*ids* reach the append-only curve at `metrics/seeded.jsonl`; keys stay on the runner.

### Module docs and signature drift

```bash
codeerratum docs                   # docs/api/*.md + .codeerratum/docs-index.json
codeerratum docs --check --strict  # CI gate: exit 1 when a public signature changed
```

Generated from the AST, not by a model, so the docs cannot drift on their own. Drift means
"the public API shape changed": line numbers are recorded for navigation but never compared,
because a check that fires on every refactor is a check nobody keeps switched on.

### Agent Skill (zero-config review)

[`skills/codeerratum/SKILL.md`](skills/codeerratum/SKILL.md) lets a coding agent
review with **its own model** — no CodeErratum API key, no config file. Copy the
folder into your agent's skill directory (Claude Code `.claude/skills/`, Codex
`~/.codex/skills/`, Cursor, etc.), or point the agent at the file. It prefers the
MCP tools `delegate_prepare` / `delegate_commit` (stdio server, 13 tools); the CLI
is a fallback for clients without MCP.

The delegate tools return one self-contained prompt per review unit plus the
closed `LLMReview` schema. The host agent answers with its own model; commit
validates every anchor against the diff revision, drops bad items with reasons,
and writes the same work order and feedback ledger as a native run. Pass `repo`
explicitly on every call — otherwise the server falls back to its launch
directory and may review the wrong project.

Set `max_units: 3`. One commit can produce ~74K chars uncapped; some clients
(notably Trae, ~45K dynamic MCP response cap) silently truncate it into broken
JSON. Three units stay near 32K. Review larger diffs in batches via `paths` or by
advancing `diff`.

### MCP server

```bash
codeerratum mcp --repo /path/to/repo
```

JSON-RPC over stdio. Tools: `delegate_prepare`, `delegate_commit`, `review_diff`,
`list_runs`, `get_finding`, `accept_finding`, `reject_finding`,
`reconcile_report`, `get_stats`, `check_docs_drift`, `regress_accepted`,
`record_escape`, `close_escape`. Register it as a stdio server
and the agent can review its own output before handing it back — no shell
round-trip, no copy-paste:

```json
{
  "mcpServers": {
    "codeerratum": {
      "command": "codeerratum",
      "args": ["mcp", "--repo", "/absolute/path/to/repo"]
    }
  }
}
```

### Local models

Any OpenAI-compatible endpoint works, and no API key is required:

```bash
export CODEERRATUM_BASE_URL=http://localhost:11434/v1   # Ollama
export CODEERRATUM_MODEL=qwen2.5-coder:14b
codeerratum review --diff HEAD~1
```

## Design invariants

1. **The reviewer is never the author** — a model that generated the code may not sit on the review panel
2. **Every finding carries a location** — if file, line and quoted snippet don't line up, the finding is dropped
3. **Output is a work order, not a comment** — expected behavior, concrete fix, acceptance criterion; all three or it doesn't ship
4. **AI review passing ≠ mergeable** — the report always keeps a human-confirmation slot
5. **Truth is not decided by majority vote** — LLM errors are highly correlated; a cross-vendor *falsification* round replaces voting, and unique findings get their own section

## Roadmap (in priority order)

| Phase | Theme | Status |
|---|---|---|
| 1 | Executable work order: diff → an `erratumReview.md` an AI can follow | ✅ Done |
| 2 | Trust: eliminate hallucinated locations and vacuous claims | ✅ Done |
| 3 | Heterogeneous cross-check: two models + falsification, surfacing unique findings | ✅ Done |
| 4 | Automation: GitHub Action, PR comments, rule library | ✅ Done |
| 5 | Doc generation: module map + signature drift | ✅ Done |
| 6 | Extensions: MCP server, local models, language tags — **sandbox reproduction deliberately not built** | ✅ Done (partial by design) |
| UI | Local web UI: three-zone report, in-place verdicts, docs drawer | ✅ Done |

Sandbox reproduction was the one feature I refused to add: it means executing untrusted
code from a pull request inside an unauthenticated local service. The risk/benefit is
not close, and "we run your code to prove the bug" is a promise a side project cannot
keep safely.

Full scope and acceptance criteria: [开发计划.md](开发计划.md) (Chinese).

## About the docs

This repo ships the README, the development plan, examples and user docs. What stays
outside is my working notebook: competitor cost analysis, pricing experiments,
half-finished design drafts. Those change weekly and a good half of them have already
been proven wrong — publishing them would present guesses as commitments.

Anything that actually decides how the tool behaves ends up in the code, the tests or
the development plan, and all three are here.

## Contributing

Issues and pull requests are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md) for dev setup and the test baseline.

- **[Report a wrong finding](https://github.com/a2012s/CodeErratum/issues/new?template=wrong_finding.yml)** — the most valuable bug report this project can get. Attach the `erratumReview.md` and the diff it came from.
- **[Something crashed / won't install](https://github.com/a2012s/CodeErratum/issues/new?template=bug_report.yml)**
- **[Ideas and questions](https://github.com/a2012s/CodeErratum/discussions)** — "does this work on X", what you built with it, why you'd never use it.

If you only do one thing: run it on one of your own repositories and tell me which findings were wrong. That single data point is worth more than a star.

## License

[MIT](LICENSE) © 2026 a2012s. Commercial use, modification and closed-source redistribution are all permitted; keep the copyright and license notice. The license does not cover your model provider's terms of service, and it warrants nothing about the correctness of the review output.
