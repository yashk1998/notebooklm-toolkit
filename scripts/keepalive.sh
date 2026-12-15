#!/bin/bash
# Daily keep-alive for the NotebookLM browser session and the YouTube token.
# Run by launchd (see scripts/tech.yashkhivasara.notebooklm-keepalive.plist).
# Shows a macOS notification when a human has to sign in again.
cd "$(dirname "$0")/.." || exit 1
LOG="data/keepalive.log"
{
  echo "=== $(date '+%Y-%m-%d %H:%M:%S')"
  /opt/homebrew/bin/python3 run.py cli/auth.py refresh
} >>"$LOG" 2>&1
status=$?
if [ $status -ne 0 ]; then
  /usr/bin/osascript -e 'display notification "Sign-in needed: run auth.py reauth or upload.py --auth-only. See data/keepalive.log" with title "NotebookLM toolkit"'
fi
# Keep the log short.
tail -n 400 "$LOG" >"$LOG.tmp" && mv "$LOG.tmp" "$LOG"
exit $status
