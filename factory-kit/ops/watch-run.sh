#!/bin/sh
# Operator watch for one run: exits when the lead posts FINAL/BLOCKED, any seat logs an error,
# or the hub has no new commit for STALL seconds. Read-only: it never posts into the room.
# usage: watch-run.sh <chat-id> <hub.git> <after-iso> [stall-seconds]
chat="$1"; hub="$2"; after="$3"; stall="${4:-3600}"
while :; do
  m=$(band room messages "$chat" 2>/dev/null)
  hit=$(printf '%s\n' "$m" | awk -v a="$after" '$1>a' | grep -E '\[error\]|\[text\] lead \(Agent\): (@\[\[[^]]*\]\] )?(FINAL|BLOCKED)' | tail -3)
  if [ -n "$hit" ]; then printf '%s\n' "$hit" | cut -c1-600; exit 0; fi
  last=$(git --git-dir="$hub" log --all -1 --format=%ct 2>/dev/null || echo 0)
  ev=$(printf '%s\n' "$m" | grep -E '^[0-9]{4}-' | tail -1 | cut -c1-19)
  if [ -n "$ev" ]; then evs=$(date -j -u -f '%Y-%m-%dT%H:%M:%S' "$ev" +%s 2>/dev/null || echo 0); [ "$evs" -gt "$last" ] && last=$evs; fi
  now=$(date +%s)
  if [ $((now - last)) -gt "$stall" ]; then echo "stall: no hub commit or room event for $((now - last))s"; git --git-dir="$hub" log --all -1 --format='%h %ci %an %s'; exit 0; fi
  sleep 120
done
