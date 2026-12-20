#!/usr/bin/env bash
# The default is no release, including pull requests and unrelated commits.
set -euo pipefail
publish=false
# A CI container may run as a different UID from the owner of the checkout.
# Trust only this working tree, never disable the ownership check globally.
repo_git() { git -c "safe.directory=$(pwd -P)" "$@"; }
case "$GITHUB_EVENT_NAME:$GITHUB_REF" in
  workflow_dispatch:refs/heads/master) publish=true ;;
  push:refs/heads/master)
    [[ "$BASE" =~ ^[0-9a-f]{40}$ ]]
    repo_git cat-file -e "${BASE}^{commit}"
    if repo_git diff --quiet "$BASE" "$GITHUB_SHA" -- \
      .github/workflows/ferry-realtime.yml tools/ferry-dashboard/site \
      tools/ferry-dashboard/scripts/stage.py tools/ferry-dashboard/scripts/select_release.sh \
      tools/ferry-dashboard/deploy/install.py; then
      publish=false
    else
      status=$?
      [[ "$status" == 1 ]]
      publish=true
    fi ;;
esac
echo "publish=$publish" >> "$GITHUB_OUTPUT"
