from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import shutil
import subprocess
from typing import Any

from .config import OciConfig
from .models import LogObject


class OciClientError(RuntimeError):
    """Raised when Object Storage access fails."""


DEFAULT_SECURITY_TOKEN_PROFILE = "JMC_DFS_AGENT_SESSION"


@dataclass(slots=True)
class ObjectStorageService:
    config: OciConfig
    backend: str
    sdk_module: Any | None = None
    sdk_config: dict[str, Any] | None = None
    sdk_client: Any | None = None
    cli_session_authenticated: bool = False

    @classmethod
    def create(cls, config: OciConfig) -> "ObjectStorageService":
        backend = config.backend
        if backend not in {"auto", "sdk", "cli"}:
            raise ValueError(f"Unsupported OCI backend: {backend}")

        prefer_cli = config.authenticate_session or config.cli_download_mode == "bulk-download" or (
            config.auth == "security_token"
        )

        if prefer_cli and backend == "auto" and shutil.which("oci"):
            return cls(config=config, backend="cli")

        if backend in {"auto", "sdk"}:
            try:
                import oci  # type: ignore

                sdk_config = oci.config.from_file(
                    file_location=str(Path(config.config_file).expanduser()),
                    profile_name=config.profile,
                )
                if config.region:
                    sdk_config["region"] = config.region
                sdk_client = oci.object_storage.ObjectStorageClient(sdk_config)
                return cls(config=config, backend="sdk", sdk_module=oci, sdk_config=sdk_config, sdk_client=sdk_client)
            except Exception:
                if backend == "sdk":
                    raise

        if shutil.which("oci"):
            return cls(config=config, backend="cli")

        raise OciClientError(
            "OCI SDK is not available and the OCI CLI was not found. Install one of them before running the tool."
        )

    def get_namespace(self) -> str:
        if self.backend == "sdk":
            response = self.sdk_client.get_namespace()
            return str(response.data)
        self.ensure_cli_session()
        payload = self._run_cli(["os", "ns", "get", "--query", "data", "--raw-output"])
        return payload.strip()

    def list_objects(self, namespace: str, bucket: str, prefix: str) -> list[LogObject]:
        if self.backend == "sdk":
            response = self.sdk_client.list_objects(namespace, bucket, prefix=prefix)
            objects = getattr(response.data, "objects", []) or []
            return [self._sdk_summary_to_log_object(namespace, bucket, item) for item in objects]

        self.ensure_cli_session()
        payload = self._run_cli(["os", "object", "list", "-ns", namespace, "-bn", bucket, "--prefix", prefix, "--all"])
        data = json.loads(payload)
        items = data.get("data", [])
        return [self._cli_summary_to_log_object(namespace, bucket, item) for item in items]

    def download_object(self, namespace: str, bucket: str, object_name: str, destination: Path) -> Path:
        destination = destination.expanduser().resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            destination.unlink()

        if self.backend == "sdk":
            response = self.sdk_client.get_object(namespace, bucket, object_name)
            with destination.open("wb") as handle:
                for chunk in response.data.raw.stream(1024 * 1024, decode_content=False):
                    handle.write(chunk)
            return destination

        self.ensure_cli_session()
        self._run_cli(
            ["os", "object", "get", "-ns", namespace, "-bn", bucket, "--name", object_name, "--file", str(destination)]
        )
        return destination

    def bulk_download_prefix(self, namespace: str, bucket: str, prefix: str, destination: Path) -> Path:
        destination = destination.expanduser().resolve()
        destination.mkdir(parents=True, exist_ok=True)

        if self.backend == "sdk":
            objects = self.list_objects(namespace, bucket, prefix)
            for item in objects:
                local_path = destination / item.name
                self.download_object(namespace, bucket, item.name, local_path)
            return destination

        self.ensure_cli_session()
        command = [
            "os",
            "object",
            "bulk-download",
            "-bn",
            bucket,
            "-ns",
            namespace,
            "--download-dir",
            str(destination),
            "--prefix",
            prefix,
        ]
        self._run_cli(command)
        return destination

    @property
    def uses_bulk_download(self) -> bool:
        return self.backend == "cli" and self.config.cli_download_mode == "bulk-download"

    def ensure_cli_session(self) -> None:
        if self.backend != "cli" or not self.config.authenticate_session or self.cli_session_authenticated:
            return

        command = ["oci"]
        config_file = self._expanded_config_file()
        profile_name = self._effective_profile_name()

        if config_file:
            command.extend(["--config-file", config_file])
        if self.config.auth:
            command.extend(["--auth", self.config.auth])
        if self.config.region:
            command.extend(["--region", self.config.region])
        command.extend(["session", "authenticate"])
        if config_file:
            command.extend(["--config-location", config_file])
        if profile_name:
            command.extend(["--profile-name", profile_name])

        try:
            subprocess.run(command, check=True)
        except subprocess.CalledProcessError as exc:
            raise OciClientError("OCI session authentication failed.") from exc
        self.cli_session_authenticated = True

    def _run_cli(self, extra_args: list[str]) -> str:
        command = ["oci"]
        config_file = self._expanded_config_file()
        profile_name = self._effective_profile_name()

        if config_file:
            command.extend(["--config-file", config_file])
        if profile_name:
            command.extend(["--profile", profile_name])
        if self.config.auth:
            command.extend(["--auth", self.config.auth])
        if self.config.region:
            command.extend(["--region", self.config.region])
        command.extend(extra_args)

        try:
            result = subprocess.run(command, check=True, capture_output=True, text=True)
        except subprocess.CalledProcessError as exc:
            stderr = exc.stderr.strip() if exc.stderr else "Unknown OCI CLI error"
            raise OciClientError(stderr) from exc
        return result.stdout

    def _expanded_config_file(self) -> str | None:
        if not self.config.config_file:
            return None
        return str(Path(self.config.config_file).expanduser())

    def _effective_profile_name(self) -> str | None:
        profile = (self.config.profile or "").strip()
        if profile:
            return profile
        if self.config.auth == "security_token":
            return DEFAULT_SECURITY_TOKEN_PROFILE
        return None

    @staticmethod
    def _parse_time(value: Any) -> datetime | None:
        if value is None:
            return None
        text = str(value).replace("Z", "+00:00")
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            return None

    def _sdk_summary_to_log_object(self, namespace: str, bucket: str, item: Any) -> LogObject:
        return LogObject(
            namespace=namespace,
            bucket=bucket,
            name=str(getattr(item, "name")),
            size=int(getattr(item, "size", 0) or 0),
            etag=getattr(item, "etag", None),
            time_modified=self._parse_time(getattr(item, "time_modified", None) or getattr(item, "time_created", None)),
        )

    def _cli_summary_to_log_object(self, namespace: str, bucket: str, item: dict[str, Any]) -> LogObject:
        return LogObject(
            namespace=namespace,
            bucket=bucket,
            name=str(item.get("name", "")),
            size=int(item.get("size", 0) or 0),
            etag=item.get("etag"),
            time_modified=self._parse_time(
                item.get("time-modified")
                or item.get("timeModified")
                or item.get("time-created")
                or item.get("timeCreated")
            ),
        )
