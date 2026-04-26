from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from jmc_dfs_agent.config import RunConfig, WatchConfig
from jmc_dfs_agent.log_watcher import LogWatcher
from jmc_dfs_agent.models import LogObject


class FakeService:
    uses_bulk_download = True

    def bulk_download_prefix(self, namespace: str, bucket: str, prefix: str, destination: Path) -> Path:
        target = destination / prefix / "factory.log"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("INFO Job completed successfully\n", encoding="utf-8")
        return destination


class LogWatcherTests(unittest.TestCase):
    def test_bulk_download_resolves_expected_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            run = RunConfig(
                job_id="job-1",
                bucket="bucket-a",
                namespace="namespace-a",
                prefix="jobs/job-1",
                owner_email="owner@example.com",
            )
            watch = WatchConfig(download_root=temp_dir)
            watcher = LogWatcher(service=FakeService(), watch=watch)
            log_object = LogObject(
                namespace="namespace-a",
                bucket="bucket-a",
                name="jobs/job-1/factory.log",
                size=100,
                time_modified=datetime.now(timezone.utc),
            )

            local_path = watcher.download(run, log_object)

            self.assertTrue(local_path.exists())
            self.assertEqual(local_path.name, "factory.log")
            self.assertIn("bulk-download", str(local_path))


if __name__ == "__main__":
    unittest.main()
