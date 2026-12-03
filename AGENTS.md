# AGENTS.md

This file provides guidance to AI Agents when working with code in this repository.

## Project Overview

VISTA (Visual Intelligence for Scientific & Tooling Assistant) is a scientific assistant for molten salt thermophysical properties. It provides an "Agent as a Service" API, and a Agentic chat-bot UI.

## OpenSpec

Spec-driven changes live under [`openspec/`](openspec/). Main specs are in
`openspec/specs/`; active proposals are in `openspec/changes/`.

In agent chat (not the terminal):

- `/opsx:explore` — think through a change before committing to artifacts
- `/opsx:propose` — draft proposal, delta specs, design, and tasks
- `/opsx:apply` — implement an open change’s `tasks.md`
- `/opsx:archive` — merge delta specs into main specs after the change ships

These commands and their skills are committed under `.claude/` (Claude Code is the
default). For Cursor, install the opsx commands **globally** so they work in every
project (not just this repo) — Cursor uses flat command names like `/opsx-apply`:

```bash
tmp=$(mktemp -d) && (cd "$tmp" && openspec init --tools cursor --force) \
  && mkdir -p ~/.cursor/commands ~/.cursor/skills \
  && cp "$tmp"/.cursor/commands/opsx-*.md ~/.cursor/commands/ \
  && cp -R "$tmp"/.cursor/skills/openspec-* ~/.cursor/skills/ && rm -rf "$tmp"
```

(Cursor already reads skills from `.claude/skills/` inside this repo; the global
copy just makes them available everywhere too.)

CLI helpers: `openspec list`, `openspec list --specs`, `openspec validate --all`,
`openspec show <name>`. Project context is in `openspec/config.yaml`.

Testing roadmap requirements are OpenSpec-first — canonical specs are in
[`openspec/specs/`](openspec/specs/) and open changes under
[`openspec/changes/`](openspec/changes/).

## Common Commands

### Full Development Setup
Starts the vista_mcp_server, backend, and frontend, logging to logs/mcp.log, logs/backend.log, and logs/ui.log respectively, and opens the UI in the VISTA window.
```bash
./launch.sh logs                # services + the VISTA window
./launch.sh logs --no-electron  # services only; use a browser (e.g. over SSH)
./launch.sh logs --no-electron --hosted  # hosted, behind a dev sign-in on :3100 (several users)
```

Note that the `./launch.sh` script will not terminate until the window is closed or the script is cancelled, and then will automatically clean up all 3 processes. With no display it fails and asks for `--no-electron` rather than falling back to a browser.

On Windows, run `launch.sh` and `build.sh` from Git Bash (installed with Git for Windows).

To build everything without launching, run
```bash
./scripts/build.sh
```

Release packages: `scripts/build_local_package.sh` builds and smoke-tests one for the host it
runs on. Tagged releases are built by `.github/workflows/release.yml` on the GitHub mirror
(`Genesis-VISTA/vista`), whose job steps live in `.github/scripts/` so they run the same
locally. See [`docs/releasing.md`](docs/releasing.md). The mirror overwrites GitHub-only
commits, so workflow changes land on GitLab like everything else.

### VISTA window (Electron)
`electron/` is VISTA's application, and in a package it is the entry point on every platform
(`VISTA.app`; `app/window/vista-app` from the Linux app menu; `app\window\VISTA.exe --startup`
from the Start menu). In startup mode it opens a startup window, runs the package launcher as
its child in supervised mode (`vista --supervised --progress=jsonl`, or `vista.ps1 -Supervised
-Progress jsonl` on Windows), shows the launcher's protocol-v1 progress
(`electron/src/startup-protocol.js`), hands over to the main window on `ui`/`ready`, and owns
the session: closing it stops the launcher, which stops every service. The terminal launchers
(`vista`, `vista.cmd`) are diagnostic commands that start the services and then the window.
Given `--url`, as `./launch.sh` does, it is only a window onto that UI and starts nothing.
```bash
./launch.sh logs              # dev stack in the window (installs it via build.sh --electron)
cd electron && npm test       # routing, startup protocol, launchers (hermetic, in PR CI)
cd electron && npm run test:e2e  # window and startup behaviour via Playwright; needs a display
./scripts/ci-local.sh launcher   # the launchers' supervised mode, bash and PowerShell
```
Every failure code a launcher emits needs a message in `startup-protocol.js`; a unit test
reads both launchers to check.
Where a link goes is decided by origin alone in `electron/src/routing.js`: VISTA's own origin
stays in the app, other http(s) goes to the system browser, and everything else is refused. So
UI links need no Electron-specific code. The prebuilt macOS package ships it as `VISTA.app` at
the package root, the Linux package as `app/window/VISTA`, and the Windows package as
`app/window/VISTA.exe`, found through the manifest's `window.exe`; the manifest's `entrypoint`
and `diagnostic_launcher` name what a researcher opens and the terminal launcher, and the app
refuses to start if they do not describe the package around it (`electron/src/package-root.js`).
There is no browser mode: a session that cannot show the window is refused.
`VISTA_NO_WINDOW=1` starts the services alone, for the build's smoke test only.

VISTA's icon is `electron/assets/icon.svg`. Every other icon file is made from it by
`cd electron && npm run icons` (`scripts/make-icons.js`, which renders with Electron itself):
`icon.icns`, `icon.ico`, `icon.png` and `icon-mac.png` beside it, and the UI's `ui/app/favicon.ico` and
`ui/app/icon.svg`. They are committed, so a build never regenerates them; rerun it after
editing the SVG.

On Linux, whether the window gets `--no-sandbox` is decided in one place,
`electron/linux/window-sandbox`. `electron/linux/vista-app` (the package's entry point, which
also refuses root, no display and missing libraries before Electron starts), the terminal
launcher, `./launch.sh` and the build's smoke test all call it, so don't hardcode the flag
anywhere else. It prints the flag
only when the host blocks Chromium's sandbox: as root, or where unprivileged user namespaces
are blocked and VISTA's AppArmor profile (`electron/linux/vista-window.apparmor`, shipped next
to the window) isn't installed, as on stock Ubuntu 24.04. Each time, it says why on stderr.
While the window is unsandboxed, `main.js` sends PDFs to the system browser, and the startup
window shows why (`VISTA_SANDBOX_NOTICE`, from `vista-app`). Test with
`cd electron && npm test`, which runs `window-sandbox.test.js` and `vista-app.test.js`
hermetically, and the Linux e2e container command in `docs/validation-lane.md`.

The one-line installers put each package in one fixed folder: macOS `/Applications/VISTA`
(`~/Applications/VISTA` where that cannot be written), Linux `~/.local/share/vista/app` with an
app-menu entry, Windows `%LOCALAPPDATA%\VISTA\app` with a Start-menu entry. They refuse while
any process runs from a folder they would replace. Test with `./scripts/ci-local.sh install`.

### MCP Server (vista_mcp_server)
Launches vista_mcp_server on :8000/mcp (HPC, RAG, display_file tools)
```bash
cd mcp_servers/vista_mcp_server
uv run vista-mcp-server --transport=http
```

The dev_mcp_server (sandbox tools: run_bash, create_file, view) is launched automatically per-agent via STDIO by the backend — it does not need to be started manually.

### Backend
Launch the PydanticAI backend

```bash
cd backend
uv run vista-backend
```

Keep `db/schemas.py` changes additive (a new owned table: see [Multi-user and hosted](#multi-user-and-hosted)): a nullable column, or a NOT NULL one with a server default. A dropped, renamed or retyped column, or a NOT NULL column without a default, fails `db/schema_check.py` (run from `init_db`) on every existing install, and each researcher is prompted to back up and reset their data.

### Collaboration server
Where researchers explicitly publish and import projects, skills and knowledge bases.
A generic item/version API, deployed on the Holly testbed behind Obsidian's gateway at
`https://obsidian.ccs.ornl.gov/vista/api` (`collaboration_server/deploy/holly/`, whose README
is the runbook; how the server works is `docs/collaboration-server.md`). Authentication is
`services/identity.py`, the one place it lives: `auth_mode=oidc` (the default) verifies a Keycloak token itself, as well as the gateway;
`dev-headers` trusts `X-Vista-Install-Id` / `X-Vista-Display-Name` and only listens on loopback.
Access is by team (`services/teams.py`): every item is in one team, and a team's items are
`404` to anyone not in it. Everyone is in the public team, which has no member rows and starts
empty; the server holds no seeds. The server chooses every item's id, and copies an item into
another team as a new one sharing its blob (`POST /items/{id}/copy`). Every item query filters
through `teams.visible_teams`, as a condition rather than a set read first, so a publish
checks it in its compare-and-set. On the backend every project, skill and knowledge base has a
`team_id`, None being private (this computer only: everything made here outside a team's
project, and everything VISTA seeds or bundles; `services/teams.py` there). There is no team
selector: a new one is private, or its project's team when made for one; an import joins its
item's; a team's project uses only its own team's, a private one any team's. A private one joins a team when it is first
published, into a team the researcher picks (`POST /…/publish-to-team`,
`services/team_publish.py`, recursively for a project), and stays in it: Publish sends its new
versions there. One in a team the researcher has left counts as private for that. A row
records its team's server too (`team_server`): on another server it is private, until that one
is in effect again. The server's `POST /items/{id}/copy` is unused by VISTA.
```bash
./launch.sh logs --collab      # also start a dev-headers one on :8002, and point the backend at it
cd collaboration_server && uv run vista-collaboration-server
```
No package, package launcher or Electron startup starts one. The backend reads its address
from Settings, falling back to `Settings.collaboration_server_url`, which defaults to
`DEFAULT_COLLABORATION_SERVER_URL` (Obsidian's, in `config.py`) and is overridden by
`VISTA_BACKEND_COLLABORATION_SERVER_URL` (what `--collab` sets; blank means none, the way to
keep a dev stack off Obsidian). Backend tests set it to none in `conftest.py`, so one that
wants a server sets it. An unreachable server is never fatal. The Collaboration switch
(`LocalSettings.collaboration_enabled`, None is on) turns it all off: `status()` returns
early, `client_for`/`required_url` refuse with `OFF_REASON`, and a forum hosted on the server
has no lab (`project_forum.hosted_while_off`), so nothing reaches the server; keep any new
traffic to it behind those. On, the UI stays quiet until signed in: the status's `shown`
(a token saved, or the server signed this install in) gates every collaboration control
outside Settings and the Skill Hub, and once shown they stay, disabled with the reason. To sign in, the researcher opens the server's `/sign-in`
page (a login gateway in front of the server logs them in; Obsidian's APISIX on the deployment)
and pastes the token it shows into Settings: `collaboration_token`, write-only like
`github_token`. The backend sends it only over https (or loopback), forgets it when the server
address changes, and keeps it out of every settings dump. Nothing in VISTA knows which login is
behind the gateway, so a self-hosted server can use any. Hosted, there is nothing to paste or
save: `collaboration.hosted_token()` takes the token from the request being served (the
researcher's own gateway token, short-lived, so never stored) and `shown` is always true. Code
with no request, a background job or a Slack turn, has none, so collaboration reports that it
needs the web app. The server's address and switch are the environment's
(`VISTA_BACKEND_COLLABORATION_SERVER_URL`, `VISTA_BACKEND_COLLABORATION_ENABLED`). The UI's Publish and Import controls read `useCollaboration()`
(`ui/lib/collaboration.ts`): drawn while `shown`, enabled when `available` (`reachable` and
`signed_in`); the Skill Hub's sidebar entry follows `enabled`.
Skills are items of kind `skill` (`services/skill_collaboration.py`): a version is the folder as
a tar.gz plus a manifest from its SKILL.md, unpacked on import through the folder-upload path.
The Skill Hub (`/skill-hub`) lists the server's skills; `/skills` publishes and holds the local
library. A local skill records `origin_server`, `remote_id`, `remote_version` and `modified`;
every write to its files must set `modified`. Projects are items of kind `project`
(`services/project_collaboration.py`): a manifest built field by field from `ProjectPublic`
(never the row) that references skill versions, published after the skills it loads and
imported with them; `/projects` publishes and imports. A project records the same four fields,
and every write that changes its `ProjectCreate` fields must set `modified`. Knowledge bases
are items of kind `knowledge-base` (`services/knowledge_base_collaboration.py`): a tar of the
PDFs and a snapshot of the index (SQLite backup API, under the indexer's lock), sent through
the server's streamed upload (`POST /blobs/stream`); a project references them and recurses
into them.
An import never writes over a store: it unpacks into `<slug>/store-<id>/` and points
`<slug>/CURRENT` at it. The MCP server, which has no database, finds stores on disk
(`rag_mcp._store_path`) and checks each one's folder before every search (`_refresh_kb`), so
nothing has to tell it about a replaced, reindexed or deleted store. Its signal is the BM25
corpus, so any code that writes a store must rewrite the corpus afterwards
(`build_rag.write_bm25_corpus`); `chroma.sqlite3` is no signal, as merely opening a store
writes it. Close ChromaDB clients
(`client.close()` or `with`) rather than dropping them: one left open serves a store rebuilt
at its path from the old one. Backend tests mount the server in-process (the `collab_server`
fixture) through the backend's dev extra, so run them with `--extra dev`.

### Frontend (UI)
Launches Next.js dev server on :3000
```bash
cd ui
npm install
npm run dev
```

### Testing & Linting

Testing roadmap (milestones A–D, VISTAGuard out of scope): canonical specs in
`openspec/specs/` and open changes `openspec/changes/milestone-*`.

Hermetic PR CI uses `-m "not live and not hpc and not sandbox"`. Live / HPC /
Playwright validation is schedule-or-manual only — see
[`docs/validation-lane.md`](docs/validation-lane.md) and
`./scripts/nightly-validation.sh`.

Mirror GitLab CI locally (targets: `backend`, `collab`, `ui`, `mcp`, `electron`, `install`, `launcher`, `image`, `docs`; actions: `lint`, `test`):
```bash
./scripts/ci-local.sh                  # all lint + test
./scripts/ci-local.sh lint             # lint only
./scripts/ci-local.sh backend test     # backend pytest only
./scripts/ci-local.sh ui mcp lint      # UI + MCP lint
./scripts/ci-local.sh collab           # collaboration server lint, typecheck, tests
./scripts/ci-local.sh electron         # window typecheck + routing tests
./scripts/ci-local.sh docs             # Markdown links, the site manifest, strict build of the published pages
./scripts/ci-local.sh install-hooks    # git pre-commit runs lint --fast
```

Lint, format and type-check Python through `ci-local.sh`, not bare `ruff` or `pyright`:
it runs the versions CI pins, and ruff is not in any project's dev extra.

Or run pieces directly:
```bash
cd mcp_servers/vista_mcp_server && uv run --extra dev pytest  # HPC/RAG MCP tests
cd mcp_servers/dev_mcp_server && uv run pytest  # Sandbox/view tests
cd collaboration_server && uv run --extra dev pytest  # Collaboration server tests
cd ui && npm run lint                           # Frontend ESLint
cd backend && uv run --extra dev pytest -vv     # Backend tests
curl http://localhost:3000/api/projects         # Smoke test: UI and backend up
curl "http://localhost:3000/api/mcp/health?project_name=<name>"  # MCP reachable
```

Use Playwright (install globally if not present) to interact with the browser, take screenshots, and manually test the frontend.

The vista MCP server boots without any interactive login — HPC job submission authenticates
with per-user tokens (S3M / NERSC IRI for compute, Globus for file ops) supplied via the UI, each
connected once per cluster in the settings modal rather than exported anywhere. Set
`VISTA_MCP_DISABLE_SERVERS=submit_job` (or `transfer`) if you want to skip mounting the job tools
(or the file transfer tools) entirely.

Those credentials reach an MCP tool only if its name is in `HPC_TOOLS`, in `_build_vista_metadata`
([`backend/src/vista_backend/agents/agents.py`](backend/src/vista_backend/agents/agents.py)). A new
tool that reads `get_vista_meta(ctx).user` must be added there too: otherwise every call reads
as "not connected", and no test catches it, because the MCP tests hand tools their config
directly.

Odo, Frontier and Lux file operations go through Globus, from the job tools (`submit_job_mcp.py`) and
the transfer tools (`transfer_mcp.py`, which list, download and upload outside a job), split across
two of its surfaces
([`lib/globus.py`](mcp_servers/vista_mcp_server/src/vista_mcp_server/lib/globus.py)). **File
contents** move over the **HTTPS interface** — ordinary `GET`/`PUT` against the cluster's own
collection, authorized by a bearer token. **Directory listings and `mkdir`** stay on the
**Transfer API**, which the HTTPS interface has no answer for. An HTTPS request needs no
collection on VISTA's side, so VISTA runs no Globus endpoint of its own: nothing to install,
nothing to start, and no second collection that could have been created by the wrong identity.

Two consequences worth knowing before touching that module, both established by probing the live
collections. `HEAD` is the only way to learn a file's size — a plain `GET` returns no
`Content-Length` and a ranged `206` reports its total as `*`. And only explicit `start-end`
ranges work; a suffix range (`bytes=-N`) answers `416`, because the server streams from the
filesystem without seeking to the end. Job logs are therefore tailed incrementally: `HEAD` for
the size, one range for what is new since the last poll.

Both OLCF collections are High Assurance with a 3-day authentication timeout that refreshing a
token does **not** reset, and a Frontier queue wait routinely exceeds it. So an expired session
is an expected outcome, not an exceptional one, and it must never be reported as an empty output
directory — that confusion is the bug this transport exists to remove. `GlobusSessionExpired`
(Globus asking for a new session, a GARE, under whatever status: `502` from Transfer,
`403 InsufficientSession` over HTTPS) and `GlobusFileNotFound` (404) are separate types for
exactly that reason; branch on them rather than on a message.

The credential is per-cluster and per-user, and is a *pair* of refresh tokens — Globus issues one
per resource server, and the collection is its own. A researcher's own Odo or Frontier pair wins,
falling back to one pair they connected for both. Lux has no collection of its own: it mounts
Frontier's filesystem, so it uses Frontier's collection and pair (`require_globus_token("lux")`),
and the settings modal shows one connection in both sections. Hosted refuses the shared pair and
turns that fallback off (`hosted.restricted_clusters()` reaches the MCP server, which refuses
any cluster outside it), and supports Odo alone for now. There is no deployment-wide Globus login: every
file operation acts as the researcher's own identity, so the facility decides what they may read
and write. Each source counts only when it has both halves: one alone lists a directory it
cannot read.
Absent Globus is never fatal; it costs only the OLCF clusters' file operations, nothing else.

## Multi-user and hosted

One backend serves two deployments (openspec change `multi-user-hosted`; the operator's view is
[`docs/hosted.md`](docs/hosted.md)): **desktop**, one researcher on their own computer, and
**hosted** (`VISTA_BACKEND_DEPLOYMENT=hosted`), several behind a gateway. Both run the same
code paths; desktop is hosted with one implicit user, `local`. Never write a desktop-only
shortcut that skips the user.

- **A request's user is `CurrentUser`** (`services/current_user.py`), a router-level dependency
  in `api/api.py`, so no route is mounted without it (health and version are outside). Desktop:
  the `local` row, no token. Hosted: the backend verifies the access token itself
  (`TokenVerifier`: signature, issuer, `typ`, `azp`, role `apisix/vista`) and creates the user
  on first sign-in; never trust a gateway header. The UI's proxy (`ui/app/api/_backend.ts` and
  the catch-all `ui/app/api/[...path]/route.ts`) turns the gateway's `X-Access-Token` into
  `Authorization: Bearer`. Code with no request reads `current_user_id()`.
- **Every query on an owned table goes through `db/ownership`**: `owned(select(T), user)`,
  `get_owned(session, T, id, user)` (another user's row is `None`, so `404`), and `visible` /
  `get_visible` where a global row (`user_id` NULL: bundled skills, the OLCF docs corpus) also
  counts. Do not filter by hand in a route, and do not `session.get` a row by id from a
  request. Child rows (messages, files, posts) are reached through their parent. Names are
  unique per owner, so a lookup by name is owner-scoped too.
- **A new owned table** gets a `user_id` column like the others (NOT NULL with server default
  `local`, so an existing install gets it filled and it stays additive; FK to `app_user`;
  `None` in Python only before the insert), an entry in `REQUIRED_OWNER_TABLES` (desktop fills
  `local`, hosted refuses an insert with no owner: `OwnerMissing`; only skills and knowledge
  bases, whose NULL means global, stay out of it and nullable), a place in
  `db.OWNED_TABLES`, which `_backfill_owners` fills with `local` on every start, and a case in
  the tenant isolation suite (`backend/tests/security/test_tenant_isolation.py`, which fails
  on an owned route with none).
- **Background work acts as a row's owner.** Job watches, the campaign monitor, inbox wakes,
  startup recovery and Slack turns run inside `as_user(row.user_id)` (`inherited_owner` for a
  row made on a parent's behalf). Hosted, code that needs a
  user outside one raises `NoUserContext`, and `settings_view.load` is such code. `as_user`
  also drops the request's access token, so work started as a user carries none
  (`request_access_token()` is `None` there): nothing that needs the researcher's token can
  run in the background.
- **Settings are split** (`services/settings_view.py`): `USER_FIELDS` live on `user_settings`
  (credentials, profile, per-cluster fields), `SERVER_FIELDS` on `local_settings`. Code reads a
  `SettingsView`, which routes each field to its row; a response says `has_*` about a
  credential, never the value. Hosted, the server fields come from the environment
  (`HOSTED_SERVER_VALUES`, `config.Settings`), `PUT /settings` ignores them and says so, and
  there is no admin UI. A new setting is a user field unless the operator, not the researcher,
  should decide it.
- **The hosted flag.** Refuse in the backend first, with `refuse_when_hosted("what")` (`403`)
  or `services/hosted` (`allowed_clusters()`, `forum_enabled()`); then hide the control in the
  UI with `useDeployment()` (`ui/lib/deployment.ts`, from `GET /version`, never a
  `NEXT_PUBLIC_` variable). A hidden control called directly must still fail. Hosted turns
  off: the Custom inference provider (a `server` provider replaces it), NERSC and every
  cluster outside `allowed_clusters` (Odo alone by default), in-app updates, Electron-only
  actions, skill import from hosts outside `skill_import_allowed_hosts`,
  `/projects/{name}/mcp/call`, the shared Globus pair, a saved `collaboration_token`, and, for
  now, the Hypothesis Lab.
- **Runtime is per user.** The agent pool key starts with the user
  (`(user_id, chat_session_id, project_id)`, `services/project_agent.py`), and a settings
  change evicts only that user's agents. Sandbox volumes are `volumes/{user_id}/{project_id}`;
  `local` keeps `volumes/{project_id}` so desktop sandboxes survive. Knowledge-base stores
  follow the same rule (`services/knowledge_base.kb_folder`). The pool caps sandboxes per user
  (`sandboxes_per_user()`: 4 hosted, the total on a desktop) and in all (`sandboxes_total`,
  40); at a cap it closes the least recently used idle one, and answers `429` when none is
  idle. The sandbox gets an allowlisted environment, not the backend's. Editing a bundled
  skill saves the editor's own copy; the OLCF docs knowledge base is read-only.
- **Loopback and a shared secret.** The backend and the MCP server bind `127.0.0.1`; the MCP
  server refuses a request without `VISTA_MCP_SECRET` (`launch.sh` makes one), and a hosted
  backend will not start without it or without its own `VISTA_BACKEND_ENCRYPTION_KEY`.
- **Tests.** `harness.tokens` mints tokens and `harness.hosted` / `harness.users` set up a
  hosted app with several users: use them, not a header. `test_desktop_upgrade.py` runs a
  pre-change `vista.db` through `init_db`; a schema change that is not additive fails it.
- **Running it locally as several people.** `./launch.sh logs --no-electron --hosted` starts
  the stack hosted behind `scripts/dev-gateway.py` on `:3100`, a name picker standing in for
  Obsidian (type `alice` in one browser, `bob` in another; a name is one stable user). It is
  the only way to see the hosted UI, and is never packaged. It always runs the built UI
  (`--prod`): `next dev` will not start a page without its hot-reload WebSocket, which the
  gateway cannot carry, so a dev UI behind it renders and then does nothing.

## Background tasks and the conversation inbox

Background commands, job watches and queued messages (openspec change background-tasks; the
researcher's view is [`docs/background-tasks.md`](docs/background-tasks.md)).

- **Every send goes through the inbox** (`services/inbox.py`). A turn starts only through
  `ChatRunRegistry.wake`, which takes everything queued and applies the hold-back rule; call
  `registry.start` directly only in tests. A running turn takes new items between its steps
  through the `InboxDelivery` capability, which leans on PydanticAI's internal enqueue queue:
  `tests/test_inbox_delivery.py` pins it, so a PydanticAI upgrade that breaks it fails there.
- **Hidden tools.** `wait_task`, `signal_task` (dev server) and `read_hpc_job_state` (vista
  MCP) are VISTA's own and are filtered from the agent by `HIDDEN_TOOLS`. `read_hpc_job_state`
  is also in `HPC_TOOLS`, so it gets credentials. A job watch reads only that tool, never
  Globus: a lapsed Globus session must not hold back a job's result.
- **The log is written by a `perl` reader, not `head -c`** (`dev_mcp_server/lib/tasks.py`):
  `head` buffers, so a running task's log stayed empty.
- **Starts are serialised per conversation** (`_start_lock`): a model step's tool calls run
  concurrently, and unserialised starts all counted none running and shared a label.
- **A command's watcher pins the agent that started it** with `TTLPool.hold(agent)`, not
  `project_agent_pool.get(key)`, so its sandbox outlives a Settings or model change that
  rebuilds the conversation's agent.
- **Tests.** Records go through `background_tasks.session_factory`, which `api_client` points
  at the test database; a test that runs the app's lifespan without it must patch it too, or
  startup recovery opens the real one (in a checkout, `data/`). Watches and commands have
  fakes: `harness.FakeSandbox` for the dev server, and an injected reader and `Clock` for
  watches. Real-sandbox cases are `-m sandbox` with `VISTA_RUN_SANDBOX=1`.

## Slack

VISTA in Slack (openspec change slack-channel; the researcher's view is
[`docs/slack.md`](docs/slack.md)). The code is `backend/src/vista_backend/slack/`.

- **A link has an owner.** `slack_link.user_id` is whoever redeemed its code. The service
  resolves it for every event and runs the turn in `as_user(owner)`, so the turn's settings,
  credentials, projects and agents are that user's. Hosted, one Slack app serves the whole
  server: its tokens come from the secrets directory, its team, channel and job limits from
  `VISTA_BACKEND_SLACK__HOSTED_*` (`slack/store.get_config`; the API cannot change them), and
  the lock is per link (`limits.user_locked`). A desktop keeps the config's one lock.
- **A Slack message enters through the inbox**, like a send in the app: `SlackService._enqueue`
  puts it and calls `ChatRunRegistry.wake`. There is no other way into a Slack turn.
- **A conversation's channel is its origin.** `chat_run.channel_of(row)` maps
  `chat_session.origin` to the run's `channel`, so every turn of a Slack conversation is a Slack
  turn, the ones VISTA starts from a job watch included. The agent side switches only on
  `channel != "app"` (the gate, the prompt rule, the instructions). The desktop is read-only for
  such a conversation: the send, prompt-answer and queue-edit endpoints answer `409`
  (`ELSEWHERE`); Stop works.
- **The relay follows runs, not messages.** `chat_run.on_run_started` tells the service of each
  run; it shows a Slack one in its thread (`slack/threads.thread_of`). Startup can begin a run
  before Slack connects, so the lifespan calls `slack_service.watch_runs()` before
  `wake_queued_inboxes`, and the service follows the held runs when it connects.
- **Confirmed actions.** On a Slack turn, `SlackGateCapability` checks every tool not marked
  read-only (MCP `readOnlyHint`, or `metadata=READ_ONLY` on a native tool) against the lock and
  the limits; the names in `gate.CONFIRMED` (job submissions and cancellations) then wait for
  Confirm. A new cluster action that changes something goes in `CONFIRMED`, with its card
  fields in `confirm.fields_for`, its step label in `relay.STEP_LABELS`, and, if it submits,
  its limits in `limits.check`. A new tool that only reads is marked read-only, or a Slack turn
  checks it against the lock for nothing.
- **Tests.** `tests/slack/conftest.py` gives every test a `FakeTransport` and points
  `chat_run.session_factory` and `background_tasks.session_factory` at the test database, with
  job watches recorded rather than run; a test that needs a real watch puts `watch_job` back.
  Turns run on the scripted agents of `tests/test_chat_run.py` (the `env` fixture).

## Hypothesis Lab forum

The Hypothesis Lab's debates live in a plain git repository per project (the
project's `forum_repo_url`); the forge is the only server. The client is
[`services/forum_git.py`](backend/src/vista_backend/services/forum_git.py), the format
is [`docs/forum-git-format.md`](docs/forum-git-format.md), and hosting is
[`docs/hypothesis-forum-hosting.md`](docs/hypothesis-forum-hosting.md).

- **It needs system git ≥ 2.34** and `VISTA_BACKEND_FORUM__ENABLED=true`, and is off when
  hosted (`hosted.forum_enabled()`, which code reads instead of the setting): its debates run
  in the background, where there is no sign-in to post with. A service token is the follow-up. Without
  git the lab is off with the reason on the page; nothing else in VISTA depends on
  it. `services/git_check.py` does the check without ever running macOS's
  `/usr/bin/git` install shim.
- **Posting is local-first.** A post is a commit in
  `data/forum-git/<project-id>/repo.git`, published by fetch–replay–push, never
  force-pushed. Which posts are *ours* lives in that directory's `outbox.db`, not in
  `vista.db`: the forum is written from code inside open app-DB transactions, and
  an outbox there deadlocked on them. Keep it out.
- **Tests.** `test_forum_git.py` runs the real client against temporary bare
  repositories as two installs; orchestrator/API/simulation tests use
  `tests/harness/fake_forum.py` (the `fake_forum` / `client` fixtures).

## Docs and the public site

`docs/site.toml` decides which `docs/*.md` pages genesis-vista.github.io publishes: every
page is either listed (with its section, nav order and title) or in `exclude`. Adding,
renaming or deleting a doc means listing or excluding it there in the same MR, or
`docs:manifest` fails. `docs:site` builds the listed pages strictly with MkDocs, so a link
or anchor into a published page must resolve. The site shows the latest release, never main:
a docs change reaches it with the next release. `scripts/docs_site/sync_docs.py` copies the
pages into the site repo, and its command line is a contract with that repo.

## Text encoding

Always pass an explicit `encoding="utf-8"` to anything that reads or writes text in
Python: `open()`, `Path.read_text()` / `write_text()`, `os.fdopen(..., "w")`, and
`subprocess` calls with `text=True`. The default encoding is the locale's, which is not
UTF-8 on Windows, so leaving it out breaks there. Ruff's `PLW1514` catches `open()`,
`Path.open()`, `read_text()` and `write_text()` at lint time; the backend and both MCP
servers also set `error::EncodingWarning` in their pytest config, which is what catches
`os.fdopen` and `subprocess`.

## NextJS
ALWAYS read docs before coding

Before any Next.js work, find and read the relevant doc in `ui/node_modules/next/dist/docs/`. Your training data is outdated — the docs are the source of truth.
