from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from jmc_dfs_agent.config import OciConfig
from jmc_dfs_agent.oci_client import DEFAULT_SECURITY_TOKEN_PROFILE, ObjectStorageService


class OciClientTests(unittest.TestCase):
    @patch("jmc_dfs_agent.oci_client.subprocess.run")
    def test_ensure_cli_session_uses_non_interactive_profile_name(self, mock_run) -> None:
        config = OciConfig(
            backend="cli",
            config_file="~/.oci/config",
            profile="",
            auth="security_token",
            region="ap-mumbai-1",
            authenticate_session=True,
        )
        service = ObjectStorageService(config=config, backend="cli")

        service.ensure_cli_session()

        command = mock_run.call_args[0][0]
        self.assertIn("--auth", command)
        self.assertIn("security_token", command)
        self.assertIn("--profile-name", command)
        profile_index = command.index("--profile-name")
        self.assertEqual(command[profile_index + 1], DEFAULT_SECURITY_TOKEN_PROFILE)

    @patch("jmc_dfs_agent.oci_client.subprocess.run")
    def test_run_cli_uses_fallback_profile_for_security_token(self, mock_run) -> None:
        mock_run.return_value.stdout = "{}"
        config = OciConfig(
            backend="cli",
            config_file="~/.oci/config",
            profile="",
            auth="security_token",
            region="ap-mumbai-1",
        )
        service = ObjectStorageService(config=config, backend="cli")

        service._run_cli(["iam", "region", "list"])

        command = mock_run.call_args[0][0]
        self.assertIn("--profile", command)
        profile_index = command.index("--profile")
        self.assertEqual(command[profile_index + 1], DEFAULT_SECURITY_TOKEN_PROFILE)


if __name__ == "__main__":
    unittest.main()
