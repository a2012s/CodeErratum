# PiMac

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](./LICENSE)
[![Platform](https://img.shields.io/badge/platform-macOS%2014%2B-lightgrey.svg)](./macos/Package.swift)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](./picore/pyproject.toml)
[![Version](https://img.shields.io/badge/version-0.4.4-blue.svg)](./CHANGELOG.md)

English | [简体中文](./README.md)

PiMac wraps the `pi --mode rpc` command-line agent in a **loopback-only** HTTP / WebSocket bridge, and ships a native macOS shell plus a Web PWA on top of it.
All three surfaces share one field-level protocol (`protocol/bridge.schema.json`); the Python side is the single source of that protocol.

> This is a local tool for developers, not a turnkey product: you must install the `pi` executable yourself, and current builds are ad-hoc signed only (see [docs/DISTRIBUTION.md](./docs/DISTRIBUTION.md)).

---

## 1. What it does

### picore (Python core service, `picore/`)

Every path below is **prefixed with `/api`** (the WebSocket is `/api/ws`; `/` and `/static/*` are served by the built-in static host, see the end of this section).

| Capability | Endpoint | Notes |
|---|---|---|
| Health & version | `GET /api/health` (no token), `GET /api/status` (token required) | `health` returns `status` / `serverVersion` / `protocolVersion` / `mode` / `piBin` / `piAvailable` / `piVersion` / `gitAvailable` / `projects` (count) / `sessions` (count) / `connections` / `uptime` / `sessionsRoot`; `/status` keeps those fields but turns `projects` into a live list, plus `registries` / `pendingPermissions` / `auth` |
| Device pairing | `POST /api/pair/new`, `/pair/claim`, `/pair/approve`, `/pair/deny`, `GET /api/pair/status/{id}`, `/pair/pending` | Three-step flow: host creates a pairing code → phone claims it and gets a 4-digit verification code → host approves before a device token is issued |
| Device management | `GET /api/devices`, `POST /api/devices/{id}/revoke` | Tokens are stored as SHA-256 digests only (`hash_token` in `devices.py`); the list never returns plaintext |
| Projects | `GET /api/projects`, `POST /api/projects` | List and register projects; a project directory is the cwd of the `pi` child process |
| Sessions | `GET /api/sessions`, `GET /api/sessions/{id}`, `POST /api/sessions/{id}/delete`, `GET /api/sessions-trash`, `POST /api/sessions-trash/collect` | Session files live under the sessions root (validated by `ensure_within`); delete is a **soft delete into `_trash`**; physical cleanup is `collect`, which supports a `dryRun` preview and defaults to 30 days / 500 entries / 512 MiB (`TRASH_MAX_AGE_DAYS` / `TRASH_MAX_ENTRIES` / `TRASH_MAX_BYTES` in `sessions.py`); once exceeded, `GET /api/sessions-trash` reports `stats.overLimit` as true |
| Streaming chat | `WS /api/ws` | First frame must be `hello`, server replies `hello.ack` (with `capabilities`); `stream.delta` carries `seq`, reconnects resume via `stream.resend` with `lastSeq` |
| Permission cards | `GET /api/permissions`, `POST /api/permissions/{id}/answer`, `/close` plus `ui.request` / `ui.resolved` pushes | A repeated `permissionId` reuses the existing card instead of delivering a duplicate |
| Model secrets & providers | `PUT /api/secrets`, `GET /api/secrets`, `DELETE /api/secrets/{name}`, `POST /api/secrets/probe`, `GET /api/providers` | Registry of 22 providers (`PROVIDERS` in `providers.py`, including 1 custom provider); secret keys are returned masked (last 4 chars), config keys in plaintext; `probe` sends one read-only request to verify a key without storing or billing it. See §5.1 |
| File browsing | `GET /api/fs/list`, `/fs/file`, `/fs/excluded` | 2 MB per-file limit (`max_file_bytes`); out-of-root paths are rejected |
| Git | `GET /api/git/changes`, `/git/diff`, `/git/worktrees`, `/git/branches`, `/git/log`, `POST /api/git/worktrees/remove`, `POST /api/git/checkout` | 3000-line diff limit (`max_diff_lines`); git subcommands are allow-listed; `checkout` switches or creates a branch and refuses with 409 `GIT_WORKTREE_DIRTY` when the worktree is dirty (untracked files included) |
| Usage summary | `GET /api/usage/summary`, `GET /api/usage/export` | Read-only aggregation over assistant `usage` entries in session jsonl files (no extra storage, `usage.py`): today / last N days (1–365, default 30), per-model and per-day breakdowns, cache hit rate `cacheRead / (input + cacheRead)`; `export` returns a CSV / JSON attachment |
| Command risk analysis | `GET /api/translate/rules`, `POST /api/translate` | 41-rule table (`picore/picore/translate/commands.json`); returns a risk level and rationale, **never executes** |
| Audit | `GET /api/audit` | Every sensitive action is appended to `logs/audit.log` (JSONL): timestamp, argv, origin, result |

The server is also a static file host: when `picore/picore/static/` exists, `/`, `/index.html`, `/manifest.webmanifest`, `/sw.js` and `/static/*` serve the Web build directly (`api/static.py`), so the PWA can be installed from the same local service without running a separate frontend server.

### macOS native shell (`macos/`)

- `PiMacKit`: pure-logic package (`BridgeClient` / `SessionStore` / `PermissionCenter` / `WorkspaceStore`), imports no SwiftUI, giving millisecond `swift test` feedback.
- `PiMacApp`: SwiftUI views (sessions, files, changes, command palette, permission cards, settings).
- Settings panel ("Settings…" / ⌘,): API keys are written to the Keychain only and pushed to local PiCore; "Launch at login" uses `SMAppService`, with explicit hints and a launchd fallback command when it fails or needs approval (see §5).
- Background tasks window ("后台任务…" / ⌘⇧B, shown only when `hello.ack.capabilities.backgroundTasks=true`): lists status / exit code / output tail and can start or cancel a task; the window never touches processes itself and goes through PiCore `/api/tasks`.
- Session trash window ("会话回收站…" / ⌘⇧T / trash button in the sidebar): read-only plus cleanup. Lists `_trash` entries with count / bytes / oldest / newest and names which limit is exceeded; the cleanup chain is preview (`dryRun`, no disk change) → confirmation → collect, and the real-delete button stays disabled until a preview result exists.
- Reconnect keeps a ledger of `messageId → max seq`; `stream.resend` rebuilds the transcript in ascending seq order, avoiding duplicated text and lost prefixes.

### Web PWA (`web/`)

- React + Vite, dependency-free Markdown rendering (no KaTeX, no WebView); `web/src/bridge/client.ts` reuses the same WS protocol.
- Screens: connect (`ConnectScreen`), transcript (`ChatView` / `Composer`), session drawer, files, permission cards, read-only banner; model selection lives in `hooks/useModel.ts`, network errors are normalized in `state/model.ts`.
- Unit tests in `web/tests/` (Vitest + Testing Library, jsdom, 463 cases across 32 files): reconnect ledger rebuilding by seq, Markdown and link safety, protocol fixtures, permission card, composer (steer / model & thinking / plan / retry / context warning), usage summary panel, git branches / history, session trash panel, background tasks panel and formatting helpers.
- Installable as a PWA: `public/manifest.webmanifest` + `public/sw.js`; the build can be served by `npm run dev` or hosted by picore's static server (see above).

---

## 2. What it does not do

These are **known, deliberate boundaries** — please don't file them as bugs:

1. **Background tasks are a PiCore-local extension contract, not a pi RPC capability**. Real pi 1.x still only offers prompt / steer / abort / get_messages / new_session / switch_session / compact / extension_ui_response (see `picore/picore/rpc/commands.py`), so background tasks are managed by `picore/picore/tasks.py` and exposed via `/api/tasks` + `event:task.updated`: `argv` is passed directly without a shell, output keeps only the last 64 KiB, task state is in memory (cleared on PiCore restart, no resume), and the UI entry appears only when `capabilities.backgroundTasks` is true. Likewise, deleting a session only moves it into `_trash`: physical cleanup is manually triggered via `POST /api/sessions-trash/collect` (a `dryRun` preview is available and is the default), with no scheduled job and no automatic deletion; the macOS app ships a 「会话回收站」 (session trash) window (`⌘⇧T`, see "macOS native shell") and the Web client opens the same trash panel from the 🗑 button in the top bar, both following preview → confirmation → collect; past 30 days / 500 entries / 512 MiB it merely sets `stats.overLimit` and never deletes on its own.
2. **You install `pi` yourself; this project neither bundles nor redistributes it**. At runtime PiMac calls the `pi` you already have on your machine via `pi --mode rpc`; the only thing in the repo is a pure-Python protocol simulator at `picore/fake_pi/`. Usage and licensing of `pi` are governed by upstream (see [docs/DEPENDENCIES.md](./docs/DEPENDENCIES.md) §6). The real `pi` **has** been exercised twice (0.74 first, which corrected the readiness handshake, `prompt` / `steer` field names, turn completion and delta shape; 1.10.0 re-verified), but **both runs were manual, on the maintainer's machine, and are not part of the per-commit gate**: day-to-day `bash scripts/check-all.sh` runs entirely against `picore/fake_pi/fake_pi.py` (a simulator; `FAKE_PI_MODE` injects crash / no_ready / garbage / hang_turn / flood / exit_mid_turn), so it verifies *our understanding of pi*, not *pi's actual behaviour*. Three ways to run the real thing: ① `PIMAC_REAL_PI_BIN=/path/to/pi .venv/bin/python -m pytest tests/test_real_pi.py` (handshake / streaming prompt / get_messages / permission round-trips); ② `bash scripts/gate-release.sh` before tagging — it auto-detects a local `pi` and runs the regression, and reports an explicit SKIP instead of a fake pass when none is found; ③ `.github/workflows/real-pi.yml` (weekly schedule + manual dispatch, needs a `PI_PROVIDER_API_KEY` secret; this makes paid model calls). When switching `pi` versions or wiring up a new machine, verify against `docs/PI_RPC.md` §6 item by item.
3. **Math is not rendered**. `$...$` / `$$...$$` degrade to monospaced plain text (macOS `MarkdownLite` in `ChatModels.swift`, `segmentView` in `ConversationView.swift`; `markdown.tsx` on the Web). KaTeX is deliberately not introduced.
4. **No real code signing / notarization / DMG**. `deploy/make_app_bundle.sh` produces a locally double-clickable `PiMac.app`, but it can only be ad-hoc signed (`codesign --force --deep -s -`); `security find-identity -v -p codesigning` reports zero valid identities on the development machine, so **developer signing, notarytool notarization and ticket stapling are not possible**, and the artifact cannot be distributed to other machines. DMG packaging remains unfinished. Downloads are blocked by Gatekeeper; the three practical ways to use it, and the steps to enable real distribution, are documented in [docs/DISTRIBUTION.md](./docs/DISTRIBUTION.md).
5. **Login item and secret storage are implemented but constrained by signing**. The login item uses `SMAppService.mainApp.register()` (`macos/Sources/PiMacApp/Support/LoginItemController.swift`); under ad-hoc signing some macOS versions report "needs approval" or "not found", in which case the UI shows an explicit hint plus the launchd fallback in `deploy/dev.pimac.core.plist`. API keys live only in the system Keychain (`macos/Sources/PiMacKit/Support/KeychainStore.swift`), and the server keeps them in memory only.
6. **Not internet-facing**. The service binds `127.0.0.1` by default and pairing endpoints accept loopback connections only; there is no TLS, no multi-user support, no remote exposure.
7. **No cross-device sync**. Sessions, devices and audit logs all live under the local `base_dir`.

---

## 3. Security boundaries

**Threat model in one sentence**: this defends against "other people on the network" and "unpaired phones", **not against other processes running as the same logged-in user** — such processes can already read `base_dir` (`state.json` filters sensitive keys, `logs/audit.log` contains argv but no secrets) and connect to `127.0.0.1` directly. Whether that is acceptable is your call; the criteria are documented as SM-01 in `docs/HUMAN-ACCEPTANCE.md`.

| Boundary | Implementation |
|---|---|
| Every HTTP endpoint except `GET /api/health` requires a token (`authorization` / `X-PiMac-Token` / query `token`) | `extract_token`, `authenticate_http` in `picore/picore/api/auth.py` |
| WS handshake also validates the token; the first frame must be `hello`, otherwise `BAD_REQUEST` | `picore/picore/api/ws.py`, `authenticate_ws` in `auth.py` |
| Pairing endpoints accept loopback only: any proxy header rejects the request (`PAIR_NOT_LOCAL`) | `require_local` in `auth.py`; `PROXY_HEADERS` / `has_proxy_headers` in `security.py` |
| The server starts with `proxy_headers=False` and never trusts `X-Forwarded-*` | `picore/picore/__main__.py` |
| Device tokens are stored as SHA-256 digests; the state file holds no plaintext | `hash_token`, `DeviceRegistry._persist` in `devices.py` |
| State serialization filters sensitive keys such as `token` / `deviceToken` / `apiKey` | `SENSITIVE_STATE_KEYS` and `StateStore.save` in `config.py` |
| The `pi` child process **does not inherit the full host environment**: only a minimal usable system set (`PATH` / `HOME` / `TMPDIR` / `LANG` …) is passed through, everything else is dropped by key name, and dropped names (never values) are logged | `PASSTHROUGH_EXACT` / `PASSTHROUGH_PREFIXES` / `build_child_env` / `describe_dropped` in `envpolicy.py`, called from `_log` in `rpc/process.py` |
| Secret injection accepts only the `PROVIDERS` registry: exact key names plus `<FAMILY>_<X>_API_KEY` variants (name-format and length validation); cloud-account credentials (`AWS_*` / `CLOUDFLARE_*`) are off by default and require `PIMAC_ALLOW_CLOUD_CREDENTIALS` | `PROVIDERS` / `resolve` / `cloud_enabled` in `providers.py`; `injected_secrets`, `_env` in `supervisor.py` |
| On the client, model secrets live only in the system Keychain (service `com.pimac.apikey`); the UI shows a last-4-chars mask | `service`, `save(name:value:)` in `KeychainStore.swift` |
| All three `/api/secrets` endpoints combine `require_local` with token auth: `GET` returns key names with `***` plus the last 4 chars, never plaintext | `put_secret` / `list_secrets` / `delete_secret` in `http.py`; `SecretStore.set` / `masked_hint` in `secrets.py` |
| Secrets stay in PiCore process memory: no state file, no audit entries | `SecretStore` in `secrets.py`; `SENSITIVE_STATE_KEYS`, `StateStore.save` in `config.py` |
| File paths must stay inside the project root; escaping raises an error | `ensure_within` in `security.py`, called from `session_path` / `list_sessions` in `sessions.py` |
| Local commands receive argv directly with no shell; shelling out by string concatenation is treated as a defect | `_run` in `workspace.py` (argv only) |
| Sensitive actions are audited individually (pairing, start/stop, file writes, git changes, command translation) | `AuditLog.record` in `audit.py`, writing `logs/audit.log` |
| Command risk levels are reported, not executed | `RISK_ORDER`, `translate_command` in `translate/translate.py` |
| Read-only mode: under `--readonly`, writes are rejected by `require_writable` | `require_writable` in `auth.py` |
| Single instance: `picore.lock` prevents two daemons from sharing one `base_dir` | `picore/picore/__main__.py` |

---

## 4. Verification commands

Four real verification commands, all run from the repository root:

```bash
# 1) Python core (463 cases: 456 passed + 7 skipped; the 7 skipped need a real pi binary — test_real_pi)
cd picore && .venv/bin/python -m pytest -p no:cacheprovider

# 2) macOS client (133 cases)
cd macos && swift test

# 3) Web unit tests (32 files, 463 cases)
cd web && npm test

# 4) Web end-to-end smoke (needs Chrome; prepend Homebrew on PATH to dodge the system node's hardened runtime)
cd web && PATH=/opt/homebrew/bin:$PATH node scripts/e2e-smoke.mjs
```

Additional notes:

- Run all three stacks: `bash scripts/check-all.sh`, which chains version consistency (`check-version.mjs`, source of truth is `picore/picore/__init__.py`) → architecture rules (`check-arch.mjs --strict`) → protocol fixtures unchanged (`gen-protocol-fixtures.mjs --check`) → protocol event names ↔ all three clients (`check-event-coverage.mjs --self-test`) → document references (`check-doc-refs.mjs --self-test`, covering 49 docs and 120 symbol references) → baseline never grows (`check-baseline-growth.mjs`) → duplicate-code report (`check-dup.mjs --report-only`) → semgrep security rules (ERROR level only; that step returns rc=1 when semgrep is not installed) → pytest → `swift build` + `swift test` → `tsc --noEmit` → `vitest run` → coverage verdict (`web/scripts/coverage-baseline.mjs --check`, fails when coverage regresses against `web/coverage-baseline.json`).
- Pre-release gate: `bash scripts/gate-release.sh` — does three things `check-all.sh` does not: requires a clean working tree, refuses when `v<version>` already exists, and runs the real-`pi` regression (reports an explicit SKIP and sets rc=1 when no `pi` is found, rather than pretending to pass) plus a bundle self-check. One command before tagging.
- Acceptance probe: `picore/.venv/bin/python scripts/acceptance-probe.py --md 2>/dev/null` prints a quantitative report (environment snapshot, cold-start handshake latency, per-process RSS with N concurrent projects, and how readable the port-conflict error is). It turns the automatable items of `docs/HUMAN-ACCEPTANCE.md` into repeatable measurements. It drives `fake_pi`, so RSS reflects PiMac's wrapper overhead, not model inference.
- Package `PiMac.app`: `bash deploy/make_app_bundle.sh` (assembly + `plutil -lint` + ad-hoc signing, printing the absolute path at the end); details in §5.3.
- Individual smoke scenarios: `node scripts/e2e-smoke.mjs --only pair` / `--only reconnect` / `--only readonly` / `--only rw`; the working directory defaults to `${TMPDIR}/pimac-web-e2e`, artifacts to `${WORK}/artifacts`.
- Last measured run (2027-01-01): pytest `456 passed, 7 skipped`; `swift test` `Executed 133 tests, 0 failures`; `vitest run` `463 passed (32 files)`; real-pi regression `3 passed, 1 skipped` (pi 1.10.0); `node scripts/check-arch.mjs --diff`, `check-baseline-growth.mjs`, `check-doc-refs.mjs`, `check-version.mjs`, `gen-protocol-fixtures.mjs --check`, `check-event-coverage.mjs` all green.

---

## 5. API key configuration and packaging PiMac.app

### 5.1 Configure model secrets (B8)

- **Where**: the macOS menu "Settings…" (⌘,) opens the settings panel → "API Key" section. On open it fetches `GET /api/providers` for the provider registry (`refreshProviderCatalog`), then `syncSecrets()` to sync server state; already-configured keys show masks only.
- **The provider list comes from the server**: configurable key names come from the `PROVIDERS` registry in `picore/picore/providers.py` (Anthropic / OpenAI / Azure OpenAI / DeepSeek / Gemini / Groq / Cerebras / xAI / Fireworks / Together / OpenRouter / Vercel AI Gateway / ZAI / Mistral / MiniMax / Moonshot / OpenCode / Kimi / Xiaomi MiMo / Cloudflare / Bedrock), so the client no longer hardcodes two vendors; when the backend is unavailable it degrades to a minimal Anthropic + OpenAI set. The full list and injection scope are in `docs/PROVIDERS.md`.
- **Secret vs config**: every registry entry carries a `kind`. `*_API_KEY` / OAuth tokens are `secret` (Keychain-backed, last-4 mask); `*_BASE_URL` / region / deployment mappings are `config` (not sensitive, returned in plaintext and shown in a normal input field).
- **Keychain only on the client**: input is written to the system Keychain first (fixed service `com.pimac.apikey`, see `service`, `save(name:value:)` in `macos/Sources/PiMacKit/Support/KeychainStore.swift`), then the same value is pushed to the local PiCore via `PUT /api/secrets`; the app never writes plaintext config and never re-fills the input. If the Keychain is unavailable (`errSecMissingEntitlement` / `errSecInteractionNotAllowed`) it shows a degradation hint instead of crashing.
- **In memory on the server**: `SecretStore` in `picore/picore/secrets.py` is a pure in-memory table; secrets vanish on restart and must be pushed again. No state file, no plaintext audit entries (`SENSITIVE_STATE_KEYS` and `StateStore.save` in `config.py` still redact sensitive keys).
- **Masked as last-4 only**: `GET /api/secrets` returns key names plus `***` and the last 4 characters (for example `***9876`), generated by `masked_hint` in `secrets.py`; neither the UI nor HTTP responses ever contain plaintext. Rotation and deletion happen in the same panel (`DELETE /api/secrets/{name}`).
- **Restricted injection scope**: registry keys enter the environment only of the spawned `pi` child process (`injected_secrets` in `supervisor.py`); PiCore's own environment and other processes are unaffected. Note that `OPENAI_BASE_URL` is not in the registry — the real `pi` does not read it; OpenAI-compatible endpoints must be declared as providers in `models.json` (see `docs/PROVIDERS.md`).
- All three endpoints combine token auth with `require_local` (loopback only): any proxy header yields 403. Scripts and CI can call them over plain HTTP:

```bash
# The token is generated on first picore start into base_dir/token
# (default ~/Library/Application Support/PiMac/token, mode 0600)
TOKEN=$(cat "$HOME/Library/Application Support/PiMac/token")
curl -s -X PUT http://127.0.0.1:8787/api/secrets \
  -H "X-PiMac-Token: $TOKEN" -H 'content-type: application/json' \
  -d '{"name":"ANTHROPIC_API_KEY","value":"sk-ant-..."}'                   # -> {"name":..., "masked":"***9876"}
curl -s http://127.0.0.1:8787/api/secrets -H "X-PiMac-Token: $TOKEN"       # masks only
curl -s -X DELETE http://127.0.0.1:8787/api/secrets/ANTHROPIC_API_KEY -H "X-PiMac-Token: $TOKEN"   # config keys return plaintext, unmasked
curl -s http://127.0.0.1:8787/api/providers -H "X-PiMac-Token: $TOKEN"      # configurable key names (with kind)
```

### 5.2 Launch at login (B7)

- Where: settings panel → "Launch at login" → "Start PiMac automatically when logging in to macOS".
- Implementation: `SMAppService.mainApp.register()` / `unregister()` (`setEnabled` in `macos/Sources/PiMacApp/Support/LoginItemController.swift`); once registered it also appears under System Settings > General > Login Items, where it can be turned off.
- **Must run from the .app**: `swift run PiMacApp` produces a bare binary whose `Bundle.main` has no `.app` suffix, so the toggle explicitly asks you to package first instead of failing silently.
- **Approval may be required**: under ad-hoc signing the system may return `.requiresApproval`; the UI then shows "login item awaiting system approval" with an "Open Login Items settings" button — approve it manually there.
- **Fallback**: if `register()` throws or approval never arrives, the UI offers a copyable launchd fallback — replace `__REPO_ROOT__` / `__HOME__` in `deploy/dev.pimac.core.plist`, install it into `~/Library/LaunchAgents/`, then run `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/dev.pimac.core.plist`. That plist only keeps the Python core service alive (`KeepAlive.SuccessfulExit=false`) and does not replace the app login item.
- Measured locally (macOS 27.2.1 / ad-hoc): checking the toggle switches the label to "registered as a login item…", unchecking returns to "not registered…", i.e. real register/unregister; if the system reports `.notFound` beforehand, the UI hints that toggling will retry registration.

### 5.3 Package a double-clickable PiMac.app (B7)

```bash
cd /path/to/PiMac                     # use your local repository path
bash deploy/make_app_bundle.sh          # assemble + plutil lint + ad-hoc sign, prints the artifact's absolute path

bash deploy/make_app_bundle.sh --help   # shows --skip-build / --output / --version
bash deploy/make_app_bundle.sh --skip-build            # reuse the existing release build, reassemble only
bash deploy/make_app_bundle.sh --output ~/Applications  # custom output directory (PiMac.app is placed inside)
```

The artifact defaults to `macos/.build/app/PiMac.app`; verify and run:

```bash
plutil -lint macos/.build/app/PiMac.app/Contents/Info.plist    # Info.plist: OK
codesign -dv macos/.build/app/PiMac.app 2>&1 | head -6          # Signature=adhoc / TeamIdentifier=not set
open macos/.build/app/PiMac.app                                 # same as double-clicking
```

Script semantics: idempotent (repeated runs overwrite the same artifact — it assembles into `macos/.build/app/.PiMac.app.stage.$$` and only swaps after validation passes, keeping the previous bundle on failure); non-zero exit on failure (2 for bad arguments, 1 for build/sign/validation failures); key `Info.plist` fields are `CFBundleIdentifier=com.pimac.app`, `CFBundleExecutable=PiMac`, `LSMinimumSystemVersion=14.0`, `NSHighResolutionCapable=true`, `LSApplicationCategoryType=public.app-category.developer-tools`. Signing is `codesign --force --deep --sign -`, ad-hoc only, not distributable.

---

## 6. Quick start

```bash
# 1. Start picore (the token is printed on first start; --print-token reprints it)
cd picore
python3 -m venv .venv && .venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m picore --port 8787 --print-token

# 2. Without a real pi, use the simulator
PI_BIN="$(pwd)/fake_pi/fake_pi.py" .venv/bin/python -m picore --port 8787

# 3. Start the Web frontend
cd ../web && npm ci && npm run dev
```

macOS client: `cd macos && swift build && swift run PiMacApp` (on first run enter the base URL and token in the app, or supply environment variables `PIMAC_BASE_URL` / `PIMAC_TOKEN`, or point `PIMAC_TOKEN_FILE` at `base_dir/token`; the server side honours `PIMAC_PORT` / `PIMAC_BASE_DIR` / `PI_BIN` — see `macos/Sources/PiMacKit/Transport/BridgeConfiguration.swift` and `picore/picore/config.py`).

---

## 7. Repository layout

```
PiMac/
├── picore/                     Python core service (fastapi + uvicorn)
│   ├── picore/
│   │   ├── __main__.py         CLI entry: --host/--port/--base-dir/--pi-bin/--readonly/--print-token/--log-level
│   │   ├── app.py              Engine wiring, tick loop, health
│   │   ├── config.py           Settings, state.json (atomic write + .bak, sensitive-key filtering), pi launch spec (B3)
│   │   ├── security.py         Proxy headers, loopback checks, Origin, ensure_within, redact
│   │   ├── envpolicy.py        Child-process env allow-list (PASSTHROUGH_EXACT / PASSTHROUGH_PREFIXES / build_child_env)
│   │   ├── providers.py        Provider registry (21 providers, key-name resolution, cloud credential switch)
│   │   ├── errors.py           Error codes and unified error responses
│   │   ├── audit.py            Audit log (JSONL)
│   │   ├── api/                http.py (routes) / ws.py (WS) / auth.py (token & require_local) / static.py (static hosting)
│   │   ├── rpc/                process.py (child process) / supervisor.py (per-project runtime) / commands.py / events.py
│   │   ├── translate/          translate.py + commands.json (41 risk rules)
│   │   ├── devices.py          Device registry (hashed tokens)
│   │   ├── pairing.py          Pairing state machine
│   │   ├── permissions.py      Permission card lifecycle
│   │   ├── sessions.py         Session storage and the _trash bin (512 MiB / 500 entries / 30 days)
│   │   ├── secrets.py          In-memory model secrets (registry allow-list + masking, B8)
│   │   ├── stream.py           Streaming fragments and indexes
│   │   └── workspace.py        File browsing / git / command audit (B9)
│   ├── fake_pi/fake_pi.py      pi --mode rpc simulator (`FAKE_PI_MODE` injects 6 fault modes, default normal)
│   ├── tests/                  conftest + e2e_ws / env_policy / pairing_devices / pairing_recycle / providers /
│   │                           real_pi / schema / schema_fixtures / secrets / security_config / stream_sessions /
│   │                           translate / trash_api / trash_collect
│   └── pyproject.toml
├── macos/                      Swift client (SwiftPM, macOS 14+)
│   ├── Sources/PiMacKit/       Domain (PermissionCenter / SessionStore / WorkspaceStore), Model (BridgeMessages /
│   │                           BridgeModels / ChatModels / HTTPModels / PermissionModels), Support (JSONValue /
│   │                           KeychainStore (B8) / PiLog / WebSocketOpenCenter), Transport (BridgeClient /
│   │                           BridgeConfiguration / BridgeEvents / PiCoreHTTPClient)
│   ├── Sources/PiMacApp/       SwiftUI shell: AppModel / PiMacApp / Views (Conversation / Files / Changes /
│   │                           PermissionCard / Settings / CommandPalette / Root) / Support/LoginItemController (B7)
│   ├── Sources/PiMacSmoke/     Smoke entry point main.swift
│   └── Tests/PiMacKitTests/    DomainTests / KeychainStoreTests / ProtocolFixtureTests / UsageModelsTests / WorkflowModelsTests
├── web/                        React + Vite PWA
│   ├── src/                    App.tsx / main.tsx / bridge/client.ts / components/ / lib/ (connection / http /
│   │                           ledger / markdown / safeHref / usage / trash) / hooks/useModel.ts / state/model.ts / protocol.ts / styles.css
│   ├── tests/                  Composer / PermissionCard / connection / ledger / markdown / markdown.links /
│   │                           protocol-fixture / safeHref / transcript / usage / UsageScreen / TrashScreen / tasks / model.tasks / TasksScreen / trash (+ setup.ts), 463 cases in total
│   ├── public/                 manifest.webmanifest / sw.js / icons/
│   └── scripts/                e2e-smoke.mjs (Puppeteer) / coverage-baseline.mjs
├── protocol/bridge.schema.json Field-level protocol definition (67 $defs, 34 error codes)
├── scripts/                    check-all.sh / check-arch.mjs / check-baseline-growth.mjs / check-dup.mjs /
│                               check-doc-refs.mjs / gen-protocol-fixtures.mjs / git-hooks
├── deploy/                     make_app_bundle.sh (assembles PiMac.app, B7) / dev.pimac.core.plist (launchd fallback) / build.sh (three-stack build)
├── docs/                       9 documents: PROTOCOL.md / PI_RPC.md / REVIEW_FIXES.md / IMPLEMENTATION_PLAN.md / constraints.md and more
├── semgrep/pi-guard.yml        Custom security rules (check-all only blocks ERROR level)
├── design/logo/                Icon sources (all three surfaces' icons are exported from here)
└── .github/                    workflows/quality.yml + ISSUE_TEMPLATE/ + pull_request_template.md
```

---

## 8. Documentation index

| Document | Contents |
|---|---|
| `README.md` | Simplified Chinese version of this document (kept in sync) |
| `docs/PROTOCOL.md` | Frame-by-frame protocol reference (envelope, handshake, streaming, permissions, error codes) with line-level pointers |
| `docs/PI_RPC.md` | `pi --mode rpc` command/event cross-check table, unverified items, degradation strategy, real-binary onboarding checklist |
| `docs/REVIEW_FIXES.md` | Mapping from review items B1–B9 and other must-fixes to real file:line locations (including "not landed" markers) |
| `docs/IMPLEMENTATION_PLAN.md` | Layering and the source of truth for rules |
| `docs/constraints.md` | Why the quality constraints exist and how scripts enforce them mechanically |
| `docs/PROVIDERS.md` | Provider registry: secret vs config keys, the list of injectable names |
| `docs/HUMAN-ACCEPTANCE.md` | 27 acceptance actions that machines cannot verify and a human must walk through |
| `docs/DEPENDENCIES.md` | License inventory across the three stacks, compatibility with MIT, and the licensing boundary of the `pi` binary |
| `docs/DISTRIBUTION.md` | Signing / notarization / DMG status, and what to do when Gatekeeper blocks a download |
| `CONTRIBUTING.md` | Environment setup, mandatory gates before committing, the four self-questions, PR conventions |
| `SECURITY.md` | Security boundaries of the `pi --mode rpc` bridge, and what does not count as a vulnerability |
| `CHANGELOG.md` | Release history (Keep a Changelog format) |
| `CODE_OF_CONDUCT.md` | Contributor code of conduct |
| `AGENTS.md` | Engineering constraints index: each entry maps to a machine check that fails when violated |

---

## 9. Contributing

Issues and PRs are welcome. Before starting, read [CONTRIBUTING.md](./CONTRIBUTING.md): it covers environment setup, the full `bash scripts/check-all.sh` gate, and the four questions you must answer before committing.

For security issues, use the private channel described in [SECURITY.md](./SECURITY.md) rather than a public issue.

## 10. License

Released under the [MIT License](./LICENSE), Copyright (c) 2026 a2012s.

All direct dependencies use permissive licenses (MIT / BSD-3-Clause / Apache-2.0 / PSF-2.0) with no copyleft, as detailed in [docs/DEPENDENCIES.md](./docs/DEPENDENCIES.md). The `pi` binary is not part of this repository and is not redistributed with this project; its license is determined upstream.
