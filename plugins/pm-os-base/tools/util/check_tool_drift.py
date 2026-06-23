#!/usr/bin/env python3
"""
Tool Drift Guard - detects when distributed copies of plugin tool code
diverge from the canonical source.

PM-OS plugin tools live in one canonical tree (v5/plugins/) but are copied
into several distribution mirrors (the marketplace clone, the HelloAI app
bundle, the public snapshot). When a fix lands in one place and not the
others, a tool can silently break in shipped artifacts - exactly how the
daily-context Jira fetch stayed broken for ~58 days.

This guard hashes every canonical *.py tool file and compares it against the
same relative path under each mirror root. It reports files that are missing
or divergent, and (with --fix) copies the canonical version over the mirrors.

Canonical:  v5/plugins/<plugin>/...
Mirrors:    claude-plugins-marketplace/external_plugins/<plugin>/...
            apps/helloai-connector/bundle/plugins/<plugin>/...
            pm-os-v5-public/pm-os/plugins/<plugin>/...

Usage:
    python3 check_tool_drift.py              # Report drift (exit 1 if any)
    python3 check_tool_drift.py --json       # Machine-readable report
    python3 check_tool_drift.py --fix        # Copy canonical over mirrors
    python3 check_tool_drift.py --plugin pm-os-daily-workflow   # Scope to one plugin
"""

import argparse
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

# Mirror roots, relative to PM_OS_ROOT. Each is a directory that mirrors the
# canonical plugins/ layout (one <plugin>/ subdir per plugin).
MIRROR_ROOTS = [
    "claude-plugins-marketplace/external_plugins",
    "apps/helloai-connector/bundle/plugins",
    "pm-os-v5-public/pm-os/plugins",
]

CANONICAL_ROOT = "v5/plugins"

# The pip bootstrapper package lives outside the plugins layout and is copied
# between the runtime common/ tree and the hf-pm-os git repo. These drifted
# independently (the downloader/cli install fix had to be hand-synced), so
# guard them as an explicit (canonical -> mirror) directory pair.
PACKAGE_PAIRS = [
    {
        "canonical": "common/package/src/pm_os",
        "mirror": "hf-pm-os/package/src/pm_os",
    },
]

# Only guard executable tool code. Skip caches, tests, and generated artifacts.
SKIP_DIR_PARTS = {"__pycache__", "tests", "node_modules", ".pytest_cache"}


def _pm_os_root() -> Path:
    """Resolve PM-OS root from env or by walking up from this file."""
    env = os.environ.get("PM_OS_ROOT")
    if env and Path(env).exists():
        return Path(env)
    # .../v5/plugins/pm-os-base/tools/util/check_tool_drift.py -> up 6
    p = Path(__file__).resolve()
    for parent in p.parents:
        if (parent / CANONICAL_ROOT).exists():
            return parent
    return Path.cwd()


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def _canonical_tool_files(root: Path, plugin_filter: str | None) -> list[Path]:
    """Every guarded *.py file under canonical plugins/, as absolute paths."""
    base = root / CANONICAL_ROOT
    files = []
    for f in base.rglob("*.py"):
        if any(part in SKIP_DIR_PARTS for part in f.parts):
            continue
        rel_plugin = f.relative_to(base).parts[0]
        if plugin_filter and rel_plugin != plugin_filter:
            continue
        files.append(f)
    return sorted(files)


def check(root: Path, plugin_filter: str | None, apply_fix: bool) -> dict:
    base = root / CANONICAL_ROOT
    canonical = _canonical_tool_files(root, plugin_filter)
    findings = []  # one entry per (file, mirror) that diverges or is missing

    for src in canonical:
        rel = src.relative_to(base)  # e.g. pm-os-daily-workflow/tools/.../x.py
        src_hash = _sha(src)
        for mirror in MIRROR_ROOTS:
            dst = root / mirror / rel
            if not dst.exists():
                fixed = False
                if apply_fix:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                    fixed = True
                findings.append({
                    "file": str(rel), "mirror": mirror,
                    "state": "missing", "fixed": fixed,
                })
                continue
            if _sha(dst) != src_hash:
                fixed = False
                if apply_fix:
                    shutil.copy2(src, dst)
                    fixed = True
                findings.append({
                    "file": str(rel), "mirror": mirror,
                    "state": "divergent", "fixed": fixed,
                })

    # Also guard the standalone package copies (outside the plugins layout).
    if not plugin_filter:
        findings.extend(_check_package_pairs(root, apply_fix))

    return {
        "canonical_files": len(canonical),
        "mirror_roots": len([m for m in MIRROR_ROOTS if (root / m).exists()]),
        "findings": findings,
    }


def _check_package_pairs(root: Path, apply_fix: bool) -> list[dict]:
    """Compare each guarded *.py under a canonical package dir to its mirror."""
    findings = []
    for pair in PACKAGE_PAIRS:
        canon_base = root / pair["canonical"]
        mirror_base = root / pair["mirror"]
        if not canon_base.exists():
            continue
        for src in sorted(canon_base.rglob("*.py")):
            if any(part in SKIP_DIR_PARTS for part in src.parts):
                continue
            rel = src.relative_to(canon_base)
            dst = mirror_base / rel
            label = f"{pair['mirror']}/{rel}"
            if not dst.exists():
                fixed = False
                if apply_fix:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                    fixed = True
                findings.append({
                    "file": str(rel), "mirror": pair["mirror"],
                    "state": "missing", "fixed": fixed,
                })
                continue
            if _sha(dst) != _sha(src):
                fixed = False
                if apply_fix:
                    shutil.copy2(src, dst)
                    fixed = True
                findings.append({
                    "file": str(rel), "mirror": pair["mirror"],
                    "state": "divergent", "fixed": fixed,
                })
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description="Detect plugin tool drift vs canonical v5/plugins")
    parser.add_argument("--json", action="store_true", help="Machine-readable output")
    parser.add_argument("--fix", action="store_true", help="Copy canonical over divergent mirrors")
    parser.add_argument("--plugin", help="Scope to a single plugin (e.g. pm-os-daily-workflow)")
    args = parser.parse_args()

    root = _pm_os_root()
    report = check(root, args.plugin, args.fix)
    findings = report["findings"]
    divergent = [f for f in findings if f["state"] == "divergent"]
    missing = [f for f in findings if f["state"] == "missing"]

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        scope = f" (plugin={args.plugin})" if args.plugin else ""
        print(f"Tool drift check{scope}: {report['canonical_files']} canonical files "
              f"x {report['mirror_roots']} mirror roots")
        if not findings:
            print("  OK - all mirrors aligned with canonical")
        else:
            for f in findings:
                tag = "FIXED" if f.get("fixed") else f["state"].upper()
                print(f"  [{tag}] {f['file']}  <-  {f['mirror']}")
            print(f"\n  {len(divergent)} divergent, {len(missing)} missing"
                  + (" (fixed divergent copies)" if args.fix else ""))

    # Exit non-zero if drift remains unfixed (so boot/preflight/CI can gate).
    unresolved = [f for f in findings if not f.get("fixed")]
    return 1 if unresolved else 0


if __name__ == "__main__":
    sys.exit(main())
