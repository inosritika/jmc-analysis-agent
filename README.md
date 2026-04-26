# JMC DFS Agent

`jmc-dfs-agent` is a local Python tool that watches OCI Object Storage for JMC job logs, classifies common failures, writes a report, and optionally sends a notification outside OCI.

This project is designed for the situation where:

- JMC job submission already exists.
- Logs land in OCI Object Storage.
- You have OCI CLI and/or Python SDK access.
- You do **not** want to create new OCI services such as Functions, Events, or Notifications.

## What It Does

1. Polls an OCI Object Storage bucket/prefix for the latest log object for a job.
2. Downloads the log locally.
3. Analyzes the log for common failure signatures such as:
   - missing files
   - syntax issues
   - missing dependencies
   - config parsing problems
   - permission errors
   - connectivity issues
   - resource exhaustion
4. Generates a text report and an HTML report.
5. Records the result in a local SQLite history database.
6. Sends the result to stdout or SMTP.

## Status Decision Rules

The analyzer now uses multiple conditions to decide status, instead of failing on a single weak phrase:

1. If JMC terminal status is provided (`[jmc]` config or `--jmc-status`), it is treated as the final truth for success/failed.
2. If JMC status is not provided, explicit terminal markers are checked first:
   - failure markers such as `job failed`, `execution failed`, or non-zero `exit code`
   - success markers such as `job completed successfully` or `exit code: 0`
3. If both success and failure markers appear, the **latest marker in the log wins**.
4. If no terminal marker is found, strong failure signatures are used (for example `FileNotFoundError`, `ModuleNotFoundError`, `SyntaxError`, `PermissionError`, `Traceback`).
5. Benign informational messages like “index/table does not exist” are not treated as failures by themselves.
6. If no decisive evidence is found, status is `UNKNOWN` and manual review is requested.
7. Confidence is computed from evidence (signal strength, support, conflicts, and marker position in log), not from fixed constants.

## Project Layout

- `src/jmc_dfs_agent/` contains the application code.
- `examples/` contains the sample config and sample logs.
- `tests/` contains analyzer-focused unit tests.

## Requirements

- Python `3.11+`
- OCI CLI configured, or the OCI Python SDK installed and configured

This project works with:

- OCI CLI fallback via `oci os ...`
- OCI Python SDK when the `oci` package is installed
- OCI CLI session-token auth plus `oci os object bulk-download` for prefix-based downloads

## Quick Start

1. Create a virtual environment and install the package:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

2. Copy the sample config and fill in your real values:

```bash
cp examples/run-config.toml your-run.toml
```

3. Watch for a JMC log and analyze it:

```bash
jmc-dfs-agent watch your-run.toml
```

4. Or test the analyzer with a local log first:

```bash
jmc-dfs-agent analyze-file examples/sample_failure.log --job-id demo-job --owner-email you@example.com
```

## End-to-End (One Command)

Run the full polling + analysis + notify flow:

```bash
./scripts/jmc_wait_notify.sh
```

It prompts for:

- JMC URL
- Customer Type
- Job Type
- Job ID
- Run ID
- Owner Email

Then it:

1. opens JMC export flow (manual login once),
2. polls run status until terminal,
3. downloads/analyzes logs if present (or reports missing logs),
4. adds Codex CLI insights (default),
5. sends email notification.

If you already know JMC terminal status, pass it so handled exceptions do not incorrectly mark the run failed:

```bash
jmc-dfs-agent analyze-file examples/sample_failure.log --job-id demo-job --owner-email you@example.com --jmc-status success
```

5. Optional: export JMC terminal status using `agent-browser` (manual login supported), then point `[jmc].status_file` to that JSON:

```bash
PYTHONPATH=src python3 -m jmc_dfs_agent.cli jmc-browser-export \
  --job-id "job_id" \
  --customer-type "SYSTEM" \
  --job-type "CopilotSetup" \
  --run-id "17059" \
  --job-match "SYSTEM.CopilotSetup.3001" \
  --jmc-url "https://<your-jmc-run-page-url-or-jmc-home>" \
  --monitor-url "https://<your-monitor-run-details-url>" \
  --auto-connect \
  --manual-login \
  --use-current-page \
  --tab-index 2 \
  --output-file ".jmc_dfs_agent/jmc_status/job_id.json" \
  --page-data-file ".jmc_dfs_agent/jmc_status/job_id.page-data.json" \
  --page-text-file ".jmc_dfs_agent/jmc_status/job_id.page.txt" \
  --monitor-page-text-file ".jmc_dfs_agent/jmc_status/job_id.monitor.page.txt"
```

If your URL is a list page with many runs (like JMC dashboard/list), set `--job-match` to the exact Job Name text from that row so status is read from the correct run.
If available, pass `--customer-type` and `--job-type` so dashboard/run matching follows the exact JMC naming pattern (`<customer>.<job-type>.<job-id>` and `<job-type>.<customer>.<run-id>`).
If your flow uses Monitor for identifiers, pass `--monitor-url` so the exporter also captures `Application ID`, `Dataflow Run ID`, and `Run Request ID`.
If you pass `--run-id`, the tool opens Job Runs for the job, verifies that run exists, then opens the incidents page for that run to extract `Application ID`, `Run Id`, and `Run Request Id`.
If you already opened JMC in your normal Chrome window after VPN/SSO login, use `--auto-connect --use-current-page` to reuse that session.
If extraction still targets the wrong tab, set `--tab-index` explicitly.
By default, the command now writes structured page capture data to `.jmc_dfs_agent/jmc_status/<job_id>.page-data.json` (full captured text + extracted fields), not only screenshots.

6. Optional: once `run_request_id` is captured in the JMC JSON, download and analyze the real OCI logs directly from your bucket:

```bash
PYTHONPATH=src python3 -m jmc_dfs_agent.cli analyze-jmc-run \
  examples/run-config.toml \
  .jmc_dfs_agent/jmc_status/3001.json \
  --bucket sci50_LOGS
```

This command reads `monitor.run_request_id`, lists objects under that prefix, picks the best log-like file, downloads it, and runs the analyzer.

7. Optional: enable Codex insights to summarize the full downloaded logs and suggest fixes:

```bash
export OPENAI_API_KEY="your_api_key"
PYTHONPATH=src python3 -m jmc_dfs_agent.cli analyze-jmc-run \
  examples/run-config.toml \
  .jmc_dfs_agent/jmc_status/3001.json \
  --bucket sci50_LOGS \
  --insights codex
```

Codex insights are appended to report notes/actions. Rule-based status logic still runs first.
You can also keep the key in a local file via `[insights].api_key_file` (for example `.jmc_dfs_agent/openai_api_key.txt`) instead of exporting an env var.

8. Optional: use local Codex CLI instead of OpenAI API key:

```bash
PYTHONPATH=src python3 -m jmc_dfs_agent.cli analyze-jmc-run \
  examples/run-config.toml \
  .jmc_dfs_agent/jmc_status/3001.json \
  --bucket sci50_LOGS \
  --insights codex-cli
```

This mode calls `codex exec` chunk-by-chunk, enforces a JSON output schema, and merges insights into the same report.
The CLI now prints per-step progress logs during this phase (chunk preparation, per-chunk invocation, parse, aggregation).

## Local UI

If you prefer a UI instead of typing full commands each time, launch the built-in desktop app:

```bash
PYTHONPATH=src python3 -m jmc_dfs_agent.cli ui --config examples/run-config.toml
```

UI flow:

1. Fill `Job ID`, `Customer Type`, `Job Type`, `Run ID`, and `JMC URL`.
2. Click `Export JMC Status` to run browser extraction and write `.jmc_dfs_agent/jmc_status/<job_id>.json`.
3. Click `Analyze From JMC Export` to download logs from `monitor.run_request_id` and analyze.
4. Or click `Run End-to-End` to do both in one shot.

## End-to-End Shell Script (Prompt UI)

If you want a single command with a basic prompt-based UI, run:

```bash
./scripts/jmc_e2e.sh
```

Mandatory inputs requested by the script:

- `Job ID`
- `Run ID`
- `JMC URL`

The script then:

1. runs `jmc-browser-export` and writes `.jmc_dfs_agent/jmc_status/<job_id>.json`
2. runs `analyze-jmc-run` on that JSON

## Wait Until Complete + Notify (No Repeated JMC Checks)

If you want mail as soon as the run finishes (success or fail), use:

```bash
./scripts/jmc_wait_notify.sh
```

What it does:

1. runs one manual-login export to establish JMC session
2. polls JMC status every N seconds
3. as soon as status is terminal (`SUCCESS` or `FAILED`), runs `analyze-jmc-run`
4. sends notification using your `[notify]` config

## Config Format

The tool reads a TOML file with these sections:

- `[run]` identifies the job, log bucket, prefix, and owner email.
- `[jmc]` optionally provides JMC terminal status (or a status file) as source of truth.
- `[oci]` defines CLI/SDK backend preferences and OCI config profile.
- `[oci]` can also force CLI session auth and bulk-download mode for bucket prefixes.
- `[watch]` controls polling, local downloads, report output, and history DB.
- `[notify]` controls stdout or SMTP delivery.
- `[insights]` optionally enables Codex-based full-log insights.

See `examples/run-config.toml` for a complete template.

`[jmc]` options:

```toml
[jmc]
# Option 1: direct terminal status from JMC UI/API
status = "success" # or "failed"

# Option 2: read status from file exported by your run tooling
status_file = "/absolute/path/to/jmc-status.json"
status_key = "job.status"
```

The `jmc-browser-export` command writes this JSON structure by default:

```json
{
  "job": {
    "id": "job_id",
    "status": "FAILED",
    "status_text": "Failed",
    "status_hint_line": "Status: Failed",
    "url": "https://...",
    "captured_page_url": "https://.../jmc/monitor",
    "captured_page_title": "ORACLE JMC",
    "source": "agent-browser",
    "captured_at": "2026-04-18T07:00:00+00:00"
  }
}
```

## Authentication

The tool never stores OCI secrets itself.

- For CLI access, it uses your existing `oci` authentication context.
- For SDK access, it reads the OCI config profile from `~/.oci/config` by default.

If your company uses SSO/session tokens, authenticate locally first and then run this tool in the same environment.

### OCI CLI Session-Token Mode

If your current workflow already uses:

```bash
oci session authenticate --profile "<profile>" --region "<region>"
oci os object bulk-download ... --auth security_token
```

then use the bundled `examples/run-config.toml` as your starting point.

Key OCI settings:

```toml
[oci]
backend = "cli"
auth = "security_token"
authenticate_session = true
cli_download_mode = "bulk-download"
```

With this mode, the tool:

1. opens `oci session authenticate` once at startup
2. polls the bucket prefix through the OCI CLI
3. uses `bulk-download` to fetch the prefix locally when a matching log is found
4. resolves the best matching downloaded file and analyzes it

Important:

- `prefix` should be the bucket folder for the current JMC run, not the whole bucket
- if your logs are stored under a job-specific path, use that full prefix such as `CustomMetadata/job_id/`
- a blank `prefix` is allowed, but in `bulk-download` mode it may download a much broader set of objects
- if `profile` is blank and `auth = "security_token"`, the tool auto-uses profile `JMC_DFS_AGENT_SESSION`
- session authentication now passes the profile name non-interactively, so you should not be prompted to type it

## SMTP Notification

For SMTP mode, update the `[notify]` section:

```toml
[notify]
mode = "smtp"
smtp_host = "localhost"
smtp_port = 1025
from_email = "jmc-dfs-agent@example.com"
```

`[insights]` options:

```toml
[insights]
mode = "off" # "off" | "codex" | "codex-cli"
model = "gpt-5.3-codex"
max_chunk_chars = 120000
max_chunks = 12
timeout_seconds = 60
codex_cli_binary = "codex"
api_key_env = "OPENAI_API_KEY"
api_key_file = ".jmc_dfs_agent/openai_api_key.txt"
api_base = "https://api.openai.com/v1"
```

If you want to avoid real mail during testing, point this at a local SMTP catcher such as Mailpit.

## Development

Run the tests:

```bash
python3 -m unittest discover -s tests -v
```

## Current Assumptions

- A job-specific bucket prefix is known after the JMC run is submitted.
- The latest object in that prefix is the log you want, unless `expected_log_filename` is set.
- The first version is rule-based, not LLM-based.
- Notifications are sent outside OCI.
