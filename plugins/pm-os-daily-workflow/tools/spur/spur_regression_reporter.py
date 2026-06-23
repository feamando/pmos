#!/usr/bin/env python3
"""
Spur Regression Reporter

Checks Spur test plan results and posts to Slack. Supports multiple plans,
each with its own channel and check frequency.

Usage:
    python3 spur_regression_reporter.py                    # Check all plans
    python3 spur_regression_reporter.py --plan tpt-funnel  # Check one plan
    python3 spur_regression_reporter.py --frequency daily  # Only daily plans
    python3 spur_regression_reporter.py --dry-run          # Print, don't post
    python3 spur_regression_reporter.py --only-failures    # Post only on fail

Config (user/config.yaml):
    integrations:
      spur:
        enabled: true
        plans:
          - id: tpt-funnel
            name: TPT Funnel Regression
            test_plan_id: 1094
            slack_channel: C0XXXXXXXXX   # Optional, falls back to integrations.slack.channel
            frequency: daily             # daily | weekly | manual

Version: 5.1.0
"""

import argparse
import json
import logging
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger(__name__)

try:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent.parent / "pm-os-base" / "tools" / "core"))
    from config_loader import get_config
    from connector_bridge import get_auth
    from path_resolver import get_paths
except ImportError:
    get_config = None
    get_auth = None
    get_paths = None


def _resolve_results_dir() -> Path:
    if get_paths:
        try:
            return get_paths().user / "brain" / "Testing"
        except Exception:
            pass
    user_dir = os.environ.get("PM_OS_USER", str(Path.home() / "pm-os" / "user"))
    return Path(user_dir) / "brain" / "Testing"


def _get_spur_plans() -> List[dict]:
    if get_config:
        try:
            config = get_config()
            spur = config.get("integrations.spur", {}) or {}
            return spur.get("plans", []) or []
        except Exception:
            pass
    return []


def _get_slack_fallback_channel() -> Optional[str]:
    if get_config:
        try:
            config = get_config()
            return config.get("integrations.slack.channel")
        except Exception:
            pass
    return None


def _call_spur_mcp(tool_name: str, params: dict) -> str:
    cmd = [
        "claude", "--print", "--allowedTools", tool_name,
        "-p", f"Call {tool_name} with params: {json.dumps(params)}. Return only the raw tool output."
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        return result.stdout
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        logger.error(f"MCP call failed: {e}")
        return ""


def get_latest_run_results(test_plan_id: int) -> dict:
    output = _call_spur_mcp("mcp__Spur__get_test_plan_runs", {"test_plan_id": test_plan_id, "limit": 1})

    parsed = {
        "status": "unknown",
        "passed": 0,
        "failed": 0,
        "total": 0,
        "failures": [],
        "run_url": f"https://app.spurtest.com/test-plans/{test_plan_id}",
        "run_id": None,
    }

    for line in output.split("\n"):
        if "run_id:" in line:
            parts = line.split("|")
            for part in parts:
                part = part.strip()
                if part.startswith("run_id:"):
                    try:
                        parsed["run_id"] = int(part.split(":")[1].strip())
                    except ValueError:
                        pass
                if "passed" in part and "failed" in part:
                    m = re.search(r"(\d+) passed, (\d+) failed.*\((\d+) total\)", part)
                    if m:
                        parsed["passed"] = int(m.group(1))
                        parsed["failed"] = int(m.group(2))
                        parsed["total"] = int(m.group(3))
                if "COMPLETE" in part.upper():
                    parsed["status"] = "complete"
                elif "ACTIVE" in part.upper() and parsed["status"] == "unknown":
                    parsed["status"] = "active"

    if parsed["run_id"]:
        parsed["run_url"] = f"https://app.spurtest.com/test-plans/{test_plan_id}/runs/{parsed['run_id']}"

    if parsed["failed"] > 0 and parsed["run_id"]:
        detail_output = _call_spur_mcp("mcp__Spur__get_test_plan_run_overview", {"run_id": parsed["run_id"]})
        for line in detail_output.split("\n"):
            if "[FAILED]" in line:
                parsed["failures"].append(line.strip())

    if parsed["failed"] == 0 and parsed["passed"] > 0:
        parsed["status"] = "pass"
    elif parsed["failed"] > 0:
        parsed["status"] = "fail"

    return parsed


def format_slack_message(plan_name: str, results: dict) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    if results["status"] == "pass":
        indicator = "[PASS]"
    elif results["status"] == "fail":
        indicator = "[FAIL]"
    else:
        indicator = "[?]"

    lines = [
        f"{indicator} *{plan_name}*",
        f"Results: {results['passed']} passed, {results['failed']} failed ({results['total']} total)",
        f"Time: {now}",
        f"<{results['run_url']}|View in Spur>",
    ]

    if results["failures"]:
        lines.append("")
        lines.append("*Failed tests:*")
        for failure in results["failures"][:5]:
            lines.append(f"  {failure}")

    return "\n".join(lines)


def post_to_slack(channel: str, text: str, dry_run: bool = False) -> bool:
    if dry_run:
        print(f"[DRY RUN] Would post to {channel}:")
        print(text)
        print("")
        return True

    token = os.environ.get("SLACK_BOT_TOKEN")
    if not token and get_auth:
        try:
            auth = get_auth("slack")
            token = auth.token
        except Exception:
            pass

    if not token:
        logger.error("No SLACK_BOT_TOKEN available")
        return False

    try:
        from slack_sdk import WebClient
        client = WebClient(token=token)
        is_fail = "[FAIL]" in text
        color = "#dc3545" if is_fail else "#36a64f"
        client.chat_postMessage(
            channel=channel,
            text=text,
            attachments=[{"color": color, "text": text, "footer": "Spur Regression Reporter"}],
            unfurl_links=False,
        )
        return True
    except Exception as e:
        logger.error(f"Slack post failed: {e}")
        return False


def save_results_to_brain(plan_id: str, results: dict):
    results_dir = _resolve_results_dir()
    log_path = results_dir / f"{plan_id}-DAILY-LOG.md"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    notes = ""
    if results["failures"]:
        notes = results["failures"][0][:60] + "..."

    entry = f"| {now} | {results['status']} | {results['passed']}/{results['total']} | {results['run_url']} | {notes} |"

    if not log_path.exists():
        log_path.parent.mkdir(parents=True, exist_ok=True)
        header = f"---\ntype: test_log\nproject: {plan_id}\narea: regression\n---\n\n# {plan_id} Regression Log\n\n| Date | Status | Passed | Link | Notes |\n|------|--------|--------|------|-------|\n"
        log_path.write_text(header + entry + "\n")
    else:
        with open(log_path, "a") as f:
            f.write(entry + "\n")

    logger.info(f"Logged to {log_path}")


def main():
    parser = argparse.ArgumentParser(description="Spur Regression Reporter")
    parser.add_argument("--plan", default=None, help="Check a specific plan by ID")
    parser.add_argument("--frequency", default=None, choices=["daily", "weekly", "manual"], help="Filter plans by frequency")
    parser.add_argument("--dry-run", action="store_true", help="Print results without posting to Slack")
    parser.add_argument("--only-failures", action="store_true", help="Only post to Slack on failure")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    plans = _get_spur_plans()
    if not plans:
        print("ERROR: No plans configured. Set integrations.spur.plans in config.yaml.", file=sys.stderr)
        sys.exit(1)

    if args.plan:
        plans = [p for p in plans if p.get("id") == args.plan]
        if not plans:
            print(f"ERROR: Plan '{args.plan}' not found in config.", file=sys.stderr)
            sys.exit(1)

    if args.frequency:
        plans = [p for p in plans if p.get("frequency") == args.frequency]
        if not plans:
            print(f"INFO: No plans with frequency '{args.frequency}'.")
            return

    slack_fallback = _get_slack_fallback_channel()
    checked = 0
    failures_found = 0

    for plan in plans:
        plan_id = plan.get("id", "unknown")
        plan_name = plan.get("name", plan_id)
        test_plan_id = plan.get("test_plan_id")

        if not test_plan_id:
            print(f"INFO: Skipping '{plan_name}' (no test_plan_id configured)")
            continue

        print(f"INFO: Checking '{plan_name}' (plan {test_plan_id})...")
        results = get_latest_run_results(int(test_plan_id))
        print(f"INFO:   Status: {results['status']} ({results['passed']} passed, {results['failed']} failed)")

        save_results_to_brain(plan_id, results)
        checked += 1

        if args.only_failures and results["status"] == "pass":
            continue

        if results["status"] == "fail":
            failures_found += 1

        channel = plan.get("slack_channel") or slack_fallback
        if not channel:
            print(f"WARNING: No Slack channel for '{plan_name}' and no fallback configured. Skipping post.")
            continue

        text = format_slack_message(plan_name, results)
        post_to_slack(channel, text, dry_run=args.dry_run)

    print(f"INFO: Done. Checked {checked} plan(s), {failures_found} with failures.")


if __name__ == "__main__":
    main()
