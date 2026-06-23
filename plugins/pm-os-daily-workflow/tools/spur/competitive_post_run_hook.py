#!/usr/bin/env python3
"""
Competitive Intelligence Post-Run Hook

Fires after Spur MCP tools related to competitive test plan (1096) are used.
When results from the competitive plan are fetched, triggers report generation
and email distribution.

Listens on: PostToolUse for mcp__Spur__get_test_plan_run_overview,
            mcp__Spur__get_test_plan_runs
"""

import json
import sys

COMPETITIVE_PLAN_ID = 1096


def main():
    try:
        input_data = json.loads(sys.stdin.read())
    except (json.JSONDecodeError, EOFError):
        return

    tool_name = input_data.get("tool_name", "")

    # Only trigger on Spur test plan result tools
    if tool_name not in (
        "mcp__Spur__get_test_plan_run_overview",
        "mcp__Spur__get_test_plan_runs",
        "mcp__Spur__get_test_run_overview",
    ):
        return

    if input_data.get("error"):
        return

    # Check if this is about our competitive plan
    tool_input = input_data.get("tool_input", {})
    plan_id = tool_input.get("test_plan_id")

    if plan_id != COMPETITIVE_PLAN_ID:
        return

    context = (
        "COMPETITIVE INTELLIGENCE REPORT — AUTO-GENERATE REQUIRED.\n"
        "You just fetched results from the TPT Competitive Intelligence test plan (1096).\n"
        "After reviewing the results:\n"
        "1. Generate the weekly competitive report at user/brain/analytics/competitive/tpt-comp-intel-{YYYY-WXX}.md\n"
        "2. Compare extracted values against previous week's report (if exists)\n"
        "3. Correlate with TPT regression suite (plan 1094) to identify gaps\n"
        "4. Run: python3 v5/plugins/pm-os-daily-workflow/tools/spur/spur_competitive_reporter.py\n"
        "   This emails the recipients configured in integrations.spur.competitive.email_recipients\n"
        "5. Post summary to the Slack channel configured in integrations.spur.competitive.slack_channel\n"
    )

    output = {
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": context
        }
    }

    print(json.dumps(output))


if __name__ == "__main__":
    main()
