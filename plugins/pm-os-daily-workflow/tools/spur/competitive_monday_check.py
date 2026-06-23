#!/usr/bin/env python3
"""
Monday check for competitive intelligence pipeline.
If today is Monday, triggers the Spur competitive run and report generation.
Called from boot pipeline extension.
"""

import os
import subprocess
import sys
from datetime import datetime

def main():
    today = datetime.now()
    if today.weekday() != 0:  # 0 = Monday
        print(f"INFO: Today is {today.strftime('%A')}, skipping competitive intelligence run (Monday only)")
        return 0

    print("INFO: Monday detected. Triggering competitive intelligence pipeline...")

    script_dir = os.path.dirname(os.path.abspath(__file__))
    reporter = os.path.join(script_dir, "spur_competitive_reporter.py")

    result = subprocess.run(
        [sys.executable, reporter],
        capture_output=True,
        text=True,
        timeout=120,
    )

    if result.stdout:
        print(result.stdout)
    if result.stderr:
        print(result.stderr, file=sys.stderr)

    if result.returncode == 0:
        print("INFO: Competitive intelligence report generated and distributed")
    else:
        print(f"WARNING: Reporter exited with code {result.returncode}")

    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
