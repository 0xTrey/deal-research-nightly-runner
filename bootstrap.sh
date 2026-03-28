#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECTS_ROOT="${FOLLOZE_PROJECTS_ROOT:-$(cd "$SCRIPT_DIR/.." && pwd)}"

if [[ -z "${PYTHON_BIN:-}" ]]; then
  if [[ -x "/opt/homebrew/opt/python@3.13/libexec/bin/python3" ]]; then
    PYTHON_BIN="/opt/homebrew/opt/python@3.13/libexec/bin/python3"
  else
    PYTHON_BIN="$(command -v python3)"
  fi
fi

load_env_file() {
  local path="$1"
  if [[ -f "$path" ]]; then
    set -a
    # shellcheck disable=SC1090
    source "$path"
    set +a
  fi
}

read_secret() {
  local service="$1"
  security find-generic-password -s "$service" -w 2>/dev/null || true
}

require_secret() {
  local service="$1"
  local value
  value="$(read_secret "$service")"
  if [[ -z "$value" ]]; then
    echo "Missing keychain secret: $service" >&2
    exit 1
  fi
  printf '%s' "$value"
}

load_env_file "$SCRIPT_DIR/.env"
load_env_file "$PROJECTS_ROOT/deal-research/.env"

export FOLLOZE_PROJECTS_ROOT="$PROJECTS_ROOT"
export GOOGLE_WORKSPACE_PATH="${GOOGLE_WORKSPACE_PATH:-$PROJECTS_ROOT/google-workspace}"
export PYTHONPATH="$GOOGLE_WORKSPACE_PATH${PYTHONPATH:+:$PYTHONPATH}"

export APOLLO_API_KEY="${APOLLO_API_KEY:-$(require_secret apollo-api)}"
export TAVILY_API_KEY="${TAVILY_API_KEY:-$(require_secret tavily-api)}"
export BRAVE_API_KEY="${BRAVE_API_KEY:-$(require_secret brave-search-api)}"
export PERPLEXITY_API_KEY="${PERPLEXITY_API_KEY:-$(require_secret perplexity-api)}"
export AI_DEEPSEEK_KEY="${AI_DEEPSEEK_KEY:-$(require_secret deepseek-api)}"
export AI_OPENAI_KEY="${AI_OPENAI_KEY:-$(require_secret openai-api)}"

GEMINI_KEY="${GEMINI_API_KEY:-${AI_GEMINI_KEY:-$(require_secret gemini-deal-research-api)}}"
export GEMINI_API_KEY="$GEMINI_KEY"
export AI_GEMINI_KEY="$GEMINI_KEY"

if [[ -z "${GOOGLE_DRIVE_FOLDER_ID:-}" ]]; then
  echo "GOOGLE_DRIVE_FOLDER_ID is required. Set it in deal-research/.env or runner .env." >&2
  exit 1
fi

exec "$PYTHON_BIN" "$SCRIPT_DIR/runner.py" "$@"
