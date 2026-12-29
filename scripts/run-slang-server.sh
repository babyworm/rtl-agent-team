#!/bin/sh
# LSP launcher named by .lsp.json. Finds slang-server on PATH or in the installer's
# default locations, so a local install works without a PATH change.
# stdout carries the LSP protocol: write messages to stderr only.

for candidate in "$(command -v slang-server 2>/dev/null)" \
                 "${HOME:-}/.local/bin/slang-server" /usr/local/bin/slang-server; do
  if [ -n "$candidate" ] && [ -x "$candidate" ]; then
    exec "$candidate" "$@"
  fi
done

echo "slang-server not found. Install it with: bash \"$(cd "$(dirname "$0")" && pwd)/install-slang-server.sh\" install" >&2
exit 127
