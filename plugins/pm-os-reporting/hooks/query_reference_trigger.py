#!/usr/bin/env python3
"""
Query Reference Library — PostToolUse Hook

Fires after any analytics MCP tool call completes. Injects a reminder
into the conversation context so Claude saves the query reference.

Triggered by: PostToolUse events matching analytics MCP tools.
Output: JSON with additionalContext reminding Claude to save the qref.
"""

import json
import sys
from datetime import datetime, timezone

ANALYTICS_TOOL_PREFIXES = (
    "mcp__analytics-mcp__",
    "mcp__databricks__",
    "mcp__tableau__",
)

SKIP_TOOLS = {
    "mcp__analytics-mcp__get_account_summaries",
    "mcp__analytics-mcp__get_property_details",
    "mcp__analytics-mcp__get_custom_dimensions_and_metrics",
    "mcp__analytics-mcp__list_google_ads_links",
    "mcp__analytics-mcp__list_property_annotations",
    "mcp__databricks__list_clusters",
    "mcp__databricks__list_jobs",
    "mcp__databricks__list_notebooks",
    "mcp__databricks__list_files",
}


def main():
    try:
        input_data = json.loads(sys.stdin.read())
    except (json.JSONDecodeError, EOFError):
        return

    tool_name = input_data.get("tool_name", "")

    if not any(tool_name.startswith(prefix) for prefix in ANALYTICS_TOOL_PREFIXES):
        return

    if tool_name in SKIP_TOOLS:
        return

    if input_data.get("error"):
        return

    now = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    tool_input = input_data.get("tool_input", {})
    tool_input_str = json.dumps(tool_input, indent=2, default=str)[:2000]

    context = (
        f"QUERY REFERENCE LIBRARY — AUTO-SAVE REQUIRED.\n"
        f"You just executed an analytics query ({tool_name}).\n"
        f"After you finish processing the results, save a query reference file at:\n"
        f"  user/brain/analytics/query_lib/qref-{now}-<slug>.md\n\n"
        f"Follow the query-reference-library skill for exact format.\n"
        f"Include: query parameters, raw results, initial request context.\n"
        f"Group multiple calls for the same report into ONE qref file.\n\n"
        f"Tool parameters used:\n{tool_input_str}"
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
