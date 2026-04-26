from __future__ import annotations

from pathlib import Path
import sys
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from jmc_dfs_agent.models import AnalysisReport, RunStatus
from jmc_dfs_agent.reporting import render_text_report


class ReportingTests(unittest.TestCase):
    def test_text_report_starts_with_important_signals(self) -> None:
        report = AnalysisReport(
            job_id="2504",
            owner_email="iitd2345@gmail.com",
            status=RunStatus.SUCCESS,
            root_cause="JMC reported successful completion.",
            confidence=0.97,
            notes=[
                "JMC terminal status is SUCCESS via jmc_export_file:/tmp/2504.json:job.status; overriding log-only status UNKNOWN.",
                "No decisive success/failure terminal marker was found.",
            ],
            suggested_actions=["No action needed."],
            text_excerpt=["INFO Job completed successfully", "INFO exit code: 0"],
        )

        output = render_text_report(report)
        self.assertIn("Important signals:", output)
        self.assertIn("- Success signals:", output)
        self.assertIn("- Failure signals:", output)
        self.assertIn("Details:", output)
        self.assertIn("Suggested actions:", output)
        self.assertIn("Notes:", output)


if __name__ == "__main__":
    unittest.main()
