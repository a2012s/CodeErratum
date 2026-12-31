"""Falsification round — a different-vendor model tries to REFUTE each finding.

This is the core mechanism that makes multi-model review more than a vote. The
second model is explicitly instructed to break the first model's conclusion,
because models show confirmation bias when asked to "verify" a presented claim.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

from pydantic import BaseModel, Field, model_validator

from ..models import Finding
from ..providers import Completion, Provider, Usage
from .executor import language_directive

PROMPT_PATH = Path(__file__).parent.parent / "prompts" / "falsify.md"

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


def should_falsify(finding: Finding) -> bool:
    """Cost gate from design §4.4 — falsify only high-value / high-risk findings."""
    if finding.verification == "reproduced":
        return False
    if finding.severity in ("P0", "P1"):
        return True
    if finding.agreement == "unique":
        return True
    # unanimous/majority low-severity: consensus + low risk, not worth the call
    return False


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
