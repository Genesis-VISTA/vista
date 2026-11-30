#!/bin/bash
set -euo pipefail
set -m # set jobcontrol

REPO_ROOT="$(dirname "$(dirname "$(realpath "${BASH_SOURCE[0]}")")")"
cd "$REPO_ROOT"

# Source the .env file if there is one, matching build.sh, so a checkout runs
# with the same configuration the services would read for themselves.
#
# Guarded with a file test rather than `source ... || true`: bash treats a
# missing *script* file as fatal and exits before the `||` is considered, so
# the tolerant-looking form kills the script on a checkout with no .env.
if [[ -f "$REPO_ROOT/.env" ]]; then
  # Strip \r so a .env saved with CRLF endings (Windows) still parses. Read
  # through eval rather than `source <(...)`: macOS ships bash 3.2, where
  # sourcing a process substitution silently reads nothing.
  set -o allexport; eval "$(tr -d '\r' < "$REPO_ROOT/.env")"; set +o allexport
fi

# Args: an optional mode (tmux|terminal|logs) plus optional flags
MODE="logs"
PROD=''
NO_BUILD=false
ELECTRON=''
NO_ELECTRON=false
COLLAB=false
HOSTED=false
for arg in "$@"; do
  case "$arg" in
    --prod) PROD=true ;;
    --no-build) NO_BUILD=true ;; # Skip the build step (e.g. baked into a container image).
    --electron) ELECTRON=true ;; # The default in logs mode; kept so existing invocations still work.
    --no-electron) NO_ELECTRON=true ;; # Services only; open http://localhost:3000 in a browser.
    --collab) COLLAB=true ;; # Also a local collaboration server, for development and tests only.
    --hosted) HOSTED=true ;; # A hosted stack behind a development sign-in (scripts/dev-gateway.py).
    tmux|terminal|logs) MODE="$arg" ;;
    *) echo "Usage: $0 [tmux|terminal|logs] [--prod] [--no-build] [--no-electron] [--collab] [--hosted]" >&2; exit 1 ;;
  esac
done
# --hosted serves the UI through scripts/dev-gateway.py, which cannot carry a
# WebSocket, and `next dev` will not start a page without its hot-reload socket:
# through the gateway the page renders and then does nothing. So hosted is the
# built UI (`next start`) always.
if [[ "$HOSTED" == true && "$PROD" != true ]]; then
  echo "--hosted runs the built UI (as --prod): next dev cannot work behind the dev gateway." >&2
  PROD=true
fi

if [[ -n "$ELECTRON" && "$NO_ELECTRON" == true ]]; then
  echo "--electron and --no-electron contradict each other; pass one." >&2
  exit 1
fi

# The window's lifetime is the stack's, which only `logs` mode owns: tmux and
# terminal hand the services to other windows and return.
if [[ -n "$ELECTRON" && "$MODE" != logs ]]; then
  echo "--electron works in logs mode only; $MODE mode does not own the services' lifetime." >&2
  exit 1
fi

# So in logs mode the UI opens in the VISTA window unless asked not to, and
# closing the window stops the stack.
if [[ "$MODE" == logs && "$NO_ELECTRON" != true ]]; then
  ELECTRON=true
fi

# Fail before building rather than after: without a display the window cannot
# open, and a session with no window has to say so rather than fall back.
if [[ -n "$ELECTRON" && "$(uname -s)" == Linux && -z "${DISPLAY:-}" && -z "${WAYLAND_DISPLAY:-}" ]]; then
  echo "No display (DISPLAY and WAYLAND_DISPLAY are unset), so the VISTA window cannot open." >&2
  echo "Pass --no-electron to start the services alone and use a browser." >&2
  exit 1
fi

if [[ "$NO_BUILD" != true ]]; then
  ./scripts/build.sh ${PROD:+--prod} ${ELECTRON:+--electron}
fi

# path.txt is what Electron's installer (`install-electron`, which build.sh
# runs after `npm ci`; Electron 44 has no postinstall) writes once it has the
# binary. The .bin/electron link exists without it, after any bare `npm ci`,
# and then fails to start with a confusing message.
if [[ -n "$ELECTRON" && ! -f "$REPO_ROOT/electron/node_modules/electron/path.txt" ]]; then
  echo "The VISTA window is not installed; run ./scripts/build.sh --electron first, or pass --no-electron." >&2
  exit 1
fi

cd "$REPO_ROOT/backend"
uv run python scripts/seed_db.py

# 127.0.0.1, not localhost: the backend and the MCP server listen on IPv4
# loopback only, and localhost can resolve to ::1 first.
export VISTA_MCP_URL="http://127.0.0.1:8000/mcp"
export VISTA_BACKEND_URL="http://127.0.0.1:8001"

# --- MCP shared secret (multi-user-hosted D13) -----------------------------
# The MCP server refuses a request without the secret the backend sends, so
# another process on this machine cannot use it. One is generated here unless
# the environment brings one, and exported so both services inherit it. A tmux
# pane or Terminal window does not inherit it, so those modes carry it inline
# (visible in `ps`; the logs mode never puts it on a command line).
if [[ -z "${VISTA_MCP_SECRET:-}" ]]; then
  VISTA_MCP_SECRET="$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
fi
export VISTA_MCP_SECRET
MCP_SECRET_ENV=''
if [[ "$MODE" != logs ]]; then
  MCP_SECRET_ENV="VISTA_MCP_SECRET='$VISTA_MCP_SECRET' "
fi
# --- end MCP shared secret -------------------------------------------------

# --collab: a local collaboration server, and the backend pointed at it. Only
# here, in a checkout: no package launcher, the Electron startup protocol or a
# package starts one. The address is the backend's fallback, so one set in
# Settings still wins, and nothing is written to the settings row.
#
# Both commands carry their settings inline rather than relying on exports: a
# tmux pane in an already-running tmux server, or a macOS Terminal window, does
# not inherit this script's environment. The server's host and port are pinned
# too, since it also reads `.env` files of its own, which must not move it away
# from the address the backend is given; and its auth mode, `dev-headers`, so
# the local server believes the backend's install id and needs no sign-in.
COLLAB_CMD=''
COLLAB_URL=''
BACKEND_ENV=''
# The checkout's commit, which Settings > About shows beside `dev`.
CHECKOUT_COMMIT="$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || true)"
if [[ -n "$CHECKOUT_COMMIT" ]]; then
  BACKEND_ENV="VISTA_COMMIT='$CHECKOUT_COMMIT' "
fi
if [[ "$COLLAB" == true ]]; then
  COLLAB_PORT="${VISTA_COLLAB_PORT:-8002}"
  COLLAB_URL="http://127.0.0.1:$COLLAB_PORT"
  BACKEND_ENV+="VISTA_BACKEND_COLLABORATION_SERVER_URL='$COLLAB_URL' "
  COLLAB_CMD="
    cd '$REPO_ROOT/collaboration_server' &&
    VISTA_COLLAB_HOST=127.0.0.1 VISTA_COLLAB_PORT='$COLLAB_PORT' VISTA_COLLAB_AUTH_MODE=dev-headers uv run vista-collaboration-server;
  "
fi


# --hosted: the multi-user deployment on this machine. scripts/dev-gateway.py
# stands in for Obsidian's gateway on :3100: a name-picker sign-in in front of
# the UI that passes each researcher's access token on, and the issuer the
# backend trusts. Development only; no package contains it. The backend gets its
# settings inline, like --collab's, so nothing is written to a settings row.
# Its encryption key is the environment's when there is one (the Holly tunnel
# test, deploy/holly/README.md, where saved credentials must outlive a restart),
# else a fresh one (a Fernet key is 32 random bytes, url-safe base64). An
# inherited key reaches the backend only in logs mode, the mode the image runs.
#
# The gateway runs on the backend's environment, which has its two
# dependencies, so nothing is fetched (the server image has no network to
# spare at start). It sits in front of the UI's own port: PORT, as `next start`
# reads it (3001 on Holly, where Grafana has 3000).
GATEWAY_CMD=''
GATEWAY_URL=''
UI_PORT="${PORT:-3000}"
if [[ "$HOSTED" == true ]]; then
  GATEWAY_PORT="${VISTA_GATEWAY_PORT:-3100}"
  GATEWAY_URL="http://127.0.0.1:$GATEWAY_PORT"
  BACKEND_ENV+="VISTA_ENV=dev VISTA_BACKEND_DEPLOYMENT=hosted "
  BACKEND_ENV+="VISTA_BACKEND_OIDC_ISSUER='$GATEWAY_URL/realms/dev' "
  if [[ -z "${VISTA_BACKEND_ENCRYPTION_KEY:-}" ]]; then
    HOSTED_KEY="$(head -c 32 /dev/urandom | base64 | tr '+/' '-_' | tr -d '\n')"
    BACKEND_ENV+="VISTA_BACKEND_ENCRYPTION_KEY='$HOSTED_KEY' "
  fi
  # The gateway's own logout, so the UI's user menu has a Sign out.
  BACKEND_ENV+="VISTA_BACKEND_SIGN_OUT_URL='$GATEWAY_URL/logout' "
  GATEWAY_CMD="
    cd '$REPO_ROOT/backend' &&
    echo 'Waiting for UI...' &&
    until curl -s -o /dev/null 'http://127.0.0.1:$UI_PORT'; do sleep 1; done &&
    uv run --no-sync python ../scripts/dev-gateway.py --port '$GATEWAY_PORT' --upstream 'http://127.0.0.1:$UI_PORT';
  "
fi


# No Globus service here, and nothing to start: OLCF file operations are HTTPS
# requests against the cluster's own collection, so VISTA no longer runs a
# Globus endpoint of its own. The credential is the researcher's, connected in
# the interface -- long after this script has finished.

MCP_CMD="
  cd '$REPO_ROOT/mcp_servers/vista_mcp_server' &&
  ${MCP_SECRET_ENV}uv run vista-mcp-server --transport=http;
"

BACKEND_CMD="
  cd '$REPO_ROOT/backend' &&
  echo 'Waiting for MCP server...' &&
  until curl -s -o /dev/null '$VISTA_MCP_URL'; do sleep 1; done &&
  ${MCP_SECRET_ENV}${BACKEND_ENV}uv run vista-backend;
"

if [[ "$PROD" == true ]]; then
  # Loopback only (VISTA_UI_HOST to override): a gateway or tunnel on this
  # machine reaches it, nothing else on the network does.
  UI_RUN_CMD="npm start -- -H '${VISTA_UI_HOST:-127.0.0.1}'"
else
  UI_RUN_CMD="npm run dev"
fi
UI_CMD="
  cd '$REPO_ROOT/ui' &&
  echo 'Waiting for backend...' &&
  until curl -s -o /dev/null '$VISTA_BACKEND_URL/openapi.json'; do sleep 1; done &&
  $UI_RUN_CMD;
"

# localhost, not 127.0.0.1: that is where `next dev` answers. --dev keeps
# DevTools and force-reload in the window's menu.
UI_URL="http://localhost:$UI_PORT"
if [[ "$PROD" == true ]]; then
  UI_URL="http://127.0.0.1:$UI_PORT" # `next start` is bound to 127.0.0.1 above.
fi
# Hosted, the window (if any) opens the sign-in in front of the UI.
if [[ -n "$GATEWAY_URL" ]]; then
  UI_URL="$GATEWAY_URL"
fi
# On Linux, the same sandbox decision the package makes (linux-desktop-window
# D8): window-sandbox prints nothing or --no-sandbox, and says why on stderr,
# which shows with the window's other output. Left for the window's own shell
# to run, so the single quotes keep it unexpanded here.
WINDOW_SANDBOX=''
if [[ "$(uname -s)" == Linux ]]; then
  # shellcheck disable=SC2016
  WINDOW_SANDBOX='$(./linux/window-sandbox)'
fi
WINDOW_CMD="
  cd '$REPO_ROOT/electron' &&
  echo 'Waiting for UI...' &&
  until curl -s -o /dev/null '$UI_URL'; do sleep 1; done &&
  ./node_modules/.bin/electron . --dev --url='$UI_URL' $WINDOW_SANDBOX;
"


# Launches a command in a new terminal window
launch_terminal() {
  local title="$1" cmd="$2"
  case "$(uname -s)" in
    Linux)
      if command -v gnome-terminal &>/dev/null; then
        gnome-terminal --title="$title" -- bash -c "$cmd"
      elif command -v konsole &>/dev/null; then
        konsole --new-tab -e bash -c "$cmd" &
      elif command -v xterm &>/dev/null; then
        xterm -title "$title" -e bash -c "$cmd" &
      else
        echo "No supported terminal emulator found (tried gnome-terminal, konsole, xterm)."
        exit 1
      fi
      ;;
    Darwin)
      osascript -e "tell application \"Terminal\" to do script \"$cmd\""
      ;;
    MINGW*|MSYS*|CYGWIN*)
      mintty -t "$title" bash -c "$cmd" &
      ;;
    *)
      echo "Unsupported platform: $(uname -s)"
      exit 1
      ;;
  esac
}

case "$MODE" in
  tmux)
    tmux new-session -d -s vista-dev "$MCP_CMD; exec bash"
    tmux split-window -v "$BACKEND_CMD; exec bash"
    tmux split-window -h "$UI_CMD; exec bash"
    if [[ -n "$COLLAB_CMD" ]]; then
      tmux split-window -v "$COLLAB_CMD; exec bash"
    fi
    if [[ -n "$GATEWAY_CMD" ]]; then
      tmux split-window -v "$GATEWAY_CMD; exec bash"
    fi
    tmux attach -t vista-dev
    ;;
  terminal)
    launch_terminal "Backend" "$BACKEND_CMD; exec bash"
    launch_terminal "UI Dev Server" "$UI_CMD; exec bash"
    launch_terminal "MCP Server" "$MCP_CMD; exec bash"
    if [[ -n "$COLLAB_CMD" ]]; then
      launch_terminal "Collaboration Server" "$COLLAB_CMD; exec bash"
    fi
    if [[ -n "$GATEWAY_CMD" ]]; then
      launch_terminal "Dev Gateway" "$GATEWAY_CMD; exec bash"
    fi
    ;;
  logs)
    LOG_DIR="$REPO_ROOT/logs"
    rm -rf "$LOG_DIR"
    mkdir -p "$LOG_DIR"

    pids=()
    cleanup() {
      trap - INT TERM EXIT  # Disarm so this only runs once.
      echo "Shutting down..."
      for pid in "${pids[@]}"; do
        case "$(uname -s)" in
          MINGW*|MSYS*|CYGWIN*)
            local proc
            for proc in /proc/[0-9]*; do
              [[ "$(cat "$proc/pgid" 2>/dev/null)" == "$pid" ]] || continue
              taskkill //F //T //PID "$(cat "$proc/winpid")" >/dev/null 2>&1 || true
            done
            ;;
          *)
            kill -- "-$pid" 2>/dev/null || kill "$pid" 2>/dev/null || true
            ;;
        esac
      done
      wait "${pids[@]}" 2>/dev/null || true
    }
    trap cleanup INT TERM EXIT

    # Run a service, tee-ing output to a log file and showing a prefix on stdout
    run_service() {
      local name="$1" logfile="$2" cmd="$3"
      ( bash -c "$cmd" 2>&1 | tee "$logfile" | sed -u "s/^/[$name] /" ) &
      pids+=($!)
    }

    echo "All services will be started, logging to:"
    echo "  MCP server: $LOG_DIR/mcp.log"
    echo "  Backend:    $LOG_DIR/backend.log"
    echo "  UI:         $LOG_DIR/ui.log"
    if [[ -n "$COLLAB_CMD" ]]; then
      echo "  Collab:     $LOG_DIR/collab.log ($COLLAB_URL)"
    fi
    if [[ -n "$GATEWAY_CMD" ]]; then
      echo "  Gateway:    $LOG_DIR/gateway.log -- open $GATEWAY_URL and sign in as a name"
    fi
    echo "Press Ctrl-C to stop all services."

    run_service backend "$LOG_DIR/backend.log" "$BACKEND_CMD"
    run_service ui "$LOG_DIR/ui.log" "$UI_CMD"
    run_service mcp "$LOG_DIR/mcp.log" "$MCP_CMD"
    if [[ -n "$COLLAB_CMD" ]]; then
      run_service collab "$LOG_DIR/collab.log" "$COLLAB_CMD"
    fi
    if [[ -n "$GATEWAY_CMD" ]]; then
      run_service gateway "$LOG_DIR/gateway.log" "$GATEWAY_CMD"
    fi

    if [[ -n "$ELECTRON" ]]; then
      echo "  Window:     $LOG_DIR/window.log (close it to stop everything)"
      run_service window "$LOG_DIR/window.log" "$WINDOW_CMD"
      # Only the window ends the session; the EXIT trap then stops the rest.
      # A window that fails says so, and the failure is the script's status.
      window_status=0
      wait "${pids[${#pids[@]}-1]}" || window_status=$?
      if [[ "$window_status" != 0 ]]; then
        echo "The VISTA window exited with status $window_status; see $LOG_DIR/window.log" >&2
      fi
      exit "$window_status"
    fi

    wait
    ;;
  *)
    echo "Usage: $0 [tmux|terminal|logs]"
    exit 1
    ;;
esac
