from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from jmc_dfs_agent.cli import (
    _build_missing_logs_report,
    _choose_log_object,
    _lookup_jmc_export_str,
    _normalize_run_request_prefix,
    _select_logs_for_download,
)
from jmc_dfs_agent.models import LogObject, RunStatus


class CliTests(unittest.TestCase):
    def test_normalize_run_request_prefix(self) -> None:
        self.assertEqual(
            _normalize_run_request_prefix("/AAA/BBB/CCC/"),
            "AAA/BBB/CCC",
        )

    def test_lookup_jmc_export_str(self) -> None:
        payload = {
            "job": {"id": "3001"},
            "monitor": {"run_request_id": "AAA/BBB/CCC"},
        }
        self.assertEqual(_lookup_jmc_export_str(payload, "job.id"), "3001")
        self.assertEqual(_lookup_jmc_export_str(payload, "monitor.run_request_id"), "AAA/BBB/CCC")
        self.assertIsNone(_lookup_jmc_export_str(payload, "monitor.missing"))

    def test_choose_log_object_prefers_stderr_recent(self) -> None:
        older = datetime(2026, 4, 20, 10, 0, tzinfo=timezone.utc)
        newer = datetime(2026, 4, 20, 10, 5, tzinfo=timezone.utc)
        objects = [
            LogObject(namespace="ns", bucket="b", name="x/driver/stdout.log", size=100, time_modified=older),
            LogObject(namespace="ns", bucket="b", name="x/driver/stderr.log", size=80, time_modified=newer),
            LogObject(namespace="ns", bucket="b", name="x/metadata.json", size=20, time_modified=newer),
        ]
        selected = _choose_log_object(objects)
        self.assertIsNotNone(selected)
        self.assertEqual(selected.name, "x/driver/stderr.log")

    def test_select_logs_for_download_includes_stderr_and_stdout(self) -> None:
        older = datetime(2026, 4, 20, 10, 0, tzinfo=timezone.utc)
        newer = datetime(2026, 4, 20, 10, 5, tzinfo=timezone.utc)
        objects = [
            LogObject(namespace="ns", bucket="b", name="x/stderr.log", size=100, time_modified=newer),
            LogObject(namespace="ns", bucket="b", name="x/stdout.log.gz", size=120, time_modified=older),
            LogObject(namespace="ns", bucket="b", name="x/metadata.json", size=20, time_modified=newer),
        ]
        selected = _select_logs_for_download(objects)
        names = [item.name for item in selected]
        self.assertIn("x/stderr.log", names)
        self.assertIn("x/stdout.log.gz", names)

    def test_build_missing_logs_report_uses_jmc_status_when_available(self) -> None:
        report = _build_missing_logs_report(
            job_id="3001",
            owner_email="owner@example.com",
            bucket="sci50_LOGS",
            prefix="A/B/C",
            reason="No objects found",
            jmc_status=RunStatus.FAILED,
            jmc_status_source="jmc_export_file:/tmp/status.json:job.status",
            run_request_id="A/B/C",
        )
        self.assertEqual(report.status, RunStatus.FAILED)
        self.assertGreaterEqual(report.confidence, 0.9)
        self.assertIn("current job status is FAILED", report.root_cause)

    def test_build_missing_logs_report_unknown_without_jmc_status(self) -> None:
        report = _build_missing_logs_report(
            job_id="3002",
            owner_email="owner@example.com",
            bucket="sci50_LOGS",
            prefix="A/B/C",
            reason="No objects found",
            jmc_status=None,
            jmc_status_source=None,
            run_request_id="A/B/C",
        )
        self.assertEqual(report.status, RunStatus.UNKNOWN)
        self.assertLess(report.confidence, 0.6)


if __name__ == "__main__":
    unittest.main()
