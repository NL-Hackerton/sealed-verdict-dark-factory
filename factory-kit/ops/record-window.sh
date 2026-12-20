#!/bin/sh
# Time-lapse recording of one application window (default: Band Desktop) without bringing
# it to the front. Frames are window captures taken every INTERVAL seconds until STOP_FILE
# exists; `assemble` turns them into an MP4.
#
# usage: record-window.sh start <out-dir> [interval-seconds] [bundle-id]
#        record-window.sh assemble <out-dir> <output.mp4> [fps]
#
# When the calling process has no screen-recording permission, `screencapture` fails and
# the frame is taken through `orca computer get-app-state` instead (set ORCA_WORKTREE to
# the Orca workspace selector if more than one workspace matches the current directory).
set -eu

cmd="$1"; out="$2"
case "$cmd" in
  start)
    interval="${3:-3}"
    bundle="${4:-com.thenvoi.jam}"
    mkdir -p "$out/frames"
    rm -f "$out/STOP"
    n=$(ls "$out/frames" 2>/dev/null | wc -l | tr -d ' ')
    while [ ! -e "$out/STOP" ]; do
      wt=""; [ -n "${ORCA_WORKTREE:-}" ] && wt="--worktree=$ORCA_WORKTREE"
      wid=$(orca computer list-windows --app "$bundle" --json 2>/dev/null \
        | python3 -c 'import json,sys; w=json.load(sys.stdin)["result"]["windows"]; w=[x for x in w if not x.get("isMinimized")]; print(w[0]["id"] if w else "")' 2>/dev/null || true)
      if [ -n "$wid" ]; then
        n=$((n + 1))
        f="$out/frames/$(printf '%07d' "$n").jpg"
        if ! screencapture -x -o -l "$wid" -t jpg "$f" 2>/dev/null; then
          p=$(orca computer get-app-state --app "$bundle" $wt --json --screenshot-format jpeg 2>/dev/null \
            | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["screenshot"]["path"])' 2>/dev/null || true)
          if [ -n "$p" ] && [ -f "$p" ]; then mv "$p" "$f"; else n=$((n - 1)); sleep "$interval"; continue; fi
        fi
        date -u +%Y-%m-%dT%H:%M:%SZ >> "$out/frames.log"
      fi
      sleep "$interval"
    done
    ;;
  assemble)
    mp4="$3"; fps="${4:-12}"
    ffmpeg -loglevel error -y -framerate "$fps" -pattern_type glob -i "$out/frames/*.jpg" \
      -vf "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p" -c:v libx264 -preset veryfast -crf 23 "$mp4"
    ;;
  *)
    echo "unknown command $cmd" >&2; exit 2 ;;
esac
