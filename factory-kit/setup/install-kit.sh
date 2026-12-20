#!/bin/sh
# Install this kit as the factory's runtime copy. Runs read tools and guards from
# $FACTORY_HOME/kit, so editing the source tree never changes a run in progress.
#
# usage: install-kit.sh            (from a checkout of the kit)
set -eu
SRC="$(cd "$(dirname "$0")/.." && pwd)"
FACTORY_HOME="${FACTORY_HOME:-/Users/Shared/dark-factory}"
mkdir -p "$FACTORY_HOME/kit"
rsync -a --delete --exclude __pycache__ --exclude .pytest_cache --exclude tests "$SRC/" "$FACTORY_HOME/kit/"
echo "installed $SRC -> $FACTORY_HOME/kit"
