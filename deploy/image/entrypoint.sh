#!/bin/bash
# The server image's entrypoint: puts the baked-in sandbox image into
# microsandbox's store, then runs VISTA headless. Arguments go on to launch.sh.
#
# MSB_HOME is on the /data volume, so the store outlives the container and the
# load is needed only when the image ships a different sandbox. Its digest,
# written by build-image.sh, is recorded beside the store to tell.
set -euo pipefail

# Hosted, both secrets come from the secrets file (deploy/holly/README.md, step 3).
# Refused here, before launch.sh: with the development sign-in on, launch.sh
# --hosted would make up a fresh key, and every researcher's saved credentials
# would be unreadable from then on (holly-deployment 1.4). The backend refuses
# too, but only when no key at all reaches it.
if [[ "${VISTA_BACKEND_DEPLOYMENT:-}" == hosted ]]; then
  for name in VISTA_BACKEND_ENCRYPTION_KEY VISTA_MCP_SECRET; do
    if [[ -z "${!name:-}" ]]; then
      echo "entrypoint: hosted, and $name is not set: refusing to start. It belongs in the secrets file (deploy/holly/README.md, step 3)." >&2
      exit 1
    fi
  done
fi

SANDBOX_TAR=/app/sandbox/vista-sandbox.tar
SANDBOX_DIGEST="$(cat "$SANDBOX_TAR.digest")"
LOADED="$MSB_HOME/vista-sandbox.digest"

# The msb binary the microsandbox SDK bundles, found as the package launcher
# finds it (scripts/package_launcher.sh).
MSB="$(find /app/mcp_servers/dev_mcp_server/.venv \
  -path '*/microsandbox/_bundled/bin/msb' -print -quit)"
[[ -x "$MSB" ]] || { echo "entrypoint: no msb in the dev MCP server's venv" >&2; exit 1; }

mkdir -p "$MSB_HOME"
if [[ "$(cat "$LOADED" 2>/dev/null)" != "$SANDBOX_DIGEST" ]] \
    || ! "$MSB" image inspect --format=json "$VISTA_DEV_MCP_IMAGE" >/dev/null 2>&1; then
  echo "entrypoint: loading the sandbox image $VISTA_DEV_MCP_IMAGE ($SANDBOX_DIGEST)"
  "$MSB" load -i "$SANDBOX_TAR" -t "$VISTA_DEV_MCP_IMAGE"
  printf '%s\n' "$SANDBOX_DIGEST" > "$LOADED"
fi

# VISTA_DEV_GATEWAY=1: the development sign-in (scripts/dev-gateway.py) on
# 127.0.0.1:3100 in front of the UI, and the backend trusting it, for trying a
# hosted install through an SSH tunnel before its real gateway exists
# (deploy/holly/README.md). Anyone who reaches :3100 can sign in as anyone, so
# it is never left on: switching to the real gateway turns it off.
dev_gateway=()
if [[ "${VISTA_DEV_GATEWAY:-}" == 1 ]]; then
  echo "entrypoint: VISTA_DEV_GATEWAY=1: development sign-in on 127.0.0.1:${VISTA_GATEWAY_PORT:-3100}"
  dev_gateway=(--hosted)
fi

# Headless: in logs mode launch.sh opens the Electron window unless told not to.
exec /app/launch.sh logs --prod --no-build --no-electron "${dev_gateway[@]}" "$@"
