#!/usr/bin/env python3
"""Denies Bash invocations that defeat the permission allowlist.

The pattern below is correct-but-costly: the command would work, and would
raise an approval prompt a person has to clear. Denying with the replacement
in the reason turns a prompt into a retry.

Exit status is always 0; the decision travels in the JSON on stdout.
"""

import json
import re
import sys

# A newline separates two commands as surely as `&&` or `;`, so it bounds the
# `cd` on both sides; leaving it out let `cd dir\ngit status` walk past. `git`
# must end the word — `(?![\w-])` — or an unrelated binary whose name merely
# starts `git`, like `git-secrets`, would be denied with advice meant for `git`.
CD_THEN_GIT = re.compile(r"(?:^|&&|;|\||\n)\s*cd\s[^&;|\n]*(?:&&|;|\n)\s*git(?![\w-])")

CD_THEN_GIT_REASON = (
    "Use `git -C <dir> ...` instead of `cd <dir> && git ...` — the cd triggers "
    "the untrusted-hooks prompt and defeats the Bash(git *) allowlist."
)


def main():
    command = read_command()

    if not command:
        return

    if CD_THEN_GIT.search(command):
        deny(CD_THEN_GIT_REASON)


def read_command():
    try:
        # Claude Code writes the payload as UTF-8; left to the locale, a Windows
        # Python would read it as the code page and garble every non-ASCII character.
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        payload = json.load(sys.stdin)

    except (json.JSONDecodeError, ValueError):
        return ""

    return payload.get("tool_input", {}).get("command", "")


def deny(reason):
    json.dump(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        },
        sys.stdout,
    )


if __name__ == "__main__":
    try:
        main()

    except Exception as error:
        # Fails open, so a broken hook never blocks the call it inspects. The
        # crash is still named, by type alone, so it is never mistaken for a
        # quiet pass.
        print(f"command_style_guard: failed open ({type(error).__name__})", file=sys.stderr)

    sys.exit(0)
