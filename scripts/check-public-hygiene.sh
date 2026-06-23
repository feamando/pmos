#!/usr/bin/env bash
# check-public-hygiene.sh — guard the PUBLIC PM-OS repo against internal leakage.
#
# Targets the SPECIFIC regressions the internal->public sync keeps causing, plus
# PII/secrets. Deliberately NOT a broad "HelloAI"/"HelloFresh" word grep: those
# strings appear legitimately (internal type names like HelloAIAPI, log paths,
# and "HelloFresh" as a brand name in the analytics tooling). We only block the
# things that are unambiguously wrong in public source:
#
#   1. Proprietary "Agrandir" font (licensing risk) — anywhere in app/plugins.
#   2. "Source Sans Pro" — the internal theme font that replaces public Inter/Krub.
#   3. HelloFresh green hex (#067a45 / #056238 / #064f38) in app UI/branding.
#   4. App-identity regressions in electron-builder.yml (com.hellofresh appId,
#      productName: HelloAI) and the green splash background.
#   5. Personal / colleague PII (work + colleague emails, internal Slack IDs).
#   6. Obvious secrets (Slack/GitHub tokens, private keys).
#
# Run locally:  bash scripts/check-public-hygiene.sh
# Runs in CI:   .github/workflows/public-hygiene.yml on every push / PR.

set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

EXCLUDE_RE='(/node_modules/|/out/|/dist/|/bundle/|\.woff2$|\.png$|\.icns$|\.ico$|package-lock\.json$|scripts/check-public-hygiene\.sh$)'

# Each check: "<label>|<glob-paths>|<ERE>"
#   glob-paths is space-separated; passed to `git ls-files`.
CHECKS=(
  "Proprietary Agrandir font (licensing risk)|app/src plugins|Agrandir"
  "Source Sans Pro (internal theme font; public uses Inter/Krub)|app/src|Source Sans Pro"
  "HelloFresh green theme color|app/src/renderer app/splash app/electron-builder.yml|#067a45|#056238|#064[fF]38"
  "Internal app identity (appId/productName) in electron-builder|app/electron-builder.yml|com\.hellofresh|productName: *\"?HelloAI"
  "Personal email leak|app/src plugins|nikita\.gorshkov@"
  "Colleague email leak (third-party PII)|app/src plugins|[a-z.]+@hellofresh\.com"
  "Internal Slack channel IDs|app/src plugins|C042XGZUQKT|C0ACTEZMA5S|G018LQBLWGZ"
  "Slack bot/user token|app/src plugins|xox[bp]-[0-9]"
  "GitHub personal access token|app/src plugins|ghp_[A-Za-z0-9]{20}"
  "Private key block|app/src plugins|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)

fail=0
scanned_any=0
for entry in "${CHECKS[@]}"; do
  label="${entry%%|*}"
  rest="${entry#*|}"
  paths="${rest%%|*}"
  regex="${rest#*|}"   # remainder is the ERE (|-alternation preserved)

  files="$(git ls-files -- $paths 2>/dev/null | grep -vE "$EXCLUDE_RE")"
  [ -z "$files" ] && continue
  scanned_any=1

  hits="$(printf '%s\n' "$files" | tr '\n' '\0' | xargs -0 grep -nE "$regex" 2>/dev/null)"
  if [ -n "$hits" ]; then
    echo "::group::BLOCKED: $label"
    printf '%s\n' "$hits"
    echo "::endgroup::"
    fail=1
  fi
done

if [ "$scanned_any" -eq 0 ]; then
  echo "check-public-hygiene: no files matched (run from repo root)." >&2
  exit 2
fi

if [ "$fail" -ne 0 ]; then
  echo ""
  echo "❌ Public-hygiene check FAILED. The matches above are internal-only and"
  echo "   must not ship in the public repo. Fix them, or if a match is a genuine"
  echo "   false positive, narrow the pattern in scripts/check-public-hygiene.sh."
  exit 1
fi

echo "✅ Public-hygiene check passed: no internal branding, fonts, PII, or secrets found."
