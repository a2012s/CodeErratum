---
name: codeerratum
description: >-
  Review code changes with CodeErratum and produce an executable erratum work order. Use when the user asks for a code review, wants findings before merging, asks what is wrong with a diff, or wants to review their own generated code. Two modes: zero-config delegation (you are the reviewer, no API key needed) and native mode (CodeErratum calls its configured provider). Prefer delegation when no CodeErratum config exists or the user has no separate endpoint.
license: MIT
compatibility: >-
  Preferred: the `codeerratum` MCP server registered in this client (stdio, 13 tools). Fallback: the `codeerratum` CLI on PATH (`uv tool install git+https://github.com/a2012s/CodeErratum@v0.8.0`, or the bundled desktop app). Delegation mode needs no API key; native mode needs a CodeErratum model config.
metadata:
  author: CodeErratum
  homepage: https://github.com/a2012s/CodeErratum
  version: "0.8.3"
---

# CodeErratum

Turn a git diff into an **erratum work order** another agent can execute: exact
location, expected behaviour, a concrete fix and an acceptance command. Never
write free-form "consider refactoring" advice.

## Choose a mode

| Situation | Mode |
|---|---|
| No CodeErratum config / no separate API key | **Delegation** (you review with your own model) |
| `.codeerratum/config.json` exists with a provider | Native (CodeErratum's own models) |

If the user just says "review this" and there is no config, use delegation. Do not
ask the user to set up an endpoint — that is the wall this mode exists to remove.

Use the MCP tools when the server is registered; fall back to the CLI only when
it is not. Both paths produce the same work order and feedback ledger.

## Delegation workflow (zero config)

### Step 1 — Prepare prompts

**MCP (preferred):** call tool `delegate_prepare` with:

```json
{
  "repo": "<absolute path of the repo being reviewed>",
  "diff": "HEAD~1",
  "whitespace": "keep",
  "max_units": 3
}
```

**CLI fallback:**

```bash
codeerratum delegate-prepare --repo <abs-path> --diff <revspec> --json
```

**Always pass `repo` explicitly** with the target project's absolute path. If you
omit it on the MCP path, the server falls back to the directory it was launched
from, which may be a different repository — you would review the wrong code.

**Keep `max_units` at 3 or lower.** Each unit carries a full prompt plus a JSON
schema (~10K chars). A single commit can produce 74K chars uncapped, which some
clients (notably Trae, ~45K dynamic cap) silently truncate — leaving you with a
broken JSON and a run you cannot commit. With `max_units: 3` the response is
~32K chars. Review in batches: narrow with `paths` (a git pathspec) or move the
`diff` revspec forward between batches, and run Step 1 → 2 → 3 once per batch.

The result carries `run_id`, `commit` and `units[]`. Each unit has:

- `messages`: a ready-to-send `[system, user]` prompt (cite only lines from its excerpt)
- `schema`: the closed JSON Schema your answer must satisfy (`LLMReview`)
- `anchor_hint`: the first changed line — use it as `anchor.start_line`
- `file`, `symbol`, `unit_id`

No model call happens here; no key is needed.

### Step 2 — Review each unit with YOUR model

For every unit, answer with **only** a JSON object matching its `schema`:

```json
{
  "summary": "one sentence",
  "findings": [
    {
      "lens": "correctness",
      "category": "boundary",
      "severity": "P1",
      "claim": "one-sentence conclusion, <= 60 chars",
      "detail": "trigger + impact + why it is wrong",
      "anchor": {
        "file": "<unit.file verbatim>",
        "start_line": <verbatim line number from the excerpt>,
        "end_line": <same or later line>,
        "snippet": "<EXACT characters from the excerpt, copied literally>"
      },
      "suggestion": {
        "diff": null,
        "explanation": "what to change and why",
        "acceptance": "exact command + expected result"
      }
    }
  ]
}
```

Hard rules — breaking any of these drops the finding with a recorded reason:

- `snippet` must match the file's bytes at that line. Never paraphrase.
- `file` must be copied verbatim from the unit. Caller snippets are context, not citable.
- An empty `findings` list is a valid answer. Do not invent issues to look thorough.
- Only report a real defect. Formatting preferences are not findings.

### Step 3 — Commit

**MCP:** call tool `delegate_commit` with every answer keyed by unit id:

```json
{
  "repo": "<same absolute path as Step 1>",
  "run_id": "<run_id from Step 1>",
  "reviews": {
    "<unit_id>": { "summary": "...", "findings": [...] },
    "<unit_id2>": { "summary": "...", "findings": [] }
  }
}
```

The MCP tool has no `out` parameter — it returns the work order as text and
writes the run ledger under `.codeerratum/runs/<run_id>/`; save the text yourself
if the user wants a file.

**CLI fallback:** write the same map to a JSON file, then:

```bash
codeerratum delegate-commit --repo <abs-path> --run-id <run_id> \
  --reviews /tmp/reviews.json --out erratumReview.md
```

Either path validates every anchor against the diff revision, drops malformed or
duplicate items with reasons, renders blocking vs advisory sections, and writes
the run ledger so verdicts can feed back later. Exit code 2 with
`--fail-on-blocking` means a blocking item exists — never "the review crashed".

## Native mode

MCP: call tool `review_diff` with `repo` and `diff`. CLI fallback:

```bash
codeerratum review --repo <abs-path> --diff HEAD~1 --out erratumReview.md
```

Default to `quick` (one model). Use `dual` only for high-risk directories or
before a release: it runs two models and a falsifier limited by default to P0/P1,
or P2 security/memory-safety findings — P3 is never falsified in that scope
(`--falsify-scope off|high_risk|all`).
Static diagnostics on changed lines are synthesised into blocking work items
even when no model mentioned them. Docs, tests and formatting-only hunks are
skipped by default. `--context-depth off|callees|signatures|full` (default `off`) optionally
adds bounded callee definitions (and, with `full`, test-file snippets) to the
prompt as non-citable context.

## Reading the work order

- **必须处理（阻断段）**: hard evidence + an acceptance command. Must be fixed.
- **建议处理（建议段）**: judgement calls. The downstream agent may skip them.
- Findings carry an `F-001` style id; a PR verdict like `F-001 accept` feeds the
  model-routing feedback loop (MCP tools `accept_finding` / `reject_finding`).

Do not silently rewrite the work order. If you disagree with a finding, record a
reject verdict with a reason — that is data, not noise.

## Closing the loop

When the user confirms a finding is real, feed it back instead of stopping at the
verdict:

- `accept_finding` / `reject_finding` (or `reconcile_report`) — record the verdict.
- `regress_accepted` — preview accepted findings as regression cards; pass
  `write: true`, `tests_dir` and/or `append_rules: true` to write append-only,
  idempotent cards under `.codeerratum/regressions.md`, `pytest.skip` skeletons
  and candidate house rules. Skeletons never overwrite existing files.
- `record_escape` — record a defect that escaped review to prod/test/user,
  optionally linked to a finding id.
- `close_escape` — attach the new rule and/or regression case that closes it.
- `get_stats` — acceptance rate and escape defect rate with Wilson 95% CI;
  below 30 samples the rates are placeholders, say so.

Always pass `repo` explicitly to these tools too.
