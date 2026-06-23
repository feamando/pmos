#!/usr/bin/env python3
"""
Google OAuth Scope Validator

Validates that the current Google token has all required scopes.
If scopes are missing, triggers re-authentication.
"""

import json
import os
import shutil
import sys

# Add parent directory to path for config_loader
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config_loader
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow


def _is_interactive() -> bool:
    """
    True only when a real interactive session is available for the browser-based
    OAuth flow. The boot/background pipelines run non-interactively, where
    run_local_server() can never complete — so we must NOT delete the existing
    token in that case (see PEP-276 token self-delete fix).
    """
    if os.environ.get("PM_OS_NONINTERACTIVE") or os.environ.get("CI"):
        return False
    try:
        return sys.stdin is not None and sys.stdin.isatty()
    except Exception:
        return False

# Required scopes for full PM-OS functionality
REQUIRED_SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/documents",
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.readonly",
]


def get_token_scopes(token_file: str) -> list:
    """Read scopes from existing token file."""
    if not os.path.exists(token_file):
        return []

    try:
        with open(token_file, "r") as f:
            token_data = json.load(f)
        return token_data.get("scopes", [])
    except Exception:
        return []


def validate_scopes(token_file: str) -> tuple[bool, list]:
    """
    Check if token has all required scopes.
    Returns (is_valid, missing_scopes)
    """
    current_scopes = set(get_token_scopes(token_file))
    required_scopes = set(REQUIRED_SCOPES)
    missing = required_scopes - current_scopes
    return len(missing) == 0, list(missing)


def trigger_reauth(credentials_file: str, token_file: str) -> bool:
    """Trigger OAuth flow with full scopes.

    Safety (PEP-276): the previous implementation removed token.json BEFORE the
    interactive browser flow. In non-interactive boots that flow can never
    complete, so a working token was destroyed and never rebuilt, breaking every
    downstream Google sync. We now:
      1. Refuse to run the destructive flow when non-interactive (browser can't open).
      2. Back up the existing token before removing it, and restore it on failure.
    """
    if not _is_interactive():
        print(
            "Skipping OAuth re-auth: non-interactive session (browser flow unavailable). "
            "Existing token left untouched. Run `python3 google_scope_validator.py --fix` "
            "in a terminal to re-authenticate.",
            file=sys.stderr,
        )
        return False

    if not os.path.exists(credentials_file):
        print(
            f"Error: Credentials file not found at {credentials_file}", file=sys.stderr
        )
        return False

    backup_file = token_file + ".bak-pre-reauth"
    backed_up = False
    try:
        # Back up the existing token before removing it, so a failed/cancelled
        # flow can be rolled back instead of leaving the user with no token.
        if os.path.exists(token_file):
            shutil.copy2(token_file, backup_file)
            backed_up = True
            os.remove(token_file)

        flow = InstalledAppFlow.from_client_secrets_file(
            credentials_file, REQUIRED_SCOPES
        )
        creds = flow.run_local_server(port=0)

        # Save new token
        os.makedirs(os.path.dirname(token_file), exist_ok=True)
        with open(token_file, "w") as f:
            f.write(creds.to_json())

        return True
    except Exception as e:
        print(f"Error during re-authentication: {e}", file=sys.stderr)
        # Roll back: restore the token we backed up so we never leave nothing.
        if backed_up and not os.path.exists(token_file):
            try:
                shutil.copy2(backup_file, token_file)
                print("Restored previous token.json after failed re-auth.", file=sys.stderr)
            except Exception:
                print(
                    f"Could not auto-restore token; backup is at {backup_file}",
                    file=sys.stderr,
                )
        return False


def main():
    """Main entry point."""
    import argparse

    parser = argparse.ArgumentParser(description="Validate Google OAuth scopes")
    parser.add_argument(
        "--fix", action="store_true", help="Trigger re-auth if scopes missing"
    )
    parser.add_argument(
        "--quiet", action="store_true", help="Suppress output unless action needed"
    )
    args = parser.parse_args()

    # Get paths from config
    google_paths = config_loader.get_google_paths()
    token_file = google_paths["token"]
    credentials_file = google_paths["credentials"]

    # Check if token exists
    if not os.path.exists(token_file):
        # Always report missing token — this is a failure, not noise
        print("Google token not found - authentication required")
        if args.fix:
            print("Triggering Google OAuth authentication...")
            if trigger_reauth(credentials_file, token_file):
                # Verify file was actually created
                if os.path.exists(token_file):
                    print("Authentication successful!")
                    return 0
                else:
                    print("Error: OAuth flow completed but token.json was not created", file=sys.stderr)
                    return 1
            else:
                print("Error: OAuth re-authentication failed", file=sys.stderr)
                return 1
        return 1

    # Validate scopes
    is_valid, missing = validate_scopes(token_file)

    if is_valid:
        if not args.quiet:
            print("Google OAuth scopes: OK (all 6 scopes present)")
        return 0

    # Scopes missing
    print(f"Google OAuth scopes: INCOMPLETE")
    print(f"Missing scopes: {len(missing)}")
    for scope in missing:
        scope_name = scope.split("/")[-1]
        print(f"  - {scope_name}")

    if args.fix:
        print("\nTriggering re-authentication with full scopes...")
        if trigger_reauth(credentials_file, token_file):
            print("Re-authentication successful! All scopes now available.")
            return 0
        else:
            return 1
    else:
        print("\nRun with --fix to trigger re-authentication")
        return 1


if __name__ == "__main__":
    sys.exit(main())
