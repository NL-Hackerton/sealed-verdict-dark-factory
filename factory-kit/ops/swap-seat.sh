#!/bin/sh
# Switch one seat of a running factory to another runtime or model in place. The Band
# identity, its room memberships, mandate and grants stay; the seat restarts with fresh
# model memory, receives any message buffered during the restart, and rebuilds its state
# from the room and the hub as its mandate requires. No message is posted to the room.
#
# usage: swap-seat.sh prepare <seat> <seats-json>   wrapper and tool configuration for the
#                                                   seat's new entry; first launch warmed up
#        (Band Desktop: Agents > <seat> > Runtime > Configuration: set Runtime, Model,
#         Reasoning effort, Command = $FACTORY_HOME/seats/<seat>/bin/run, Arguments
#         (`acp` for OpenCode), then "Save for new sessions". Band CLI 0.5 cannot change a
#         template's transport.)
#        swap-seat.sh apply <seat>                 restart the seat's live room sessions on
#                                                   the saved template
#
# <seats-json> uses the format of setup/seats.json (setup/seats-free.json is the variant
# used when the paid provider ran low: builder, verifier and auditor on DeepSeek V4.1 Flash
# through OpenCode Zen's free tier, lead on the paid DeepSeek API).
set -eu

CMD="$1"; SEAT="$2"
FACTORY_HOME="${FACTORY_HOME:-/Users/Shared/dark-factory}"
KIT="$FACTORY_HOME/kit"

case "$CMD" in
  prepare)
    SEATS_FILE="$3"
    rm -rf "$FACTORY_HOME/seats/$SEAT/home/.local/share/opencode" "$FACTORY_HOME/seats/$SEAT/home/.local/state/opencode" "$FACTORY_HOME/seats/$SEAT/home/.cache/opencode"
    SEATS_JSON="$SEATS_FILE" sh "$KIT/setup/make-seat.sh" "$SEAT" >/dev/null
    RUN_DIR="$(cat "$FACTORY_HOME/seats/$SEAT/run-dir")"
    # A first OpenCode launch installs the guard plugin's dependencies, which can exceed
    # Band's 30-second handshake limit; do it once here.
    if grep -q opencode "$FACTORY_HOME/seats/$SEAT/bin/run"; then
      ( cd "$RUN_DIR/seat/$SEAT" && { printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":1,"clientCapabilities":{}}}'; sleep 40; } \
        | "$FACTORY_HOME/seats/$SEAT/bin/run" acp 2>/dev/null | head -c 40 >/dev/null ) || true
    fi
    echo "prepared $SEAT; now change its runtime template in Band Desktop, then run: swap-seat.sh apply $SEAT"
    ;;
  apply)
    for i in 1 2 3 4; do
      out="$(band runtime template set --session "$SEAT" --apply-and-restart 2>&1 || true)"
      echo "$out" | grep -E 'Restarted|RestartFailed' || true
      echo "$out" | grep -q 'RestartFailed' || { echo "applied $SEAT"; exit 0; }
      sleep 5
    done
    echo "swap-seat: $SEAT did not restart cleanly" >&2; exit 1
    ;;
  *)
    echo "usage: swap-seat.sh prepare <seat> <seats-json> | apply <seat>" >&2; exit 2 ;;
esac
