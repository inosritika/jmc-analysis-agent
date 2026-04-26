from __future__ import annotations

from pathlib import Path
import sqlite3

from .models import AnalysisReport


class HistoryStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path)
        self._ensure_schema()

    def close(self) -> None:
        self.connection.close()

    def record_report(self, report: AnalysisReport, report_paths: dict[str, Path]) -> None:
        self.connection.execute(
            """
            INSERT INTO run_reports (
                job_id,
                owner_email,
                status,
                root_cause,
                confidence,
                bucket,
                object_name,
                local_log_path,
                text_report_path,
                html_report_path,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                report.job_id,
                report.owner_email,
                report.status.value,
                report.root_cause,
                report.confidence,
                report.log_object.bucket if report.log_object else None,
                report.log_object.name if report.log_object else None,
                str(report.log_object.local_path) if report.log_object and report.log_object.local_path else None,
                str(report_paths["text"]),
                str(report_paths["html"]),
                report.analyzed_at.isoformat(),
            ),
        )
        self.connection.commit()

    def _ensure_schema(self) -> None:
        self.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS run_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL,
                owner_email TEXT NOT NULL,
                status TEXT NOT NULL,
                root_cause TEXT NOT NULL,
                confidence REAL NOT NULL,
                bucket TEXT,
                object_name TEXT,
                local_log_path TEXT,
                text_report_path TEXT NOT NULL,
                html_report_path TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        self.connection.commit()

