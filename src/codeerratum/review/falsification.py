"""Falsification round — a different-vendor model tries to REFUTE each finding.

This is the core mechanism that makes multi-model review more than a vote. The
second model is explicitly instructed to break the first model's conclusion,
because models show confirmation bias when asked to "verify" a presented claim.
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from pathlib import Path

from pydantic import BaseModel, Field, model_validator

from ..models import Finding
from ..models.finding import DefectCategory
from ..providers import Completion, Provider, Usage
from .executor import language_directive

PROMPT_PATH = Path(__file__).parent.parent / "prompts" / "falsify.md"

# Falsification is a full extra model call per finding; on the AACR batch it
# consumed 54% of all tokens for +0.7pp precision while costing 8pp recall.
# ``high_risk`` keeps the round for the claims where a wrong conclusion hurts:
# P0/P1, or P2 security/memory-safety. P3 is treated as off even when tagged
# with a scary category — a P3 "null deref" is still a nit, not worth a call.
FALSIFY_SCOPES = ("off", "high_risk", "all")
DEFAULT_FALSIFY_SCOPE = "high_risk"

# Security issues plus memory-safety-flavoured defects: null/bounds/resource/race.
HIGH_RISK_CATEGORIES: frozenset[str] = frozenset(
    {
        DefectCategory.INJECTION.value,
        DefectCategory.AUTHZ_BYPASS.value,
        DefectCategory.SECRET_EXPOSURE.value,
        DefectCategory.SSRF.value,
        DefectCategory.PATH_TRAVERSAL.value,
        DefectCategory.NULL_DEREF.value,
        DefectCategory.BOUNDARY.value,
        DefectCategory.OFF_BY_ONE.value,
        DefectCategory.RESOURCE_LEAK.value,
        DefectCategory.RACE_CONDITION.value,
        DefectCategory.DEADLOCK.value,
        DefectCategory.MISSING_LOCK.value,
    }
)


def normalize_falsify_scope(scope: str | None = None) -> str:
    """Resolve the falsify scope: explicit value → env → default ``high_risk``.

    Raises ValueError for an unknown value: a typo must not silently fall back
    to a more expensive (or a silent-off) behaviour.
    """
    raw = (
        (scope or os.environ.get("CODEERRATUM_FALSIFY_SCOPE", "") or DEFAULT_FALSIFY_SCOPE)
        .strip()
        .lower()
    )
    if raw not in FALSIFY_SCOPES:
        raise ValueError(f"Invalid falsify scope {raw!r}; choose from {', '.join(FALSIFY_SCOPES)}")
    return raw


_FALSIFY_CACHE: dict[Path, tuple[int, str]] = {}


def _falsify_prompt() -> str:
    """The falsify prompt template, cached per path and invalidated on mtime.

    Re-reading per finding cost one file IO for every falsified claim; tests
    that swap the file's contents still see the new text via mtime invalidation.
    """
    stat = PROMPT_PATH.stat()
    entry = _FALSIFY_CACHE.get(PROMPT_PATH)
    if entry is None or entry[0] != stat.st_mtime_ns:
        text = PROMPT_PATH.read_text(encoding="utf-8")
        _FALSIFY_CACHE[PROMPT_PATH] = (stat.st_mtime_ns, text)
        return text
    return entry[1]


class LLMFalsify(BaseModel):
    verdict: str = Field(description="Exactly one of: refuted, confirmed, insufficient_context")
    reason: str = Field(description="Why you reached this verdict; do not restate the claim")
    counterexample: str | None = Field(
        default=None, description="Required when verdict=refuted: concrete input or path"
    )
    broken_assumption: str | None = Field(
        default=None, description="Required when verdict=refuted: the false assumption"
    )

    @model_validator(mode="after")
    def _check(self) -> LLMFalsify:
        if self.verdict not in ("refuted", "confirmed", "insufficient_context"):
            raise ValueError("verdict must be refuted / confirmed / insufficient_context")
        if self.verdict == "refuted" and not (self.counterexample or self.broken_assumption):
            raise ValueError("refuted verdict needs a counterexample or broken_assumption")
        return self


def should_falsify(finding: Finding, scope: str = DEFAULT_FALSIFY_SCOPE) -> bool:
    """Cost gate — falsify only where a wrong conclusion is expensive.

    ``scope="off"`` disables the round entirely; ``"all"`` keeps the old broad
    gate (every unique finding). ``"high_risk"`` (default) falsifies P0/P1, or
    P2 whose category is security/memory-safety; P3 is never falsified in this
    scope regardless of category. A reproduced finding never needs a second
    opinion.
    """
    if finding.verification == "reproduced":
        return False
    if scope == "off":
        return False
    if finding.severity in ("P0", "P1"):
        return True
    if scope == "all":
        return finding.agreement == "unique"
    if finding.severity == "P3":
        return False
    return finding.category.value in HIGH_RISK_CATEGORIES


_RETRY_NOTE = """
# Retry with more context

An earlier pass on this same claim answered `insufficient_context`. The
context above now includes related definitions looked up in the repository
and, where available, the code around the cited site. Re-judge the claim with
this material. Answer `insufficient_context` again only if the missing piece
is still genuinely absent — and name it in `reason`.
"""


def build_falsify_messages(
    finding: Finding,
    context: str,
    known_facts: str,
    output_lang: str = "",
    retry: bool = False,
) -> list[dict[str, str]]:
    anchor = finding.anchors[0]
    prompt = _falsify_prompt().format(
        category=finding.category.value,
        claim=finding.claim,
        detail=finding.detail,
        snippet=anchor.snippet.rstrip("\n"),
        context=context.rstrip("\n") or "(no additional context)",
        known_facts=known_facts.rstrip("\n") or "(none)",
    )
    if retry:
        prompt += _RETRY_NOTE
    # Language, unlike house rules, travels with the falsifier: a verdict the
    # reader cannot read destroys the independence it exists to provide.
    directive = language_directive(output_lang)
    if directive:
        prompt = f"{directive}\n{prompt}"
    return [
        {"role": "system", "content": prompt},
        {"role": "user", "content": "Return your verdict JSON now."},
    ]


def _combine(first: Completion, second: Completion) -> Completion:
    """One ledger row for a retried falsification, with both calls' cost."""
    return Completion(
        text=second.text,
        parsed=second.parsed,
        usage=Usage(
            input_tokens=first.usage.input_tokens + second.usage.input_tokens,
            output_tokens=first.usage.output_tokens + second.usage.output_tokens,
            cached_tokens=first.usage.cached_tokens + second.usage.cached_tokens,
        ),
        raw_request_hash=second.raw_request_hash,
        latency_ms=first.latency_ms + second.latency_ms,
        finish_reason=second.finish_reason,
        cached=first.cached and second.cached,
    )


async def falsify_finding(
    provider: Provider,
    model_id: str,
    finding: Finding,
    context: str,
    known_facts: str,
    output_lang: str = "",
    expand_context: Callable[[], Awaitable[str]] | None = None,
) -> tuple[LLMFalsify, Completion]:
    """Run one falsification call. Caller decides how to apply the verdict.

    A verdict of ``insufficient_context`` means the falsifier lacked the code
    it needed, not that the claim is dead. When ``expand_context`` is given
    the call is retried exactly once with that larger context; the retry's
    verdict is the one recorded, and both calls' tokens are reported.
    """
    from ..i18n import get_lang
    from ..models.finding import Verdict

    completion = await provider.complete(
        model_id=model_id,
        messages=build_falsify_messages(finding, context, known_facts, output_lang),
        schema=LLMFalsify,
        temperature=0.0,
    )
    assert isinstance(completion.parsed, LLMFalsify)
    verdict = completion.parsed
    if verdict.verdict == "insufficient_context" and expand_context is not None:
        try:
            wider = await expand_context() or ""
        except Exception:  # noqa: BLE001 - the retry is best-effort enrichment
            wider = ""
        if wider.strip() and wider.strip() != context.strip():
            retry_completion = await provider.complete(
                model_id=model_id,
                messages=build_falsify_messages(
                    finding, wider, known_facts, output_lang, retry=True
                ),
                schema=LLMFalsify,
                temperature=0.0,
            )
            assert isinstance(retry_completion.parsed, LLMFalsify)
            verdict = retry_completion.parsed
            completion = _combine(completion, retry_completion)
    role = {
        "refuted": "refute",
        "confirmed": "confirm",
        "insufficient_context": "abstain",
    }[verdict.verdict]
    # The labels are UI prose, not model output: they follow the run's language,
    # not the falsifier's.
    label_counter, label_assumption = {
        "zh": ("反例", "错误假设"),
        "en": ("Counterexample", "Broken assumption"),
    }.get(output_lang or get_lang(), ("反例", "错误假设"))
    reason = verdict.reason
    if verdict.counterexample:
        reason += f" | {label_counter}: {verdict.counterexample}"
    if verdict.broken_assumption:
        reason += f" | {label_assumption}: {verdict.broken_assumption}"
    finding.verdicts.append(
        Verdict(
            model_id=model_id,
            role=role,  # type: ignore[arg-type]
            reason=reason,
            counterexample=verdict.counterexample,
            spec_level=finding.spec_level,
        )
    )
    return verdict, completion
