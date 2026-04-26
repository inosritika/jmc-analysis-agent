from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from jmc_dfs_agent.config import load_app_config


class ConfigTests(unittest.TestCase):
    def test_load_app_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "run.toml"
            config_path.write_text(
                """
                [run]
                job_id = "job-123"
                bucket = "logs"
                prefix = "jobs/job-123/"
                owner_email = "owner@example.com"

                [oci]
                backend = "cli"
                auth = "security_token"
                authenticate_session = true
                cli_download_mode = "bulk-download"

                [notify]
                mode = "stdout"
                """,
                encoding="utf-8",
            )

            config = load_app_config(config_path)
            self.assertEqual(config.run.job_id, "job-123")
            self.assertEqual(config.oci.backend, "cli")
            self.assertEqual(config.oci.auth, "security_token")
            self.assertTrue(config.oci.authenticate_session)
            self.assertEqual(config.oci.cli_download_mode, "bulk-download")
            self.assertEqual(config.notify.mode, "stdout")
            self.assertIsNone(config.jmc.status)
            self.assertEqual(config.insights.mode, "off")
            self.assertEqual(config.insights.model, "gpt-5.3-codex")
            self.assertIsNone(config.insights.api_key_file)
            self.assertEqual(config.insights.codex_cli_binary, "codex")

    def test_load_app_config_allows_blank_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "run.toml"
            config_path.write_text(
                """
                [run]
                job_id = "job-123"
                bucket = "logs"
                prefix = ""
                owner_email = "owner@example.com"
                """,
                encoding="utf-8",
            )

            config = load_app_config(config_path)
            self.assertEqual(config.run.prefix, "")

    def test_load_app_config_with_jmc_section(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "run.toml"
            config_path.write_text(
                """
                [run]
                job_id = "job-123"
                bucket = "logs"
                prefix = "jobs/job-123/"
                owner_email = "owner@example.com"

                [jmc]
                status_file = "/tmp/jmc-status.json"
                status_key = "job.status"
                """,
                encoding="utf-8",
            )

            config = load_app_config(config_path)
            self.assertEqual(config.jmc.status_file, "/tmp/jmc-status.json")
            self.assertEqual(config.jmc.status_key, "job.status")

    def test_load_app_config_with_insights_section(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "run.toml"
            config_path.write_text(
                """
                [run]
                job_id = "job-123"
                bucket = "logs"
                prefix = "jobs/job-123/"
                owner_email = "owner@example.com"

                [insights]
                mode = "codex"
                model = "gpt-5.3-codex"
                max_chunk_chars = 50000
                max_chunks = 4
                timeout_seconds = 40
                codex_cli_binary = "codex"
                api_key_env = "OPENAI_API_KEY"
                api_key_file = "/tmp/openai_api_key.txt"
                api_base = "https://api.openai.com/v1"
                """,
                encoding="utf-8",
            )

            config = load_app_config(config_path)
            self.assertEqual(config.insights.mode, "codex")
            self.assertEqual(config.insights.max_chunk_chars, 50000)
            self.assertEqual(config.insights.max_chunks, 4)
            self.assertEqual(config.insights.timeout_seconds, 40)
            self.assertEqual(config.insights.codex_cli_binary, "codex")
            self.assertEqual(config.insights.api_key_file, "/tmp/openai_api_key.txt")


if __name__ == "__main__":
    unittest.main()
