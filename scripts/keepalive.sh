#!/bin/bash
# Daily keep-alive for the NotebookLM browser session and the YouTube token.
# Run by launchd (see scripts/tech.yashkhivasara.notebooklm-keepalive.plist).
# Shows a macOS notification when a human has to sign in again.
# If the paper pipeline holds the browser lock, the NotebookLM part is skipped
# (logged as "skipped: pipeline running"), the command still exits 0 and no
# notification is shown.
cd "$(dirname "$0")/.." || exit 1
LOG="data/keepalive.log"
OUT="$(mktemp)"
{
  echo "=== $(date '+%Y-%m-%d %H:%M:%S')"
  /opt/homebrew/bin/python3 run.py cli/auth.py refresh >"$OUT" 2>&1
  status=$?
  cat "$OUT"
} >>"$LOG" 2>&1
if grep -q "skipped (pipeline running)" "$OUT" 2>/dev/null; then
  echo "keepalive: skipped: pipeline running (browser lock held; NotebookLM session not refreshed)" >>"$LOG"
fi
rm -f "$OUT"
if [ $status -ne 0 ]; then
  /usr/bin/osascript -e 'display notification "Sign-in needed: run auth.py reauth or upload.py --auth-only. See data/keepalive.log" with title "NotebookLM toolkit"'
fi
# Keep the log short.
tail -n 400 "$LOG" >"$LOG.tmp" && mv "$LOG.tmp" "$LOG"
exit $status
