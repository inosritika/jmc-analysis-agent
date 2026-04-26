from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

from .analyzer import analyze_log_file, analyze_log_text, read_log_text
from .config import InsightsConfig, JmcConfig, WatchConfig, load_app_config
from .history import HistoryStore
from .jmc_browser import AgentBrowserError, export_jmc_status_with_agent_browser, extract_dashboard_options_with_agent_browser
from .jmc_status import JmcStatusError, parse_jmc_status, resolve_jmc_status
from .llm_insights import LlmInsightError, LlmInsightResult, generate_codex_cli_insights, generate_codex_insights
from .log_watcher import LogWatchTimeoutError, LogWatcher
from .models import AnalysisReport, LogObject, RunStatus
from .notifier import NotificationError, send_notification
from .oci_client import ObjectStorageService
from .reporting import write_reports


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Watch OCI Object Storage logs for JMC runs and classify failures.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    ui_parser = subparsers.add_parser("ui", help="Launch a local UI for JMC export and log analysis.")
    ui_parser.add_argument(
        "--config",
        default="examples/run-config.toml",
        help="Default config path to prefill in the UI (default: examples/run-config.toml).",
    )

    watch_parser = subparsers.add_parser("watch", help="Poll OCI Object Storage for a job log, analyze it, and notify.")
    watch_parser.add_argument("config", help="Path to the TOML config file.")

    list_parser = subparsers.add_parser("list-logs", help="List candidate log objects under the configured prefix.")
    list_parser.add_argument("config", help="Path to the TOML config file.")

    browser_parser = subparsers.add_parser(
        "jmc-browser-export",
        help="Use agent-browser on the JMC web page and export a status JSON artifact.",
    )
    browser_parser.add_argument("--job-id", required=True, help="JMC job identifier.")
    browser_parser.add_argument(
        "--customer-type",
        default=None,
        help="Customer/Tenant type from Dashboard (for example SYSTEM).",
    )
    browser_parser.add_argument(
        "--job-type",
        default=None,
        help="Job type from Dashboard job name (for example CopilotSetup).",
    )
    browser_parser.add_argument(
        "--run-id",
        default=None,
        help=(
            "Optional JMC run id (for example 17059). When provided, the tool opens Job Runs, verifies this run exists "
            "for the job, then opens incidents for that run and extracts Application ID / Run Id / Run Request Id."
        ),
    )
    browser_parser.add_argument(
        "--job-match",
        default=None,
        help="Optional text to identify the target row on list pages (for example exact job name shown in JMC table).",
    )
    browser_parser.add_argument(
        "--jmc-url",
        default="",
        help="JMC run details URL. Optional when --use-current-page is set.",
    )
    browser_parser.add_argument(
        "--monitor-url",
        default=None,
        help="Optional Monitor details URL for the same run. Used to extract Application ID / Run Request ID.",
    )
    browser_parser.add_argument(
        "--output-file",
        default=None,
        help="Where to write JMC status JSON (default: .jmc_dfs_agent/jmc_status/<job_id>.json).",
    )
    browser_parser.add_argument("--session", default="jmc", help="agent-browser session id (default: jmc).")
    browser_parser.add_argument("--session-name", default=None, help="Optional human-readable session name.")
    browser_parser.add_argument("--profile", default=None, help="Optional browser profile name.")
    browser_parser.add_argument(
        "--headed",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Force visible browser window (recommended for --manual-login).",
    )
    browser_parser.add_argument(
        "--auto-connect",
        action="store_true",
        help="Attach agent-browser to an already running Chrome/Chromium session.",
    )
    browser_parser.add_argument(
        "--tab-index",
        type=int,
        default=None,
        help="Optional tab index to switch to before extraction (useful with --use-current-page).",
    )
    browser_parser.add_argument(
        "--wait-seconds",
        type=int,
        default=90,
        help="Wait time for manual VPN/SSO/passkey login before status extraction (default: 90).",
    )
    browser_parser.add_argument(
        "--manual-login",
        action="store_true",
        help="Open headed browser for VPN/SSO/passkey login and auto-continue once page is ready (no Enter prompt).",
    )
    browser_parser.add_argument(
        "--use-current-page",
        action="store_true",
        help="Do not navigate to --jmc-url after login; extract data from the page currently open in the session.",
    )
    browser_parser.add_argument(
        "--screenshot-file",
        default=None,
        help="Optional screenshot output path for the JMC page.",
    )
    browser_parser.add_argument(
        "--page-text-file",
        default=None,
        help="Optional raw page text dump path for debugging status extraction.",
    )
    browser_parser.add_argument(
        "--monitor-page-text-file",
        default=None,
        help="Optional raw monitor-page text dump path (used with --monitor-url).",
    )
    browser_parser.add_argument(
        "--page-data-file",
        default=None,
        help=(
            "Optional structured page-data JSON path. Stores captured URL/title/text/html preview "
            "and extracted monitor fields."
        ),
    )

    options_parser = subparsers.add_parser(
        "jmc-browser-options",
        help="Use agent-browser on the JMC Dashboard page and extract available Customer/Job Type options.",
    )
    options_parser.add_argument(
        "--jmc-url",
        required=True,
        help="JMC dashboard URL.",
    )
    options_parser.add_argument(
        "--output-file",
        default=".jmc_dfs_agent/jmc_status/dashboard-options.json",
        help="Where to write extracted dashboard options JSON.",
    )
    options_parser.add_argument("--session", default="jmc", help="agent-browser session id (default: jmc).")
    options_parser.add_argument("--session-name", default=None, help="Optional human-readable session name.")
    options_parser.add_argument("--profile", default=None, help="Optional browser profile name.")
    options_parser.add_argument(
        "--headed",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Force visible browser window (recommended for --manual-login).",
    )
    options_parser.add_argument(
        "--auto-connect",
        action="store_true",
        help="Attach agent-browser to an already running Chrome/Chromium session.",
    )
    options_parser.add_argument(
        "--tab-index",
        type=int,
        default=None,
        help="Optional tab index to switch to before extraction (useful with --use-current-page).",
    )
    options_parser.add_argument(
        "--wait-seconds",
        type=int,
        default=90,
        help="Wait time for manual VPN/SSO/passkey login before extraction (default: 90).",
    )
    options_parser.add_argument(
        "--manual-login",
        action="store_true",
        help="Open headed browser for VPN/SSO/passkey login and auto-continue once page is ready (no Enter prompt).",
    )
    options_parser.add_argument(
        "--use-current-page",
        action="store_true",
        help="Do not navigate to --jmc-url; extract options from the current page in the session.",
    )

    analyze_parser = subparsers.add_parser("analyze-file", help="Analyze a local log file without OCI access.")
    analyze_parser.add_argument("file", help="Path to the local log file.")
    analyze_parser.add_argument("--job-id", required=True, help="Job identifier to include in the report.")
    analyze_parser.add_argument("--owner-email", required=True, help="Email address used in the report output.")
    analyze_parser.add_argument(
        "--jmc-status",
        help="Optional JMC terminal status override (success/failed/unknown). If provided, this is treated as the source of truth.",
    )
    analyze_parser.add_argument(
        "--jmc-status-file",
        help="Optional file path (json/toml/text) that contains JMC status. Used only when --jmc-status is not set.",
    )
    analyze_parser.add_argument(
        "--jmc-status-key",
        default="status",
        help="Dot-path key for JSON/TOML JMC status files (default: status).",
    )
    analyze_parser.add_argument(
        "--report-root",
        default=".jmc_dfs_agent/reports",
        help="Directory where text and HTML reports should be written.",
    )

    analyze_run_parser = subparsers.add_parser(
        "analyze-jmc-run",
        help="Use JMC export JSON run_request_id to download logs from OCI bucket and analyze them.",
    )
    analyze_run_parser.add_argument("config", help="Path to the TOML config file.")
    analyze_run_parser.add_argument(
        "jmc_export_file",
        help="Path to JSON produced by jmc-browser-export (contains monitor.run_request_id).",
    )
    analyze_run_parser.add_argument(
        "--bucket",
        default=None,
        help="Optional Object Storage bucket override (default: [run].bucket from config).",
    )
    analyze_run_parser.add_argument(
        "--namespace",
        default=None,
        help="Optional namespace override (default: [run].namespace or OCI namespace lookup).",
    )
    analyze_run_parser.add_argument("--job-id", default=None, help="Optional job-id override.")
    analyze_run_parser.add_argument("--owner-email", default=None, help="Optional owner-email override.")
    analyze_run_parser.add_argument(
        "--report-root",
        default=None,
        help="Optional report root override (default: [watch].report_root from config).",
    )
    analyze_run_parser.add_argument(
        "--insights",
        choices=["off", "codex", "codex-cli"],
        default=None,
        help="Optional insights mode override (default: [insights].mode).",
    )
    analyze_run_parser.add_argument(
        "--insights-model",
        default=None,
        help="Optional Codex model override (default: [insights].model).",
    )
    analyze_run_parser.add_argument(
        "--insights-max-chunk-chars",
        type=int,
        default=None,
        help="Optional chunk size override for Codex insights (default: [insights].max_chunk_chars).",
    )
    analyze_run_parser.add_argument(
        "--insights-max-chunks",
        type=int,
        default=None,
        help="Optional max chunk count override for Codex insights (default: [insights].max_chunks).",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "ui":
        return run_ui(args.config)
    if args.command == "watch":
        return run_watch(args.config)
    if args.command == "list-logs":
        return run_list_logs(args.config)
    if args.command == "jmc-browser-export":
        return run_jmc_browser_export(
            job_id=args.job_id,
            customer_type=args.customer_type,
            job_type=args.job_type,
            run_id=args.run_id,
            job_match_text=args.job_match,
            jmc_url=args.jmc_url,
            monitor_url=args.monitor_url,
            output_file=args.output_file,
            session=args.session,
            session_name=args.session_name,
            profile=args.profile,
            auto_connect=args.auto_connect,
            tab_index=args.tab_index,
            headed=args.headed,
            wait_seconds=args.wait_seconds,
            manual_login=args.manual_login,
            use_current_page=args.use_current_page,
            screenshot_file=args.screenshot_file,
            page_text_file=args.page_text_file,
            monitor_page_text_file=args.monitor_page_text_file,
            page_data_file=args.page_data_file,
        )
    if args.command == "jmc-browser-options":
        return run_jmc_browser_options(
            jmc_url=args.jmc_url,
            output_file=args.output_file,
            session=args.session,
            session_name=args.session_name,
            profile=args.profile,
            auto_connect=args.auto_connect,
            tab_index=args.tab_index,
            headed=args.headed,
            wait_seconds=args.wait_seconds,
            manual_login=args.manual_login,
            use_current_page=args.use_current_page,
        )
    if args.command == "analyze-file":
        return run_analyze_file(
            args.file,
            args.job_id,
            args.owner_email,
            args.report_root,
            args.jmc_status,
            args.jmc_status_file,
            args.jmc_status_key,
        )
    if args.command == "analyze-jmc-run":
        return run_analyze_jmc_run(
            config_path=args.config,
            jmc_export_file=args.jmc_export_file,
            bucket_override=args.bucket,
            namespace_override=args.namespace,
            job_id_override=args.job_id,
            owner_email_override=args.owner_email,
            report_root_override=args.report_root,
            insights_mode_override=args.insights,
            insights_model_override=args.insights_model,
            insights_max_chunk_chars_override=args.insights_max_chunk_chars,
            insights_max_chunks_override=args.insights_max_chunks,
        )
    parser.error(f"Unsupported command: {args.command}")
    return 2


def run_watch(config_path: str) -> int:
    app_config = load_app_config(config_path)
    service = ObjectStorageService.create(app_config.oci)
    watcher = LogWatcher(service=service, watch=app_config.watch)
    try:
        jmc_status, jmc_status_source = resolve_jmc_status(app_config.jmc)
    except JmcStatusError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    try:
        log_object = watcher.wait_for_log(app_config.run)
    except LogWatchTimeoutError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    local_log = watcher.download(app_config.run, log_object)
    report = analyze_log_file(
        local_log,
        job_id=app_config.run.job_id,
        owner_email=app_config.run.owner_email,
        log_object=log_object,
        jmc_status=jmc_status,
        jmc_status_source=jmc_status_source,
        max_bytes=app_config.watch.max_log_bytes,
    )
    report_paths = write_reports(report, app_config.watch)

    history = HistoryStore(app_config.watch.state_db_path)
    try:
        history.record_report(report, report_paths)
    finally:
        history.close()

    send_notification(report, app_config.notify)
    print(f"Text report: {report_paths['text']}")
    print(f"HTML report: {report_paths['html']}")
    return 0 if report.status == "success" else 1


def run_ui(default_config_path: str) -> int:
    try:
        from .ui import launch_ui
    except Exception as exc:
        print(f"Unable to load UI module: {exc}", file=sys.stderr)
        return 2
    return launch_ui(default_config_path)


def run_list_logs(config_path: str) -> int:
    app_config = load_app_config(config_path)
    service = ObjectStorageService.create(app_config.oci)
    watcher = LogWatcher(service=service, watch=app_config.watch)
    namespace = app_config.run.namespace or service.get_namespace()
    candidates = watcher.find_candidates(namespace, app_config.run)
    if not candidates:
        print("No candidate log objects found.")
        return 1
    for item in candidates:
        modified = item.time_modified.isoformat() if item.time_modified else "unknown"
        print(f"{modified}  {item.size:>10}  {item.name}")
    return 0


def run_jmc_browser_export(
    *,
    job_id: str,
    customer_type: str | None,
    job_type: str | None,
    run_id: str | None,
    job_match_text: str | None,
    jmc_url: str,
    monitor_url: str | None,
    output_file: str | None,
    session: str,
    session_name: str | None,
    profile: str | None,
    auto_connect: bool,
    tab_index: int | None,
    headed: bool | None,
    wait_seconds: int,
    manual_login: bool,
    use_current_page: bool,
    screenshot_file: str | None,
    page_text_file: str | None,
    monitor_page_text_file: str | None,
    page_data_file: str | None,
) -> int:
    destination = output_file or str(Path(".jmc_dfs_agent/jmc_status") / f"{job_id}.json")
    page_data_destination = page_data_file or str(Path(".jmc_dfs_agent/jmc_status") / f"{job_id}.page-data.json")
    print(
        "[jmc-browser-export] mode: "
        f"auto_connect={auto_connect} manual_login={manual_login} "
        f"headed={headed} use_current_page={use_current_page}"
    )
    try:
        result = export_jmc_status_with_agent_browser(
            job_id=job_id,
            customer_type=customer_type,
            job_type=job_type,
            run_id=run_id,
            job_match_text=job_match_text,
            jmc_url=jmc_url,
            monitor_url=monitor_url,
            output_file=destination,
            session=session,
            session_name=session_name,
            profile=profile,
            auto_connect=auto_connect,
            tab_index=tab_index,
            headed=headed,
            wait_seconds=wait_seconds,
            manual_login=manual_login,
            use_current_page=use_current_page,
            screenshot_file=screenshot_file,
            page_text_file=page_text_file,
            monitor_page_text_file=monitor_page_text_file,
            page_data_file=page_data_destination,
        )
    except AgentBrowserError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    status_text = result.status.value.upper() if result.status else "UNKNOWN"
    print(f"JMC Status: {status_text}")
    if result.page_url:
        print(f"Captured Page URL: {result.page_url}")
    if result.page_title:
        print(f"Captured Page Title: {result.page_title}")
    if result.run_id:
        print(f"Run ID: {result.run_id}")
    if result.job_run_id:
        print(f"Job Run ID: {result.job_run_id}")
    if result.application_id:
        print(f"Application ID: {result.application_id}")
    if result.dataflow_run_id:
        print(f"Dataflow Run ID: {result.dataflow_run_id}")
    if result.run_request_id:
        print(f"Run Request ID: {result.run_request_id}")
    if result.log_path_hint:
        print(f"Log Path Hint: {result.log_path_hint}")
    print(f"Status file: {result.output_file}")
    if result.page_data_file:
        print(f"Page data: {result.page_data_file}")
    if result.screenshot_file:
        print(f"Screenshot: {result.screenshot_file}")
    return 0


def run_jmc_browser_options(
    *,
    jmc_url: str,
    output_file: str,
    session: str,
    session_name: str | None,
    profile: str | None,
    auto_connect: bool,
    tab_index: int | None,
    headed: bool | None,
    wait_seconds: int,
    manual_login: bool,
    use_current_page: bool,
) -> int:
    print(
        "[jmc-browser-options] mode: "
        f"auto_connect={auto_connect} manual_login={manual_login} "
        f"headed={headed} use_current_page={use_current_page}"
    )
    try:
        result = extract_dashboard_options_with_agent_browser(
            jmc_url=jmc_url,
            output_file=output_file,
            session=session,
            session_name=session_name,
            profile=profile,
            auto_connect=auto_connect,
            tab_index=tab_index,
            headed=headed,
            wait_seconds=wait_seconds,
            manual_login=manual_login,
            use_current_page=use_current_page,
        )
    except AgentBrowserError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    print(f"Customers found: {len(result.customers)}")
    if result.customers:
        print("Customer options: " + ", ".join(result.customers))
    else:
        print("Customer options: none detected from Dashboard filter dropdown.")
    print(f"Job Types found: {len(result.job_types)}")
    if result.job_types:
        print("Job Type options: " + ", ".join(result.job_types))
    else:
        print("Job Type options: none detected from Dashboard filter dropdown.")
    if result.page_url:
        print(f"Captured Page URL: {result.page_url}")
    if result.page_title:
        print(f"Captured Page Title: {result.page_title}")
    print(f"Options file: {result.output_file}")
    return 0


def run_analyze_file(
    file_path: str,
    job_id: str,
    owner_email: str,
    report_root: str,
    jmc_status_text: str | None,
    jmc_status_file: str | None,
    jmc_status_key: str,
) -> int:
    watch = WatchConfig(report_root=report_root)
    try:
        jmc_status, jmc_status_source = _resolve_analyze_file_jmc_status(jmc_status_text, jmc_status_file, jmc_status_key)
    except JmcStatusError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    report = analyze_log_file(
        file_path,
        job_id=job_id,
        owner_email=owner_email,
        jmc_status=jmc_status,
        jmc_status_source=jmc_status_source,
    )
    report_paths = write_reports(report, watch)
    print(f"Text report: {report_paths['text']}")
    print(f"HTML report: {report_paths['html']}")
    return 0 if report.status == "success" else 1


def _resolve_analyze_file_jmc_status(
    jmc_status_text: str | None,
    jmc_status_file: str | None,
    jmc_status_key: str,
) -> tuple[RunStatus | None, str | None]:
    if jmc_status_text:
        parsed = parse_jmc_status(jmc_status_text)
        if parsed is None:
            raise JmcStatusError(f"Unsupported JMC status value: {jmc_status_text!r}")
        return parsed, "cli --jmc-status"
    if not jmc_status_file:
        return None, None
    return resolve_jmc_status(JmcConfig(status_file=jmc_status_file, status_key=jmc_status_key))


def run_analyze_jmc_run(
    *,
    config_path: str,
    jmc_export_file: str,
    bucket_override: str | None,
    namespace_override: str | None,
    job_id_override: str | None,
    owner_email_override: str | None,
    report_root_override: str | None,
    insights_mode_override: str | None,
    insights_model_override: str | None,
    insights_max_chunk_chars_override: int | None,
    insights_max_chunks_override: int | None,
) -> int:
    _log_step("Loading app config")
    app_config = load_app_config(config_path)
    _log_step("Creating OCI Object Storage client")
    service = ObjectStorageService.create(app_config.oci)

    try:
        _log_step(f"Reading JMC export JSON: {jmc_export_file}")
        payload = _load_json_file(Path(jmc_export_file).expanduser().resolve())
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    run_request_id = _lookup_jmc_export_str(payload, "monitor.run_request_id")
    if not run_request_id:
        print(f"run_request_id is missing in JMC export file: {jmc_export_file}", file=sys.stderr)
        return 2
    prefix = _normalize_run_request_prefix(run_request_id)
    if not prefix:
        print(f"run_request_id is empty/invalid in JMC export file: {jmc_export_file}", file=sys.stderr)
        return 2

    bucket = (bucket_override or app_config.run.bucket).strip()
    if not bucket:
        print("Bucket is required. Set [run].bucket or pass --bucket.", file=sys.stderr)
        return 2

    namespace = (namespace_override or app_config.run.namespace or "").strip() or service.get_namespace()
    job_id = (
        (job_id_override or "").strip() or _lookup_jmc_export_str(payload, "job.id") or app_config.run.job_id
    )
    owner_email = (owner_email_override or app_config.run.owner_email).strip()
    jmc_status_text = _lookup_jmc_export_str(payload, "job.status")
    jmc_status = parse_jmc_status(jmc_status_text)
    jmc_status_source = f"jmc_export_file:{Path(jmc_export_file).expanduser().resolve()}:job.status"
    _log_step(f"Resolved run_request_id prefix: {prefix}")
    _log_step(f"Listing OCI objects under {namespace}/{bucket}/{prefix}")

    objects = _list_objects_for_prefix(service, namespace=namespace, bucket=bucket, prefix=prefix)
    if not objects:
        _log_step("No objects found under resolved prefix; generating JMC-only fallback report.")
        report = _build_missing_logs_report(
            job_id=job_id,
            owner_email=owner_email,
            bucket=bucket,
            prefix=prefix,
            reason=f"No objects found for prefix '{prefix}' in {namespace}/{bucket}.",
            jmc_status=jmc_status,
            jmc_status_source=jmc_status_source if jmc_status is not None else None,
            run_request_id=run_request_id,
        )
        report_watch = WatchConfig(
            report_root=report_root_override or app_config.watch.report_root,
            max_log_bytes=app_config.watch.max_log_bytes,
        )
        _log_step(f"Writing reports under {report_watch.report_root}")
        report_paths = write_reports(report, report_watch)
        _log_step(f"Sending notification using mode={app_config.notify.mode}")
        try:
            delivery = send_notification(report, app_config.notify)
            _log_step(f"Notification delivered via {delivery}")
        except NotificationError as exc:
            print(f"Notification failed: {exc}", file=sys.stderr)
            return 2
        print(f"Resolved prefix: {prefix}")
        print(f"Text report: {report_paths['text']}")
        print(f"HTML report: {report_paths['html']}")
        return 0 if report.status == "success" else 1
    _log_step(f"Found {len(objects)} object(s) under prefix")

    selected_for_download = _select_logs_for_download(objects)
    if not selected_for_download:
        _log_step("Objects exist, but no log-like file was detected; generating JMC-only fallback report.")
        report = _build_missing_logs_report(
            job_id=job_id,
            owner_email=owner_email,
            bucket=bucket,
            prefix=prefix,
            reason=(
                "Objects were found, but no log-like file detected "
                "(.log/.txt/.out/.err/.gz)."
            ),
            jmc_status=jmc_status,
            jmc_status_source=jmc_status_source if jmc_status is not None else None,
            run_request_id=run_request_id,
        )
        report_watch = WatchConfig(
            report_root=report_root_override or app_config.watch.report_root,
            max_log_bytes=app_config.watch.max_log_bytes,
        )
        _log_step(f"Writing reports under {report_watch.report_root}")
        report_paths = write_reports(report, report_watch)
        _log_step(f"Sending notification using mode={app_config.notify.mode}")
        try:
            delivery = send_notification(report, app_config.notify)
            _log_step(f"Notification delivered via {delivery}")
        except NotificationError as exc:
            print(f"Notification failed: {exc}", file=sys.stderr)
            return 2
        print(f"Resolved prefix: {prefix}")
        print(f"Text report: {report_paths['text']}")
        print(f"HTML report: {report_paths['html']}")
        return 0 if report.status == "success" else 1
    _log_step(
        "Selected log object(s): " + ", ".join(item.name for item in selected_for_download)
    )

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    download_root = Path(app_config.watch.download_root).expanduser() / job_id / "run-request-id" / timestamp
    downloaded: list[tuple[LogObject, Path]] = []
    for item in selected_for_download:
        target = download_root / item.name
        _log_step(f"Downloading {item.name} to {target}")
        local_log = service.download_object(namespace, bucket, item.name, target)
        item.local_path = local_log
        downloaded.append((item, local_log))

    primary_log_object = _choose_log_object([item for item, _ in downloaded])
    if primary_log_object is None:
        primary_log_object = downloaded[0][0]
    local_log = primary_log_object.local_path or downloaded[0][1]

    combined_text = _build_combined_log_text(downloaded, max_bytes=app_config.watch.max_log_bytes)
    if combined_text:
        report = analyze_log_text(
            combined_text,
            job_id=job_id,
            owner_email=owner_email,
            log_object=primary_log_object,
            jmc_status=jmc_status,
            jmc_status_source=jmc_status_source if jmc_status is not None else None,
        )
        report.notes.append(
            "Analyzed combined logs: " + ", ".join(item.name for item, _ in downloaded)
        )
    else:
        report = analyze_log_file(
            local_log,
            job_id=job_id,
            owner_email=owner_email,
            log_object=primary_log_object,
            jmc_status=jmc_status,
            jmc_status_source=jmc_status_source if jmc_status is not None else None,
            max_bytes=app_config.watch.max_log_bytes,
        )

    insights_config = _resolve_insights_config(
        app_config.insights,
        mode_override=insights_mode_override,
        model_override=insights_model_override,
        max_chunk_chars_override=insights_max_chunk_chars_override,
        max_chunks_override=insights_max_chunks_override,
    )
    if insights_config.mode == "codex":
        full_text = _build_combined_log_text(downloaded, max_bytes=None)
        _log_step(
            f"Running Codex insights using model={insights_config.model} "
            f"chunk_chars={insights_config.max_chunk_chars} max_chunks={insights_config.max_chunks}"
        )
        try:
            llm_insight = generate_codex_insights(
                full_text,
                model=insights_config.model,
                max_chunk_chars=insights_config.max_chunk_chars,
                max_chunks=insights_config.max_chunks,
                timeout_seconds=insights_config.timeout_seconds,
                api_key_env=insights_config.api_key_env,
                api_key_file=insights_config.api_key_file,
                api_base=insights_config.api_base,
                log=_log_step,
            )
            _augment_report_with_llm_insights(report, llm_insight)
        except LlmInsightError as exc:
            report.notes.append(f"Codex insights unavailable: {exc}")
            _log_step(f"Codex insights skipped: {exc}")
    elif insights_config.mode == "codex-cli":
        full_text = _build_combined_log_text(downloaded, max_bytes=None)
        _log_step(
            f"Running Codex CLI insights using model={insights_config.model} "
            f"chunk_chars={insights_config.max_chunk_chars} max_chunks={insights_config.max_chunks}"
        )
        try:
            llm_insight = generate_codex_cli_insights(
                full_text,
                model=insights_config.model,
                max_chunk_chars=insights_config.max_chunk_chars,
                max_chunks=insights_config.max_chunks,
                timeout_seconds=insights_config.timeout_seconds,
                codex_cli_binary=insights_config.codex_cli_binary,
                log=_log_step,
            )
            _augment_report_with_llm_insights(report, llm_insight)
        except LlmInsightError as exc:
            report.notes.append(f"Codex CLI insights unavailable: {exc}")
            _log_step(f"Codex CLI insights skipped: {exc}")
    _log_step(f"Analysis complete: status={report.status.upper()} confidence={report.confidence:.2f}")

    report_watch = WatchConfig(
        report_root=report_root_override or app_config.watch.report_root,
        max_log_bytes=app_config.watch.max_log_bytes,
    )
    _log_step(f"Writing reports under {report_watch.report_root}")
    report_paths = write_reports(report, report_watch)

    _log_step(f"Sending notification using mode={app_config.notify.mode}")
    try:
        delivery = send_notification(report, app_config.notify)
        _log_step(f"Notification delivered via {delivery}")
    except NotificationError as exc:
        print(f"Notification failed: {exc}", file=sys.stderr)
        return 2

    print(f"Resolved prefix: {prefix}")
    print("Selected log object(s): " + ", ".join(item.name for item, _ in downloaded))
    print("Downloaded log file(s):")
    for _, path in downloaded:
        print(f"- {path}")
    print(f"Text report: {report_paths['text']}")
    print(f"HTML report: {report_paths['html']}")
    return 0 if report.status == "success" else 1


def _load_json_file(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ValueError(f"File not found: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON file: {path}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"Expected JSON object at root: {path}")
    return payload


def _lookup_jmc_export_str(payload: dict[str, Any], key: str) -> str | None:
    current: Any = payload
    for part in key.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
            continue
        return None
    if current is None:
        return None
    text = str(current).strip()
    return text or None


def _normalize_run_request_prefix(value: str) -> str:
    return (value or "").strip().strip("/")


def _list_objects_for_prefix(
    service: ObjectStorageService,
    *,
    namespace: str,
    bucket: str,
    prefix: str,
) -> list[LogObject]:
    prefixes = [prefix] if prefix.endswith("/") else [prefix, f"{prefix}/"]
    seen: set[str] = set()
    result: list[LogObject] = []
    for item_prefix in prefixes:
        for item in service.list_objects(namespace, bucket, item_prefix):
            if item.name in seen:
                continue
            seen.add(item.name)
            result.append(item)
    return result


def _choose_log_object(objects: list[LogObject]) -> LogObject | None:
    if not objects:
        return None

    def score(item: LogObject) -> tuple[int, float, int]:
        name_lower = item.name.lower()
        filename = Path(item.name).name.lower()
        score_value = 0
        if filename.endswith(".log") or filename.endswith(".log.gz"):
            score_value += 50
        elif filename.endswith(".out") or filename.endswith(".err"):
            score_value += 40
        elif filename.endswith(".txt"):
            score_value += 25
        elif filename.endswith(".gz"):
            score_value += 20
        else:
            score_value -= 40

        if "stderr" in name_lower:
            score_value += 24
        if "stdout" in name_lower:
            score_value += 20
        if "driver" in name_lower:
            score_value += 8

        modified = item.time_modified.timestamp() if item.time_modified else 0.0
        return (score_value, modified, item.size)

    filtered = [item for item in objects if score(item)[0] > 0]
    if not filtered:
        return None
    return max(filtered, key=score)


def _select_logs_for_download(objects: list[LogObject]) -> list[LogObject]:
    primary = _choose_log_object(objects)
    if primary is None:
        return []

    def by_name_token(token: str) -> LogObject | None:
        token_lower = token.lower()
        candidates = [item for item in objects if token_lower in item.name.lower()]
        return _choose_log_object(candidates) if candidates else None

    stderr_obj = by_name_token("stderr")
    stdout_obj = by_name_token("stdout")

    selected: list[LogObject] = []
    for item in (stderr_obj, stdout_obj, primary):
        if item is None:
            continue
        if any(existing.name == item.name for existing in selected):
            continue
        selected.append(item)
    return selected


def _build_combined_log_text(downloaded: list[tuple[LogObject, Path]], *, max_bytes: int | None) -> str:
    if not downloaded:
        return ""
    if len(downloaded) == 1:
        return read_log_text(downloaded[0][1], max_bytes=max_bytes)

    per_file_limit: int | None = None
    if max_bytes and max_bytes > 0:
        per_file_limit = max(200_000, max_bytes // len(downloaded))

    parts: list[str] = []
    for item, path in downloaded:
        parts.append(f"===== BEGIN {item.name} =====")
        parts.append(read_log_text(path, max_bytes=per_file_limit))
        parts.append(f"===== END {item.name} =====")
    return "\n".join(parts)


def _log_step(message: str) -> None:
    print(f"[analyze-jmc-run] {message}")


def _resolve_insights_config(
    base: InsightsConfig,
    *,
    mode_override: str | None,
    model_override: str | None,
    max_chunk_chars_override: int | None,
    max_chunks_override: int | None,
) -> InsightsConfig:
    mode_value = (mode_override or base.mode).strip().lower()
    if mode_value not in {"off", "codex", "codex-cli"}:
        mode_value = "off"
    max_chunk_chars = max_chunk_chars_override if max_chunk_chars_override is not None else base.max_chunk_chars
    max_chunks = max_chunks_override if max_chunks_override is not None else base.max_chunks
    return InsightsConfig(
        mode=mode_value,
        model=(model_override or base.model).strip() or base.model,
        max_chunk_chars=max(5_000, int(max_chunk_chars)),
        max_chunks=max(1, int(max_chunks)),
        timeout_seconds=base.timeout_seconds,
        codex_cli_binary=base.codex_cli_binary,
        api_key_env=base.api_key_env,
        api_key_file=base.api_key_file,
        api_base=base.api_base,
    )


def _augment_report_with_llm_insights(report: AnalysisReport, insight: LlmInsightResult) -> None:
    report.notes.append(insight.summary)
    if insight.root_cause:
        report.notes.append(f"Codex root cause hypothesis: {insight.root_cause}")
    if insight.evidence_lines:
        report.notes.append("Codex evidence lines:")
        report.notes.extend(f"- {line}" for line in insight.evidence_lines[:5])
    for action in insight.fix_suggestions:
        if action not in report.suggested_actions:
            report.suggested_actions.append(action)


def _build_missing_logs_report(
    *,
    job_id: str,
    owner_email: str,
    bucket: str,
    prefix: str,
    reason: str,
    jmc_status: RunStatus | None,
    jmc_status_source: str | None,
    run_request_id: str | None,
) -> AnalysisReport:
    if jmc_status in {RunStatus.SUCCESS, RunStatus.FAILED}:
        status = jmc_status
        confidence = 0.92
        root_cause = (
            f"We could not fetch logs from Object Storage. Based on JMC, current job status is {jmc_status.upper()}."
        )
    else:
        status = RunStatus.UNKNOWN
        confidence = 0.45
        root_cause = (
            "We could not fetch logs from Object Storage, so job outcome could not be validated from logs."
        )

    notes = [
        reason,
        f"Bucket: {bucket}",
        f"Prefix: {prefix}",
        "We could not get the logs, so this status is based on JMC export data.",
        "If you want to know more about the issue, please check whether logs are being generated and retry analysis.",
    ]
    if run_request_id:
        notes.append(f"Run Request ID: {run_request_id}")
    if jmc_status_source:
        notes.append(f"JMC status source: {jmc_status_source}")

    suggested_actions = [
        "Verify Object Storage path and permissions for the run_request_id folder.",
        "Check JMC Monitor page status/details while logs are missing.",
        "If you want detailed root-cause analysis, confirm stderr/stdout logs are generated in bucket and retry.",
    ]
    if status == RunStatus.SUCCESS:
        suggested_actions = [
            "No immediate action required on runtime failure. Validate why logs were not persisted for this successful run.",
            *suggested_actions[:2],
        ]

    return AnalysisReport(
        job_id=job_id,
        owner_email=owner_email,
        status=status,
        root_cause=root_cause,
        confidence=confidence,
        suggested_actions=suggested_actions,
        notes=notes,
    )


if __name__ == "__main__":
    raise SystemExit(main())
