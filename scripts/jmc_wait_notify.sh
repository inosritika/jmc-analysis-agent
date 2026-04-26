#!/usr/bin/env bash

set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"

DEFAULT_CONFIG="examples/run-config.toml"
DEFAULT_CUSTOMER_TYPE="SYSTEM"
DEFAULT_JOB_TYPE="Setup"
DEFAULT_POLL_SECONDS="60"

echo "JMC DFS Agent - Wait And Notify"
echo "This script polls JMC until run status is terminal, analyzes logs, adds Codex insights, and sends notification."
echo

if [[ -f "$DEFAULT_CONFIG" ]]; then
  CONFIG_PATH="$DEFAULT_CONFIG"
else
  read -r -p "Config TOML path: " CONFIG_PATH
fi

read -r -p "Job ID (mandatory): " JOB_ID
if [[ -z "${JOB_ID// }" ]]; then
  echo "Job ID is required."
  exit 2
fi

read -r -p "Run ID (mandatory): " RUN_ID
if [[ -z "${RUN_ID// }" ]]; then
  echo "Run ID is required."
  exit 2
fi

read -r -p "JMC URL (mandatory): " JMC_URL
if [[ -z "${JMC_URL// }" ]]; then
  echo "JMC URL is required."
  exit 2
fi

read -r -p "Customer Type [${DEFAULT_CUSTOMER_TYPE}]: " CUSTOMER_TYPE
CUSTOMER_TYPE="${CUSTOMER_TYPE:-$DEFAULT_CUSTOMER_TYPE}"

read -r -p "Job Type [${DEFAULT_JOB_TYPE}]: " JOB_TYPE
JOB_TYPE="${JOB_TYPE:-$DEFAULT_JOB_TYPE}"

read -r -p "Owner email (mandatory): " OWNER_EMAIL
if [[ -z "${OWNER_EMAIL// }" ]]; then
  echo "Owner email is required."
  exit 2
fi

read -r -p "Poll interval seconds [${DEFAULT_POLL_SECONDS}]: " POLL_SECONDS
POLL_SECONDS="${POLL_SECONDS:-$DEFAULT_POLL_SECONDS}"

read -r -p "Bucket override (optional, Enter to use config): " BUCKET_OVERRIDE

read -r -p "Insights mode [codex-cli/off/codex] (default: codex-cli): " INSIGHTS_MODE
INSIGHTS_MODE="${INSIGHTS_MODE:-codex-cli}"

SESSION_ID="jmc_watch_${JOB_ID}"
STATUS_FILE=".jmc_dfs_agent/jmc_status/${JOB_ID}.json"
PAGE_DATA_FILE=".jmc_dfs_agent/jmc_status/${JOB_ID}.page-data.json"

mkdir -p ".jmc_dfs_agent/jmc_status"

run_analysis_and_notify() {
  local terminal_status="$1"
  echo "Terminal status reached: ${terminal_status}. Running analyze-jmc-run and sending notification..."
  ANALYZE_CMD=(
    python3 -m jmc_dfs_agent.cli analyze-jmc-run
    "$CONFIG_PATH"
    "$STATUS_FILE"
    --insights "$INSIGHTS_MODE"
    --owner-email "$OWNER_EMAIL"
  )
  if [[ -n "${BUCKET_OVERRIDE// }" ]]; then
    ANALYZE_CMD+=(--bucket "$BUCKET_OVERRIDE")
  fi
  PYTHONPATH=src "${ANALYZE_CMD[@]}"
  echo "Done. Notification/report flow completed."
}

is_non_terminal_status() {
  local value="$1"
  case "$value" in
    unknown|running|queued|pending|in_progress|"in progress"|submitted)
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}

echo
echo "Step 1: Initial login/export (manual once)"
PYTHONPATH=src python3 -m jmc_dfs_agent.cli jmc-browser-export \
  --job-id "$JOB_ID" \
  --customer-type "$CUSTOMER_TYPE" \
  --job-type "$JOB_TYPE" \
  --run-id "$RUN_ID" \
  --jmc-url "$JMC_URL" \
  --session "$SESSION_ID" \
  --manual-login \
  --headed \
  --output-file "$STATUS_FILE" \
  --page-data-file "$PAGE_DATA_FILE"

echo
echo "Step 2: Polling JMC every ${POLL_SECONDS}s until terminal status..."

while true; do
  set +e
  PYTHONPATH=src python3 -m jmc_dfs_agent.cli jmc-browser-export \
    --job-id "$JOB_ID" \
    --customer-type "$CUSTOMER_TYPE" \
    --job-type "$JOB_TYPE" \
    --run-id "$RUN_ID" \
    --jmc-url "$JMC_URL" \
    --session "$SESSION_ID" \
    --auto-connect \
    --output-file "$STATUS_FILE" \
    --page-data-file "$PAGE_DATA_FILE" >/tmp/jmc_wait_notify_export.log 2>&1
  EXPORT_RC=$?
  set -e

  if [[ $EXPORT_RC -ne 0 ]]; then
    echo "Export retry failed (rc=$EXPORT_RC). Will retry in ${POLL_SECONDS}s."
    tail -n 5 /tmp/jmc_wait_notify_export.log || true
    sleep "$POLL_SECONDS"
    continue
  fi

  STATUS_VALUE="$(python3 - <<PY
import json
from pathlib import Path
path = Path("${STATUS_FILE}")
if not path.exists():
    print("unknown")
else:
    data = json.loads(path.read_text(encoding="utf-8"))
    status = str(((data.get("job") or {}).get("status") or "unknown")).strip().lower()
    print(status or "unknown")
PY
)"

  NOW_TS="$(date '+%Y-%m-%d %H:%M:%S')"
  echo "[${NOW_TS}] Current JMC status: ${STATUS_VALUE}"

  if ! is_non_terminal_status "$STATUS_VALUE"; then
    run_analysis_and_notify "$STATUS_VALUE"
    break
  fi

  sleep "$POLL_SECONDS"
done
