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

# VISTA_TLS_PORT: the TLS front (deploy/image/tls-front.mjs), the one port beyond
# loopback (holly-deployment D1). It fronts the UI, or the development sign-in
# while that is on, so a tunnel to it is signed in. Its certificate is in /tls
# (the host's secrets/tls); a self-signed one is made there on first start, as the
# collaboration server's launch.sh does, until Holly has one from a CA. Restarted
# if it ends. It logs to the container's output (the unit's journal), not
# /app/logs, which launch.sh starts afresh after this.
if [[ -n "${VISTA_TLS_PORT:-}" ]]; then
  export VISTA_TLS_CERT="${VISTA_TLS_CERT:-/tls/cert.pem}" VISTA_TLS_KEY="${VISTA_TLS_KEY:-/tls/key.pem}"
  if [[ ! -s "$VISTA_TLS_CERT" || ! -s "$VISTA_TLS_KEY" ]]; then
    echo "entrypoint: no certificate at $VISTA_TLS_CERT; making a self-signed one"
    name="$(hostname -f 2>/dev/null || hostname)"
    (
      umask 077
      openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 3650 \
        -subj "/CN=$name" -addext "subjectAltName=DNS:$name,DNS:localhost,IP:127.0.0.1" \
        -keyout "$VISTA_TLS_KEY" -out "$VISTA_TLS_CERT" 2>/dev/null
    )
  fi
  if [[ "${VISTA_DEV_GATEWAY:-}" == 1 ]]; then
    export VISTA_TLS_UPSTREAM="${VISTA_TLS_UPSTREAM:-http://127.0.0.1:${VISTA_GATEWAY_PORT:-3100}}"
    # The development sign-in hands anyone a token, so in front of it the TLS
    # front is loopback only, whatever VISTA_TLS_HOST says: reached by a tunnel.
    export VISTA_TLS_HOST=127.0.0.1
  else
    export VISTA_TLS_UPSTREAM="${VISTA_TLS_UPSTREAM:-http://127.0.0.1:${PORT:-3000}}"
  fi
  echo "entrypoint: TLS front on :$VISTA_TLS_PORT in front of $VISTA_TLS_UPSTREAM"
  (
    while :; do
      node /app/deploy/image/tls-front.mjs 2>&1 | sed -u 's/^/[tls] /' || true
      sleep 2
    done
  ) &
fi

# Headless: in logs mode launch.sh opens the Electron window unless told not to.
exec /app/launch.sh logs --prod --no-build --no-electron "${dev_gateway[@]}" "$@"
