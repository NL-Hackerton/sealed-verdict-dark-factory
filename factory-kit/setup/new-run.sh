#!/bin/sh
# Stand up one factory run: hub repository, operator checkout, seat clones, the four seats
# in Band Desktop and their room.
#
# usage: new-run.sh <run-id> [room-title]
#
# Requires: Band Desktop signed in (`band whoami`), git, docker, the seat runtimes
# (claude, opencode), setup/bootstrap.sh done, and the secrets named in make-seat.sh.
set -eu

RUN="$1"
TITLE="${2:-$RUN}"
FACTORY_HOME="${FACTORY_HOME:-/Users/Shared/dark-factory}"
export FACTORY_HOME
KIT="$FACTORY_HOME/kit"
SETUP="$KIT/setup"
SEATS_JSON="${SEATS_JSON:-$SETUP/seats.json}"
export SEATS_JSON
PY="$FACTORY_HOME/venv/bin/python3"
R="$FACTORY_HOME/runs/$RUN"
WHOAMI="$(band whoami)"
OWNER="$(printf '%s\n' "$WHOAMI" | awk '{for(i=1;i<=NF;i++) if ($i ~ /^@/) {sub("@","",$i); print $i; exit}}')"
HUMAN_ID="$(printf '%s\n' "$WHOAMI" | awk '{print $NF}')"

case "$RUN" in *[!a-z0-9-]*|'') echo "run id must match [a-z0-9-]+" >&2; exit 2 ;; esac
[ -x "$PY" ] || { echo "missing $PY; run setup/bootstrap.sh first" >&2; exit 1; }
[ -e "$R" ] && { echo "run $RUN already exists at $R" >&2; exit 1; }
SEATS="$("$PY" -c "import json,sys; print(' '.join(json.load(open(sys.argv[1]))['seats']))" "$SEATS_JSON")"
mkdir -p "$R/input" "$R/checks" "$R/seat"

# 1. Hub with the ownership hook.
git init -q --bare -b main "$R/hub.git"
"$PY" "$KIT/factory/ownership/pre_receive.py" --install "$R/hub.git" >/dev/null

# 2. Operator checkout: factory tools, contract and mandates, committed before dispatch.
git clone -q "$R/hub.git" "$R/result" 2>/dev/null
mkdir -p "$R/result/factory" "$R/result/mandates"
cp -R "$KIT/factory/." "$R/result/factory/"
cp "$KIT/docs/contract.md" "$R/result/factory/CONTRACT.md"
find "$R/result/factory" -name __pycache__ -prune -exec rm -rf {} +
"$PY" "$SETUP/build-mandates.py" --seats "$SEATS_JSON" --out "$R/result/mandates" >/dev/null
cp "$SETUP/LICENSE.mit" "$R/result/LICENSE"
printf '%s\n' '__pycache__/' '*.pyc' '.DS_Store' 'node_modules/' '.venv/' > "$R/result/.gitignore"
git -C "$R/result" -c user.name=operator -c user.email=operator@factory.local add -A
git -C "$R/result" -c user.name=operator -c user.email=operator@factory.local commit -q -m "operator: factory tools, contract and mandates"
git -C "$R/result" push -q origin main

# 3. Seats: fresh memory, isolated home, own clone, Band agent with mandate and narrowed grants.
for SEAT in $SEATS; do
  field() { "$PY" -c "import json,sys; print(json.load(open(sys.argv[1]))['seats'][sys.argv[2]].get(sys.argv[3], ''))" "$SEATS_JSON" "$SEAT" "$1"; }
  RUNTIME="$(field runtime)"; TRANSPORT="$(field transport)"; MODEL="$(field model)"
  EFFORT="$(field effort)"; DESC="$(field description)"
  if [ -d "$FACTORY_HOME/seats/$SEAT/home/.claude" ]; then
    find "$FACTORY_HOME/seats/$SEAT/home/.claude" -mindepth 1 -maxdepth 1 ! -name settings.json -exec rm -rf {} +
  fi
  rm -f "$FACTORY_HOME/seats/$SEAT/home/.claude.json"
  rm -rf "$FACTORY_HOME/seats/$SEAT/home/.local/share/opencode" "$FACTORY_HOME/seats/$SEAT/home/.local/state/opencode" "$FACTORY_HOME/seats/$SEAT/home/.cache/opencode"
  sh "$SETUP/make-seat.sh" "$SEAT" >/dev/null
  printf '%s\n' "$R" > "$FACTORY_HOME/seats/$SEAT/run-dir"
  git clone -q "$R/hub.git" "$R/seat/$SEAT" 2>/dev/null
  band rm --as "$OWNER/$SEAT" >/dev/null 2>&1 || true
  set -- --session "$SEAT" --name "$SEAT" --description "$DESC" --cwd "$R/seat/$SEAT" \
    --transport "$TRANSPORT" --runtime-model "$MODEL" \
    --spawn-command "$FACTORY_HOME/seats/$SEAT/bin/run" --spawn-cwd "$R/seat/$SEAT"
  if [ "$RUNTIME" = claude ]; then
    set -- "$@" --claude-permission-mode bypassPermissions --claude-context-mode local_config
    [ -n "$EFFORT" ] && set -- "$@" --runtime-effort "$EFFORT"
  else
    set -- "$@" --runtime-approval approve-all --spawn-arg acp
  fi
  band agent create "$@" >/dev/null
  band agent instructions set --as "$OWNER/$SEAT" --instructions-file "$R/result/mandates/$SEAT.md" >/dev/null
  band agent access set --as "$OWNER/$SEAT" \
    --grant send_as_owner=off --grant create_hosted_agents=off --grant manage_teams=off \
    --grant delete_chats=off --grant routines=off --grant sharing=off \
    --grant manage_agent_runtimes=off >/dev/null
done

# 4. Room: lead owns it, every seat and the human are members.
set --
for SEAT in $SEATS; do [ "$SEAT" = lead ] || set -- "$@" --with "$OWNER/$SEAT"; done
CHAT="$(band chat new --as "$OWNER/lead" "$@" | tail -1)"
band chat add --as "$OWNER/lead" "$CHAT" "$HUMAN_ID" >/dev/null
band room rename "$CHAT" "$TITLE" >/dev/null 2>&1 || true
printf '%s\n' "$CHAT" > "$R/chat_id"
band room participants "$CHAT"
echo "run: $R"
echo "chat: $CHAT"
