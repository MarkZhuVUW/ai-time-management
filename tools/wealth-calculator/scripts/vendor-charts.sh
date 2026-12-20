#!/usr/bin/env bash
# Run from tools/wealth-calculator; regenerate the checked-in offline D3 subset.
set -euo pipefail
npm install --no-save --no-package-lock --no-audit --no-fund --ignore-scripts \
  d3-array@3.2.4 d3-path@3.1.1 d3-selection@3.0.0 d3-shape@3.2.0 esbuild@0.25.12
bundle="$(mktemp)"
trap 'rm -f "$bundle"' EXIT
./node_modules/.bin/esbuild chart-library-entry.mjs --bundle --format=esm --minify --legal-comments=inline --outfile="$bundle"
{
  printf '/*! @license\n'
  for module in d3-array d3-path d3-selection d3-shape; do
    printf '%s %s\n' "$module" "$(node -p "require('./node_modules/$module/package.json').version")"
    cat "node_modules/$module/LICENSE"
    printf '\n'
  done
  printf '*/\n'
  cat "$bundle"
} > site/d3-charts.mjs
