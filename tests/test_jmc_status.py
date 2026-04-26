from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from jmc_dfs_agent.config import JmcConfig
from jmc_dfs_agent.jmc_status import parse_jmc_status, resolve_jmc_status
from jmc_dfs_agent.models import RunStatus


class JmcStatusTests(unittest.TestCase):
    def test_parse_jmc_status(self) -> None:
        self.assertEqual(parse_jmc_status("SUCCEEDED"), RunStatus.SUCCESS)
        self.assertEqual(parse_jmc_status("FAILED"), RunStatus.FAILED)
        self.assertEqual(parse_jmc_status("RUNNING"), RunStatus.UNKNOWN)

    def test_resolve_from_config_status(self) -> None:
        status, source = resolve_jmc_status(JmcConfig(status="success"))
        self.assertEqual(status, RunStatus.SUCCESS)
        self.assertEqual(source, "jmc.status")

    def test_resolve_from_json_status_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            status_path = Path(temp_dir) / "jmc-status.json"
            status_path.write_text(
                json.dumps(
                    {
                        "job": {
                            "status": "FAILED",
                        }
                    }
                ),
                encoding="utf-8",
            )
            status, source = resolve_jmc_status(JmcConfig(status_file=str(status_path), status_key="job.status"))
            self.assertEqual(status, RunStatus.FAILED)
            self.assertIn("jmc.status_file:", source or "")


if __name__ == "__main__":
    unittest.main()

