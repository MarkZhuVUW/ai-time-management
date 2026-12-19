#!/usr/bin/env bash
# Public Actions logs must not contain private command output or summaries.
# Preserve the exit status, but keep detailed diagnostics on the private host.
set -euo pipefail
umask 077
folder="$(mktemp -d)"
trap 'rm -rf "$folder"' EXIT
export GITHUB_STEP_SUMMARY="$folder/summary" GITHUB_OUTPUT="$folder/output" GITHUB_ENV="$folder/env" GITHUB_PATH="$folder/path" GITHUB_STATE="$folder/state"
for file in summary output env path state; do : > "$folder/$file"; done
if "$@" >"$folder/diagnostic" 2>&1; then
  echo 'Protected operation succeeded.'
else
  status=$?
  echo "::error::Protected operation failed (exit $status); inspect the private service directly."
  exit "$status"
fi
