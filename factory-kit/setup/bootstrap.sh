#!/bin/sh
# One-time machine setup for the factory: the shared Python environment every seat uses
# (pytest, httpx, Playwright with Chromium) and the factory home with private permissions.
#
# usage: bootstrap.sh          (Python 3.12+ and either uv or python3 -m venv required)
set -eu
FACTORY_HOME="${FACTORY_HOME:-/Users/Shared/dark-factory}"
mkdir -p "$FACTORY_HOME/seats" "$FACTORY_HOME/runs"
chmod 700 "$FACTORY_HOME"
if [ ! -x "$FACTORY_HOME/venv/bin/python3" ]; then
  if command -v uv >/dev/null 2>&1; then
    uv venv -q -p 3.12 "$FACTORY_HOME/venv"
    VIRTUAL_ENV="$FACTORY_HOME/venv" uv pip install -q pytest httpx playwright
  else
    python3 -m venv "$FACTORY_HOME/venv"
    "$FACTORY_HOME/venv/bin/pip" install -q pytest httpx playwright
  fi
fi
PLAYWRIGHT_BROWSERS_PATH="$FACTORY_HOME/ms-playwright" "$FACTORY_HOME/venv/bin/python3" -m playwright install chromium
mkdir -p "${FACTORY_SECRETS_DIR:-$HOME/.config/dark-factory}"
chmod 700 "${FACTORY_SECRETS_DIR:-$HOME/.config/dark-factory}"
echo "factory home ready: $FACTORY_HOME"
