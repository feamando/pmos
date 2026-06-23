#!/bin/bash
# bundle-pmos.sh — Assemble bundle/ for the public PM-OS Electron app.
#
# Public repo layout (pm-os-v5-public/pm-os) is plugin-based (v5): there is no
# common/ dir — tools, commands, and pipelines live INSIDE each plugin under
# plugins/pm-os-*/. The app's distributor consumes bundle/plugins/ (-> v5/plugins)
# and bundle/templates/; it does not use bundle/common. bundle/data/ is hand-
# maintained (requirements.txt, Google creds) and is preserved across runs.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_ROOT="$(dirname "$SCRIPT_DIR")"
# Public repo root is the parent of app/ (flattened layout: app/, plugins/, templates/).
PMOS_ROOT="${PM_OS_ROOT:-$(cd "$APP_ROOT/.." && pwd)}"
BUNDLE_DIR="$APP_ROOT/bundle"

echo "=== PM-OS Bundle Script (public/plugin-based) ==="
echo "  PM-OS root: $PMOS_ROOT"
echo "  Bundle dir: $BUNDLE_DIR"
echo ""

# --- Copy plugins (the v5 source of tools/commands/pipelines/skills) ---
PLUGINS_SRC="$PMOS_ROOT/plugins"
BUNDLE_PLUGINS="$BUNDLE_DIR/plugins"
if [ ! -d "$PLUGINS_SRC" ]; then
  echo "ERROR: plugins/ not found at $PLUGINS_SRC" >&2
  exit 1
fi
echo "Copying plugins..."
rm -rf "$BUNDLE_PLUGINS"
mkdir -p "$BUNDLE_PLUGINS"
for plugin_dir in "$PLUGINS_SRC"/pm-os-*; do
  [ -d "$plugin_dir" ] || continue
  plugin_name=$(basename "$plugin_dir")
  echo "  $plugin_name"
  rsync -a --exclude='__pycache__' --exclude='*.pyc' --exclude='tests/' --exclude='.git' \
    "$plugin_dir/" "$BUNDLE_PLUGINS/$plugin_name/"
done
# Marketplace manifest, if present alongside plugins
if [ -f "$PLUGINS_SRC/.claude-plugin/marketplace.json" ]; then
  mkdir -p "$BUNDLE_PLUGINS/.claude-plugin"
  cp "$PLUGINS_SRC/.claude-plugin/marketplace.json" "$BUNDLE_PLUGINS/.claude-plugin/"
fi
PLUGIN_COUNT=$(find "$BUNDLE_PLUGINS" -maxdepth 1 -type d -name "pm-os-*" | wc -l | tr -d ' ')
echo "  Bundled $PLUGIN_COUNT plugins"

# --- Copy templates (bundle/templates -> target/v5/templates) ---
if [ -d "$PMOS_ROOT/templates" ]; then
  echo "Copying templates/..."
  rm -rf "$BUNDLE_DIR/templates"
  mkdir -p "$BUNDLE_DIR/templates"
  rsync -a "$PMOS_ROOT/templates/" "$BUNDLE_DIR/templates/"
fi

# --- Google credentials if available (kept in bundle/data, preserved otherwise) ---
mkdir -p "$BUNDLE_DIR/data"
for creds in \
  "$PMOS_ROOT/plugins/pm-os-base/data/google_client_secret.json" \
  "$APP_ROOT/bundle/data/google_client_secret.json"; do
  if [ -f "$creds" ]; then
    cp "$creds" "$BUNDLE_DIR/data/google_client_secret.json"
    echo "Google OAuth credentials present."
    break
  fi
done

# --- Generate MANIFEST.json over the plugins bundle (for update integrity) ---
echo "Generating MANIFEST.json..."
( cd "$BUNDLE_PLUGINS"
  find . -type f | sort | while read -r file; do
    cksum=$(shasum -a 256 "$file" | awk '{print $1}')
    echo "  \"${file#./}\": \"$cksum\","
  done | sed '$ s/,$//' | (echo '{'; cat; echo '}')
) > "$BUNDLE_PLUGINS/MANIFEST.json"

# --- Report ---
BUNDLE_SIZE=$(du -sh "$BUNDLE_DIR" | awk '{print $1}')
FILE_COUNT=$(find "$BUNDLE_PLUGINS" -type f | wc -l | tr -d ' ')
echo ""
echo "=== Bundle Complete ==="
echo "  Total size: $BUNDLE_SIZE"
echo "  Plugin files: $FILE_COUNT"
echo "  Manifest: $BUNDLE_PLUGINS/MANIFEST.json"
