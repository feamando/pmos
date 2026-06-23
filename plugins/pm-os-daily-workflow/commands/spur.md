# /spur - Spur Test Management

Parse the first argument to determine which subcommand to run:

| Subcommand | Description |
|------------|-------------|
| `check` | Check latest regression test plan results and post to Slack |
| `run` | Trigger a regression test plan run |
| `status` | Show current test plan status |

If no arguments provided, display available subcommands.

## Arguments

- `check` - Check results. Options: `--dry-run`, `--only-failures`, `--channel <id>`
- `run` - Trigger run. Options: `--plan <id>`
- `status` - Show status of latest run

## check

Check the latest Spur test plan run and post results to Slack:

```bash
export PM_OS_ROOT="${PM_OS_ROOT:-$(git rev-parse --show-toplevel 2>/dev/null || echo "$HOME/pm-os")}"
source "$PM_OS_ROOT/user/.env" 2>/dev/null
python3 "$PM_OS_ROOT/v5/plugins/pm-os-daily-workflow/tools/spur/spur_regression_reporter.py"
```

For `--dry-run`: add `--dry-run`
For `--only-failures`: add `--only-failures`
For `--channel`: add `--channel <CHANNEL_ID>`

After running, display the results summary to the user.

## run

Trigger a test plan run using Spur MCP:

1. Get the test_plan_id from config (default: 1094)
2. Call `mcp__Spur__run_test_plan` with that ID
3. Report that the run has started with link

## status

Show the latest run status:

1. Call `mcp__Spur__get_test_plan_runs` with test_plan_id (default: 1094), limit: 3
2. Display results in a table format
3. If failures found, show failure reasons

## Execute

Parse arguments and run the appropriate subcommand.
