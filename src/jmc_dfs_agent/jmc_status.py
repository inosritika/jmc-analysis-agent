from __future__ import annotations

import json
from pathlib import Path
import tomllib
from typing import Any

from .config import JmcConfig
from .models import RunStatus


class JmcStatusError(ValueError):
    """Raised when JMC status configuration is invalid."""


def resolve_jmc_status(jmc: JmcConfig) -> tuple[RunStatus | None, str | None]:
    if jmc.status:
        status = parse_jmc_status(jmc.status)
        if status is None:
            raise JmcStatusError(f"Unsupported JMC status value: {jmc.status!r}")
        return status, "jmc.status"

    if jmc.status_file:
        file_path = Path(jmc.status_file).expanduser().resolve()
        value = _read_status_value(file_path, jmc.status_key)
        status = parse_jmc_status(value)
        if status is None:
            raise JmcStatusError(
                f"Could not map JMC status from {file_path} using key '{jmc.status_key}'. Found value: {value!r}"
            )
        return status, f"jmc.status_file:{file_path}"

    return None, None


def parse_jmc_status(value: str | None) -> RunStatus | None:
    if value is None:
        return None
    text = value.strip().lower()
    if not text:
        return None

    normalized = text.replace("-", "_").replace(" ", "_")

    failure_tokens = (
        "failed",
        "failure",
        "error",
        "aborted",
        "cancelled",
        "canceled",
        "terminated",
        "killed",
    )
    success_tokens = (
        "success",
        "succeeded",
        "completed",
        "done",
        "finished",
    )
    unknown_tokens = (
        "unknown",
        "running",
        "queued",
        "pending",
        "in_progress",
        "created",
    )

    if any(token in normalized for token in failure_tokens):
        return RunStatus.FAILED
    if any(token in normalized for token in success_tokens):
        return RunStatus.SUCCESS
    if any(token in normalized for token in unknown_tokens):
        return RunStatus.UNKNOWN

    return None


def _read_status_value(path: Path, status_key: str) -> str:
    if not path.exists():
        raise JmcStatusError(f"JMC status file not found: {path}")
    if path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        return str(_lookup_key(data, status_key, source=f"{path} (json)"))
    if path.suffix.lower() == ".toml":
        with path.open("rb") as handle:
            data = tomllib.load(handle)
        return str(_lookup_key(data, status_key, source=f"{path} (toml)"))

    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        text = line.strip()
        if text:
            return text
    raise JmcStatusError(f"JMC status text file is empty: {path}")


def _lookup_key(data: Any, status_key: str, *, source: str) -> Any:
    current = data
    for part in status_key.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
            continue
        raise JmcStatusError(f"Key '{status_key}' not found in {source}")
    return current

