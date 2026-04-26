from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path


class RunStatus(StrEnum):
    SUCCESS = "success"
    FAILED = "failed"
    UNKNOWN = "unknown"


@dataclass(slots=True)
class LogObject:
    namespace: str
    bucket: str
    name: str
    size: int
    etag: str | None = None
    time_modified: datetime | None = None
    local_path: Path | None = None


@dataclass(slots=True)
class Finding:
    code: str
    summary: str
    confidence: float
    matched_text: str
    line_number: int | None = None
    suggested_fix: str | None = None


@dataclass(slots=True)
class AnalysisReport:
    job_id: str
    owner_email: str
    status: RunStatus
    root_cause: str
    confidence: float
    findings: list[Finding] = field(default_factory=list)
    suggested_actions: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    text_excerpt: list[str] = field(default_factory=list)
    log_object: LogObject | None = None
    analyzed_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def manual_review_required(self) -> bool:
        return self.status != RunStatus.SUCCESS and self.confidence < 0.75

