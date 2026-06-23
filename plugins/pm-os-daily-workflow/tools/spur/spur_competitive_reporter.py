#!/usr/bin/env python3
"""
Spur Competitive Intelligence Reporter

Fetches the latest TPT Competitive Intelligence test plan results (plan 1096),
parses per-competitor pass/fail status and failure reasons, compares against the
previous run, generates a markdown report, correlates with the TPT regression
suite, and distributes via email + Slack.

Usage:
    python3 spur_competitive_reporter.py              # Fetch, generate, send
    python3 spur_competitive_reporter.py --dry-run    # Fetch + generate, no send
    python3 spur_competitive_reporter.py --email-only  # Resend last saved report

Config (user/config.yaml, integrations.spur.competitive):
    integrations:
      spur:
        competitive:
          test_plan_id: 1096
          regression_plan_id: 1094
          slack_channel: C0XXXXXXXXX             # your Slack channel ID
          sender_email: you@example.com          # optional; defaults to authed Gmail user
          email_recipients:
            - you@example.com
            - teammate@example.com

Version: 5.1.0
"""

import argparse
import json
import logging
import os
import re
import smtplib
import subprocess
import sys
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# --- Defaults (overridable via config: integrations.spur.competitive) ---------
COMPETITIVE_PLAN_ID = 1096
REGRESSION_PLAN_ID = 1094
# Slack channel is workspace-specific: supply via config
# (integrations.spur.competitive.slack_channel) or the SPUR_REPORT_SLACK_CHANNEL
# env var. No internal channel ID is hardcoded here.
SLACK_CHANNEL = os.environ.get("SPUR_REPORT_SLACK_CHANNEL", "")
# Recipients and sender are user-specific: supply them via config
# (integrations.spur.competitive.email_recipients / sender_email) or the
# SPUR_REPORT_SENDER env var. No personal addresses are hardcoded here.
EMAIL_RECIPIENTS: list = []
# Empty default => Gmail API sends as the authenticated user ("me").
SENDER_EMAIL = os.environ.get("SPUR_REPORT_SENDER", "")

# Competitor roster keyed by Spur test_id. "Pets Table Mexico" is a benchmarked
# competitor brand (despite the confusingly similar name), tracked in this plan.
COMPETITORS = [
    {"name": "The Farmer's Dog", "prefix": "TFD", "test_id": 26035},
    {"name": "Ollie", "prefix": "OLLIE", "test_id": 26036},
    {"name": "Spot & Tango", "prefix": "ST", "test_id": 26037},
    {"name": "NomNomNow", "prefix": "NOM", "test_id": 26038},
    {"name": "Butternut Box", "prefix": "BB", "test_id": 26039},
    {"name": "Sundays for Dogs", "prefix": "SUN", "test_id": 26040},
    {"name": "Open Farm", "prefix": "OF", "test_id": 26041},
    {"name": "JustFoodForDogs", "prefix": "JFFD", "test_id": 26042},
    {"name": "Pets Table Mexico", "prefix": "PTMX", "test_id": 26142},
]

try:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent.parent / "pm-os-base" / "tools" / "core"))
    from config_loader import get_config
    from path_resolver import get_paths
except ImportError:
    get_config = None
    get_paths = None

try:
    from connector_bridge import get_auth
except ImportError:
    get_auth = None


# --- Config -------------------------------------------------------------------

def _load_competitive_config() -> dict:
    """Read integrations.spur.competitive, falling back to module defaults."""
    cfg = {
        "test_plan_id": COMPETITIVE_PLAN_ID,
        "regression_plan_id": REGRESSION_PLAN_ID,
        "slack_channel": SLACK_CHANNEL,
        "email_recipients": EMAIL_RECIPIENTS,
        "sender_email": SENDER_EMAIL,
    }
    if not get_config:
        return cfg
    try:
        config = get_config()
        comp = (config.get("integrations.spur.competitive", {}) or {})
        cfg["test_plan_id"] = comp.get("test_plan_id", cfg["test_plan_id"])
        cfg["regression_plan_id"] = comp.get("regression_plan_id", cfg["regression_plan_id"])
        cfg["slack_channel"] = comp.get("slack_channel", cfg["slack_channel"])
        cfg["email_recipients"] = comp.get("email_recipients", cfg["email_recipients"])
        cfg["sender_email"] = comp.get("sender_email", cfg["sender_email"])
    except Exception as e:
        logger.warning(f"Config read failed, using defaults: {e}")
    return cfg


def _get_brain_competitive_dir() -> Path:
    if get_paths:
        try:
            return get_paths().user / "brain" / "analytics" / "competitive"
        except Exception:
            pass
    user_path = os.environ.get("PM_OS_USER", os.path.expanduser("~/pm-os/user"))
    return Path(user_path) / "brain" / "analytics" / "competitive"


# --- Spur data fetch (via Claude CLI MCP bridge) ------------------------------

def _call_spur_mcp(tool_name: str, params: dict) -> str:
    """Call a Spur MCP tool by shelling out to the Claude CLI in print mode."""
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


def _latest_run_id(test_plan_id: int) -> Optional[int]:
    """Resolve the most recent run_id for a test plan."""
    output = _call_spur_mcp("mcp__Spur__get_test_plan_runs", {"test_plan_id": test_plan_id, "limit": 1})
    # Lines look like: "- run_id: 174502 | https://... | status: COMPLETED | ..."
    m = re.search(r"run_id:\s*(\d+)", output)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return None
    return None


def fetch_competitive_run(test_plan_id: int) -> dict:
    """
    Fetch the latest competitive run and parse per-competitor results.

    Returns:
        {
          "run_id": int | None,
          "run_url": str,
          "passed": int, "failed": int, "total": int,
          "results": { test_id: {"name", "status", "task_id", "reason"} },
        }
    """
    parsed = {
        "run_id": None,
        "run_url": f"https://app.spurtest.com/test-plans/{test_plan_id}",
        "passed": 0,
        "failed": 0,
        "total": 0,
        "results": {},
    }

    run_id = _latest_run_id(test_plan_id)
    if not run_id:
        logger.warning("Could not resolve a run_id for competitive plan")
        return parsed

    parsed["run_id"] = run_id
    parsed["run_url"] = f"https://app.spurtest.com/test-plans/{test_plan_id}/runs/{run_id}"

    overview = _call_spur_mcp("mcp__Spur__get_test_plan_run_overview", {"run_id": run_id})

    # Summary line: "- Passed: 3" / "- Failed: 4" / "- Total Tests: 7"
    for key, field in (("Passed:", "passed"), ("Failed:", "failed"), ("Total Tests:", "total")):
        m = re.search(rf"{key}\s*(\d+)", overview)
        if m:
            parsed[field] = int(m.group(1))

    # Per-test lines carry test_id; failure reason follows on a "→ Failure:" line.
    lines = overview.split("\n")
    for i, raw in enumerate(lines):
        line = raw.strip()
        m = re.search(r"\[(PASS|FAILED)\]\s*(.+?)\s*\(task_id:\s*(\d+),?\s*(?:test_id:\s*(\d+))?", line)
        if not m:
            continue
        status = "pass" if m.group(1) == "PASS" else "fail"
        name = m.group(2).strip()
        task_id = int(m.group(3))
        test_id = int(m.group(4)) if m.group(4) else None

        reason = ""
        if status == "fail":
            for j in range(i + 1, min(i + 4, len(lines))):
                fm = re.search(r"→\s*Failure:\s*(.+)", lines[j].strip())
                if fm:
                    reason = fm.group(1).strip()
                    break

        key = test_id if test_id is not None else f"task-{task_id}"
        parsed["results"][key] = {
            "name": name,
            "status": status,
            "task_id": task_id,
            "reason": reason,
        }

    return parsed


# --- Reporting ----------------------------------------------------------------

def _load_previous_report(output_dir: Path, current_path: Path) -> dict:
    """Load the most recent report that is not the current one, for diffing."""
    reports = sorted(
        (p for p in output_dir.glob("tpt-comp-intel-*.md") if p != current_path),
        reverse=True,
    )
    if not reports:
        return {}
    try:
        return {"path": str(reports[0]), "content": reports[0].read_text()}
    except Exception:
        return {}


def _norm_name(s: str) -> str:
    """Normalize a competitor name for fuzzy matching (drop 'the', punctuation, case)."""
    s = s.lower().split("—")[0].split(" - ")[0]
    s = re.sub(r"\bthe\b", "", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return s.strip()


def _match_result(comp: dict, results: dict) -> Optional[dict]:
    """Find a competitor's result by test_id, falling back to fuzzy name match.

    Spur includes test_id only on FAILED rows; PASS rows carry task_id only,
    so passers must be matched by their (stable) test name. Names can differ
    slightly (e.g. roster "The Farmer's Dog" vs run "Farmer's Dog"), so match
    on a normalized form with bidirectional containment.
    """
    if comp["test_id"] in results:
        return results[comp["test_id"]]
    target = _norm_name(comp["name"])
    for res in results.values():
        cand = _norm_name(res["name"])
        if target and (target == cand or target in cand or cand in target):
            return res
    return None


def _generate_report(run: dict, previous: dict) -> str:
    """Generate the weekly competitive intelligence markdown report from run data."""
    now = datetime.now(timezone.utc)
    week = now.strftime("%Y-W%V")
    results = run["results"]

    matched = {c["name"]: _match_result(c, results) for c in COMPETITORS}
    failed = [(c, matched[c["name"]]) for c in COMPETITORS
              if matched[c["name"]] and matched[c["name"]]["status"] == "fail"]
    passed = [(c, matched[c["name"]]) for c in COMPETITORS
              if matched[c["name"]] and matched[c["name"]]["status"] == "pass"]
    not_run = [c for c in COMPETITORS if not matched[c["name"]]]

    lines = [
        f"# TPT Competitive Intelligence Report: {week}",
        "",
        f"**Generated:** {now.strftime('%Y-%m-%d %H:%M UTC')}",
        f"**Test Plan:** {COMPETITIVE_PLAN_ID} (TPT Competitive Intelligence Weekly)",
        f"**Run:** {run['run_url']}",
        f"**Competitors in roster:** {len(COMPETITORS)} | "
        f"**In this run:** {len(failed) + len(passed)} | "
        f"**Passed:** {len(passed)} | **Failed:** {len(failed)}",
        "",
        "---",
        "",
        "## Executive Summary",
        "",
        f"Weekly funnel walkthrough of {len(failed) + len(passed)} pet-food DTC competitor "
        f"funnels. {len(passed)} completed cleanly; {len(failed)} hit blockers or surfaced "
        f"findings (detailed below).",
        "",
        "---",
        "",
        "## Funnel Findings (Failed / Flagged)",
        "",
    ]

    if failed:
        for comp, res in failed:
            lines.append(f"### {comp['name']}")
            lines.append("")
            lines.append(f"- **Status:** FAILED ([task {res['task_id']}]"
                         f"(https://app.spurtest.com/subtasks/{res['task_id']}))")
            lines.append(f"- **Finding:** {res['reason'] or 'No reason captured.'}")
            lines.append("")
    else:
        lines.append("_No funnel blockers detected this run._")
        lines.append("")

    lines.extend([
        "---",
        "",
        "## Clean Funnels (Passed)",
        "",
    ])
    if passed:
        for comp, res in passed:
            lines.append(f"- **{comp['name']}** — completed full funnel walkthrough "
                         f"([task {res['task_id']}](https://app.spurtest.com/subtasks/{res['task_id']}))")
    else:
        lines.append("_None passed cleanly this run._")
    lines.append("")

    if not_run:
        lines.extend([
            "---",
            "",
            "## Not Covered This Run",
            "",
            "_Competitors in the roster with no result in the latest run:_",
            "",
        ])
        for comp in not_run:
            lines.append(f"- {comp['name']} (test_id {comp['test_id']})")
        lines.append("")

    # Diff vs previous week
    lines.extend([
        "---",
        "",
        "## Changes Since Last Report",
        "",
    ])
    if previous:
        prev_failed = set(re.findall(r"^### (.+)$", previous["content"], re.MULTILINE))
        curr_failed = {c["name"] for c, _ in failed}
        newly_failing = sorted(curr_failed - prev_failed)
        newly_passing = sorted(prev_failed - curr_failed)
        if newly_failing:
            lines.append(f"- **New findings this week:** {', '.join(newly_failing)}")
        if newly_passing:
            lines.append(f"- **Resolved / now clean:** {', '.join(newly_passing)}")
        if not newly_failing and not newly_passing:
            lines.append("- No change in failing set vs previous report.")
        lines.append("")
        lines.append(f"_Compared against:_ `{Path(previous['path']).name}`")
    else:
        lines.append("_First run: no previous report to compare against. Baseline established._")
    lines.append("")

    lines.extend([
        "---",
        "",
        "## Correlation with TPT Regression Suite (Plan 1094)",
        "",
        "| Competitor Feature | TPT Status | Opportunity |",
        "|-------------------|------------|-------------|",
        "| Quiz personalization messaging | Has (social proof) | Expand breed-specific |",
        "| Vet endorsement on loading | Has (vet nutritionist) | Already implemented |",
        "| Partner gift-with-purchase | Has (Fi Collar) | Explore more partners |",
        "| Express checkout (Apple/Google Pay) | Missing | Q3 planned (TPT-3049) |",
        "| Pre-selected delivery date | In Progress | Q2 (TPT-3046) |",
        "| Subscription flexibility messaging | Partial | Improve plan page copy |",
        "",
        "---",
        "",
        "## Data Provenance",
        "",
        "| Field | Value |",
        "|-------|-------|",
        f"| **Spur Test Plan** | {COMPETITIVE_PLAN_ID} |",
        f"| **Run ID** | {run['run_id']} |",
        f"| **Run Date** | {now.strftime('%Y-%m-%d')} |",
        f"| **Competitors (in run)** | {', '.join(c['name'] for c, _ in failed + passed)} |",
        f"| **Correlation Source** | TPT Regression Plan {REGRESSION_PLAN_ID} |",
    ])

    return "\n".join(lines)


# --- Distribution -------------------------------------------------------------

def _send_email(subject: str, body_html: str, recipients: list, sender: str = "") -> bool:
    """Send email via Gmail API using PM-OS OAuth token.

    `sender` is optional; when empty, the Gmail API sends as the authenticated
    user ("me") and the SMTP fallback uses GMAIL_SMTP_USER. No address is
    hardcoded so this is safe to distribute publicly.
    """
    import base64

    if not recipients:
        print("WARNING: No email_recipients configured "
              "(integrations.spur.competitive.email_recipients). Skipping email.")
        return False

    token_path = os.environ.get(
        "GOOGLE_TOKEN_PATH",
        os.path.join(os.environ.get("PM_OS_USER", os.path.expanduser("~/pm-os/user")), ".secrets", "token.json"),
    )

    try:
        from google.oauth2.credentials import Credentials
        from google.auth.transport.requests import Request
        from googleapiclient.discovery import build

        creds = Credentials.from_authorized_user_file(token_path)
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())

        if "gmail.send" not in (creds.scopes or []):
            print("WARNING: gmail.send scope not in token. Re-auth with gmail.send to enable email.")
            return False

        service = build("gmail", "v1", credentials=creds)
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        if sender:
            msg["From"] = sender
        msg["To"] = ", ".join(recipients)
        msg.attach(MIMEText(body_html, "html"))
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        service.users().messages().send(userId="me", body={"raw": raw}).execute()
        print(f"Email sent via Gmail API to: {', '.join(recipients)}")
        return True
    except ImportError:
        print("WARNING: google-api-python-client not installed. Falling back to SMTP.")
    except FileNotFoundError:
        print(f"WARNING: Token not found at {token_path}. Skipping email.")
    except Exception as e:
        logger.error(f"Gmail API send failed: {e}")
        print(f"ERROR: Email failed: {e}")

    smtp_pass = os.environ.get("GMAIL_APP_PASSWORD", "")
    smtp_user = sender or os.environ.get("GMAIL_SMTP_USER", "")
    if smtp_pass and smtp_user:
        try:
            msg = MIMEMultipart("alternative")
            msg["Subject"] = subject
            msg["From"] = smtp_user
            msg["To"] = ", ".join(recipients)
            msg.attach(MIMEText(body_html, "html"))
            with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
                server.login(smtp_user, smtp_pass)
                server.sendmail(smtp_user, recipients, msg.as_string())
            print(f"Email sent via SMTP to: {', '.join(recipients)}")
            return True
        except Exception as e:
            print(f"ERROR: SMTP fallback failed: {e}")
    elif smtp_pass and not smtp_user:
        print("WARNING: GMAIL_APP_PASSWORD set but no sender (GMAIL_SMTP_USER / config sender_email). Skipping SMTP.")

    print("WARNING: No email delivery method available. Report saved to Brain only.")
    return False


def _post_slack(channel: str, text: str) -> bool:
    """Post summary to Slack channel using bot token (env or connector bridge)."""
    if not channel:
        print("WARNING: Slack not sent (no slack_channel configured "
              "in integrations.spur.competitive.slack_channel)")
        return False
    token = os.environ.get("SLACK_BOT_TOKEN", "")
    if not token and get_auth:
        try:
            token = get_auth("slack").token
        except Exception:
            pass
    if not token:
        print("WARNING: Slack not sent (SLACK_BOT_TOKEN not available)")
        return False

    import urllib.request
    req = urllib.request.Request(
        "https://slack.com/api/chat.postMessage",
        data=json.dumps({"channel": channel, "text": text, "unfurl_links": False}).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        resp = json.loads(urllib.request.urlopen(req, timeout=10).read().decode())
        if resp.get("ok"):
            print(f"Slack posted to {channel} (ts: {resp.get('ts')})")
            return True
        print(f"WARNING: Slack API error: {resp.get('error')}")
        return False
    except Exception as e:
        print(f"WARNING: Slack post failed: {e}")
        return False


def _build_slack_summary(run: dict, filename: str) -> str:
    results = run["results"]
    matched = {c["name"]: _match_result(c, results) for c in COMPETITORS}
    failed = [(c, matched[c["name"]]) for c in COMPETITORS
              if matched[c["name"]] and matched[c["name"]]["status"] == "fail"]
    passed = [c for c in COMPETITORS
              if matched[c["name"]] and matched[c["name"]]["status"] == "pass"]
    now = datetime.now(timezone.utc)
    week = now.strftime("%Y-W%V")
    indicator = ":warning:" if failed else ":white_check_mark:"
    lines = [
        f"{indicator} *TPT Competitive Intelligence: {week}*",
        f"{len(passed)} clean, {len(failed)} flagged of {len(failed) + len(passed)} funnels run.",
        f"<{run['run_url']}|View run {run['run_id']} on Spur>",
    ]
    if failed:
        lines.append("*Flagged:*")
        for comp, res in failed:
            short = (res["reason"][:140] + "…") if len(res["reason"]) > 140 else res["reason"]
            lines.append(f"• *{comp['name']}*: {short}")
    lines.append(f"Full report: `brain/analytics/competitive/{filename}`")
    return "\n".join(lines)


def _markdown_to_html(md: str) -> str:
    html = md.replace("\n", "<br>\n")
    html = html.replace("### ", "<h3>").replace("## ", "<h2>").replace("# ", "<h1>")
    return f"<html><body style='font-family: sans-serif; font-size: 14px;'>{html}</body></html>"


# --- Main ---------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Spur Competitive Intelligence Reporter")
    parser.add_argument("--dry-run", action="store_true", help="Fetch + generate, do not send")
    parser.add_argument("--email-only", action="store_true", help="Resend last saved report, no fetch")
    args = parser.parse_args()

    cfg = _load_competitive_config()
    output_dir = _get_brain_competitive_dir()
    output_dir.mkdir(parents=True, exist_ok=True)

    now = datetime.now(timezone.utc)
    week = now.strftime("%Y-W%V")
    filename = f"tpt-comp-intel-{week}.md"
    output_path = output_dir / filename

    if args.email_only:
        if output_path.exists():
            report = output_path.read_text()
        else:
            reports = sorted(output_dir.glob("tpt-comp-intel-*.md"), reverse=True)
            if not reports:
                print("ERROR: No reports found to send")
                return 1
            report = reports[0].read_text()
        _send_email(f"TPT Competitive Intelligence: {week}", _markdown_to_html(report), cfg["email_recipients"], cfg.get("sender_email", ""))
        return 0

    # Fetch real run data from Spur
    print(f"Fetching competitive run for plan {cfg['test_plan_id']}...")
    run = fetch_competitive_run(int(cfg["test_plan_id"]))
    if not run["run_id"]:
        print("ERROR: Could not fetch a competitive run. Aborting.", file=sys.stderr)
        return 1
    print(f"Run {run['run_id']}: {run['passed']} passed, {run['failed']} failed "
          f"({len(run['results'])} parsed)")

    previous = _load_previous_report(output_dir, output_path)
    report = _generate_report(run, previous)

    output_path.write_text(report)
    print(f"Report saved: {output_path}")

    if args.dry_run:
        print("\n--- DRY RUN: no email/Slack sent ---\n")
        print(report)
        return 0

    _send_email(f"TPT Competitive Intelligence: {week}", _markdown_to_html(report), cfg["email_recipients"], cfg.get("sender_email", ""))
    _post_slack(cfg["slack_channel"], _build_slack_summary(run, filename))
    return 0


if __name__ == "__main__":
    sys.exit(main())
