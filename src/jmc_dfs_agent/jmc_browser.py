from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import socket
import subprocess
import time
from typing import Callable
from urllib.parse import urlencode, urlparse, urlsplit, urlunsplit

from .jmc_status import parse_jmc_status
from .models import RunStatus


class AgentBrowserError(RuntimeError):
    """Raised when agent-browser automation fails."""


@dataclass(slots=True)
class AgentBrowserExportResult:
    status: RunStatus | None
    status_text: str | None
    status_line: str | None
    output_file: Path
    page_url: str | None = None
    page_title: str | None = None
    run_id: str | None = None
    job_run_id: str | None = None
    application_id: str | None = None
    dataflow_run_id: str | None = None
    run_request_id: str | None = None
    archive_uri: str | None = None
    log_path_hint: str | None = None
    screenshot_file: Path | None = None
    page_data_file: Path | None = None


@dataclass(slots=True)
class BrowserTab:
    index: int
    url: str | None = None
    title: str | None = None


@dataclass(slots=True)
class AgentBrowserDashboardOptionsResult:
    customers: list[str]
    job_types: list[str]
    output_file: Path
    page_url: str | None = None
    page_title: str | None = None


def export_jmc_status_with_agent_browser(
    *,
    job_id: str,
    customer_type: str | None = None,
    job_type: str | None = None,
    run_id: str | None = None,
    jmc_url: str,
    output_file: str | Path,
    job_match_text: str | None = None,
    monitor_url: str | None = None,
    session: str = "jmc",
    session_name: str | None = None,
    profile: str | None = None,
    auto_connect: bool = False,
    tab_index: int | None = None,
    headed: bool | None = None,
    wait_seconds: int = 90,
    manual_login: bool = False,
    use_current_page: bool = False,
    screenshot_file: str | Path | None = None,
    page_text_file: str | Path | None = None,
    monitor_page_text_file: str | Path | None = None,
    page_data_file: str | Path | None = None,
    command: str = "agent-browser",
) -> AgentBrowserExportResult:
    output_path = Path(output_file).expanduser().resolve()
    screenshot_path = Path(screenshot_file).expanduser().resolve() if screenshot_file else None
    page_data_path = Path(page_data_file).expanduser().resolve() if page_data_file else None

    if not jmc_url.strip() and not use_current_page:
        raise AgentBrowserError("JMC URL is required.")

    normalized_run_id = (run_id or "").strip() or None
    normalized_customer_type = (customer_type or "").strip() or None
    normalized_job_type = (job_type or "").strip() or None
    effective_job_match_text = (
        (job_match_text or "").strip()
        or _build_dashboard_job_match_text(
            job_id=job_id,
            customer_type=normalized_customer_type,
            job_type=normalized_job_type,
        )
    ) or None
    run_targets = _build_run_targets(
        run_id=normalized_run_id,
        customer_type=normalized_customer_type,
        job_type=normalized_job_type,
    )

    effective_headed = manual_login if headed is None else headed

    base_args = _agent_browser_base_args(
        session=session,
        session_name=session_name,
        profile=profile,
        auto_connect=auto_connect,
        headed=effective_headed,
    )
    if jmc_url.strip():
        _check_dns_preflight(jmc_url)
    if monitor_url:
        _check_dns_preflight(monitor_url)

    opened_target_before_wait = False
    if manual_login:
        # For private JMC hosts, allow user to finish VPN/SSO first.
        if not auto_connect:
            # Reset stale session state (for example old headless daemon) before opening login tab.
            _try_run_agent_browser(command, [*base_args, "close"])
            if not use_current_page and jmc_url.strip():
                _run_agent_browser(command, [*base_args, "open", jmc_url])
                opened_target_before_wait = True
            else:
                _run_agent_browser(command, [*base_args, "open", "about:blank"])
        elif not use_current_page and jmc_url.strip():
            # In auto-connect mode, explicitly open the target page in the attached browser session
            # so manual login can happen on the intended JMC host.
            _run_agent_browser(command, [*base_args, "open", jmc_url])
            opened_target_before_wait = True
        timeout_seconds = max(1, wait_seconds)
        if use_current_page:
            print(f"Waiting up to {timeout_seconds}s for VPN/SSO/passkey login and JMC page readiness...")
        else:
            print(f"Waiting up to {timeout_seconds}s for VPN/SSO/passkey login in opened JMC page...")
        _wait_for_snapshot(
            command=command,
            base_args=base_args,
            condition=lambda snap: _snapshot_is_login_ready(snap, jmc_url=jmc_url),
            timeout_seconds=timeout_seconds,
        )
    elif wait_seconds > 0 and not auto_connect:
        print(f"Waiting {wait_seconds}s for manual login in browser...")
        time.sleep(wait_seconds)
    elif auto_connect and wait_seconds > 0:
        print("Auto-connect mode enabled: skipping manual-login sleep.")

    resolved_monitor_url = monitor_url
    preloaded_monitor_snapshot: dict[str, str] | None = None
    if normalized_run_id:
        # 1) Open dashboard/home.
        _run_agent_browser(command, [*base_args, "open", jmc_url])

        # 2) Try clicking the job from dashboard using the user-provided job string (for example SYSTEM.CopilotSetup.3001).
        _try_apply_dashboard_filters(
            command=command,
            base_args=base_args,
            customer_type=normalized_customer_type,
            job_type=normalized_job_type,
        )
        dashboard_targets = _dashboard_job_targets(
            job_id=job_id,
            job_match_text=effective_job_match_text,
            customer_type=normalized_customer_type,
            job_type=normalized_job_type,
        )
        clicked_dashboard_job = _click_dashboard_job(command, base_args, dashboard_targets)
        if clicked_dashboard_job:
            _wait_for_snapshot(
                command=command,
                base_args=base_args,
                condition=lambda snap: (
                    "jobruns" in (snap.get("url", "").lower())
                    or "job runs" in (snap.get("text", "").lower())
                ),
                timeout_seconds=20,
            )
        else:
            # Fallback to deterministic URL when dashboard click cannot be resolved.
            job_runs_url = _build_jmc_subpage_url(
                jmc_url,
                "jmc/jobruns;name=Job%20Runs",
                {"job": job_id},
            )
            _run_agent_browser(command, [*base_args, "open", job_runs_url])

        # 3) Verify run is visible on Job Runs page.
        job_runs_snapshot, job_runs_text = _wait_for_job_run_presence(
            command=command,
            base_args=base_args,
            job_id=job_id,
            run_id=normalized_run_id,
            run_targets=run_targets,
        )
        if not _job_run_present_in_page_text(
            job_runs_text,
            job_id=job_id,
            run_id=normalized_run_id,
            run_targets=run_targets,
        ):
            raise AgentBrowserError(
                f"Run ID '{normalized_run_id}' for job '{job_id}' was not found on the JMC Job Runs page."
            )

        job_run_param = _extract_jobrun_param_for_run_id(command, base_args, run_targets)

        # 4) Click target run row by run-id.
        if not _click_run_row_for_run_id(command, base_args, run_targets):
            raise AgentBrowserError(
                f"Run ID '{normalized_run_id}' was found on Job Runs page but could not be clicked."
            )

        # 5) Wait for incidents/log page.
        incidents_snapshot = _wait_for_snapshot(
            command=command,
            base_args=base_args,
            condition=_snapshot_is_incidents_page,
            timeout_seconds=30,
        )

        if not _snapshot_is_incidents_page(incidents_snapshot):
            fallback_jobrun = job_run_param or normalized_run_id
            fallback_incidents_url = _build_jmc_subpage_url(
                jmc_url,
                "jmc/incidents",
                {"job": job_id, "jobrun": fallback_jobrun},
            )
            _run_agent_browser(command, [*base_args, "open", fallback_incidents_url])
            incidents_snapshot = _wait_for_snapshot(
                command=command,
                base_args=base_args,
                condition=_snapshot_is_incidents_page,
                timeout_seconds=20,
            )
        preloaded_monitor_snapshot = incidents_snapshot

        # Use the selected run's monitor/incidents page as primary status source.
        page_snapshot = incidents_snapshot
        page_text = page_snapshot.get("text", "")
        status, status_text, status_line = infer_jmc_status_from_page_text(
            page_text,
            job_id=job_id,
            job_match_text=effective_job_match_text or normalized_run_id,
        )
        if page_text_file is not None:
            page_text_path = Path(page_text_file).expanduser().resolve()
            page_text_path.parent.mkdir(parents=True, exist_ok=True)
            page_text_path.write_text(page_text, encoding="utf-8")
        resolved_monitor_url = incidents_snapshot.get("url") or _build_jmc_subpage_url(
            jmc_url,
            "jmc/incidents",
            {"job": job_id, "jobrun": job_run_param or normalized_run_id},
        )
    else:
        if not use_current_page and not opened_target_before_wait:
            _run_agent_browser(command, [*base_args, "open", jmc_url])
        elif tab_index is not None:
            _switch_tab(command, base_args, tab_index)

        page_snapshot = _capture_page_snapshot(command, base_args)
        page_text = page_snapshot.get("text", "")
        status, status_text, status_line = infer_jmc_status_from_page_text(
            page_text,
            job_id=job_id,
            job_match_text=effective_job_match_text,
        )
        if use_current_page and jmc_url.strip() and _snapshot_needs_recovery(page_snapshot, status):
            # Recovery path: if current page is unusable, attempt opening the provided JMC URL once.
            try:
                _run_agent_browser(command, [*base_args, "open", jmc_url])
                page_snapshot = _capture_page_snapshot(command, base_args)
                page_text = page_snapshot.get("text", "")
                status, status_text, status_line = infer_jmc_status_from_page_text(
                    page_text,
                    job_id=job_id,
                    job_match_text=effective_job_match_text,
                )
            except AgentBrowserError:
                # Continue with tab-scanning fallback and final explicit error handling.
                pass
        recovered = _recover_snapshot_from_tabs(
            command=command,
            base_args=base_args,
            jmc_url=jmc_url,
            job_id=job_id,
            job_match_text=effective_job_match_text,
            current_snapshot=page_snapshot,
            current_status=status,
            current_tab_index=tab_index,
        )
        if recovered is not None:
            page_snapshot = recovered
            page_text = page_snapshot.get("text", "")
            status, status_text, status_line = infer_jmc_status_from_page_text(
                page_text,
                job_id=job_id,
                job_match_text=effective_job_match_text,
            )

    if _is_blank_page_snapshot(page_snapshot):
        url = page_snapshot.get("url") or "unknown"
        title = page_snapshot.get("title") or "unknown"
        raise AgentBrowserError(
            "agent-browser captured a blank page (likely about:blank or wrong tab/session). "
            f"Captured page url={url!r}, title={title!r}. "
            "Open the target JMC page inside the same agent-browser session window, then retry. "
            "Tip: use --auto-connect and optionally --tab-index to target the right browser tab."
        )

    monitor_details = extract_monitor_details_from_page_text(page_text)
    monitor_snapshot: dict[str, str] | None = None
    monitor_text: str | None = None

    if page_text_file is not None:
        page_text_path = Path(page_text_file).expanduser().resolve()
        page_text_path.parent.mkdir(parents=True, exist_ok=True)
        page_text_path.write_text(page_text, encoding="utf-8")

    if resolved_monitor_url:
        if preloaded_monitor_snapshot is None:
            _run_agent_browser(command, [*base_args, "open", resolved_monitor_url])
            monitor_snapshot = _capture_page_snapshot(command, base_args)
        else:
            monitor_snapshot = preloaded_monitor_snapshot
        monitor_main_text = monitor_snapshot.get("text", "")
        monitor_main_status, monitor_main_status_text, monitor_main_status_line = infer_jmc_status_from_page_text(
            monitor_main_text,
            job_id=job_id,
            job_match_text=effective_job_match_text or normalized_run_id,
        )
        if normalized_run_id:
            _try_open_job_step_details_modal(command, base_args, monitor_snapshot)
            monitor_snapshot = _capture_page_snapshot(command, base_args)
        monitor_text = monitor_snapshot.get("text", "")
        if normalized_run_id:
            monitor_snapshot, monitor_text = _search_application_id_in_step_logs(
                command=command,
                base_args=base_args,
                snapshot=monitor_snapshot,
            )
        monitor_status, monitor_status_text, monitor_status_line = infer_jmc_status_from_page_text(
            monitor_text,
            job_id=job_id,
            job_match_text=effective_job_match_text or normalized_run_id,
        )
        monitor_details = _merge_monitor_details(monitor_details, extract_monitor_details_from_page_text(monitor_text))
        if normalized_run_id and not monitor_details.get("job_run_id"):
            monitor_details["job_run_id"] = normalized_run_id

        if monitor_page_text_file is not None:
            monitor_page_text_path = Path(monitor_page_text_file).expanduser().resolve()
            monitor_page_text_path.parent.mkdir(parents=True, exist_ok=True)
            monitor_page_text_path.write_text(monitor_text, encoding="utf-8")

        # For run-specific flow, keep status from the main monitor page only
        # (not from step-log/application-log modal content).
        if normalized_run_id and monitor_main_status is not None:
            status = monitor_main_status
            status_text = monitor_main_status_text
            status_line = monitor_main_status_line
        elif status is None and monitor_status is not None:
            status = monitor_status
            status_text = monitor_status_text
            status_line = monitor_status_line

    log_path_hint = _build_log_path_hint(
        application_id=monitor_details.get("application_id"),
        dataflow_run_id=monitor_details.get("dataflow_run_id"),
        run_request_id=monitor_details.get("run_request_id"),
        archive_uri=monitor_details.get("archive_uri"),
    )

    if screenshot_path is not None:
        screenshot_path.parent.mkdir(parents=True, exist_ok=True)
        _run_agent_browser(command, [*base_args, "screenshot", str(screenshot_path)])

    payload = {
        "job": {
            "id": job_id,
            "status": status.value if status else "UNKNOWN",
            "status_text": status_text,
            "status_hint_line": status_line,
            "job_match_text": effective_job_match_text,
            "customer_type": normalized_customer_type,
            "job_type": normalized_job_type,
            "run_id": normalized_run_id,
            "url": jmc_url,
            "monitor_url": resolved_monitor_url,
            "captured_page_url": page_snapshot.get("url"),
            "captured_page_title": page_snapshot.get("title"),
            "source": "agent-browser",
            "captured_at": datetime.now(timezone.utc).isoformat(),
        }
    }
    payload["monitor"] = {
        "job_run_id": monitor_details.get("job_run_id"),
        "application_id": monitor_details.get("application_id"),
        "dataflow_run_id": monitor_details.get("dataflow_run_id"),
        "run_request_id": monitor_details.get("run_request_id"),
        "archive_uri": monitor_details.get("archive_uri"),
        "log_path_hint": log_path_hint,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    if page_data_path is not None:
        page_data_payload = _build_page_data_payload(
            job_id=job_id,
            customer_type=normalized_customer_type,
            job_type=normalized_job_type,
            job_match_text=effective_job_match_text,
            jmc_url=jmc_url,
            monitor_url=resolved_monitor_url,
            page_snapshot=page_snapshot,
            page_text=page_text,
            monitor_snapshot=monitor_snapshot,
            monitor_text=monitor_text,
            status=status,
            status_text=status_text,
            status_line=status_line,
            run_id=normalized_run_id,
            monitor_details=monitor_details,
            log_path_hint=log_path_hint,
        )
        page_data_path.parent.mkdir(parents=True, exist_ok=True)
        page_data_path.write_text(json.dumps(page_data_payload, indent=2), encoding="utf-8")

    return AgentBrowserExportResult(
        status=status,
        status_text=status_text,
        status_line=status_line,
        output_file=output_path,
        page_url=page_snapshot.get("url"),
        page_title=page_snapshot.get("title"),
        run_id=normalized_run_id,
        job_run_id=monitor_details.get("job_run_id"),
        application_id=monitor_details.get("application_id"),
        dataflow_run_id=monitor_details.get("dataflow_run_id"),
        run_request_id=monitor_details.get("run_request_id"),
        archive_uri=monitor_details.get("archive_uri"),
        log_path_hint=log_path_hint,
        screenshot_file=screenshot_path,
        page_data_file=page_data_path,
    )


def extract_dashboard_options_with_agent_browser(
    *,
    jmc_url: str,
    output_file: str | Path,
    session: str = "jmc",
    session_name: str | None = None,
    profile: str | None = None,
    auto_connect: bool = False,
    tab_index: int | None = None,
    headed: bool | None = None,
    wait_seconds: int = 90,
    manual_login: bool = False,
    use_current_page: bool = False,
    command: str = "agent-browser",
) -> AgentBrowserDashboardOptionsResult:
    output_path = Path(output_file).expanduser().resolve()
    if not jmc_url.strip() and not use_current_page:
        raise AgentBrowserError("JMC URL is required.")

    effective_headed = manual_login if headed is None else headed
    base_args = _agent_browser_base_args(
        session=session,
        session_name=session_name,
        profile=profile,
        auto_connect=auto_connect,
        headed=effective_headed,
    )

    if jmc_url.strip():
        _check_dns_preflight(jmc_url)

    opened_target_before_wait = False
    if manual_login:
        if not auto_connect:
            _try_run_agent_browser(command, [*base_args, "close"])
            if not use_current_page and jmc_url.strip():
                _run_agent_browser(command, [*base_args, "open", jmc_url])
                opened_target_before_wait = True
            else:
                _run_agent_browser(command, [*base_args, "open", "about:blank"])
        elif not use_current_page and jmc_url.strip():
            _run_agent_browser(command, [*base_args, "open", jmc_url])
            opened_target_before_wait = True
        timeout_seconds = max(1, wait_seconds)
        if use_current_page:
            print(f"Waiting up to {timeout_seconds}s for VPN/SSO/passkey login and JMC page readiness...")
        else:
            print(f"Waiting up to {timeout_seconds}s for VPN/SSO/passkey login in opened JMC page...")
        _wait_for_snapshot(
            command=command,
            base_args=base_args,
            condition=lambda snap: _snapshot_is_login_ready(snap, jmc_url=jmc_url),
            timeout_seconds=timeout_seconds,
        )
    elif wait_seconds > 0 and not auto_connect:
        print(f"Waiting {wait_seconds}s for manual login in browser...")
        time.sleep(wait_seconds)
    elif auto_connect and wait_seconds > 0:
        print("Auto-connect mode enabled: skipping manual-login sleep.")

    if not use_current_page and not opened_target_before_wait:
        _run_agent_browser(command, [*base_args, "open", jmc_url])
    elif tab_index is not None:
        _switch_tab(command, base_args, tab_index)

    if not use_current_page and jmc_url.strip():
        dashboard_url = _build_jmc_subpage_url(jmc_url, "jmc/dashboard;name=dashboard", {})
        _run_agent_browser(command, [*base_args, "open", dashboard_url])
        _wait_for_snapshot(
            command=command,
            base_args=base_args,
            condition=lambda snap: _snapshot_has_dashboard_filters(snap),
            timeout_seconds=20,
        )

    page_snapshot = _capture_page_snapshot(command, base_args)
    if _is_blank_page_snapshot(page_snapshot):
        url = page_snapshot.get("url") or "unknown"
        title = page_snapshot.get("title") or "unknown"
        raise AgentBrowserError(
            "agent-browser captured a blank page (likely about:blank or wrong tab/session). "
            f"Captured page url={url!r}, title={title!r}. "
            "Open the target JMC page inside the same agent-browser session window, then retry."
        )

    customers = _extract_dashboard_dropdown_options(
        command=command,
        base_args=base_args,
        filter_labels=("customer", "customer.."),
        fallback_patterns=(r"^[A-Z0-9_-]{2,}$", r"^[A-Za-z0-9_.-]{2,}$"),
    )
    job_types = _extract_dashboard_dropdown_options(
        command=command,
        base_args=base_args,
        filter_labels=("job type", "jobtype"),
        fallback_patterns=(r"(?i)^(all|[a-z][a-z0-9 _-]{1,50})$",),
        blocked_values={"asc", "desc", "page size"},
    )

    # Fallback only if dropdown extraction did not work for one side.
    fallback = _extract_dashboard_options_from_page_text(page_snapshot.get("text", ""))
    if not customers:
        customers = fallback["customers"]
    if not job_types:
        job_types = fallback["job_types"]
    decoded = {
        "page_url": page_snapshot.get("url"),
        "page_title": page_snapshot.get("title"),
        "extracted_at": datetime.now(timezone.utc).isoformat(),
        "job_name_matches": fallback["job_name_matches"],
    }

    payload = {
        "dashboard": {
            "customers": customers,
            "job_types": job_types,
            "page_url": decoded.get("page_url") or page_snapshot.get("url"),
            "page_title": decoded.get("page_title") or page_snapshot.get("title"),
            "source": "agent-browser",
            "extracted_at": decoded.get("extracted_at") or datetime.now(timezone.utc).isoformat(),
            "job_name_matches": decoded.get("job_name_matches", []),
        }
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    return AgentBrowserDashboardOptionsResult(
        customers=customers,
        job_types=job_types,
        output_file=output_path,
        page_url=payload["dashboard"]["page_url"],
        page_title=payload["dashboard"]["page_title"],
    )


def _extract_dashboard_dropdown_options(
    *,
    command: str,
    base_args: list[str],
    filter_labels: tuple[str, ...],
    fallback_patterns: tuple[str, ...],
    blocked_values: set[str] | None = None,
) -> list[str]:
    common_blocked = {
        "dashboard",
        "monitor",
        "predictions",
        "job runs",
        "system health",
        "health history",
        "about oracle",
        "contact us",
        "legal notices",
        "terms of use",
        "your privacy rights",
        "asc",
        "desc",
        "page size",
        "local",
        "fusion",
        "internal_user",
    }
    effective_blocked = set(blocked_values or set())
    effective_blocked.update(common_blocked)
    options: list[str] = []
    for _ in range(3):
        opened = False
        for label in filter_labels:
            if _open_dashboard_dropdown(command=command, base_args=base_args, filter_label=label):
                opened = True
                break
        if not opened:
            time.sleep(0.2)
            continue
        time.sleep(0.45)
        raw = _try_run_agent_browser(command, [*base_args, "eval", _dashboard_visible_options_js()]) or ""
        decoded = _decode_eval_output(raw)
        if isinstance(decoded, list):
            options = [str(item).strip() for item in decoded if str(item).strip()]
        _close_dashboard_dropdown(command=command, base_args=base_args)
        normalized = _normalize_dashboard_options(
            options,
            fallback_patterns=fallback_patterns,
            blocked_values=effective_blocked,
        )
        if normalized:
            return normalized
        time.sleep(0.25)
    return []


def _open_dashboard_dropdown(*, command: str, base_args: list[str], filter_label: str) -> bool:
    js = (
        "(() => {"
        f"const filterLabel = {json.dumps(filter_label.lower())};"
        "const norm = (s) => (s || '').toLowerCase().replace(/\\s+/g, ' ').trim();"
        "const deepNodes = (root) => {"
        "  const out = [];"
        "  const stack = [root];"
        "  while (stack.length) {"
        "    const node = stack.pop();"
        "    if (!node || !(node instanceof Element)) continue;"
        "    out.push(node);"
        "    for (const child of Array.from(node.children || [])) stack.push(child);"
        "    const sr = node.shadowRoot;"
        "    if (sr) for (const child of Array.from(sr.children || [])) stack.push(child);"
        "  }"
        "  return out;"
        "};"
        "const visible = (el) => {"
        "  if (!el || !(el instanceof Element)) return false;"
        "  const r = el.getBoundingClientRect();"
        "  return r.width > 8 && r.height > 8;"
        "};"
        "const score = (el) => {"
        "  const txt = norm((el.innerText || '') + ' ' + (el.textContent || '') + ' ' + (el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('placeholder') || '') + ' ' + (el.id || '') + ' ' + (el.className || ''));"
        "  if (!txt.includes(filterLabel)) return -1;"
        "  let s = 0;"
        "  if (txt.includes('filter')) s += 4;"
        "  if (txt.includes('..')) s += 2;"
        "  if (txt.includes('all')) s += 2;"
        "  if (txt.includes('job')) s += filterLabel.includes('job') ? 3 : 0;"
        "  if (txt.includes('customer')) s += filterLabel.includes('customer') ? 3 : 0;"
        "  return s;"
        "};"
        "const candidates = deepNodes(document.documentElement)"
        "  .filter((n) => n.matches && n.matches('oj-select-single,oj-select-one,[role=\"combobox\"],button,div,input,a,[role=\"button\"]'));"
        "let best = null;"
        "let bestScore = -1;"
        "for (const node of candidates) {"
        "  if (!visible(node)) continue;"
        "  const sc = score(node);"
        "  if (sc > bestScore) { bestScore = sc; best = node; }"
        "}"
        "if (!best || bestScore < 0) return 'not-found';"
        "const clickTarget = best.querySelector('[role=\"button\"],button,.oj-select-arrow,[aria-haspopup],a') || best;"
        "const r = clickTarget.getBoundingClientRect();"
        "window.__jmcDropdownAnchor = {"
        "  x: r.left + (r.width / 2),"
        "  y: r.top + (r.height / 2),"
        "  top: r.top,"
        "  left: r.left,"
        "  width: r.width,"
        "  height: r.height,"
        "  label: filterLabel"
        "};"
        "try { clickTarget.scrollIntoView({ block: 'center' }); } catch (_) {}"
        "try { clickTarget.click(); } catch (_) {"
        "  const evt = new MouseEvent('click', { bubbles: true, cancelable: true, view: window });"
        "  clickTarget.dispatchEvent(evt);"
        "}"
        "return 'clicked';"
        "})()"
    )
    result = _try_run_agent_browser(command, [*base_args, "eval", js]) or ""
    return "clicked" in result.lower()


def _dashboard_visible_options_js() -> str:
    return (
        "(() => {"
        "const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();"
        "const deepNodes = (root) => {"
        "  const out = [];"
        "  const stack = [root];"
        "  while (stack.length) {"
        "    const node = stack.pop();"
        "    if (!node || !(node instanceof Element)) continue;"
        "    out.push(node);"
        "    for (const child of Array.from(node.children || [])) stack.push(child);"
        "    const sr = node.shadowRoot;"
        "    if (sr) for (const child of Array.from(sr.children || [])) stack.push(child);"
        "  }"
        "  return out;"
        "};"
        "const visible = (el) => {"
        "  if (!el || !(el instanceof Element)) return false;"
        "  const r = el.getBoundingClientRect();"
        "  if (r.width < 6 || r.height < 6) return false;"
        "  const style = window.getComputedStyle(el);"
        "  return style.display !== 'none' && style.visibility !== 'hidden';"
        "};"
        "const scoreContainer = (el, anchor) => {"
        "  if (!visible(el)) return -1;"
        "  const r = el.getBoundingClientRect();"
        "  let score = 0;"
        "  if (r.width > 120 && r.height > 80) score += 15;"
        "  const optionNodes = Array.from(el.querySelectorAll('[role=\"option\"],li[role=\"option\"],oj-option,.oj-listbox-result,.oj-listbox-result-label,li'));"
        "  const visibleOptions = optionNodes.filter(visible).length;"
        "  score += Math.min(visibleOptions * 3, 60);"
        "  if (anchor) {"
        "    const dx = Math.abs((r.left + r.width / 2) - anchor.x);"
        "    const dy = Math.abs(r.top - anchor.top);"
        "    score += Math.max(0, 35 - Math.floor(dx / 8));"
        "    score += Math.max(0, 35 - Math.floor(dy / 6));"
        "  }"
        "  return score;"
        "};"
        "const collectTexts = (root) => {"
        "  const out = new Set();"
        "  const candidates = Array.from(root.querySelectorAll('[role=\"option\"],li[role=\"option\"],oj-option,.oj-listbox-result,.oj-listbox-result-label,li'));"
        "  for (const node of candidates) {"
        "    if (!visible(node)) continue;"
        "    const text = clean(node.innerText || node.textContent || '');"
        "    if (!text || text.length > 64) continue;"
        "    out.add(text);"
        "  }"
        "  return Array.from(out);"
        "};"
        "const anchor = window.__jmcDropdownAnchor || null;"
        "const containerSelectors = ["
        "  '[role=\"listbox\"]',"
        "  '.oj-listbox-drop',"
        "  '.oj-listbox-results',"
        "  'oj-popup',"
        "  '.oj-popup',"
        "  '.oj-listview-container'"
        "];"
        "const containers = [];"
        "for (const sel of containerSelectors) {"
        "  for (const node of Array.from(document.querySelectorAll(sel))) {"
        "    if (!visible(node)) continue;"
        "    containers.push(node);"
        "  }"
        "}"
        "let best = null;"
        "let bestScore = -1;"
        "for (const c of containers) {"
        "  const sc = scoreContainer(c, anchor);"
        "  if (sc > bestScore) { bestScore = sc; best = c; }"
        "}"
        "if (best) {"
        "  const texts = collectTexts(best);"
        "  if (texts.length) return JSON.stringify(texts);"
        "}"
        "const expanded = Array.from(document.querySelectorAll('[aria-expanded=\"true\"]'));"
        "for (const exp of expanded) {"
        "  const owns = exp.getAttribute('aria-owns') || exp.getAttribute('aria-controls') || '';"
        "  if (!owns) continue;"
        "  const target = document.getElementById(owns);"
        "  if (!target) continue;"
        "  const texts = collectTexts(target);"
        "  if (texts.length) return JSON.stringify(texts);"
        "}"
        "return JSON.stringify([]);"
        "})()"
    )


def _normalize_dashboard_options(
    raw_options: list[str],
    *,
    fallback_patterns: tuple[str, ...],
    blocked_values: set[str] | None = None,
) -> list[str]:
    blocked = {item.lower().strip() for item in (blocked_values or set())}
    deduped: list[str] = []
    seen: set[str] = set()
    for value in raw_options:
        text = re.sub(r"\s+", " ", value).strip()
        if not text:
            continue
        lowered = text.lower()
        if lowered in blocked:
            continue
        if lowered in seen:
            continue
        if any(re.search(pattern, text) for pattern in fallback_patterns):
            seen.add(lowered)
            deduped.append(text)
    return sorted(deduped, key=lambda item: item.lower())


def _close_dashboard_dropdown(*, command: str, base_args: list[str]) -> None:
    _try_run_agent_browser(command, [*base_args, "eval", "document.body && document.body.click && document.body.click(); 'ok';"])


def _snapshot_has_dashboard_filters(snapshot: dict[str, str]) -> bool:
    text = (snapshot.get("text") or "").lower()
    if not text:
        return False
    return "customer" in text and "job type" in text and "dashboard" in text


def _extract_dashboard_options_from_page_text(page_text: str) -> dict[str, list[str] | list[dict[str, str]]]:
    lines = [line.strip() for line in page_text.splitlines() if line.strip()]
    customers: set[str] = set()
    job_types: set[str] = set()
    job_name_matches: list[dict[str, str]] = []
    rx = re.compile(r"\b([A-Za-z0-9_-]+)\.([A-Za-z][A-Za-z0-9_-]+)\.(\d{2,})\b")
    for line in lines:
        for match in rx.finditer(line):
            customer = match.group(1).strip()
            job_type = match.group(2).strip()
            job_id = match.group(3).strip()
            if customer:
                customers.add(customer)
            if job_type:
                job_types.add(job_type)
            job_name_matches.append(
                {
                    "customer": customer,
                    "jobType": job_type,
                    "jobId": job_id,
                    "raw": match.group(0).strip(),
                }
            )
    return {
        "customers": sorted(customers, key=lambda item: item.lower()),
        "job_types": sorted(job_types, key=lambda item: item.lower()),
        "job_name_matches": job_name_matches[:500],
    }


def infer_jmc_status_from_page_text(
    page_text: str,
    *,
    job_id: str | None = None,
    job_match_text: str | None = None,
) -> tuple[RunStatus | None, str | None, str | None]:
    lines = [line.strip() for line in page_text.splitlines() if line.strip()]
    if not lines:
        return None, None, None

    # Highest priority: explicit top-level status/state labels only
    # (for example "Status: FAILED"), not nested lines like
    # "Copilot model training status : IN_PROGRESS".
    for line in lines:
        status_text = _extract_status_token_from_line(line)
        if not status_text:
            continue
        parsed = parse_jmc_status(status_text)
        if parsed is not None:
            return parsed, status_text, line

    selectors = [value for value in (job_match_text, job_id) if value and value.strip()]
    has_selector = bool(selectors)
    selector_seen = any(_selector_seen_in_lines(lines, value) for value in selectors)

    # With selectors, prefer selector-context parsing on list/table pages.
    for selector in selectors:
        selected = _infer_status_from_selector_context(lines, selector)
        if selected is not None:
            return selected

    # If a specific job selector was requested but is not present on the page,
    # avoid guessing status from unrelated rows.
    if has_selector and not selector_seen:
        return None, None, None

    # Fallback: short badge-like lines with explicit terminal-state words only.
    explicit_terminal_words = {
        "success",
        "succeeded",
        "completed",
        "failed",
        "failure",
        "aborted",
        "cancelled",
        "canceled",
        "running",
        "queued",
        "pending",
        "in_progress",
        "in progress",
    }
    for line in lines:
        if len(line.split()) > 3:
            continue
        lowered = line.lower().strip()
        if lowered not in explicit_terminal_words:
            continue
        parsed = parse_jmc_status(lowered)
        if parsed is not None:
            return parsed, line, line

    # Global fallback: direct terminal keywords on any line that also mentions job/run context.
    for line in lines:
        lowered = line.lower()
        if "job" not in lowered and "run" not in lowered:
            continue
        keyword = _extract_terminal_keyword(line)
        if not keyword:
            continue
        parsed = parse_jmc_status(keyword)
        if parsed is not None:
            return parsed, keyword, line

    return None, None, None


def _selector_seen_in_lines(lines: list[str], selector: str) -> bool:
    text = selector.strip().lower()
    if not text:
        return False
    return any(text in line.lower() for line in lines)


def _extract_status_token_from_line(line: str) -> str | None:
    normalized = re.sub(r"\s+", " ", line).strip()

    patterns = (
        # Strict primary labels only (line must start with status/state label).
        r"(?i)^(?:job\s+)?status\b\s*[:=\-]?\s*([a-z_ -]+)",
        r"(?i)^(?:job\s+)?state\b\s*[:=\-]?\s*([a-z_ -]+)",
    )
    for pattern in patterns:
        match = re.search(pattern, normalized)
        if not match:
            continue
        token = match.group(1).strip()
        # Keep only the first 3 words to avoid long sentences.
        token = " ".join(token.split()[:3])
        if token:
            return token
    return None


def _extract_terminal_keyword(line: str) -> str | None:
    keyword_order = (
        "completedwitherrors",
        "complete_with_errors",
        "failed",
        "failure",
        "succeeded",
        "success",
        "completed",
        "aborted",
        "cancelled",
        "canceled",
        "running",
        "queued",
        "pending",
        "in_progress",
        "in progress",
    )
    lowered = line.lower()
    for keyword in keyword_order:
        if re.search(rf"\b{re.escape(keyword)}\b", lowered):
            return keyword
    return None


def _find_nearby_lines(lines: list[str], needle: str, radius: int) -> list[str]:
    result: list[str] = []
    lowered_needle = needle.lower()
    for index, line in enumerate(lines):
        if lowered_needle not in line.lower():
            continue
        start = max(0, index - radius)
        end = min(len(lines), index + radius + 1)
        result.extend(lines[start:end])
    return result


def _infer_status_from_selector_context(
    lines: list[str],
    selector: str | None,
) -> tuple[RunStatus, str, str] | None:
    if not selector:
        return None
    selector_text = selector.strip().lower()
    if not selector_text:
        return None

    match_indices = [index for index, line in enumerate(lines) if selector_text in line.lower()]
    if not match_indices:
        return None

    candidates = _status_candidates(lines)
    if not candidates:
        return None

    best: tuple[tuple[int, int, int], tuple[RunStatus, str, str]] | None = None
    for row_index in match_indices:
        for cand_index, cand_status, cand_text, cand_line in candidates:
            distance = abs(cand_index - row_index)
            direction_penalty = 0 if cand_index >= row_index else 1
            key = (distance, direction_penalty, cand_index)
            payload = (cand_status, cand_text, cand_line)
            if best is None or key < best[0]:
                best = (key, payload)

    return best[1] if best else None


def _status_candidates(lines: list[str]) -> list[tuple[int, RunStatus, str, str]]:
    candidates: list[tuple[int, RunStatus, str, str]] = []
    for index, line in enumerate(lines):
        status_text = _extract_status_token_from_line(line) or _extract_terminal_keyword(line)
        if not status_text:
            continue
        parsed = parse_jmc_status(status_text)
        if parsed is None:
            continue
        candidates.append((index, parsed, status_text, line))
    return candidates


def extract_monitor_details_from_page_text(page_text: str) -> dict[str, str | None]:
    return {
        "job_run_id": _first_group(page_text, r"(?i)\bjob\s*run\s*id\b\s*[:=]\s*([A-Za-z0-9._-]+)"),
        "application_id": _extract_wrapped_ocid(
            page_text,
            "ocid1.dataflowapplication.",
            label_pattern=r"(?is)\bapplication\s*id\b\s*[:=]\s*",
        ),
        "dataflow_run_id": _extract_wrapped_ocid(
            page_text,
            "ocid1.dataflowrun.",
            label_pattern=r"(?is)\brun\s*id\b\s*[:=]\s*",
        ),
        "run_request_id": _extract_wrapped_run_request_id(page_text),
        "archive_uri": _extract_archive_uri(page_text),
    }


def _extract_archive_uri(text: str) -> str | None:
    explicit = _first_group(text, r"(?is)\barchiveuri\b\s*[:=]\s*['\"]?([^,'\"\s}]+)")
    if explicit:
        return explicit
    return _first_group(text, r"\b(oci://[^\s,'\"}]+)")


def _extract_wrapped_ocid(text: str, prefix: str, *, label_pattern: str | None = None) -> str | None:
    direct = _first_group(text, rf"\b({re.escape(prefix)}[A-Za-z0-9._-]+)\b")
    candidates: list[str] = []
    if direct and direct.lower().startswith(prefix.lower()):
        candidates.append(_strip_known_label_suffixes(direct))

    if label_pattern:
        for label in re.finditer(label_pattern, text):
            segment = text[label.end() : label.end() + 500]
            candidate = _collect_wrapped_token(
                segment,
                allowed_chars="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-",
            )
            if candidate and candidate.lower().startswith(prefix.lower()):
                candidates.append(_strip_known_label_suffixes(candidate))

    compact = re.sub(r"\s+", "", text)
    match = re.search(
        rf"({re.escape(prefix)}[A-Za-z0-9._-]+?)(?=runid|runrequestid|archiveuri|jobstepdetails|$)",
        compact,
        flags=re.IGNORECASE,
    )
    compact_value = match.group(1) if match else None
    if compact_value and compact_value.lower().startswith(prefix.lower()):
        candidates.append(_strip_known_label_suffixes(compact_value))

    if not candidates:
        return None
    # Prefer the longest valid candidate to handle line-wrapped IDs.
    return max(candidates, key=len)


def _extract_wrapped_run_request_id(text: str) -> str | None:
    direct = _first_group(text, r"(?is)\brun\s*request\s*id\b\s*[:=]\s*([A-Za-z0-9/_\.-]{8,})")
    candidates: list[str] = []
    if direct:
        candidates.append(direct)

    label_matches = list(re.finditer(r"(?is)\brun\s*request\s*id\b\s*[:=]\s*", text))
    for label in label_matches:
        segment = text[label.end() : label.end() + 500]
        value = _collect_wrapped_token(segment, allowed_chars="0123456789abcdefABCDEF/-")
        if value and len(value) >= 8 and "/" in value:
            candidates.append(value)

    if not candidates:
        return None
    normalized_candidates: list[str] = []
    for candidate in candidates:
        normalized = _normalize_run_request_candidate(candidate)
        if normalized:
            normalized_candidates.append(normalized)
    if not normalized_candidates:
        return None
    return max(normalized_candidates, key=lambda value: (_run_request_score(value), len(value)))


def _normalize_run_request_candidate(value: str) -> str | None:
    compact = re.sub(r"\s+", "", value or "")
    compact = re.sub(r"(?is)(archiveuri|jobstepdetails|applicationid|runid).*$", "", compact)
    compact = compact.strip(" /")
    if not compact or "/" not in compact:
        return None

    parts = [part for part in compact.split("/") if part]
    if len(parts) < 2:
        return None

    cleaned: list[str] = []
    for part in parts:
        match = re.match(r"^[0-9A-Fa-f]+", part)
        if not match:
            break
        hex_part = match.group(0)
        if not hex_part:
            break
        cleaned.append(hex_part)
        if len(hex_part) != len(part):
            break

    if len(cleaned) < 2:
        return None

    if len(cleaned) >= 2:
        prev = cleaned[-2]
        last = cleaned[-1]
        # Guard against a single hex char leaking from the following label (for example "archiveUri" -> trailing "a").
        if len(last) >= 10 and len(prev) >= 10 and len(last) == len(prev) + 1 and len(last) % 2 == 1:
            cleaned[-1] = last[:-1]

    return "/".join(cleaned)


def _run_request_score(value: str) -> int:
    parts = [part for part in value.split("/") if part]
    if len(parts) < 2:
        return 0

    score = 0
    if len(parts) >= 3:
        score += 40
    if all(len(part) >= 2 for part in parts):
        score += 20
    if all((len(part) % 2 == 0) or (len(part) < 10) for part in parts):
        score += 20
    if len(parts) >= 2 and len(parts[-1]) == len(parts[-2]):
        score += 30
    if len(parts[-1]) >= 10 and len(parts[-1]) % 2 == 1:
        score -= 35
        if parts[-1].lower().endswith("a"):
            score -= 15
    if len(parts) >= 2 and len(parts[-1]) > len(parts[-2]) and (len(parts[-1]) - len(parts[-2])) <= 4:
        score -= 10
    return score


def _collect_wrapped_token(segment: str, *, allowed_chars: str) -> str | None:
    allowed = set(allowed_chars)
    started = False
    chars: list[str] = []
    for ch in segment:
        if ch in allowed:
            chars.append(ch)
            started = True
            continue
        if ch.isspace():
            # Wrapped IDs may include line breaks/spaces; skip them once parsing started.
            if started:
                continue
            continue
        if started:
            break
    if not chars:
        return None
    return "".join(chars)


def _strip_known_label_suffixes(value: str) -> str:
    stripped = re.sub(r"(?is)(runid|runrequestid|archiveuri|jobstepdetails).*$", "", value)
    return stripped.strip()


def _first_group(text: str, pattern: str) -> str | None:
    match = re.search(pattern, text)
    if not match:
        return None
    value = (match.group(1) or "").strip()
    return value or None


def _merge_monitor_details(
    primary: dict[str, str | None],
    secondary: dict[str, str | None],
) -> dict[str, str | None]:
    merged = dict(primary)
    for key, value in secondary.items():
        if merged.get(key):
            continue
        merged[key] = value
    return merged


def _build_log_path_hint(
    *,
    application_id: str | None,
    dataflow_run_id: str | None,
    run_request_id: str | None,
    archive_uri: str | None,
) -> str | None:
    if application_id and dataflow_run_id and run_request_id:
        return f"{application_id}/{dataflow_run_id}/{run_request_id}"
    if archive_uri and run_request_id:
        return f"{archive_uri.rstrip('/')}/{run_request_id}"
    if archive_uri:
        return archive_uri
    return None


def _build_page_data_payload(
    *,
    job_id: str,
    run_id: str | None,
    customer_type: str | None,
    job_type: str | None,
    job_match_text: str | None,
    jmc_url: str,
    monitor_url: str | None,
    page_snapshot: dict[str, str],
    page_text: str,
    monitor_snapshot: dict[str, str] | None,
    monitor_text: str | None,
    status: RunStatus | None,
    status_text: str | None,
    status_line: str | None,
    monitor_details: dict[str, str | None],
    log_path_hint: str | None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "job_context": {
            "job_id": job_id,
            "run_id": run_id,
            "customer_type": customer_type,
            "job_type": job_type,
            "job_match_text": job_match_text,
            "jmc_url": jmc_url,
            "monitor_url": monitor_url,
        },
        "status_inference": {
            "status": status.value if status else "UNKNOWN",
            "status_text": status_text,
            "status_line": status_line,
        },
        "job_page": {
            "url": page_snapshot.get("url"),
            "title": page_snapshot.get("title"),
            "text": page_text,
            "html_preview": page_snapshot.get("html"),
        },
        "monitor_details": {
            "job_run_id": monitor_details.get("job_run_id"),
            "application_id": monitor_details.get("application_id"),
            "dataflow_run_id": monitor_details.get("dataflow_run_id"),
            "run_request_id": monitor_details.get("run_request_id"),
            "archive_uri": monitor_details.get("archive_uri"),
            "log_path_hint": log_path_hint,
        },
    }
    if monitor_snapshot is not None:
        payload["monitor_page"] = {
            "url": monitor_snapshot.get("url"),
            "title": monitor_snapshot.get("title"),
            "text": monitor_text or "",
            "html_preview": monitor_snapshot.get("html"),
        }
    return payload


def _build_jmc_subpage_url(base_jmc_url: str, ojr_value: str, params: dict[str, str]) -> str:
    parsed = urlsplit(base_jmc_url)
    if not parsed.scheme or not parsed.netloc:
        raise AgentBrowserError(f"Invalid JMC URL: {base_jmc_url!r}")
    path = parsed.path or "/jmc/"
    query = {"ojr": ojr_value, **params}
    return urlunsplit((parsed.scheme, parsed.netloc, path, urlencode(query), ""))


def _dashboard_job_targets(
    *,
    job_id: str,
    job_match_text: str | None,
    customer_type: str | None,
    job_type: str | None,
) -> list[str]:
    targets: list[str] = []
    if job_match_text and job_match_text.strip():
        targets.append(job_match_text.strip())
    if customer_type and job_type:
        targets.extend(
            [
                f"{customer_type}.{job_type}.{job_id}",
                f"{job_type}.{customer_type}.{job_id}",
            ]
        )
    if job_type:
        targets.append(f"{job_type}.{job_id}")
    if customer_type:
        targets.append(f"{customer_type}.{job_id}")
    targets.extend(
        [
            f"CopilotSetup.{job_id}",
            f".{job_id}",
            job_id,
        ]
    )
    # Preserve order while deduping.
    seen: set[str] = set()
    deduped: list[str] = []
    for item in targets:
        key = item.strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        deduped.append(item.strip())
    return deduped


def _click_dashboard_job(command: str, base_args: list[str], targets: list[str]) -> bool:
    if not targets:
        return False
    js = (
        "(() => {"
        f"const targets = {json.dumps(targets)};"
        "const norm = (s) => (s || '').toLowerCase().replace(/[^a-z0-9]+/g, '');"
        "const tnorm = targets.map(norm).filter(Boolean);"
        "const rows = Array.from(document.querySelectorAll('tr,[role=\"row\"],li,oj-table tr'));"
        "for (const row of rows) {"
        "  const text = (row.innerText || row.textContent || '').trim();"
        "  if (!text) continue;"
        "  const n = norm(text);"
        "  let hit = false;"
        "  for (const t of tnorm) { if (t && n.includes(t)) { hit = true; break; } }"
        "  if (!hit) continue;"
        "  const link = row.querySelector('a,[role=\"link\"]');"
        "  if (link) { link.click(); return 'clicked-row'; }"
        "}"
        "const links = Array.from(document.querySelectorAll('a,[role=\"link\"]'));"
        "for (const link of links) {"
        "  const text = (link.innerText || link.textContent || '').trim();"
        "  const n = norm(text);"
        "  for (const t of tnorm) {"
        "    if (t && n.includes(t)) { link.click(); return 'clicked-link'; }"
        "  }"
        "}"
        "return 'not-found';"
        "})()"
    )
    result = _try_run_agent_browser(command, [*base_args, "eval", js]) or ""
    return "clicked" in result.lower()


def _try_apply_dashboard_filters(
    *,
    command: str,
    base_args: list[str],
    customer_type: str | None,
    job_type: str | None,
) -> None:
    if not customer_type and not job_type:
        return
    js = (
        "(() => {"
        f"const customerType = {json.dumps(customer_type or '')};"
        f"const jobType = {json.dumps(job_type or '')};"
        "const setField = (labelHints, value) => {"
        "  if (!value) return false;"
        "  const nodes = Array.from(document.querySelectorAll('input,textarea,[contenteditable=\"true\"],oj-input-text input'));"
        "  for (const node of nodes) {"
        "    const placeholder = (node.getAttribute && (node.getAttribute('placeholder') || '')) || '';"
        "    const aria = (node.getAttribute && (node.getAttribute('aria-label') || '')) || '';"
        "    const ctx = (placeholder + ' ' + aria + ' ' + (node.id || '') + ' ' + (node.className || '')).toLowerCase();"
        "    if (!labelHints.some((h) => ctx.includes(h))) continue;"
        "    try { node.focus(); } catch (_) {}"
        "    if ('value' in node) { node.value = value; }"
        "    node.dispatchEvent(new Event('input', { bubbles: true }));"
        "    node.dispatchEvent(new Event('change', { bubbles: true }));"
        "    return true;"
        "  }"
        "  return false;"
        "};"
        "let changed = false;"
        "changed = setField(['customer'], customerType) || changed;"
        "changed = setField(['job type', 'type'], jobType) || changed;"
        "return changed ? 'filters-applied' : 'filters-skipped';"
        "})()"
    )
    _try_run_agent_browser(command, [*base_args, "eval", js])
    time.sleep(0.35)


def _click_run_row_for_run_id(command: str, base_args: list[str], run_targets: list[str]) -> bool:
    if not run_targets:
        return False
    js = (
        "(() => {"
        f"const runTargets = {json.dumps(run_targets)};"
        "const norm = (s) => (s || '').toLowerCase().replace(/[^a-z0-9]+/g, '');"
        "const targets = runTargets.map(norm).filter(Boolean);"
        "const rows = Array.from(document.querySelectorAll('tr,[role=\"row\"],oj-table tr'));"
        "for (const row of rows) {"
        "  const text = (row.innerText || row.textContent || '').trim();"
        "  if (!text) continue;"
        "  const rowNorm = norm(text);"
        "  let hit = false;"
        "  for (const t of targets) { if (t && rowNorm.includes(t)) { hit = true; break; } }"
        "  if (!hit) continue;"
        "  const links = Array.from(row.querySelectorAll('a,[role=\"link\"]'));"
        "  for (const link of links) {"
        "    const lt = (link.innerText || link.textContent || '').trim();"
        "    const lh = link.getAttribute('href') || '';"
        "    const ln = norm(lt);"
        "    const hn = norm(lh);"
        "    for (const t of targets) {"
        "      if (t && (ln.includes(t) || hn.includes(t))) { link.click(); return 'clicked-run-link'; }"
        "    }"
        "  }"
        "  if (links.length > 0) { links[0].click(); return 'clicked-row-link'; }"
        "}"
        "const links = Array.from(document.querySelectorAll('a,[role=\"link\"]'));"
        "for (const link of links) {"
        "  const text = (link.innerText || link.textContent || '').trim();"
        "  const href = link.getAttribute('href') || '';"
        "  const tn = norm(text);"
        "  const hn = norm(href);"
        "  for (const t of targets) {"
        "    if (t && (tn.includes(t) || hn.includes(t))) { link.click(); return 'clicked-link'; }"
        "  }"
        "}"
        "return 'not-found';"
        "})()"
    )
    result = _try_run_agent_browser(command, [*base_args, "eval", js]) or ""
    return "clicked" in result.lower()


def _extract_jobrun_param_for_run_id(command: str, base_args: list[str], run_targets: list[str]) -> str | None:
    if not run_targets:
        return None
    js = (
        "(() => {"
        f"const runTargets = {json.dumps(run_targets)};"
        "const norm = (s) => (s || '').toLowerCase().replace(/[^a-z0-9]+/g, '');"
        "const targets = runTargets.map(norm).filter(Boolean);"
        "const rows = Array.from(document.querySelectorAll('tr,[role=\"row\"],oj-table tr'));"
        "for (const row of rows) {"
        "  const text = (row.innerText || row.textContent || '').trim();"
        "  if (!text) continue;"
        "  const rowNorm = norm(text);"
        "  let hit = false;"
        "  for (const t of targets) { if (t && rowNorm.includes(t)) { hit = true; break; } }"
        "  if (!hit) continue;"
        "  const links = Array.from(row.querySelectorAll('a[href]'));"
        "  for (const link of links) {"
        "    const rawHref = link.getAttribute('href') || '';"
        "    if (!rawHref) continue;"
        "    let href = rawHref;"
        "    try { href = new URL(rawHref, window.location.href).toString(); } catch (_) {}"
        "    const match = href.match(/[?&]jobrun=([^&#]+)/i);"
        "    if (match && match[1]) {"
        "      try { return decodeURIComponent(match[1]); } catch (_) { return match[1]; }"
        "    }"
        "  }"
        "  const html = row.outerHTML || '';"
        "  const htmlMatch = html.match(/jobrun=([A-Za-z0-9._-]+)/i);"
        "  if (htmlMatch && htmlMatch[1]) return htmlMatch[1];"
        "}"
        "return '';"
        "})()"
    )
    raw = _try_run_agent_browser(command, [*base_args, "eval", js])
    if not raw:
        return None
    decoded = _decode_eval_output(raw)
    if not isinstance(decoded, str):
        return None
    value = decoded.strip()
    return value or None


def _job_run_present_in_page_text(
    page_text: str,
    *,
    job_id: str,
    run_id: str,
    run_targets: list[str] | None = None,
) -> bool:
    lines = [line.strip() for line in page_text.splitlines() if line.strip()]
    if not lines:
        return False

    run_token = run_id.strip()
    job_token = job_id.strip()
    if not run_token or not job_token:
        return False

    job_token_norm = _normalize_for_match(job_token)
    run_tokens = [run_token]
    if run_targets:
        run_tokens.extend([item for item in run_targets if item and item.strip()])
    run_token_norms = [_normalize_for_match(item) for item in run_tokens]
    raw_lines_lower = [line.lower() for line in lines]
    norm_lines = [_normalize_for_match(line) for line in lines]

    job_indices = [index for index, line in enumerate(raw_lines_lower) if job_token.lower() in line]
    if not job_indices:
        job_indices = [index for index, line in enumerate(norm_lines) if job_token_norm in line]

    run_indices = [
        index
        for index, line in enumerate(raw_lines_lower)
        if any(token.lower() in line for token in run_tokens if token.strip())
    ]
    if not run_indices:
        run_indices = [
            index for index, line in enumerate(norm_lines) if any(token and token in line for token in run_token_norms)
        ]

    if not run_indices:
        return False
    if not job_indices:
        # Job Runs view is frequently already scoped by selected job, so allow run-only match.
        return True

    # Prefer rows where job and run appear close to each other.
    for job_index in job_indices:
        if any(abs(run_index - job_index) <= 8 for run_index in run_indices):
            return True
    return True


def _wait_for_job_run_presence(
    *,
    command: str,
    base_args: list[str],
    job_id: str,
    run_id: str,
    run_targets: list[str] | None = None,
    timeout_seconds: int = 30,
    poll_interval_seconds: float = 1.0,
) -> tuple[dict[str, str], str]:
    deadline = time.monotonic() + max(1, timeout_seconds)
    last_snapshot: dict[str, str] = {"url": "", "title": "", "text": "", "html": ""}
    while time.monotonic() <= deadline:
        snapshot = _capture_page_snapshot(command, base_args)
        text = snapshot.get("text", "")
        if _job_run_present_in_page_text(text, job_id=job_id, run_id=run_id, run_targets=run_targets):
            return snapshot, text
        last_snapshot = snapshot
        time.sleep(max(0.1, poll_interval_seconds))
    return last_snapshot, last_snapshot.get("text", "")


def _build_dashboard_job_match_text(*, job_id: str, customer_type: str | None, job_type: str | None) -> str | None:
    if not customer_type or not job_type:
        return None
    return f"{customer_type}.{job_type}.{job_id}"


def _build_run_targets(*, run_id: str | None, customer_type: str | None, job_type: str | None) -> list[str]:
    if not run_id:
        return []
    targets: list[str] = [run_id]
    if customer_type and job_type:
        targets.extend(
            [
                f"{job_type}.{customer_type}.{run_id}",
                f"CopilotFactorySetUp.{customer_type}.{run_id}",
                f"CopilotTenantSetUp.{customer_type}.{run_id}",
            ]
        )
    # preserve order and dedupe
    seen: set[str] = set()
    deduped: list[str] = []
    for item in targets:
        key = item.strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        deduped.append(item.strip())
    return deduped


def _wait_for_snapshot(
    *,
    command: str,
    base_args: list[str],
    condition: Callable[[dict[str, str]], bool],
    timeout_seconds: int = 30,
    poll_interval_seconds: float = 1.0,
) -> dict[str, str]:
    deadline = time.monotonic() + max(1, timeout_seconds)
    last_snapshot: dict[str, str] = {"url": "", "title": "", "text": "", "html": ""}
    while time.monotonic() <= deadline:
        snapshot = _capture_page_snapshot(command, base_args)
        last_snapshot = snapshot
        try:
            if condition(snapshot):
                return snapshot
        except Exception:
            pass
        time.sleep(max(0.1, poll_interval_seconds))
    return last_snapshot


def _normalize_for_match(text: str) -> str:
    lowered = text.lower()
    return re.sub(r"[^a-z0-9]+", "", lowered)


def _snapshot_is_incidents_page(snapshot: dict[str, str]) -> bool:
    url = (snapshot.get("url") or "").lower()
    text = (snapshot.get("text") or "").lower()
    if "incidents" in url:
        return True
    if "dataflow app and run" in text or "job step details" in text:
        return True
    if "step #" in text and "payload" in text and "message" in text:
        return True
    return False


def _snapshot_is_login_ready(snapshot: dict[str, str], *, jmc_url: str) -> bool:
    if _is_blank_page_snapshot(snapshot):
        return False
    url = (snapshot.get("url") or "").lower()
    title = (snapshot.get("title") or "").lower()
    text = (snapshot.get("text") or "").lower()

    parsed = urlparse(jmc_url) if jmc_url else None
    host = (parsed.hostname or "").lower() if parsed else ""
    if host and host in url:
        return True
    if "oracle" in title and "jmc" in title:
        return True
    if "dashboard" in text and "job runs" in text:
        return True
    if "oracle" in text and "jmc" in text:
        return True
    return False


def _try_open_job_step_details_modal(
    command: str,
    base_args: list[str],
    snapshot: dict[str, str],
    *,
    candidate_index: int = 0,
) -> None:
    text = (snapshot.get("text") or "").lower()
    if "run request id" in text and "application id" in text and "run id" in text:
        return
    _try_close_job_step_modal(command, base_args)
    js = (
        "(() => {"
        f"const targetIndex = {max(0, int(candidate_index))};"
        "const hasActionControls = (row) => {"
        "  const controls = Array.from(row.querySelectorAll('button,a,[role=\"button\"],[role=\"link\"]'));"
        "  if (!controls.length) return false;"
        "  return controls.some((el) => {"
        "    const label = ((el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('title') || '') + ' ' + (el.innerText || '')).toLowerCase();"
        "    return !label.includes('close');"
        "  });"
        "};"
        "const scoreRow = (content) => {"
        "  let score = 0;"
        "  const progressMatch = content.match(/(\\d+)\\s*%/);"
        "  const progress = progressMatch ? parseInt(progressMatch[1], 10) : null;"
        "  const hasDataFlow = content.includes('dataflow app and run');"
        "  const hasAppId = content.includes('application id');"
        "  if (!hasDataFlow) return -1000;"
        "  if (hasDataFlow) score += 300;"
        "  if (content.includes('application id')) score += 200;"
        "  if (content.includes('run request id')) score += 150;"
        "  if (hasDataFlow && hasAppId && progress === 30) score += 700;"
        "  else if (hasDataFlow && hasAppId) score += 350;"
        "  if (progress === 30) score += 260;"
        "  else if (progress !== null && progress >= 25 && progress <= 35) score += 140;"
        "  else if (progress !== null && progress >= 90) score -= 240;"
        "  else if (progress !== null && progress >= 80) score -= 120;"
        "  if (content.includes('info')) score += 30;"
        "  if (content.includes('in progress')) score += 20;"
        "  if (content.includes('completed')) score += 10;"
        "  if (content.includes('cleanup') || content.includes('assistant')) score -= 120;"
        "  return score;"
        "};"
        "const getProgress = (content) => {"
        "  const m = content.match(/(\\d+)\\s*%/);"
        "  return m ? parseInt(m[1], 10) : null;"
        "};"
        "const isStrictTarget = (content) => {"
        "  const p = getProgress(content);"
        "  return content.includes('dataflow app and run') && content.includes('application id') && p === 30;"
        "};"
        "const scoreAction = (el) => {"
        "  const label = ((el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('title') || '') + ' ' + (el.innerText || '')).toLowerCase();"
        "  let score = 0;"
        "  if (label.includes('job step')) score += 120;"
        "  if (label.includes('details')) score += 100;"
        "  if (label.includes('view')) score += 60;"
        "  if (label.includes('log')) score += 40;"
        "  if (label.includes('message')) score += 30;"
        "  return score;"
        "};"
        "const collectCandidates = () => {"
        "  const rows = Array.from(document.querySelectorAll('tr,[role=\"row\"],oj-table tr'));"
        "  const out = [];"
        "  for (const row of rows) {"
        "    const content = (row.innerText || row.textContent || '').toLowerCase();"
        "    if (!hasActionControls(row)) continue;"
        "    const score = scoreRow(content);"
        "    if (score <= 0) continue;"
        "    out.push({row, score, content});"
        "  }"
        "  out.sort((a, b) => b.score - a.score);"
        "  return out;"
        "};"
        "const clickCandidate = (row) => {"
        "  const actions = Array.from(row.querySelectorAll('button,a,[role=\"button\"],[role=\"link\"]'));"
        "  if (actions.length) {"
        "    actions.sort((a, b) => scoreAction(b) - scoreAction(a));"
        "    const best = actions[0];"
        "    if (best) { best.click(); return true; }"
        "  }"
        "  return false;"
        "};"
        "const scrollables = Array.from(document.querySelectorAll('*')).filter((el) => {"
        "  if (!(el instanceof HTMLElement)) return false;"
        "  if (el.scrollHeight <= el.clientHeight + 20) return false;"
        "  const hint = ((el.id || '') + ' ' + String(el.className || '') + ' ' + (el.getAttribute('role') || '') + ' ' + (el.tagName || '')).toLowerCase();"
        "  if (hint.includes('table') || hint.includes('grid') || hint.includes('list') || hint.includes('scroller') || hint.includes('body')) return true;"
        "  return !!el.querySelector('tr,[role=\"row\"],oj-table tr');"
        "});"
        "const passLimit = 14;"
        "let bestCandidate = null;"
        "for (let pass = 0; pass < passLimit; pass++) {"
        "  const candidates = collectCandidates();"
        "  const strict = candidates.filter((c) => isStrictTarget(c.content));"
        "  if (strict.length) {"
        "    const chosen = strict[Math.min(targetIndex, strict.length - 1)] || strict[0];"
        "    if (clickCandidate(chosen.row)) return 'clicked-strict-30';"
        "  }"
        "  if (targetIndex < candidates.length) {"
        "    const candidate = candidates[targetIndex];"
        "    if (!bestCandidate || candidate.score > bestCandidate.score) bestCandidate = candidate;"
        "  } else if (candidates.length) {"
        "    const candidate = candidates[0];"
        "    if (!bestCandidate || candidate.score > bestCandidate.score) bestCandidate = candidate;"
        "  }"
        "  let moved = false;"
        "  for (const sc of scrollables) {"
        "    const before = sc.scrollTop;"
        "    const delta = Math.max(120, Math.floor(sc.clientHeight * 0.75));"
        "    sc.scrollTop = Math.min(sc.scrollHeight, before + delta);"
        "    if (sc.scrollTop > before) moved = true;"
        "  }"
        "  const yBefore = window.scrollY;"
        "  window.scrollBy(0, 380);"
        "  if (window.scrollY > yBefore) moved = true;"
        "  if (!moved && pass >= 2) break;"
        "}"
        "if (bestCandidate && clickCandidate(bestCandidate.row)) return 'clicked-best-after-scroll';"
        "const fallback = collectCandidates();"
        "if (targetIndex < fallback.length) {"
        "  const row = fallback[targetIndex].row;"
        "  if (clickCandidate(row)) return 'clicked-dataflow-fallback';"
        "}"
        "const links = Array.from(document.querySelectorAll('a,[role=\"link\"]'));"
        "for (const link of links) {"
        "  const label = (link.innerText || link.textContent || '').toLowerCase();"
        "  if (!label.includes('dataflow app and run') && !label.includes('application id')) continue;"
        "  link.click(); return 'clicked-dataflow-link';"
        "}"
        "return 'no-action';"
        "})()"
    )
    _try_run_agent_browser(command, [*base_args, "eval", js])
    time.sleep(0.45)


def _search_application_id_in_step_logs(
    *,
    command: str,
    base_args: list[str],
    snapshot: dict[str, str],
) -> tuple[dict[str, str], str]:
    max_row_candidates = 3
    deadline = time.monotonic() + 8.0

    best_snapshot = snapshot
    best_text = snapshot.get("text", "")
    best_details = extract_monitor_details_from_page_text(best_text)
    best_score = _monitor_details_score(best_details)
    if _has_application_monitor_details(best_details):
        return best_snapshot, best_text

    # Explore "DataFlow App And Run" candidates and message-log entries until we find IDs.
    for row_index in range(max_row_candidates):
        if time.monotonic() > deadline:
            break
        _try_open_job_step_details_modal(command, base_args, best_snapshot, candidate_index=row_index)
        row_snapshot, row_text = _wait_for_modal_content_refresh(
            command=command,
            base_args=base_args,
            previous_text=best_text,
            timeout_seconds=0.9,
        )
        row_text = row_snapshot.get("text", "")
        row_details = extract_monitor_details_from_page_text(row_text)
        row_score = _monitor_details_score(row_details)
        if row_score > best_score:
            best_snapshot, best_text, best_details, best_score = row_snapshot, row_text, row_details, row_score
        if _has_application_monitor_details(row_details):
            return row_snapshot, row_text

    return best_snapshot, best_text


def _try_click_step_log_next(command: str, base_args: list[str]) -> bool:
    js = (
        "(() => {"
        "const dialogs = Array.from(document.querySelectorAll('[role=\"dialog\"], .oj-dialog, oj-dialog'));"
        "let dialog = null;"
        "for (const d of dialogs) {"
        "  const t = (d.innerText || '').toLowerCase();"
        "  if (t.includes('job step details') || t.includes('message/log')) { dialog = d; break; }"
        "}"
        "if (!dialog) return 'no-dialog';"
        "const controls = Array.from(dialog.querySelectorAll('button,a,[role=\"button\"],[role=\"link\"]'));"
        "const score = (el) => {"
        "  const text = ((el.innerText || '') + ' ' + (el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('title') || '')).toLowerCase().trim();"
        "  let s = 0;"
        "  if (text === '>') s += 200;"
        "  if (text.includes('next')) s += 160;"
        "  if (text.includes('message')) s += 40;"
        "  if (text.includes('log')) s += 40;"
        "  if (text.includes('close')) s -= 180;"
        "  if (text === '<') s -= 80;"
        "  return s;"
        "};"
        "controls.sort((a, b) => score(b) - score(a));"
        "if (!controls.length || score(controls[0]) <= 0) return 'not-found';"
        "controls[0].click();"
        "return 'clicked-next';"
        "})()"
    )
    result = _try_run_agent_browser(command, [*base_args, "eval", js]) or ""
    return "clicked-next" in result.lower()


def _try_close_job_step_modal(command: str, base_args: list[str]) -> None:
    js = (
        "(() => {"
        "const dialogs = Array.from(document.querySelectorAll('[role=\"dialog\"], .oj-dialog, oj-dialog'));"
        "let dialog = null;"
        "for (const d of dialogs) {"
        "  const t = (d.innerText || '').toLowerCase();"
        "  if (t.includes('job step details')) { dialog = d; break; }"
        "}"
        "if (!dialog) return 'no-dialog';"
        "const controls = Array.from(dialog.querySelectorAll('button,a,[role=\"button\"],[role=\"link\"]'));"
        "for (const el of controls) {"
        "  const label = ((el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('title') || '') + ' ' + (el.innerText || '')).toLowerCase();"
        "  if (label.includes('close') || label === 'x') { el.click(); return 'closed'; }"
        "}"
        "return 'no-close';"
        "})()"
    )
    _try_run_agent_browser(command, [*base_args, "eval", js])
    time.sleep(0.15)


def _wait_for_modal_content_refresh(
    *,
    command: str,
    base_args: list[str],
    previous_text: str,
    timeout_seconds: float,
) -> tuple[dict[str, str], str]:
    deadline = time.monotonic() + max(0.4, timeout_seconds)
    best_snapshot = _capture_page_snapshot(command, base_args)
    best_text = best_snapshot.get("text", "")
    while time.monotonic() <= deadline:
        snapshot = _capture_page_snapshot(command, base_args)
        text = snapshot.get("text", "")
        if _snapshot_has_monitor_ids(text):
            return snapshot, text
        if text and text != previous_text and len(text) >= len(best_text):
            best_snapshot, best_text = snapshot, text
        time.sleep(0.18)
    return best_snapshot, best_text


def _snapshot_has_monitor_ids(text: str) -> bool:
    lowered = (text or "").lower()
    if "application id" in lowered and "run request id" in lowered:
        return True
    if "application id" in lowered and "ocid1.dataflowapplication." in lowered:
        return True
    return False


def _has_application_monitor_details(details: dict[str, str | None]) -> bool:
    return bool(details.get("application_id") and details.get("run_request_id"))


def _monitor_details_score(details: dict[str, str | None]) -> int:
    score = 0
    if details.get("application_id"):
        score += 50
    if details.get("dataflow_run_id"):
        score += 35
    if details.get("run_request_id"):
        score += 50
    if details.get("archive_uri"):
        score += 15
    return score


def _capture_page_snapshot(command: str, base_args: list[str]) -> dict[str, str]:
    raw = _run_agent_browser(
        command,
        [
            *base_args,
            "eval",
            (
                "JSON.stringify({"
                "url: window.location.href || '',"
                "title: document.title || '',"
                "text: (document.body && document.body.innerText) ? document.body.innerText : '',"
                "html: (document.documentElement && document.documentElement.outerHTML) ? "
                "document.documentElement.outerHTML.slice(0, 800) : ''"
                "})"
            ),
        ],
    )
    decoded = _decode_eval_output(raw)
    snapshot: dict[str, str]
    if isinstance(decoded, dict):
        snapshot = {
            "url": str(decoded.get("url", "")),
            "title": str(decoded.get("title", "")),
            "text": str(decoded.get("text", "")),
            "html": str(decoded.get("html", "")),
        }
    else:
        snapshot = {
            "url": "",
            "title": "",
            "text": str(decoded),
            "html": "",
        }

    # Some pages return empty body.innerText even when visible content exists.
    if not snapshot.get("url"):
        url_text = _try_run_agent_browser(command, [*base_args, "get", "url"])
        if url_text:
            snapshot["url"] = _normalize_scalar_output(url_text)
    if not snapshot.get("title"):
        title_text = _try_run_agent_browser(command, [*base_args, "get", "title"])
        if title_text:
            snapshot["title"] = _normalize_scalar_output(title_text)

    text = (snapshot.get("text") or "").strip()
    if not text:
        body_text = _try_run_agent_browser(command, [*base_args, "get", "text", "body"])
        if body_text:
            snapshot["text"] = body_text
            text = body_text.strip()
    if not text:
        dom_text = _try_run_agent_browser(
            command,
            [
                *base_args,
                "eval",
                "(document.documentElement && document.documentElement.innerText) ? document.documentElement.innerText : ''",
            ],
        )
        if dom_text:
            decoded_dom_text = _decode_eval_output(dom_text)
            snapshot["text"] = str(decoded_dom_text)
            text = snapshot["text"].strip()
    if not text:
        snapshot_text = _try_run_agent_browser(command, [*base_args, "snapshot", "-c"])
        if snapshot_text:
            snapshot["text"] = snapshot_text

    return snapshot


def _decode_eval_output(raw: str) -> object:
    text = raw.strip()
    if not text:
        return ""
    # Common case: direct JSON object string.
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return text

    # If eval returned a JSON-encoded string, decode one more layer.
    if isinstance(parsed, str):
        inner = parsed.strip()
        if not inner:
            return ""
        try:
            return json.loads(inner)
        except json.JSONDecodeError:
            return inner
    return parsed


def _is_blank_page_snapshot(snapshot: dict[str, str]) -> bool:
    url = (snapshot.get("url") or "").strip().lower()
    title = (snapshot.get("title") or "").strip().lower()
    text = (snapshot.get("text") or "").strip()
    html = (snapshot.get("html") or "").strip().lower()

    # about:blank is always invalid for JMC extraction, even if helper text is present.
    if url == "about:blank" or "about:blank" in url:
        return True
    if url == "":
        # Empty URL with tiny/empty text is usually a detached context.
        return len(text) < 40
    if text:
        return False
    if url in {"", "about:blank"}:
        return True
    if title in {"", "about:blank"} and ("<body" in html or "<html" in html):
        return True
    return False


def _snapshot_needs_recovery(snapshot: dict[str, str], status: RunStatus | None) -> bool:
    if _is_blank_page_snapshot(snapshot):
        return True
    text = (snapshot.get("text") or "").strip()
    if status is None and len(text) < 80:
        return True
    return False


def _recover_snapshot_from_tabs(
    *,
    command: str,
    base_args: list[str],
    jmc_url: str,
    job_id: str,
    job_match_text: str | None,
    current_snapshot: dict[str, str],
    current_status: RunStatus | None,
    current_tab_index: int | None,
) -> dict[str, str] | None:
    if current_status is not None and not _is_blank_page_snapshot(current_snapshot):
        return None

    best_snapshot = current_snapshot
    best_score = _snapshot_score(
        current_snapshot,
        status=current_status,
        jmc_url=jmc_url,
        job_id=job_id,
        job_match_text=job_match_text,
    )
    tabs = _list_tabs(command, base_args)
    if not tabs:
        return None

    tried: set[int] = set()
    if current_tab_index is not None:
        tried.add(current_tab_index)

    for tab in tabs:
        if tab.index in tried:
            continue
        tried.add(tab.index)
        if not _switch_tab(command, base_args, tab.index):
            continue
        snapshot = _capture_page_snapshot(command, base_args)
        status, _, _ = infer_jmc_status_from_page_text(
            snapshot.get("text", ""),
            job_id=job_id,
            job_match_text=job_match_text,
        )
        score = _snapshot_score(
            snapshot,
            status=status,
            jmc_url=jmc_url,
            job_id=job_id,
            job_match_text=job_match_text,
        )
        if score > best_score:
            best_score = score
            best_snapshot = snapshot

    if best_snapshot is current_snapshot:
        return None
    return best_snapshot


def _snapshot_score(
    snapshot: dict[str, str],
    *,
    status: RunStatus | None,
    jmc_url: str,
    job_id: str,
    job_match_text: str | None,
) -> int:
    text = snapshot.get("text", "") or ""
    url = (snapshot.get("url", "") or "").lower()
    title = (snapshot.get("title", "") or "").lower()
    score = min(len(text), 1200) // 6
    if not _is_blank_page_snapshot(snapshot):
        score += 120
    if status is not None:
        score += 250

    jmc_host = urlparse(jmc_url).hostname if jmc_url else None
    if jmc_host and jmc_host.lower() in url:
        score += 160
    if "/jmc" in url or "oracle" in title or "jmc" in title:
        score += 80
    if _contains_fragment(text, job_id):
        score += 140
    if job_match_text and _contains_fragment(text, job_match_text):
        score += 220
    return score


def _contains_fragment(haystack: str, needle: str) -> bool:
    text = needle.strip().lower()
    if not text:
        return False
    return text in haystack.lower()


def _list_tabs(command: str, base_args: list[str]) -> list[BrowserTab]:
    raw_json = _try_run_agent_browser(command, [*base_args, "--json", "tab", "list"])
    tabs = _parse_tab_list_json(raw_json or "")
    if tabs:
        return tabs
    raw_text = _try_run_agent_browser(command, [*base_args, "tab", "list"])
    if not raw_text:
        return []
    return _parse_tab_list_text(raw_text)


def _parse_tab_list_json(raw: str) -> list[BrowserTab]:
    text = (raw or "").strip()
    if not text:
        return []
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return []

    items: list[dict[str, object]] = []
    if isinstance(payload, list):
        items = [item for item in payload if isinstance(item, dict)]
    elif isinstance(payload, dict):
        for key in ("tabs", "items", "data"):
            node = payload.get(key)
            if isinstance(node, list):
                items = [item for item in node if isinstance(item, dict)]
                break
        if not items:
            items = [candidate for candidate in _tab_payload_candidates(payload) if candidate]

    result: list[BrowserTab] = []
    for item in items:
        index = item.get("index", item.get("id", item.get("tabId", item.get("tab"))))
        try:
            parsed_index = int(index)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        url = item.get("url")
        title = item.get("title", item.get("name"))
        result.append(
            BrowserTab(
                index=parsed_index,
                url=str(url) if isinstance(url, str) else None,
                title=str(title) if isinstance(title, str) else None,
            )
        )
    return result


def _tab_payload_candidates(payload: dict[str, object]) -> list[dict[str, object]]:
    candidates: list[dict[str, object]] = []
    if {"index", "url", "title"}.intersection(payload.keys()):
        candidates.append(payload)
    for value in payload.values():
        if isinstance(value, dict) and {"index", "url", "title"}.intersection(value.keys()):
            candidates.append(value)
    return candidates


def _parse_tab_list_text(raw: str) -> list[BrowserTab]:
    tabs: list[BrowserTab] = []
    for line in raw.splitlines():
        text = line.strip()
        if not text:
            continue
        match = re.match(r"^\*?\s*(\d+)\s+(.*)$", text)
        if not match:
            continue
        index = int(match.group(1))
        rest = match.group(2).strip()
        url_match = re.search(r"(https?://\S+|about:blank)", rest)
        url = url_match.group(1) if url_match else None
        title = rest.replace(url, "").strip() if url else rest
        tabs.append(BrowserTab(index=index, url=url, title=title or None))
    return tabs


def _switch_tab(command: str, base_args: list[str], tab_index: int) -> bool:
    try:
        _run_agent_browser(command, [*base_args, "tab", str(tab_index)], capture_output=False)
        return True
    except AgentBrowserError:
        return False


def _try_run_agent_browser(command: str, args: list[str]) -> str | None:
    try:
        return _run_agent_browser(command, args, capture_output=True)
    except AgentBrowserError:
        return None


def _normalize_scalar_output(raw: str) -> str:
    text = raw.strip()
    if not text:
        return ""
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"'}:
        text = text[1:-1]
    url_match = re.search(r"(https?://\S+|about:blank)", text)
    if url_match:
        return url_match.group(1)
    return text


def _agent_browser_base_args(
    *,
    session: str,
    session_name: str | None,
    profile: str | None,
    auto_connect: bool,
    headed: bool,
) -> list[str]:
    args: list[str] = []
    if session.strip():
        args.extend(["--session", session.strip()])
    if session_name:
        text = session_name.strip()
        if text:
            args.extend(["--session-name", text])
    if profile:
        text = profile.strip()
        if text:
            args.extend(["--profile", text])
    if auto_connect:
        args.append("--auto-connect")
    if headed:
        args.append("--headed")
    return args


def _run_agent_browser(command: str, args: list[str], capture_output: bool = True) -> str:
    full_command = [command, *args]
    try:
        result = subprocess.run(full_command, check=True, capture_output=capture_output, text=True)
    except FileNotFoundError as exc:
        raise AgentBrowserError(
            "agent-browser is not installed. Install it first (for example: `brew install agent-browser`)."
        ) from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        stdout = (exc.stdout or "").strip()
        details = stderr or stdout or str(exc) or f"exit status {exc.returncode}"
        if "ERR_NAME_NOT_RESOLVED" in details or "Name or service not known" in details:
            raise AgentBrowserError(
                "JMC host could not be resolved (DNS). Connect VPN first and verify the host resolves in terminal "
                "(for example: `nslookup <jmc-host>`), then retry."
            ) from exc
        raise AgentBrowserError(f"agent-browser command failed (exit {exc.returncode}): {details}") from exc

    return (result.stdout or "").strip()


def _check_dns_preflight(jmc_url: str) -> None:
    parsed = urlparse(jmc_url)
    host = parsed.hostname
    if not host:
        raise AgentBrowserError(f"Invalid JMC URL: {jmc_url!r}")
    try:
        socket.getaddrinfo(host, None)
    except socket.gaierror:
        # Do not hard fail because VPN/DNS may come up during manual login.
        print(
            f"Warning: DNS lookup failed for host '{host}'. If this is a private JMC host, connect VPN first, then continue."
        )
