from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import tempfile
from typing import Any, Callable
from urllib import error, request

from .models import RunStatus


class LlmInsightError(RuntimeError):
    """Raised when Codex insight generation fails."""


@dataclass(frozen=True, slots=True)
class LlmChunkInsight:
    status: RunStatus | None
    confidence: float | None
    root_cause: str | None
    insights: list[str]
    evidence_lines: list[str]
    fix_suggestions: list[str]


@dataclass(frozen=True, slots=True)
class LlmInsightResult:
    summary: str
    status: RunStatus | None
    confidence: float | None
    root_cause: str | None
    insights: list[str]
    evidence_lines: list[str]
    fix_suggestions: list[str]
    chunk_count: int


def generate_codex_insights(
    text: str,
    *,
    model: str,
    max_chunk_chars: int,
    max_chunks: int,
    timeout_seconds: int,
    api_key_env: str,
    api_key_file: str | None,
    api_base: str,
    log: Callable[[str], None] | None = None,
) -> LlmInsightResult:
    source_text = text.strip()
    if not source_text:
        raise LlmInsightError("Cannot generate Codex insights for empty log text.")

    api_key = resolve_api_key(api_key_env=api_key_env, api_key_file=api_key_file)

    chunks = split_text_into_chunks(source_text, max_chunk_chars=max_chunk_chars, max_chunks=max_chunks)
    if not chunks:
        raise LlmInsightError("No log chunks were generated for Codex insight analysis.")
    _log(log, f"Codex API insights: prepared {len(chunks)} chunk(s).")

    chunk_results: list[LlmChunkInsight] = []
    for index, chunk in enumerate(chunks, start=1):
        _log(log, f"Codex API insights: analyzing chunk {index}/{len(chunks)} ({len(chunk)} chars).")
        content = _call_responses_api(
            model=model,
            api_key=api_key,
            api_base=api_base,
            timeout_seconds=timeout_seconds,
            prompt=_build_prompt_for_chunk(chunk, chunk_index=index, total_chunks=len(chunks)),
        )
        _log(log, f"Codex API insights: received response for chunk {index}/{len(chunks)}.")
        payload = _extract_json_payload(content)
        chunk_results.append(_chunk_insight_from_payload(payload))

    result = aggregate_chunk_insights(chunk_results)
    _log(log, f"Codex API insights: aggregation complete over {result.chunk_count} chunk(s).")
    return result


def generate_codex_cli_insights(
    text: str,
    *,
    model: str,
    max_chunk_chars: int,
    max_chunks: int,
    timeout_seconds: int,
    codex_cli_binary: str,
    log: Callable[[str], None] | None = None,
) -> LlmInsightResult:
    source_text = text.strip()
    if not source_text:
        raise LlmInsightError("Cannot generate Codex CLI insights for empty log text.")

    chunks = split_text_into_chunks(source_text, max_chunk_chars=max_chunk_chars, max_chunks=max_chunks)
    if not chunks:
        raise LlmInsightError("No log chunks were generated for Codex CLI insight analysis.")
    _log(log, f"Codex CLI insights: prepared {len(chunks)} chunk(s).")

    chunk_results: list[LlmChunkInsight] = []
    for index, chunk in enumerate(chunks, start=1):
        _log(log, f"Codex CLI insights: analyzing chunk {index}/{len(chunks)} ({len(chunk)} chars).")
        payload = _call_codex_cli_for_chunk(
            chunk=chunk,
            chunk_index=index,
            total_chunks=len(chunks),
            model=model,
            timeout_seconds=timeout_seconds,
            codex_cli_binary=codex_cli_binary,
            log=log,
        )
        chunk_results.append(_chunk_insight_from_payload(payload))

    result = aggregate_chunk_insights(chunk_results)
    _log(log, f"Codex CLI insights: aggregation complete over {result.chunk_count} chunk(s).")
    return result


def split_text_into_chunks(text: str, *, max_chunk_chars: int, max_chunks: int) -> list[str]:
    if max_chunk_chars <= 0:
        raise ValueError("max_chunk_chars must be > 0")
    if max_chunks <= 0:
        raise ValueError("max_chunks must be > 0")

    chunks: list[str] = []
    start = 0
    text_length = len(text)
    while start < text_length and len(chunks) < max_chunks:
        end = min(text_length, start + max_chunk_chars)
        chunks.append(text[start:end])
        start = end
    return chunks


def aggregate_chunk_insights(results: list[LlmChunkInsight]) -> LlmInsightResult:
    if not results:
        raise ValueError("results cannot be empty")

    statuses = [item.status for item in results if item.status is not None]
    winning_status = _majority_status(statuses)

    confidences = [item.confidence for item in results if item.confidence is not None]
    avg_confidence = (sum(confidences) / len(confidences)) if confidences else None
    status_disagreement = len(set(statuses)) > 1 if statuses else False
    if avg_confidence is not None and status_disagreement:
        avg_confidence = max(0.05, min(0.99, avg_confidence - 0.12))

    root_cause = _most_common_non_empty([item.root_cause for item in results])
    insights = _dedupe_limit([point for item in results for point in item.insights], limit=8)
    evidence = _dedupe_limit([line for item in results for line in item.evidence_lines], limit=12)
    fixes = _dedupe_limit([fix for item in results for fix in item.fix_suggestions], limit=8)

    status_text = winning_status.upper() if winning_status else "UNKNOWN"
    confidence_text = f"{avg_confidence:.2f}" if avg_confidence is not None else "n/a"
    summary = f"Codex analyzed {len(results)} chunk(s); inferred status={status_text}, confidence={confidence_text}."
    if root_cause:
        summary = summary + f" Root cause hypothesis: {root_cause}"

    return LlmInsightResult(
        summary=summary,
        status=winning_status,
        confidence=avg_confidence,
        root_cause=root_cause,
        insights=insights,
        evidence_lines=evidence,
        fix_suggestions=fixes,
        chunk_count=len(results),
    )


def _build_prompt_for_chunk(chunk: str, *, chunk_index: int, total_chunks: int) -> str:
    clean_chunk = _sanitize_text_for_prompt(chunk)
    return (
        "You are a production log analysis assistant. "
        "Analyze this JMC/OCI log chunk and return only valid JSON with keys: "
        "status, confidence, root_cause, insights, evidence_lines, fix_suggestions. "
        "Rules: status must be one of success|failed|unknown. confidence must be 0..1. "
        "insights/evidence_lines/fix_suggestions must be arrays of short strings.\n"
        f"Chunk {chunk_index} of {total_chunks}:\n"
        f"{clean_chunk}"
    )


def _call_responses_api(
    *,
    model: str,
    api_key: str,
    api_base: str,
    timeout_seconds: int,
    prompt: str,
) -> str:
    url = f"{api_base.rstrip('/')}/responses"
    payload = {
        "model": model,
        "input": [
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": prompt},
                ],
            }
        ],
    }

    data = json.dumps(payload).encode("utf-8")
    req = request.Request(
        url=url,
        data=data,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    try:
        with request.urlopen(req, timeout=timeout_seconds) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise LlmInsightError(f"Codex API HTTP error: {exc.code} {detail}") from exc
    except OSError as exc:
        raise LlmInsightError(f"Codex API request failed: {exc}") from exc

    try:
        payload_json = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LlmInsightError("Codex API returned non-JSON response.") from exc
    text = _extract_response_text(payload_json)
    if not text:
        raise LlmInsightError("Codex API response did not include output text.")
    return text


def _extract_response_text(payload: dict[str, Any]) -> str:
    output_text = payload.get("output_text")
    if isinstance(output_text, str) and output_text.strip():
        return output_text.strip()

    outputs = payload.get("output")
    if not isinstance(outputs, list):
        return ""
    fragments: list[str] = []
    for item in outputs:
        if not isinstance(item, dict):
            continue
        content = item.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            text = block.get("text")
            if isinstance(text, str) and text.strip():
                fragments.append(text.strip())
    return "\n".join(fragments).strip()


def _call_codex_cli_for_chunk(
    *,
    chunk: str,
    chunk_index: int,
    total_chunks: int,
    model: str,
    timeout_seconds: int,
    codex_cli_binary: str,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    prompt = _build_prompt_for_chunk(chunk, chunk_index=chunk_index, total_chunks=total_chunks)
    with tempfile.TemporaryDirectory(prefix="jmc_dfs_codex_") as temp_dir:
        temp_path = Path(temp_dir)
        schema_path = temp_path / "insight-schema.json"
        output_path = temp_path / "insight-output.json"
        schema_path.write_text(_INSIGHT_JSON_SCHEMA, encoding="utf-8")

        command = [
            codex_cli_binary,
            "exec",
            "-",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "--color",
            "never",
            "--output-schema",
            str(schema_path),
            "--output-last-message",
            str(output_path),
        ]
        if model.strip():
            command.extend(["--model", model.strip()])
        _log(
            log,
            f"Codex CLI insights: invoking '{codex_cli_binary} exec' for chunk "
            f"{chunk_index}/{total_chunks} with timeout={timeout_seconds}s.",
        )

        try:
            completed = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                input=prompt,
                timeout=timeout_seconds,
            )
        except FileNotFoundError as exc:
            raise LlmInsightError(
                f"Codex CLI binary not found: {codex_cli_binary}. Install/login Codex CLI first."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise LlmInsightError(
                f"Codex CLI timed out after {timeout_seconds}s for chunk {chunk_index}/{total_chunks}."
            ) from exc
        except OSError as exc:
            raise LlmInsightError(f"Codex CLI execution failed: {exc}") from exc

        if completed.returncode != 0:
            stderr_tail = (completed.stderr or "").strip()[-1000:]
            raise LlmInsightError(
                f"Codex CLI returned non-zero exit code {completed.returncode}. Details: {stderr_tail}"
            )
        _log(log, f"Codex CLI insights: command succeeded for chunk {chunk_index}/{total_chunks}.")

        if output_path.exists():
            content = output_path.read_text(encoding="utf-8", errors="replace")
        else:
            content = (completed.stdout or "").strip()
        payload = _extract_json_payload(content)
        _log(log, f"Codex CLI insights: parsed JSON output for chunk {chunk_index}/{total_chunks}.")
        return payload


def _sanitize_text_for_prompt(text: str) -> str:
    if "\x00" not in text:
        return text
    return text.replace("\x00", "\\x00")


def _log(log: Callable[[str], None] | None, message: str) -> None:
    if log is not None:
        log(message)


def resolve_api_key(*, api_key_env: str, api_key_file: str | None) -> str:
    env_value = os.getenv(api_key_env, "").strip()
    if env_value:
        return env_value

    if api_key_file:
        key_path = Path(api_key_file).expanduser().resolve()
        if not key_path.exists():
            raise LlmInsightError(f"Codex API key file not found: {key_path}")
        for line in key_path.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            return stripped
        raise LlmInsightError(f"Codex API key file is empty: {key_path}")

    raise LlmInsightError(
        f"Missing API key. Set env '{api_key_env}' or configure [insights].api_key_file."
    )


def _extract_json_payload(content: str) -> dict[str, Any]:
    body = content.strip()
    if body.startswith("```"):
        body = body.strip("`")
        if body.lower().startswith("json"):
            body = body[4:].strip()

    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        start = body.find("{")
        end = body.rfind("}")
        if start < 0 or end < 0 or end <= start:
            raise LlmInsightError("Codex response did not include a JSON object.")
        try:
            payload = json.loads(body[start : end + 1])
        except json.JSONDecodeError as exc:
            raise LlmInsightError("Codex response JSON was invalid.") from exc

    if not isinstance(payload, dict):
        raise LlmInsightError("Codex response JSON must be an object.")
    return payload


def _chunk_insight_from_payload(payload: dict[str, Any]) -> LlmChunkInsight:
    status = _to_run_status(payload.get("status"))
    confidence = _to_confidence(payload.get("confidence"))
    root_cause = _to_optional_str(payload.get("root_cause"))
    insights = _to_str_list(payload.get("insights"))
    evidence_lines = _to_str_list(payload.get("evidence_lines"))
    fix_suggestions = _to_str_list(payload.get("fix_suggestions"))
    return LlmChunkInsight(
        status=status,
        confidence=confidence,
        root_cause=root_cause,
        insights=insights,
        evidence_lines=evidence_lines,
        fix_suggestions=fix_suggestions,
    )


def _to_run_status(value: Any) -> RunStatus | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in ("success", "succeeded", "completed"):
        return RunStatus.SUCCESS
    if text in ("failed", "failure", "error"):
        return RunStatus.FAILED
    if text in ("unknown", "unclear", "inconclusive"):
        return RunStatus.UNKNOWN
    return None


def _to_confidence(value: Any) -> float | None:
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if parsed < 0:
        return 0.0
    if parsed > 1:
        return 1.0
    return parsed


def _to_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _to_str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        text = str(item).strip()
        if text:
            result.append(text)
    return result


def _majority_status(statuses: list[RunStatus]) -> RunStatus | None:
    if not statuses:
        return None
    scores = {RunStatus.SUCCESS: 0, RunStatus.FAILED: 0, RunStatus.UNKNOWN: 0}
    for status in statuses:
        scores[status] = scores.get(status, 0) + 1
    return max(scores.items(), key=lambda item: item[1])[0]


def _most_common_non_empty(values: list[str | None]) -> str | None:
    counts: dict[str, int] = {}
    for value in values:
        if not value:
            continue
        counts[value] = counts.get(value, 0) + 1
    if not counts:
        return None
    return max(counts.items(), key=lambda item: item[1])[0]


def _dedupe_limit(values: list[str], *, limit: int) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        token = value.strip()
        if not token or token in seen:
            continue
        seen.add(token)
        result.append(token)
        if len(result) >= limit:
            break
    return result


_INSIGHT_JSON_SCHEMA = """{
  "type": "object",
  "additionalProperties": false,
  "required": ["status", "confidence", "root_cause", "insights", "evidence_lines", "fix_suggestions"],
  "properties": {
    "status": { "type": "string", "enum": ["success", "failed", "unknown"] },
    "confidence": { "type": "number", "minimum": 0, "maximum": 1 },
    "root_cause": { "type": "string" },
    "insights": { "type": "array", "items": { "type": "string" } },
    "evidence_lines": { "type": "array", "items": { "type": "string" } },
    "fix_suggestions": { "type": "array", "items": { "type": "string" } }
  }
}"""
