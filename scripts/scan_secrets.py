"""Scan the full git history for real secrets.

The naive version of this check (grep for "sk-" or "api_key") fires on the word
"ask-vs-act", on empty placeholders in .env.example, and on the grep command
written down in our own checklist. A scanner that cries wolf is a scanner you
stop reading, so these patterns require an actual secret-shaped *value*, not
just a key name.

    python scripts/scan_secrets.py           # scan all history
    python scripts/scan_secrets.py --staged  # scan what is about to be committed

Exit code 1 if anything is found, so it can be wired into a pre-push hook.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys

# Each pattern must match a credential's VALUE, not merely its name.
PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("openai/anthropic key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    ("groq key", re.compile(r"\bgsk_[A-Za-z0-9]{20,}")),
    ("google api key", re.compile(r"\bAIza[0-9A-Za-z_-]{35,}")),
    ("github token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}")),
    ("aws access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private key block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    (
        "assigned secret value",
        re.compile(
            r"(?i)(?:api[_-]?key|secret|password|passwd|token|bearer)"
            r"\s*[:=]\s*[\"']?([A-Za-z0-9/+_-]{16,})[\"']?"
            # Not a function call: `token = get_access_token()` is code, and a
            # scanner that flags code is a scanner people stop reading.
            r"(?!\s*\()"
        ),
    ),
    # "Authorization: Bearer <value>" uses a space, not = or :, so it needs its own
    # pattern. Placeholders like <token>, $TOKEN or YOUR_TOKEN are too short or
    # contain characters the value class excludes, so they do not fire.
    ("bearer token literal", re.compile(r"(?i)\bbearer\s+([A-Za-z0-9._/+-]{20,})")),
    (
        "credentials in a database url",
        re.compile(r"(?i)\bpostgres(?:ql)?(?:\+\w+)?://[^\s:/@]+:([^\s@]+)@"),
    ),
]

# Values that look like secrets but are deliberate placeholders in .env.example.
PLACEHOLDERS = {
    "password",
    "passwd",
    "user",
    "username",
    "changeme",
    "your_key_here",
    "xxxxxxxxxxxxxxxx",
    "replace_me",
    "none",
    "null",
    "example",
}


def is_placeholder(value: str) -> bool:
    stripped = value.strip("\"'").lower()
    return stripped in PLACEHOLDERS or set(stripped) <= {"x"} or stripped.startswith("your_")


def git(*args: str) -> str:
    result = subprocess.run(["git", *args], capture_output=True, text=True, errors="replace")
    if result.returncode != 0:
        sys.exit(f"git {' '.join(args)} failed:\n{result.stderr}")
    return result.stdout


def scan(text: str) -> list[tuple[str, str]]:
    findings: list[tuple[str, str]] = []
    for line in text.splitlines():
        # Only added lines matter in a diff; plain file text has no prefix.
        if line.startswith("-"):
            continue
        for label, pattern in PATTERNS:
            match = pattern.search(line)
            if not match:
                continue
            captured = match.group(1) if match.groups() else match.group(0)
            if is_placeholder(captured):
                continue
            findings.append((label, line.strip()[:160]))
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--staged", action="store_true", help="scan staged changes instead of all history"
    )
    args = parser.parse_args()

    diff = git("diff", "--cached") if args.staged else git("log", "-p", "--all")
    scope = "staged changes" if args.staged else "full git history"

    findings = scan(diff)
    if not findings:
        print(f"clean: no secrets found in {scope}")
        return 0

    print(f"FOUND {len(findings)} possible secret(s) in {scope}:\n")
    for label, line in findings:
        print(f"  [{label}] {line}")
    print("\nDo not push. Remove the secret and rewrite the offending commits.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
