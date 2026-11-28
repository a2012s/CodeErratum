"""AACR-Bench alignment — external ground truth for the nightly curve.

The seeded fixture in ``demo/seeded-bugs`` is only two bugs, so a recall number
from it says almost nothing about review quality. AACR-Bench (Alibaba) ships
150 PRs / 944 expert-verified positive review comments across 10 languages.
Its GitHub mirror is used because huggingface.co is unreachable from some
networks; the dataset is never vendored into this repository.

Honesty note: the positive manifest has no complete negative ground truth, so
``precision`` computed against it is an **upper bound** — findings that are real
defects but absent from the manifest are counted as false positives. That caveat
is written into the manifest itself so no one reads the number as absolute.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import urllib.request
from collections.abc import Iterable
from pathlib import Path

DATASET_REPO = "alibaba/aacr-bench"
# raw.githubusercontent.com is blocked on some networks while api.github.com
# is reachable; the contents endpoint returns base64 JSON and worked in testing.
DATASET_URL = (
    "https://api.github.com/repos/alibaba/aacr-bench/contents/dataset/{version}/{name}.json"
)
DEFAULT_CATEGORIES = ("Code Defect", "Security Vulnerability", "Performance")


class AacrError(Exception):
    """The external dataset is malformed or unreachable."""


def fetch(version: str = "v2", cache_dir: Path | None = None) -> Path:
    """Return a cached local copy of the dataset, downloading once if needed.

    Cache lives outside the repository by default so a 742 KB third-party file
    never enters git. Set ``CODEERRATUM_AACR_DIR`` to pin the location.
    """
    if version not in {"v1", "v2"}:
        raise AacrError(f"unknown AACR-Bench version: {version}")
    name = "positive_samples"
    directory = cache_dir or Path(
        os.environ.get("CODEERRATUM_AACR_DIR") or Path.home() / ".cache" / "codeerratum" / "aacr"
    )
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{version}-{name}.json"
    if target.exists() and target.stat().st_size > 0:
        return target
    url = DATASET_URL.format(version=version, name=name)
    try:
        request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(request, timeout=60) as response:
            envelope = json.loads(response.read().decode("utf-8"))
        payload = base64.b64decode(envelope["content"])
        json.loads(payload.decode("utf-8"))  # fail before caching a truncated body
    except Exception as exc:  # noqa: BLE001 - network errors vary by platform
        raise AacrError(f"cannot download {url}: {exc}") from exc
    target.write_bytes(payload)
    return target


def _normalise_categories(categories: Iterable[str] | None) -> frozenset[str]:
    chosen = DEFAULT_CATEGORIES if categories is None else categories
    return frozenset(str(c).strip().lower() for c in chosen)


def convert(
    source: Path | str,
    output: Path | str,
    version: str = "v2",
    categories: Iterable[str] | None = None,
) -> Path:
    """Turn AACR-Bench PR comments into a CodeErratum bug manifest.

    Only comments anchored to a concrete file and line with ``side == right``
    become bugs: left-side comments point at the deleted revision, which our
    finding anchors never cite. Category filtering is opt-out via ``categories``.
    """
    src = Path(source)
    try:
        raw = json.loads(src.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AacrError(f"cannot read {src}: {exc}") from exc
    if not isinstance(raw, list):
        raise AacrError(f"{src}: expected a JSON list of pull requests")

    wanted = _normalise_categories(categories)
    bugs: list[dict] = []
    seen: set[tuple[str, int, int, str]] = set()
    pr_count = 0
    for pr in raw:
        if not isinstance(pr, dict):
            continue
        pr_count += 1
        for comment in pr.get("comments") or []:
            if not isinstance(comment, dict):
                continue
            if str(comment.get("side") or "right") != "right":
                continue
            category = str(comment.get("category") or "")
            if category.strip().lower() not in wanted:
                continue
            path = str(comment.get("path") or "").strip()
            start = int(comment.get("from_line") or 0)
            end = int(comment.get("to_line") or start)
            if not path or start < 1 or end < start:
                continue
            note = str(comment.get("note") or "").strip()
            key = (path, start, end, note)
            if key in seen:
                continue
            seen.add(key)
            bugs.append(
                {
                    "file": path,
                    "start_line": start,
                    "end_line": end,
                    "category": category,
                    "note": note,
                    "pr": str(pr.get("githubPrUrl") or ""),
                    "source_commit": str(pr.get("source_commit") or ""),
                    "target_commit": str(pr.get("target_commit") or ""),
                    "language": str(pr.get("project_main_language") or ""),
                    "source_model": str(comment.get("source_model") or ""),
                }
            )

    if not bugs:
        raise AacrError(f"{src}: no usable comments after filtering")
    digest = hashlib.sha256(src.read_bytes()).hexdigest()[:16]
    manifest = {
        "_about": (
            "Converted from AACR-Bench positive samples. Precision against this manifest "
            "is an upper bound: real defects absent from the positive set count as misses. "
            "Recall is meaningful; precision must be read with that caveat."
        ),
        "_source": {
            "dataset": "alibaba/aacr-bench",
            "version": version,
            "sha256_16": digest,
            "pull_requests": pr_count,
            "categories": sorted(wanted),
            "precision_upper_bound": True,
        },
        "bugs": bugs,
    }
    out = Path(output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return out
