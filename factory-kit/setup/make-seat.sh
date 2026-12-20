#!/bin/sh
# Create an isolated home and a runtime wrapper for one factory seat.
#
# usage: make-seat.sh <seat>
#
# The seat's runtime, model and provider come from setup/seats.json (override the file
# with SEATS_JSON). The wrapper gives the seat its own HOME, tool configuration and git
# identity, so the seat never reads the operator's personal instruction files, skills,
# plugins or memory. Secrets are referenced by absolute path and never copied.
set -eu

SEAT="$1"
FACTORY_HOME="${FACTORY_HOME:-/Users/Shared/dark-factory}"
SECRETS_DIR="${FACTORY_SECRETS_DIR:-$HOME/.config/dark-factory}"
KIT="$FACTORY_HOME/kit"
SEATS_JSON="${SEATS_JSON:-$KIT/setup/seats.json}"
SEAT_DIR="$FACTORY_HOME/seats/$SEAT"
SEAT_HOME="$SEAT_DIR/home"
JAM_DIR="${JAM_CONFIG_DIR:-$HOME/.jam}"
PY="$FACTORY_HOME/venv/bin/python3"

die() { echo "make-seat: $*" >&2; exit 1; }

for v in "$FACTORY_HOME" "$SECRETS_DIR" "$JAM_DIR" "$SEAT"; do
  case "$v" in *"'"*) die "paths and seat names must not contain a single quote: $v" ;; esac
done
[ -x "$PY" ] || die "missing $PY; run setup/bootstrap.sh first"
[ -f "$SEATS_JSON" ] || die "missing $SEATS_JSON"

conf() { "$PY" -c "import json,sys; s=json.load(open(sys.argv[1]))['seats'][sys.argv[2]]; print(s.get(sys.argv[3], ''))" "$SEATS_JSON" "$SEAT" "$1"; }
RUNTIME="$(conf runtime)"
[ -n "$RUNTIME" ] || die "seat $SEAT is not in $SEATS_JSON"

mkdir -p "$SEAT_HOME/.config" "$SEAT_DIR/bin"

# Git identity: commits are attributed to the seat (the ownership hook reads the email).
cat > "$SEAT_HOME/.gitconfig" <<EOF
[user]
	name = $SEAT
	email = $SEAT@factory.local
[init]
	defaultBranch = main
[pull]
	rebase = true
[push]
	default = current
EOF

# Container engine: keep an explicit DOCKER_HOST, else ask the active docker context,
# else look for the usual sockets. The operator's Docker configuration and registry
# credentials are not shared; only the CLI plugins are linked.
DOCKER_HOST_VALUE="${DOCKER_HOST:-}"
if [ -z "$DOCKER_HOST_VALUE" ]; then
  DOCKER_HOST_VALUE="$(docker context inspect --format '{{.Endpoints.docker.Host}}' 2>/dev/null || true)"
fi
if [ -z "$DOCKER_HOST_VALUE" ]; then
  for s in "$HOME/.docker/run/docker.sock" /var/run/docker.sock; do
    if [ -S "$s" ]; then DOCKER_HOST_VALUE="unix://$s"; break; fi
  done
fi
[ -n "$DOCKER_HOST_VALUE" ] || die "no Docker engine found (set DOCKER_HOST)"
mkdir -p "$SEAT_HOME/.docker/cli-plugins"
for p in docker-buildx docker-compose; do
  for d in /Applications/Docker.app/Contents/Resources/cli-plugins /usr/local/lib/docker/cli-plugins /usr/libexec/docker/cli-plugins "$HOME/.docker/cli-plugins"; do
    if [ -e "$d/$p" ]; then ln -sf "$d/$p" "$SEAT_HOME/.docker/cli-plugins/$p"; break; fi
  done
done

# Provider of a claude-runtime seat: none means the Anthropic API with a per-seat key file;
# a provider with "anthropic_base_url" points Claude Code at an Anthropic-compatible
# gateway. Its key is read at launch from "key_command" and exported only to the seat
# process environment; it is never written to disk.
PROVIDER="$(conf provider)"
pconf() { "$PY" -c "import json,sys; p=json.load(open(sys.argv[1]))['providers'][sys.argv[2]]; print(p.get(sys.argv[3], ''))" "$SEATS_JSON" "$PROVIDER" "$1"; }
ENV_PREAMBLE=""

case "$RUNTIME" in
  claude)
    REAL_BIN="$(command -v claude)" || die "claude is not installed"
    CLAUDE_DIR="$SEAT_HOME/.claude"
    mkdir -p "$CLAUDE_DIR"
    MODEL="$(conf model)"
    if [ -n "$PROVIDER" ]; then
      BASE_URL="$(pconf anthropic_base_url)"
      KEY_COMMAND="$(pconf key_command)"
      PROXY="$(pconf https_proxy)"
      [ -n "$BASE_URL" ] || die "provider $PROVIDER has no anthropic_base_url"
      [ -n "$KEY_COMMAND" ] || die "provider $PROVIDER has no key_command"
      AUTH_LINE=""
      GATEWAY_ENV="    \"ANTHROPIC_BASE_URL\": \"$BASE_URL\",
    \"ANTHROPIC_MODEL\": \"$MODEL\",
    \"ANTHROPIC_SMALL_FAST_MODEL\": \"$MODEL\",
    \"ANTHROPIC_DEFAULT_OPUS_MODEL\": \"$MODEL\",
    \"ANTHROPIC_DEFAULT_SONNET_MODEL\": \"$MODEL\",
    \"ANTHROPIC_DEFAULT_HAIKU_MODEL\": \"$MODEL\",
    \"CLAUDE_CODE_SUBAGENT_MODEL\": \"$MODEL\","
      ENV_PREAMBLE="ANTHROPIC_AUTH_TOKEN=\"\$($KEY_COMMAND 2>/dev/null)\" || exit 78
[ -n \"\$ANTHROPIC_AUTH_TOKEN\" ] || { echo 'seat: provider key unavailable' >&2; exit 78; }
export ANTHROPIC_AUTH_TOKEN"
      if [ -n "$PROXY" ]; then
        ENV_PREAMBLE="$ENV_PREAMBLE
export HTTPS_PROXY='$PROXY' https_proxy='$PROXY'
export NO_PROXY='localhost,127.0.0.1,::1,host.docker.internal' no_proxy='localhost,127.0.0.1,::1,host.docker.internal'"
      fi
    else
      KEY_FILE="$SECRETS_DIR/anthropic-$SEAT.key"
      [ -f "$KEY_FILE" ] || die "missing $KEY_FILE"
      AUTH_LINE="  \"apiKeyHelper\": \"cat '$KEY_FILE'\","
      GATEWAY_ENV=""
    fi
    cat > "$CLAUDE_DIR/settings.json" <<EOF
{
$AUTH_LINE
  "includeCoAuthoredBy": false,
  "env": {
$GATEWAY_ENV
    "DISABLE_TELEMETRY": "1",
    "DISABLE_AUTOUPDATER": "1",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"
  },
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "*",
        "hooks": [
          {"type": "command", "command": "'$PY' '$KIT/factory/guard/claude_hook.py'", "timeout": 30}
        ]
      }
    ]
  }
}
EOF
    ;;
  opencode)
    REAL_BIN="$(command -v opencode)" || die "opencode is not installed"
    OC_MAJOR="$("$REAL_BIN" --version 2>/dev/null | sed -E 's/^[^0-9]*([0-9]+).*/\1/' | head -1)"
    [ "$OC_MAJOR" = "1" ] || die "the guard plugin targets OpenCode 1.x (found major version '$OC_MAJOR')"
    OC_DIR="$SEAT_HOME/.config/opencode"
    mkdir -p "$OC_DIR/plugin"
    cp "$KIT/factory/guard/opencode-guard.js" "$OC_DIR/plugin/opencode-guard.js" || die "could not install the guard plugin"
    "$PY" - "$SEATS_JSON" "$SEAT" "$SECRETS_DIR" "$OC_DIR/opencode.json" <<'PYEOF'
import json, os, sys
seats_json, seat, secrets_dir, out = sys.argv[1:5]
cfg = json.load(open(seats_json))
pid = cfg["seats"][seat]["provider"]
p = cfg["providers"][pid]
doc = {"$schema": "https://opencode.ai/config.json", "autoupdate": False, "share": "disabled"}
if not p.get("builtin"):
    key_file = os.path.join(secrets_dir, p["key_file"])
    if not os.path.isfile(key_file):
        sys.exit(f"make-seat: missing {key_file}")
    models = {m: {"name": v.get("name", m), "limit": {"context": v.get("context", 128000), "output": v.get("output", 16384)}}
              for m, v in p["models"].items()}
    doc["provider"] = {pid: {"npm": "@ai-sdk/openai-compatible", "name": p.get("name", pid),
                             "options": {"baseURL": p["base_url"], "apiKey": "{file:%s}" % key_file},
                             "models": models}}
json.dump(doc, open(out, "w"), indent=2)
PYEOF
    ;;
  *)
    die "unknown runtime: $RUNTIME" ;;
esac

# Runtime wrapper Band Desktop launches instead of the bare executable.
cat > "$SEAT_DIR/bin/run" <<EOF
#!/bin/sh
$ENV_PREAMBLE
export HOME='$SEAT_HOME'
export XDG_CONFIG_HOME='$SEAT_HOME/.config'
export XDG_DATA_HOME='$SEAT_HOME/.local/share'
export XDG_STATE_HOME='$SEAT_HOME/.local/state'
export XDG_CACHE_HOME='$SEAT_HOME/.cache'
export CLAUDE_CONFIG_DIR='$SEAT_HOME/.claude'
export GIT_CONFIG_GLOBAL='$SEAT_HOME/.gitconfig'
export JAM_CONFIG_DIR='$JAM_DIR'
export DOCKER_HOST='$DOCKER_HOST_VALUE'
export OPENCODE_DISABLE_CLAUDE_CODE=1
export OPENCODE_DISABLE_AUTOUPDATE=1
export FACTORY_HOME='$FACTORY_HOME'
export FACTORY_SECRETS_DIR='$SECRETS_DIR'
export FACTORY_SEAT='$SEAT'
export PATH='$FACTORY_HOME/venv/bin':"\$PATH"
export PLAYWRIGHT_BROWSERS_PATH='$FACTORY_HOME/ms-playwright'
if [ -f '$SEAT_DIR/run-dir' ]; then export FACTORY_RUN_DIR="\$(cat '$SEAT_DIR/run-dir')"; fi
case "\$PWD" in '$FACTORY_HOME'/runs/*/seat/*) export FACTORY_RUN_DIR="\${PWD%/seat/*}" ;; esac
exec '$REAL_BIN' "\$@"
EOF
chmod 755 "$SEAT_DIR/bin/run"
echo "$SEAT_DIR/bin/run"
