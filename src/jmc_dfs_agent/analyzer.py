from __future__ import annotations

from dataclasses import dataclass
import gzip
from pathlib import Path
import re

from .models import AnalysisReport, Finding, LogObject, RunStatus


@dataclass(frozen=True, slots=True)
class Signature:
    code: str
    summary: str
    suggested_fix: str
    weight: float
    patterns: tuple[str, ...]
    status: RunStatus


FAILURE_SIGNATURES: tuple[Signature, ...] = (
    Signature(
        code="missing_file",
        summary="Required file was missing at runtime.",
        suggested_fix="Verify the input file exists in the expected OCI bucket or VM path and that the metadata points to it.",
        weight=0.78,
        patterns=(
            r"FileNotFoundError",
            r"No such file or directory",
            r"\bmissing required file\b",
            r"\binput file .* not found\b",
        ),
        status=RunStatus.FAILED,
    ),
    Signature(
        code="syntax_error",
        summary="Python syntax or indentation error blocked startup.",
        suggested_fix="Run a local syntax check before upload, then fix the reported line in the application or config file.",
        weight=0.82,
        patterns=(
            r"SyntaxError",
            r"IndentationError",
            r"TabError",
        ),
        status=RunStatus.FAILED,
    ),
    Signature(
        code="missing_dependency",
        summary="A required Python package or module could not be imported.",
        suggested_fix="Check the runtime dependency list and make sure the missing module is installed in the job environment.",
        weight=0.78,
        patterns=(
            r"ModuleNotFoundError",
            r"ImportError",
            r"No module named",
        ),
        status=RunStatus.FAILED,
    ),
    Signature(
        code="bad_config",
        summary="The job failed while parsing configuration or metadata.",
        suggested_fix="Validate JSON, YAML, and required config keys before upload. Make sure metadata matches the runtime schema.",
        weight=0.72,
        patterns=(
            r"JSONDecodeError",
            r"yaml\..*Error",
            r"KeyError: .*config",
            r"ValueError: .*config",
        ),
        status=RunStatus.FAILED,
    ),
    Signature(
        code="permission_error",
        summary="The runtime did not have permission to access a required resource.",
        suggested_fix="Check OCI policies, bucket permissions, filesystem permissions, and any scoped credentials used by the job.",
        weight=0.74,
        patterns=(
            r"PermissionError",
            r"AccessDenied",
            r"NotAuthorized",
            r"403 Forbidden",
            r"\bEACCES\b",
        ),
        status=RunStatus.FAILED,
    ),
    Signature(
        code="connectivity_issue",
        summary="The job hit a network or service connectivity issue.",
        suggested_fix="Review endpoint reachability, DNS resolution, proxy settings, and transient network errors before retrying.",
        weight=0.66,
        patterns=(
            r"ConnectionError",
            r"ConnectTimeout",
            r"ReadTimeout",
            r"Temporary failure in name resolution",
            r"Connection refused",
        ),
        status=RunStatus.FAILED,
    ),
    Signature(
        code="resource_exhausted",
        summary="The runtime appears to have run out of memory or another resource.",
        suggested_fix="Increase runtime resources, reduce input size, or optimize memory-heavy steps before rerunning the job.",
        weight=0.70,
        patterns=(
            r"OOMKilled",
            r"OutOfMemory",
            r"MemoryError",
            r"^Killed$",
        ),
        status=RunStatus.FAILED,
    ),
    Signature(
        code="traceback",
        summary="The application raised an exception but the exact signature is not yet classified.",
        suggested_fix="Open the stack trace and inspect the topmost application frame, then add a new rule if this failure repeats.",
        weight=0.45,
        patterns=(r"Traceback \(most recent call last\):",),
        status=RunStatus.FAILED,
    ),
)

SUCCESS_SIGNATURES: tuple[Signature, ...] = (
    Signature(
        code="success",
        summary="The job completed successfully.",
        suggested_fix="No action needed.",
        weight=0.78,
        patterns=(
            r"\bjob completed successfully\b",
            r"\bjob succeeded\b",
            r"\bexecution succeeded\b",
            r"\bexit code[:=]\s*0\b",
        ),
        status=RunStatus.SUCCESS,
    ),
)

TERMINAL_STATUS_SIGNATURES: tuple[Signature, ...] = (
    Signature(
        code="terminal_failure",
        summary="The job has an explicit terminal failure marker.",
        suggested_fix="Inspect the final stack trace or error block near the terminal failure line in the downloaded logs.",
        weight=0.88,
        patterns=(
            r"\bjob failed\b",
            r"\bexecution failed\b",
            r"\bstatus[:=]\s*failed\b",
            r"\bexit code[:=]\s*(?:[1-9]\d*)\b",
            r"\bnon[- ]zero exit code\b",
            r"\bfatal error\b",
        ),
        status=RunStatus.FAILED,
    ),
    Signature(
        code="terminal_success",
        summary="The job has an explicit terminal success marker.",
        suggested_fix="No action needed.",
        weight=0.88,
        patterns=(
            r"\bjob completed successfully\b",
            r"\bjob succeeded\b",
            r"\bexecution succeeded\b",
            r"\bstatus[:=]\s*success\b",
            r"\bexit code[:=]\s*0\b",
        ),
        status=RunStatus.SUCCESS,
    ),
)


def analyze_log_file(
    path: str | Path,
    *,
    job_id: str,
    owner_email: str,
    log_object: LogObject | None = None,
    jmc_status: RunStatus | None = None,
    jmc_status_source: str | None = None,
    max_bytes: int | None = None,
    max_excerpt_lines: int = 5,
) -> AnalysisReport:
    text = read_log_text(path, max_bytes=max_bytes)
    return analyze_log_text(
        text,
        job_id=job_id,
        owner_email=owner_email,
        log_object=log_object,
        jmc_status=jmc_status,
        jmc_status_source=jmc_status_source,
        max_excerpt_lines=max_excerpt_lines,
    )


def analyze_log_text(
    text: str,
    *,
    job_id: str,
    owner_email: str,
    log_object: LogObject | None = None,
    jmc_status: RunStatus | None = None,
    jmc_status_source: str | None = None,
    max_excerpt_lines: int = 5,
) -> AnalysisReport:
    lines = text.splitlines()
    failure_findings = _match_signatures(lines, FAILURE_SIGNATURES)
    success_findings = _match_signatures(lines, SUCCESS_SIGNATURES)
    terminal_failure = _latest_status_signal(lines, RunStatus.FAILED)
    terminal_success = _latest_status_signal(lines, RunStatus.SUCCESS)
    strongest_failure = _best_finding(failure_findings)
    strongest_success = _best_finding(success_findings)
    total_lines = len(lines)

    # Decision policy:
    # 1) Explicit terminal markers win, and the latest terminal marker wins on conflicts.
    # 2) Otherwise, strong failure signatures win.
    # 3) Otherwise, success signatures.
    # 4) Otherwise unknown.
    if terminal_failure and (not terminal_success or _line(terminal_failure) >= _line(terminal_success)):
        selected_failure_findings = [terminal_failure, *failure_findings]
        selected_success_findings = [terminal_success, *success_findings] if terminal_success else success_findings
        confidence = _compute_status_confidence(
            status=RunStatus.FAILED,
            decisive=terminal_failure,
            total_lines=total_lines,
            same_status_findings=selected_failure_findings,
            opposite_status_findings=selected_success_findings,
            decisive_is_terminal=True,
            opposite_terminal_present=terminal_success is not None,
        )
        excerpt = _extract_excerpt(lines, terminal_failure.line_number, radius=max_excerpt_lines)
        report = AnalysisReport(
            job_id=job_id,
            owner_email=owner_email,
            status=RunStatus.FAILED,
            root_cause=terminal_failure.summary,
            confidence=confidence,
            findings=selected_failure_findings,
            suggested_actions=_dedupe_actions(
                [terminal_failure.suggested_fix, *[item.suggested_fix for item in failure_findings]]
            ),
            notes=["Conflicting success markers were found earlier in the log."] if terminal_success else [],
            text_excerpt=excerpt,
            log_object=log_object,
        )
        return _apply_jmc_status(report, jmc_status=jmc_status, jmc_status_source=jmc_status_source)

    if terminal_success and (not strongest_failure or _line(terminal_success) > _line(strongest_failure)):
        selected_success_findings = [terminal_success, *success_findings]
        selected_failure_findings = failure_findings
        confidence = _compute_status_confidence(
            status=RunStatus.SUCCESS,
            decisive=terminal_success,
            total_lines=total_lines,
            same_status_findings=selected_success_findings,
            opposite_status_findings=selected_failure_findings,
            decisive_is_terminal=True,
            opposite_terminal_present=terminal_failure is not None,
        )
        notes: list[str] = []
        if strongest_failure and _line(strongest_failure) < _line(terminal_success):
            notes.append(
                "Failure-like lines appeared earlier, but the log ends with a later success marker. Verify final JMC status if needed."
            )
        if terminal_failure:
            notes.append("Conflicting failure markers were found earlier in the log.")
        excerpt = _extract_excerpt(lines, terminal_success.line_number, radius=max_excerpt_lines)
        report = AnalysisReport(
            job_id=job_id,
            owner_email=owner_email,
            status=RunStatus.SUCCESS,
            root_cause=terminal_success.summary,
            confidence=confidence,
            findings=selected_success_findings,
            suggested_actions=["No action needed."],
            notes=notes,
            text_excerpt=excerpt,
            log_object=log_object,
        )
        return _apply_jmc_status(report, jmc_status=jmc_status, jmc_status_source=jmc_status_source)

    if strongest_failure:
        selected_failure_findings = failure_findings
        selected_success_findings = [terminal_success, *success_findings] if terminal_success else success_findings
        confidence = _compute_status_confidence(
            status=RunStatus.FAILED,
            decisive=strongest_failure,
            total_lines=total_lines,
            same_status_findings=selected_failure_findings,
            opposite_status_findings=selected_success_findings,
            decisive_is_terminal=False,
            opposite_terminal_present=terminal_success is not None,
        )
        notes: list[str] = []
        if confidence < 0.75:
            notes.append("Manual review is recommended when confidence is below 0.75.")
        if terminal_success:
            notes.append("A success marker was found in logs, which reduces confidence in failure classification.")
        excerpt = _extract_excerpt(lines, strongest_failure.line_number, radius=max_excerpt_lines)
        report = AnalysisReport(
            job_id=job_id,
            owner_email=owner_email,
            status=RunStatus.FAILED,
            root_cause=strongest_failure.summary,
            confidence=confidence,
            findings=selected_failure_findings,
            suggested_actions=_dedupe_actions([item.suggested_fix for item in failure_findings]),
            notes=notes,
            text_excerpt=excerpt,
            log_object=log_object,
        )
        return _apply_jmc_status(report, jmc_status=jmc_status, jmc_status_source=jmc_status_source)

    if strongest_success:
        selected_success_findings = success_findings
        selected_failure_findings = [terminal_failure, *failure_findings] if terminal_failure else failure_findings
        confidence = _compute_status_confidence(
            status=RunStatus.SUCCESS,
            decisive=strongest_success,
            total_lines=total_lines,
            same_status_findings=selected_success_findings,
            opposite_status_findings=selected_failure_findings,
            decisive_is_terminal=False,
            opposite_terminal_present=terminal_failure is not None,
        )
        notes: list[str] = []
        if terminal_failure:
            notes.append("A failure marker was found in logs, which reduces confidence in success classification.")
        excerpt = _extract_excerpt(lines, strongest_success.line_number, radius=max_excerpt_lines)
        report = AnalysisReport(
            job_id=job_id,
            owner_email=owner_email,
            status=RunStatus.SUCCESS,
            root_cause=strongest_success.summary,
            confidence=confidence,
            findings=selected_success_findings,
            suggested_actions=["No action needed."],
            notes=notes,
            text_excerpt=excerpt,
            log_object=log_object,
        )
        return _apply_jmc_status(report, jmc_status=jmc_status, jmc_status_source=jmc_status_source)

    unknown_confidence = _compute_status_confidence(
        status=RunStatus.UNKNOWN,
        decisive=None,
        total_lines=total_lines,
        same_status_findings=[],
        opposite_status_findings=[*failure_findings, *success_findings],
        decisive_is_terminal=False,
        opposite_terminal_present=terminal_failure is not None or terminal_success is not None,
    )
    notes = [
        "No decisive success/failure terminal marker was found.",
        "No known signature matched. Review the full log and add a new rule if this pattern is common.",
    ]
    excerpt = lines[-max_excerpt_lines:] if lines else []
    report = AnalysisReport(
        job_id=job_id,
        owner_email=owner_email,
        status=RunStatus.UNKNOWN,
        root_cause="No known success or failure signature matched.",
        confidence=unknown_confidence,
        findings=[],
        suggested_actions=["Review the downloaded log manually."],
        notes=notes,
        text_excerpt=excerpt,
        log_object=log_object,
    )
    return _apply_jmc_status(report, jmc_status=jmc_status, jmc_status_source=jmc_status_source)


def read_log_text(path: str | Path, max_bytes: int | None = None) -> str:
    log_path = Path(path)
    if log_path.suffix.lower() == ".gz":
        with gzip.open(log_path, "rt", encoding="utf-8", errors="replace") as handle:
            text = handle.read()
            if max_bytes and len(text.encode("utf-8", errors="replace")) > max_bytes:
                encoded = text.encode("utf-8", errors="replace")
                text = encoded[-max_bytes:].decode("utf-8", errors="replace")
                return "[truncated to final bytes]\n" + text
            return text

    if max_bytes is None:
        return log_path.read_text(encoding="utf-8", errors="replace")

    with log_path.open("rb") as handle:
        handle.seek(0, 2)
        size = handle.tell()
        if size <= max_bytes:
            handle.seek(0)
            return handle.read().decode("utf-8", errors="replace")
        handle.seek(-max_bytes, 2)
        tail = handle.read().decode("utf-8", errors="replace")
        return "[truncated to final bytes]\n" + tail


def _match_signatures(lines: list[str], signatures: tuple[Signature, ...]) -> list[Finding]:
    findings: list[Finding] = []
    for signature in signatures:
        match = _find_first_match(lines, signature.patterns)
        if match is None:
            continue
        line_number, matched_text = match
        confidence = _score_finding(
            signature=signature,
            matched_text=matched_text,
            line_number=line_number,
            lines=lines,
        )
        findings.append(
            Finding(
                code=signature.code,
                summary=signature.summary,
                confidence=confidence,
                matched_text=matched_text,
                line_number=line_number,
                suggested_fix=signature.suggested_fix,
            )
        )
    return findings


def _latest_status_signal(lines: list[str], status: RunStatus) -> Finding | None:
    latest: Finding | None = None
    for signature in TERMINAL_STATUS_SIGNATURES:
        if signature.status != status:
            continue
        match = _find_last_match(lines, signature.patterns)
        if match is None:
            continue
        line_number, matched_text = match
        confidence = _score_finding(
            signature=signature,
            matched_text=matched_text,
            line_number=line_number,
            lines=lines,
        )
        candidate = Finding(
            code=signature.code,
            summary=signature.summary,
            confidence=confidence,
            matched_text=matched_text,
            line_number=line_number,
            suggested_fix=signature.suggested_fix,
        )
        if latest is None or _line(candidate) > _line(latest):
            latest = candidate
    return latest


def _best_finding(findings: list[Finding]) -> Finding | None:
    if not findings:
        return None
    return max(findings, key=lambda item: (item.confidence, _line(item)))


def _line(finding: Finding) -> int:
    return finding.line_number or -1


def _dedupe_actions(actions: list[str | None]) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for action in actions:
        if not action:
            continue
        if action in seen:
            continue
        deduped.append(action)
        seen.add(action)
        if len(deduped) >= 3:
            break
    return deduped


def _score_finding(signature: Signature, matched_text: str, line_number: int, lines: list[str]) -> float:
    total_lines = max(1, len(lines))
    score = signature.weight
    tail_bonus = 0.08 * _tail_ratio(line_number, total_lines)
    context = _context_window(lines, line_number, radius=2).lower()
    line = matched_text.lower()

    if signature.status == RunStatus.FAILED:
        positive_tokens = ("error", "exception", "traceback", "failed", "fatal", "non-zero", "exit code")
        token_hits = sum(1 for token in positive_tokens if token in context)
        score += min(0.12, token_hits * 0.03)
        if "info" in line and token_hits == 0:
            score -= 0.12
    elif signature.status == RunStatus.SUCCESS:
        positive_tokens = ("success", "completed", "succeeded", "exit code: 0", "status: success", "status=success")
        negative_tokens = ("error", "exception", "traceback", "failed", "fatal", "non-zero", "exit code: 1")
        token_hits = sum(1 for token in positive_tokens if token in context)
        negative_hits = sum(1 for token in negative_tokens if token in context)
        score += min(0.12, token_hits * 0.03)
        score -= min(0.15, negative_hits * 0.05)

    score += tail_bonus
    return _clamp(score, 0.05, 0.98)


def _compute_status_confidence(
    *,
    status: RunStatus,
    decisive: Finding | None,
    total_lines: int,
    same_status_findings: list[Finding],
    opposite_status_findings: list[Finding],
    decisive_is_terminal: bool,
    opposite_terminal_present: bool,
) -> float:
    if status == RunStatus.UNKNOWN:
        evidence_count = len(opposite_status_findings)
        base = 0.15 + min(0.20, evidence_count * 0.03)
        if opposite_terminal_present:
            base += 0.05
        return _clamp(base, 0.10, 0.45)

    if decisive is None:
        return 0.25

    base = decisive.confidence
    support_bonus = min(0.12, max(0, len(same_status_findings) - 1) * 0.03)
    tail_bonus = (0.12 if decisive_is_terminal else 0.05) * _tail_ratio(_line(decisive), max(1, total_lines))
    contradiction_penalty = min(0.30, len(opposite_status_findings) * 0.10)
    if opposite_terminal_present:
        contradiction_penalty += 0.10

    confidence = base + support_bonus + tail_bonus - contradiction_penalty
    if not decisive_is_terminal:
        confidence = min(confidence, 0.88)
    return _clamp(confidence, 0.05, 0.99)


def _apply_jmc_status(
    report: AnalysisReport,
    *,
    jmc_status: RunStatus | None,
    jmc_status_source: str | None,
) -> AnalysisReport:
    if jmc_status is None or jmc_status == RunStatus.UNKNOWN:
        return report

    source_note = f" via {jmc_status_source}" if jmc_status_source else ""
    original_status = report.status
    original_confidence = report.confidence

    if original_status == jmc_status:
        report.confidence = _clamp(original_confidence + 0.08, 0.05, 0.99)
        report.notes.append(f"JMC terminal status confirms {jmc_status.upper()}{source_note}.")
        return report

    report.notes.append(
        f"JMC terminal status is {jmc_status.upper()}{source_note}; overriding log-only status {original_status.upper()}."
    )

    if jmc_status == RunStatus.SUCCESS:
        report.status = RunStatus.SUCCESS
        report.root_cause = "JMC reported successful completion. Failure-like log lines appear to be handled or non-fatal."
        report.suggested_actions = ["No action needed."]
    else:
        report.status = RunStatus.FAILED
        if original_status != RunStatus.FAILED:
            report.root_cause = "JMC reported job failure. Inspect the terminal error/exception block in downloaded logs."
        if not report.suggested_actions or report.suggested_actions == ["No action needed."]:
            report.suggested_actions = ["Review terminal error lines in downloaded logs and JMC run details."]

    report.confidence = _confidence_when_jmc_controls(
        original_status=original_status,
        overridden_status=report.status,
        original_confidence=original_confidence,
    )
    return report


def _confidence_when_jmc_controls(
    *,
    original_status: RunStatus,
    overridden_status: RunStatus,
    original_confidence: float,
) -> float:
    if original_status == overridden_status:
        return _clamp(original_confidence + 0.08, 0.05, 0.99)

    if original_status == RunStatus.UNKNOWN:
        # JMC is decisive, and logs were inconclusive.
        return _clamp(0.92 + (0.06 * (1.0 - original_confidence)), 0.90, 0.98)

    # Conflicting strong signals: trust JMC, but reduce certainty due to disagreement.
    return _clamp(0.70 + (0.20 * (1.0 - original_confidence)), 0.65, 0.90)


def _context_window(lines: list[str], line_number: int, radius: int) -> str:
    index = max(0, line_number - 1)
    start = max(0, index - radius)
    end = min(len(lines), index + radius + 1)
    return "\n".join(lines[start:end])


def _tail_ratio(line_number: int, total_lines: int) -> float:
    if total_lines <= 0:
        return 0.0
    ratio = line_number / total_lines
    return _clamp(ratio, 0.0, 1.0)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _find_first_match(lines: list[str], patterns: tuple[str, ...]) -> tuple[int, str] | None:
    compiled = [re.compile(pattern, flags=re.IGNORECASE) for pattern in patterns]
    for index, line in enumerate(lines, start=1):
        for pattern in compiled:
            if pattern.search(line):
                return index, line.strip()
    return None


def _find_last_match(lines: list[str], patterns: tuple[str, ...]) -> tuple[int, str] | None:
    compiled = [re.compile(pattern, flags=re.IGNORECASE) for pattern in patterns]
    for index in range(len(lines) - 1, -1, -1):
        line = lines[index]
        for pattern in compiled:
            if pattern.search(line):
                return index + 1, line.strip()
    return None


def _extract_excerpt(lines: list[str], line_number: int | None, radius: int) -> list[str]:
    if not lines:
        return []
    if line_number is None:
        return lines[: max(1, radius)]
    start = max(0, line_number - radius - 1)
    end = min(len(lines), line_number + radius)
    return lines[start:end]
