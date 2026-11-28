---
name: codeerratum
description: >-
  Review code changes with CodeErratum and produce an executable erratum work order. Use when the user asks for a code review, wants findings before merging, asks what is wrong with a diff, or wants to review their own generated code. Two modes: zero-config delegation (you are the reviewer, no API key needed) and native mode (CodeErratum calls its configured provider). Prefer delegation when no CodeErratum config exists or the user has no separate endpoint.
license: MIT
compatibility: >-
  Requires the `codeerratum` CLI on PATH (pip install codeerratum, or the bundled desktop app). Delegation mode needs no API key; native mode needs a CodeErratum model config.
metadata:
  author: CodeErratum
  homepage: https://github.com/a2012s/CodeErratum
  version: "0.7.9"
---

# CodeErratum

Turn a git diff into an **erratum work order** another agent can execute: exact
location, expected behaviour, a concrete fix and an acceptance command. Never
write free-form "consider refactoring" advice.

## Choose a mode

| Situation | Mode |
|---|---|
| No CodeErratum config / no separate API key | **Delegation** (you review with your own model) |
| `.codeerratum/config.json` exists with a provider | Native (`codeerratum review`) |

If the user just says "review this" and there is no config, use delegation. Do not
ask the user to set up an endpoint — that is the wall this mode exists to remove.

## Delegation workflow (zero config)

### Step 1 — Prepare prompts

```bash
codeerratum delegate-prepare --repo <abs-path> --diff <revspec> --json
```

It prints one JSON object with `run_id` and `units[]`. Each unit carries:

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

Write all answers to one JSON file keyed by unit id:

```json
{ "<unit_id>": { "summary": "...", "findings": [...] }, "<unit_id2>": { ... } }
```

Then:

```bash
codeerratum delegate-commit --repo <abs-path> --run-id <run_id> \
  --reviews /tmp/reviews.json --out erratumReview.md
```

This validates every anchor against the diff revision, drops malformed or
duplicate items with reasons, renders blocking vs advisory sections, and writes
the run ledger so verdicts can feed back later. Exit code 2 with
`--fail-on-blocking` means a blocking item exists — never "the review crashed".

### MCP equivalent

If CodeErratum is registered as a stdio MCP server, call `delegate_prepare` then
`delegate_commit` with the same payloads. The schemas are exposed in `tools/list`.

## Native mode

```bash
codeerratum review --repo <abs-path> --diff HEAD~1 --out erratumReview.md
```

Prefer `dual` for risky changes; it runs two vendors and a falsifier that tries
to tear down each finding. Static diagnostics on changed lines are synthesised
into blocking work items even when no model mentioned them.

## Reading the work order

- **必须处理（阻断段）**: hard evidence + an acceptance command. Must be fixed.
- **建议处理（建议段）**: judgement calls. The downstream agent may skip them.
- Findings carry an `F-001` style id; a PR verdict like `F-001 accept` feeds the
  model-routing feedback loop.

Do not silently rewrite the work order. If you disagree with a finding, record a
reject verdict with a reason — that is data, not noise.
