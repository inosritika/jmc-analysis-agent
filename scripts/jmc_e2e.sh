#!/usr/bin/env bash

set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"

DEFAULT_CONFIG="examples/run-config.toml"
DEFAULT_CUSTOMER_TYPE="SYSTEM"
DEFAULT_JOB_TYPE="CopilotSetup"

echo "JMC DFS Agent - End-to-End Runner"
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

read -r -p "Bucket override (optional, Enter to use config): " BUCKET_OVERRIDE

read -r -p "Insights mode [codex-cli/off/codex] (default: codex-cli): " INSIGHTS_MODE
INSIGHTS_MODE="${INSIGHTS_MODE:-codex-cli}"

read -r -p "Manual login? [Y/n]: " MANUAL_LOGIN_ANSWER
MANUAL_LOGIN_ANSWER="${MANUAL_LOGIN_ANSWER:-Y}"

read -r -p "Headed browser? [Y/n]: " HEADED_ANSWER
HEADED_ANSWER="${HEADED_ANSWER:-Y}"

SESSION_ID="jmc_ui_${JOB_ID}"
STATUS_FILE=".jmc_dfs_agent/jmc_status/${JOB_ID}.json"
PAGE_DATA_FILE=".jmc_dfs_agent/jmc_status/${JOB_ID}.page-data.json"

mkdir -p ".jmc_dfs_agent/jmc_status"

EXPORT_CMD=(
  python3 -m jmc_dfs_agent.cli jmc-browser-export
  --job-id "$JOB_ID"
  --customer-type "$CUSTOMER_TYPE"
  --job-type "$JOB_TYPE"
  --run-id "$RUN_ID"
  --jmc-url "$JMC_URL"
  --session "$SESSION_ID"
  --output-file "$STATUS_FILE"
  --page-data-file "$PAGE_DATA_FILE"
)

if [[ "$MANUAL_LOGIN_ANSWER" =~ ^[Yy]$ ]]; then
  EXPORT_CMD+=(--manual-login)
fi
if [[ "$HEADED_ANSWER" =~ ^[Yy]$ ]]; then
  EXPORT_CMD+=(--headed)
fi

echo
echo "Step 1/2: Exporting JMC status..."
PYTHONPATH=src "${EXPORT_CMD[@]}"

if [[ ! -f "$STATUS_FILE" ]]; then
  echo "Expected status file was not created: $STATUS_FILE"
  exit 1
fi

ANALYZE_CMD=(
  python3 -m jmc_dfs_agent.cli analyze-jmc-run
  "$CONFIG_PATH"
  "$STATUS_FILE"
  --insights "$INSIGHTS_MODE"
)

if [[ -n "${BUCKET_OVERRIDE// }" ]]; then
  ANALYZE_CMD+=(--bucket "$BUCKET_OVERRIDE")
fi

echo
echo "Step 2/2: Downloading and analyzing logs..."
PYTHONPATH=src "${ANALYZE_CMD[@]}"

echo
echo "Completed."
echo "Status file: $STATUS_FILE"
echo "Page data:   $PAGE_DATA_FILE"

