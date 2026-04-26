from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import tomllib


@dataclass(slots=True)
class RunConfig:
    job_id: str
    bucket: str
    prefix: str
    owner_email: str
    namespace: str | None = None
    expected_log_filename: str | None = None
    name_contains: list[str] = field(default_factory=list)


@dataclass(slots=True)
class OciConfig:
    backend: str = "auto"
    config_file: str = "~/.oci/config"
    profile: str = "DEFAULT"
    auth: str | None = None
    region: str | None = None
    authenticate_session: bool = False
    cli_download_mode: str = "object-get"


@dataclass(slots=True)
class WatchConfig:
    poll_interval_seconds: int = 30
    timeout_seconds: int = 1800
    download_root: str = ".jmc_dfs_agent/downloads"
    report_root: str = ".jmc_dfs_agent/reports"
    state_db_path: str = ".jmc_dfs_agent/history.db"
    max_log_bytes: int = 2_000_000


@dataclass(slots=True)
class NotificationConfig:
    mode: str = "stdout"
    from_email: str = "jmc-dfs-agent@example.com"
    subject_prefix: str = "[JMC DFS Agent]"
    smtp_host: str | None = None
    smtp_port: int = 25
    smtp_username: str | None = None
    smtp_password_env: str | None = None


@dataclass(slots=True)
class JmcConfig:
    status: str | None = None
    status_file: str | None = None
    status_key: str = "status"


@dataclass(slots=True)
class InsightsConfig:
    mode: str = "off"
    model: str = "gpt-5.3-codex"
    max_chunk_chars: int = 120_000
    max_chunks: int = 12
    timeout_seconds: int = 60
    codex_cli_binary: str = "codex"
    api_key_env: str = "OPENAI_API_KEY"
    api_key_file: str | None = None
    api_base: str = "https://api.openai.com/v1"


@dataclass(slots=True)
class AppConfig:
    run: RunConfig
    oci: OciConfig = field(default_factory=OciConfig)
    watch: WatchConfig = field(default_factory=WatchConfig)
    notify: NotificationConfig = field(default_factory=NotificationConfig)
    jmc: JmcConfig = field(default_factory=JmcConfig)
    insights: InsightsConfig = field(default_factory=InsightsConfig)


def load_app_config(path: str | Path) -> AppConfig:
    config_path = Path(path).expanduser().resolve()
    with config_path.open("rb") as handle:
        raw = tomllib.load(handle)

    run_data = raw.get("run", {})
    oci_data = raw.get("oci", {})
    watch_data = raw.get("watch", {})
    notify_data = raw.get("notify", {})
    jmc_data = raw.get("jmc", {})
    insights_data = raw.get("insights", {})

    missing = [name for name in ("job_id", "bucket", "owner_email") if not run_data.get(name)]
    if "prefix" not in run_data:
        missing.append("prefix")
    if missing:
        joined = ", ".join(sorted(missing))
        raise ValueError(f"Missing required [run] values: {joined}")

    run = RunConfig(
        job_id=str(run_data["job_id"]),
        bucket=str(run_data["bucket"]),
        prefix=str(run_data["prefix"]),
        owner_email=str(run_data["owner_email"]),
        namespace=_optional_str(run_data.get("namespace")),
        expected_log_filename=_optional_str(run_data.get("expected_log_filename")),
        name_contains=[str(item) for item in run_data.get("name_contains", [])],
    )

    oci = OciConfig(
        backend=str(oci_data.get("backend", "auto")).lower(),
        config_file=str(oci_data.get("config_file", "~/.oci/config")),
        profile=str(oci_data.get("profile", "DEFAULT")),
        auth=_optional_str(oci_data.get("auth")),
        region=_optional_str(oci_data.get("region")),
        authenticate_session=bool(oci_data.get("authenticate_session", False)),
        cli_download_mode=str(oci_data.get("cli_download_mode", "object-get")).lower(),
    )

    watch = WatchConfig(
        poll_interval_seconds=int(watch_data.get("poll_interval_seconds", 30)),
        timeout_seconds=int(watch_data.get("timeout_seconds", 1800)),
        download_root=str(watch_data.get("download_root", ".jmc_dfs_agent/downloads")),
        report_root=str(watch_data.get("report_root", ".jmc_dfs_agent/reports")),
        state_db_path=str(watch_data.get("state_db_path", ".jmc_dfs_agent/history.db")),
        max_log_bytes=int(watch_data.get("max_log_bytes", 2_000_000)),
    )

    notify = NotificationConfig(
        mode=str(notify_data.get("mode", "stdout")).lower(),
        from_email=str(notify_data.get("from_email", "jmc-dfs-agent@example.com")),
        subject_prefix=str(notify_data.get("subject_prefix", "[JMC DFS Agent]")),
        smtp_host=_optional_str(notify_data.get("smtp_host")),
        smtp_port=int(notify_data.get("smtp_port", 25)),
        smtp_username=_optional_str(notify_data.get("smtp_username")),
        smtp_password_env=_optional_str(notify_data.get("smtp_password_env")),
    )

    jmc = JmcConfig(
        status=_optional_str(jmc_data.get("status")),
        status_file=_optional_str(jmc_data.get("status_file")),
        status_key=str(jmc_data.get("status_key", "status")),
    )

    insights = InsightsConfig(
        mode=str(insights_data.get("mode", "off")).lower(),
        model=str(insights_data.get("model", "gpt-5.3-codex")),
        max_chunk_chars=int(insights_data.get("max_chunk_chars", 120_000)),
        max_chunks=int(insights_data.get("max_chunks", 12)),
        timeout_seconds=int(insights_data.get("timeout_seconds", 60)),
        codex_cli_binary=str(insights_data.get("codex_cli_binary", "codex")),
        api_key_env=str(insights_data.get("api_key_env", "OPENAI_API_KEY")),
        api_key_file=_optional_str(insights_data.get("api_key_file")),
        api_base=str(insights_data.get("api_base", "https://api.openai.com/v1")),
    )

    return AppConfig(run=run, oci=oci, watch=watch, notify=notify, jmc=jmc, insights=insights)


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
