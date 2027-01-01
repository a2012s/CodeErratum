"""Persisted configuration: per-project file, plus a user-level default.

Resolution order is project ``.codeerratum/config.json`` → ``~/.codeerratum/
config.json`` → environment. The middle layer exists because the model roster
(endpoints, keys, seats) is a property of *you*, not of one repository: adding a
second project used to show an empty settings drawer and force the same keys to
be typed again. A project file still wins, so a repo can pin a different roster.

Environment variables stay the CLI bootstrap. The files hold API keys, hence the
0600 mode and the masked read path — ``public()`` is the only shape allowed to
reach HTTP.
"""

from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import replace
from pathlib import Path

from .config import Config
from .i18n import t
from .models import ModelRegistry, ModelSpec
from .repo_ignore import ensure_state_dir_ignored

CONFIG_REL = Path(".codeerratum") / "config.json"
USER_HOME_ENV = "CODEERRATUM_HOME"  # override for tests and portable installs
USER_CONFIG_LABEL = "~/.codeerratum/config.json"
KEEP_SECRET = "__KEEP__"  # client sends this to retain an existing api_key
MODES = ("quick", "dual", "committee")
MAX_MODELS = 20
_URL_RE = re.compile(r"^https?://", re.I)

# save() is a read-modify-write (masked keys and measured stats are carried
# over from the old file). Two tabs saving at once used to interleave and the
# later writer silently dropped the other's edits; one process-wide serialises
# them. Cross-process config editing remains last-writer-wins by design.
_SAVE_LOCK = threading.Lock()

# Parsed-file cache keyed by (path, mtime_ns, size). /api/config and the
# pipeline's effective() both hit this on every status tick; re-parsing and
# re-validating a pydantic model per request is pure waste when the bytes on
# disk have not changed.
_READ_CACHE: dict[Path, tuple[int, int, Config]] = {}
_READ_CACHE_SIZE = 32


def config_path(repo_root: Path) -> Path:
    return repo_root.resolve() / CONFIG_REL


def user_home() -> Path:
    """Where the per-user state lives; ``CODEERRATUM_HOME`` overrides it."""
    raw = os.environ.get(USER_HOME_ENV, "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".codeerratum"


def user_config_path() -> Path:
    return user_home() / "config.json"


def load(repo_root: Path) -> Config | None:
    """Read the project config file; None when absent."""
    return _read(config_path(repo_root), str(CONFIG_REL))


def load_user() -> Config | None:
    """Read the user-level default roster; None when absent."""
    return _read(user_config_path(), USER_CONFIG_LABEL)


def _read(path: Path, label: str) -> Config | None:
    """Parse one config file; return None when absent.

    A malformed file is an error, never a silent fallback to the next layer:
    falling back would make a broken edit look like the old config still worked.
    """
    if not path.exists():
        return None
    stat = path.stat()
    cached = _READ_CACHE.get(path)
    if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        # A copy, not the cached object: callers like apply_measured_profiles
        # mutate spec scores in place, and that must not poison the next read.
        # Config is a frozen dataclass holding a mutable pydantic registry: a new
        # instance plus a deep copy of that registry is the whole story.
        cached_cfg = cached[2]
        return replace(cached_cfg, registry=cached_cfg.registry.model_copy(deep=True))
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{label} must be a JSON object")
    mode = str(data.get("mode") or "quick").strip().lower()
    if mode not in MODES:
        raise ValueError(f"{label}: invalid mode {mode!r}; choose quick/dual/committee")
    falsify_scope = str(data.get("falsify_scope") or "high_risk").strip().lower()
    if falsify_scope not in ("off", "high_risk", "all"):
        raise ValueError(
            f"{label}: invalid falsify_scope {falsify_scope!r}; choose off/high_risk/all"
        )
    context_depth = str(data.get("context_depth") or "off").strip().lower()
    if context_depth not in ("off", "callees", "signatures", "full"):
        raise ValueError(
            f"{label}: invalid context_depth {context_depth!r}; choose off/callees/signatures/full"
        )
    models = data.get("models")
    if not isinstance(models, list) or not models:
        raise ValueError(f"{label}: models must be a non-empty array")
    registry = ModelRegistry.model_validate({"models": models})
    primary = registry.models[0]
    config = Config(
        base_url=primary.base_url,
        api_key=primary.api_key,
        model=primary.model_id,
        registry=registry,
        mode=mode,  # type: ignore[arg-type]
        falsify_scope=falsify_scope,
        context_depth=context_depth,
    )
    if len(_READ_CACHE) >= _READ_CACHE_SIZE:
        _READ_CACHE.clear()
    _READ_CACHE[path] = (stat.st_mtime_ns, stat.st_size, config)
    return config


def effective(repo_root: Path) -> tuple[Config | None, str]:
    """Return (config, source): ``file`` → ``user`` → ``env`` → ``none``.

    Used by both the UI read paths and the pipeline, so a repository that never
    saved a roster still runs with the user-level default instead of telling the
    operator to configure everything again.
    """
    try:
        file_config = load(repo_root)
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read {CONFIG_REL}: {exc}") from exc
    if file_config is not None:
        return file_config, "file"
    try:
        user_config = load_user()
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read {USER_CONFIG_LABEL}: {exc}") from exc
    if user_config is not None:
        return user_config, "user"
    try:
        return Config.from_env(), "env"
    except ValueError:
        return None, "none"


def mask_secret(value: str) -> str:
    """Never send a full key to the browser, not even over loopback."""
    if not value:
        return ""
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:3]}***{value[-4:]}"


def public(repo_root: Path) -> dict:
    """Masked description of the active configuration, safe for HTTP."""
    info: dict = {
        "path": str(CONFIG_REL),
        "default_path": USER_CONFIG_LABEL,
        "source": "none",
        "configured": False,
        "mode": "quick",
        "falsify_scope": "high_risk",
        "context_depth": "off",
        "models": [],
        "config_error": "",
    }
    try:
        config, source = effective(repo_root)
    except ValueError as exc:
        info["config_error"] = str(exc)
        return info
    if config is None:
        info["config_error"] = t("config.no_models", path=CONFIG_REL)
        return info
    info.update(
        configured=True,
        source=source,
        # When the roster comes from the default file, name the file the user
        # would actually have to edit, not this project's (nonexistent) one.
        path=USER_CONFIG_LABEL if source == "user" else str(CONFIG_REL),
        mode=config.mode,
        falsify_scope=config.falsify_scope,
        context_depth=config.context_depth,
        models=[
            {
                "model_id": m.model_id,
                "base_url": m.base_url,
                "family": m.family,
                "resolved_family": m.resolved_family(),
                "affinity": m.affinity,
                "max_tokens": m.max_tokens,
                "api_key_set": bool(m.api_key),
                "api_key_hint": mask_secret(m.api_key),
            }
            for m in config.registry.models
        ],
    )
    return info


def save(repo_root: Path, payload: dict) -> dict:
    """Serialised wrapper: save is a read-modify-write, never two at once."""
    with _SAVE_LOCK:
        return _save_unlocked(repo_root, payload)


def _save_unlocked(repo_root: Path, payload: dict) -> dict:
    """Validate and persist a config posted by the UI; return ``public()``.

    The project file is always written. ``save_as_default`` (default true) also
    refreshes ``~/.codeerratum/config.json``, which is what a newly added project
    reads before it has a file of its own — without it every new project would
    open with an empty drawer and the same keys to retype.
    """
    mode = str(payload.get("mode") or "").strip().lower()
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    models = payload.get("models")
    if not isinstance(models, list) or not 1 <= len(models) <= MAX_MODELS:
        raise ValueError(f"models must be an array of 1..{MAX_MODELS} entries")
    mirror = _as_bool(payload.get("save_as_default", True))

    # Old rows supply the masked-key sentinel and the measured stats; the
    # default layer counts too, or a project that was reading the default would
    # lose every stored key the moment it saved its first project file.
    previous: dict[str, ModelSpec] = {}
    try:
        user_old = load_user()
    except (OSError, ValueError):
        user_old = None
    if user_old:
        previous.update({m.model_id: m for m in user_old.registry.models})
    try:
        old = load(repo_root)
    except (OSError, ValueError):
        old = None
    if old:
        previous.update({m.model_id: m for m in old.registry.models})
    previous_scope = (
        old.falsify_scope if old else (user_old.falsify_scope if user_old else "high_risk")
    )
    scope = str(payload.get("falsify_scope") or previous_scope).strip().lower()
    if scope not in ("off", "high_risk", "all"):
        raise ValueError("falsify_scope must be one of off, high_risk, all")
    previous_depth = old.context_depth if old else (user_old.context_depth if user_old else "off")
    depth = str(payload.get("context_depth") or previous_depth).strip().lower()
    if depth not in ("off", "callees", "signatures", "full"):
        raise ValueError("context_depth must be one of off, callees, signatures, full")

    specs: list[ModelSpec] = []
    for raw in models:
        if not isinstance(raw, dict):
            raise ValueError("each model must be an object")
        model_id = str(raw.get("model_id") or "").strip()
        base_url = str(raw.get("base_url") or "").strip().rstrip("/")
        family = str(raw.get("family") or "").strip()
        api_key = str(raw.get("api_key") or "").strip()
        if not model_id or not base_url:
            raise ValueError("model_id and base_url are required")
        if len(model_id) > 200 or len(base_url) > 500:
            raise ValueError("model_id or base_url is too long")
        if not _URL_RE.match(base_url):
            raise ValueError(f"base_url must start with http:// or https:// ({model_id})")
        if api_key == KEEP_SECRET:
            api_key = previous.get(model_id).api_key if model_id in previous else ""
        if len(api_key) > 2000:
            raise ValueError(f"api_key is too long ({model_id})")
        affinity = raw.get("affinity")
        if affinity is not None and not isinstance(affinity, dict):
            raise ValueError(f"affinity must be an object ({model_id})")
        raw_max = raw.get("max_tokens")
        if raw_max in (None, ""):
            max_tokens = previous.get(model_id).max_tokens if model_id in previous else None
        else:
            try:
                max_tokens = int(raw_max)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"max_tokens must be an integer ({model_id})") from exc
            if max_tokens < 64:
                raise ValueError(f"max_tokens must be >= 64 ({model_id})")
        measured = previous.get(model_id)
        specs.append(
            ModelSpec(
                model_id=model_id,
                base_url=base_url,
                api_key=api_key,
                family=family,
                affinity={str(k): float(v) for k, v in (affinity or {}).items()},
                max_tokens=max_tokens,
                measured_n=measured.measured_n if measured else 0,
                measured_precision=measured.measured_precision if measured else None,
                measured_unique_rate=measured.measured_unique_rate if measured else None,
            )
        )

    # Let the registry reject duplicate ids before touching disk.
    registry = ModelRegistry(models=specs)
    payload_out = {
        "mode": mode,
        "falsify_scope": scope,
        "context_depth": depth,
        "models": [m.model_dump(mode="json") for m in registry.models],
    }
    path = config_path(repo_root)
    # Before the file with the keys lands on disk: from here on, `git add -A`
    # in this repository must not see it.
    ensure_state_dir_ignored(repo_root)
    _write_config(path, payload_out)
    if mirror:
        _write_config(user_config_path(), payload_out, private_dir=True)
    info = public(repo_root)
    info["default_saved"] = mirror
    return info


def _as_bool(value) -> bool:
    """Accept a real bool from JSON and the usual string spellings from forms."""
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ("0", "false", "no", "off", "")


def _write_config(path: Path, payload: dict, private_dir: bool = False) -> None:
    """Atomic 0600 write; the file carries API keys in clear text."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if private_dir:
        os.chmod(path.parent, 0o700)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, path)
    os.chmod(path, 0o600)
    # An identical mtime would keep serving the pre-save parse otherwise.
    _READ_CACHE.pop(path, None)
