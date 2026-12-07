#!/bin/sh
# Runs scripts/check_staged.py with whichever Python exists (python3, else python).
# Used by .githooks/pre-commit and the Claude Code hook in .claude/settings.json.
dir=$(cd "$(dirname "$0")" && pwd)
if command -v python3 >/dev/null 2>&1 && python3 -c "" >/dev/null 2>&1; then py=python3; else py=python; fi
exec "$py" "$dir/check_staged.py" "$@"
