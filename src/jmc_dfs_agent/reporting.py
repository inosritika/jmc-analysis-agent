from __future__ import annotations

from html import escape
from pathlib import Path
import re

from .config import NotificationConfig, WatchConfig
from .models import AnalysisReport


def build_subject(report: AnalysisReport, notify: NotificationConfig) -> str:
    return f"{notify.subject_prefix} {report.status.upper()} {report.job_id} - {report.root_cause}"


def render_text_report(report: AnalysisReport) -> str:
    success_signals, failure_signals = _collect_important_signals(report)
    lines = [
        f"Job ID: {report.job_id}",
        f"Owner: {report.owner_email}",
        f"Status: {report.status.upper()}",
        f"Root cause: {report.root_cause}",
        f"Confidence: {report.confidence:.2f}",
    ]
    lines.append("Important signals:")
    lines.append(f"- Final decision: {report.status.upper()} (confidence {report.confidence:.2f})")
    lines.append("- Success signals:")
    if success_signals:
        lines.extend(f"- {signal}" for signal in success_signals)
    else:
        lines.append("- No clear success signal detected in analyzed data.")
    lines.append("- Failure signals:")
    if failure_signals:
        lines.extend(f"- {signal}" for signal in failure_signals)
    else:
        lines.append("- No clear failure signal detected in analyzed data.")

    if report.log_object:
        lines.extend(
            [
                f"Bucket: {report.log_object.bucket}",
                f"Object: {report.log_object.name}",
            ]
        )
    lines.append("Details:")
    if report.suggested_actions:
        lines.append("Suggested actions:")
        lines.extend(f"- {action}" for action in report.suggested_actions)
    if report.notes:
        lines.append("Notes:")
        lines.extend(f"- {note}" for note in report.notes)
    if report.text_excerpt:
        lines.append("Excerpt:")
        lines.extend(report.text_excerpt)
    return "\n".join(lines)


def _collect_important_signals(report: AnalysisReport) -> tuple[list[str], list[str]]:
    success_signals: list[str] = []
    failure_signals: list[str] = []

    success_rx = re.compile(
        r"(?i)\b(success|succeeded|completed|terminal success|exit code[:=]\s*0|no action needed)\b"
    )
    failure_rx = re.compile(
        r"(?i)\b(fail|failed|failure|error|exception|traceback|non[- ]zero|missing|not found|manual review)\b"
    )

    def add_unique(target: list[str], text: str) -> None:
        cleaned = " ".join((text or "").split()).strip()
        if not cleaned:
            return
        if cleaned in target:
            return
        target.append(cleaned)

    add_unique(success_signals, f"Status is {report.status.upper()} with root cause: {report.root_cause}")
    if report.status.value == "success":
        add_unique(success_signals, "Analyzer/JMC final status resolved to SUCCESS.")
    if report.status.value == "failed":
        add_unique(failure_signals, "Analyzer/JMC final status resolved to FAILED.")
    if report.status.value == "unknown":
        add_unique(failure_signals, "Analyzer/JMC final status is UNKNOWN; manual validation may be required.")

    note_sources = list(report.notes)
    finding_sources = [f"{item.summary} {item.matched_text}" for item in report.findings]
    excerpt_sources = list(report.text_excerpt)
    sources = [*note_sources, *finding_sources, *excerpt_sources]

    for text in sources:
        if success_rx.search(text):
            add_unique(success_signals, text)
        if failure_rx.search(text):
            add_unique(failure_signals, text)
        if len(success_signals) >= 5 and len(failure_signals) >= 5:
            break

    return success_signals[:5], failure_signals[:5]


def render_html_report(report: AnalysisReport) -> str:
    excerpt_html = "".join(f"<li><code>{escape(line)}</code></li>" for line in report.text_excerpt)
    actions_html = "".join(f"<li>{escape(action)}</li>" for action in report.suggested_actions)
    notes_html = "".join(f"<li>{escape(note)}</li>" for note in report.notes)
    object_name = escape(report.log_object.name) if report.log_object else "N/A"
    bucket_name = escape(report.log_object.bucket) if report.log_object else "N/A"

    return f"""<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <title>JMC DFS Agent Report</title>
    <style>
      body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; margin: 2rem; color: #1f2937; }}
      .status {{ display: inline-block; padding: 0.35rem 0.75rem; border-radius: 999px; background: #e5eef9; }}
      .failed {{ background: #fee2e2; color: #991b1b; }}
      .success {{ background: #dcfce7; color: #166534; }}
      .unknown {{ background: #fef3c7; color: #92400e; }}
      pre {{ white-space: pre-wrap; background: #f8fafc; padding: 1rem; border-radius: 0.5rem; }}
      code {{ font-family: "SFMono-Regular", ui-monospace, monospace; }}
    </style>
  </head>
  <body>
    <h1>JMC DFS Agent Report</h1>
    <p><span class="status {escape(report.status.value)}">{escape(report.status.upper())}</span></p>
    <p><strong>Job ID:</strong> {escape(report.job_id)}</p>
    <p><strong>Owner:</strong> {escape(report.owner_email)}</p>
    <p><strong>Root Cause:</strong> {escape(report.root_cause)}</p>
    <p><strong>Confidence:</strong> {report.confidence:.2f}</p>
    <p><strong>Bucket:</strong> {bucket_name}</p>
    <p><strong>Object:</strong> {object_name}</p>
    <h2>Suggested Actions</h2>
    <ul>{actions_html or "<li>No action needed.</li>"}</ul>
    <h2>Notes</h2>
    <ul>{notes_html or "<li>No extra notes.</li>"}</ul>
    <h2>Excerpt</h2>
    <ul>{excerpt_html or "<li>No excerpt available.</li>"}</ul>
  </body>
</html>
"""


def write_reports(report: AnalysisReport, watch: WatchConfig) -> dict[str, Path]:
    report_root = Path(watch.report_root).expanduser() / report.job_id
    report_root.mkdir(parents=True, exist_ok=True)

    stem = report.analyzed_at.strftime("%Y%m%dT%H%M%S_%fZ")
    text_path = report_root / f"{stem}.txt"
    html_path = report_root / f"{stem}.html"

    text_path.write_text(render_text_report(report), encoding="utf-8")
    html_path.write_text(render_html_report(report), encoding="utf-8")
    return {"text": text_path, "html": html_path}
