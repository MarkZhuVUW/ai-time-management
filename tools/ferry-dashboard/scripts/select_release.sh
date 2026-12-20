#!/usr/bin/env bash
# The default is no release, including pull requests and unrelated commits.
set -euo pipefail
publish=false
case "$GITHUB_EVENT_NAME:$GITHUB_REF" in
  workflow_dispatch:refs/heads/master) publish=true ;;
  push:refs/heads/master)
    [[ "$BASE" =~ ^[0-9a-f]{40}$ ]]
    git cat-file -e "${BASE}^{commit}"
    if git diff --quiet "$BASE" "$GITHUB_SHA" -- \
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
