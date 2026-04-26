from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from jmc_dfs_agent.analyzer import analyze_log_text, read_log_text
from jmc_dfs_agent.models import RunStatus


class AnalyzerTests(unittest.TestCase):
    def test_missing_file_detection(self) -> None:
        report = analyze_log_text(
            """
            INFO Starting execution
            Traceback (most recent call last):
            FileNotFoundError: [Errno 2] No such file or directory: '/tmp/input.json'
            """,
            job_id="job-1",
            owner_email="owner@example.com",
        )
        self.assertEqual(report.status, RunStatus.FAILED)
        self.assertEqual(report.findings[0].code, "missing_file")
        self.assertGreaterEqual(report.confidence, 0.8)

    def test_success_detection(self) -> None:
        report = analyze_log_text(
            """
            INFO Bootstrapping
            INFO Job completed successfully
            INFO exit code: 0
            """,
            job_id="job-2",
            owner_email="owner@example.com",
        )
        self.assertEqual(report.status, RunStatus.SUCCESS)
        self.assertIn("No action needed.", report.suggested_actions)

    def test_unknown_detection(self) -> None:
        report = analyze_log_text(
            """
            INFO Bootstrapping
            INFO Still running
            """,
            job_id="job-3",
            owner_email="owner@example.com",
        )
        self.assertEqual(report.status, RunStatus.UNKNOWN)
        self.assertLess(report.confidence, 0.5)

    def test_benign_does_not_exist_info_is_not_failure(self) -> None:
        report = analyze_log_text(
            """
            INFO Index abc does not exist. No need to delete.
            INFO Table xyz does not exists...Skipping its drop using DROP strategy...
            INFO Cleanup completed.
            """,
            job_id="job-4",
            owner_email="owner@example.com",
        )
        self.assertEqual(report.status, RunStatus.UNKNOWN)

    def test_terminal_failure_marker_wins(self) -> None:
        report = analyze_log_text(
            """
            INFO Job started
            INFO Something went wrong near the end
            INFO exit code: 2
            """,
            job_id="job-5",
            owner_email="owner@example.com",
        )
        self.assertEqual(report.status, RunStatus.FAILED)
        self.assertIn("terminal failure marker", report.root_cause.lower())

    def test_later_success_marker_overrides_earlier_failure_like_lines(self) -> None:
        report = analyze_log_text(
            """
            INFO Checking historical objects
            INFO Index old_idx does not exist. No need to delete.
            INFO Job completed successfully
            INFO exit code: 0
            """,
            job_id="job-6",
            owner_email="owner@example.com",
        )
        self.assertEqual(report.status, RunStatus.SUCCESS)

    def test_confidence_drops_with_conflicting_terminal_signals(self) -> None:
        report = analyze_log_text(
            """
            INFO Job completed successfully
            INFO exit code: 0
            ERROR downstream orchestrator marked execution failed
            INFO exit code: 3
            """,
            job_id="job-7",
            owner_email="owner@example.com",
        )
        self.assertEqual(report.status, RunStatus.FAILED)
        self.assertLess(report.confidence, 0.9)

    def test_jmc_success_overrides_failure_like_log_lines(self) -> None:
        report = analyze_log_text(
            """
            INFO Starting execution
            Traceback (most recent call last):
            FileNotFoundError: [Errno 2] No such file or directory: '/tmp/input.json'
            INFO This case is handled by creating empty index
            """,
            job_id="job-8",
            owner_email="owner@example.com",
            jmc_status=RunStatus.SUCCESS,
            jmc_status_source="test",
        )
        self.assertEqual(report.status, RunStatus.SUCCESS)
        self.assertIn("JMC terminal status", " ".join(report.notes))

    def test_jmc_failed_overrides_unknown_log(self) -> None:
        report = analyze_log_text(
            """
            INFO Bootstrapping
            INFO Awaiting completion...
            """,
            job_id="job-9",
            owner_email="owner@example.com",
            jmc_status=RunStatus.FAILED,
            jmc_status_source="test",
        )
        self.assertEqual(report.status, RunStatus.FAILED)
        self.assertGreaterEqual(report.confidence, 0.9)

    def test_read_log_text_can_truncate_plain_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            log_path = Path(temp_dir) / "large.log"
            log_path.write_text("A" * 200 + "tail-marker", encoding="utf-8")
            content = read_log_text(log_path, max_bytes=20)
            self.assertIn("[truncated to final bytes]", content)
            self.assertIn("tail-marker", content)


if __name__ == "__main__":
    unittest.main()
