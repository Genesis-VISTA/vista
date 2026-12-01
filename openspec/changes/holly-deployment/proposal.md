## Why

`multi-user-hosted` makes VISTA safe for many researchers; this change puts it where they can
reach it. The step 2 pilot (branch `holly-staging`) runs on Holly with host networking, no
login, an SSH tunnel, units on a tmpfs root that a reboot erases, data in Sam's scratch folder,
and a hard dependency on Beam. Researchers should instead open VISTA through Obsidian's gateway
and find their work there after a reboot or an upgrade.

## What Changes

- **Reachable through the gateway**: every VISTA port on loopback, plus one TLS port for
  Obsidian's gateway. No host firewall: the backend verifies every request's token itself, as
  the collaboration server does on `:8081`, and the development sign-in never runs in
  production (decided with Sam, 2026-12-01).
- **Working on Holly**, installed by hand from a README: the Quadlet unit and Beam's unit with
  `[Install]`, the container unprivileged in its own user namespace, an image built from a
  tagged release, secrets in a root-owned file outside the data folder. Holly's root is
  tmpfs, so surviving a reboot comes from Ansible in a **follow-up**: this change ends with a
  handoff note listing what Lawrence's Ansible must own.
- **Data kept**: VISTA's own ZFS dataset on `/scratch` with nightly snapshots, and the
  encryption key copied off Holly. An off-host copy of the data is a follow-up.
- **Beam as a soft dependency** (`Wants=`/`After=`), so freeing the GPUs stops only the server
  model; starting VISTA, at boot too, starts Beam.
- **Sized for a many-core host**: microsandbox's thread pools capped and the container's pids
  limit raised, so concurrent conversations each get a sandbox (found on Holly, 2026-12-01).
- **Fixes found on Holly**: a sandbox that cannot start fails fast with a clear message; the
  development gateway sends `/` to the UI's base path; the build's smoke test keeps both phases'
  logs.
- **The Obsidian route**: `/vista/ui` (settled with Jesse) with browser-mode
  `openid-connect`, the token passed upstream, no response buffering and long timeouts for
  streams; a Keycloak redirect URI; certificate verification for both Holly upstreams.
- **Operations**: an upgrade runbook (announce, drain, restart; startup recovery resumes work).
- **A tunnel test before the route**: the real install tried through an SSH tunnel with the
  development sign-in, so everything but the Obsidian route is checked first; switched to
  Obsidian before acceptance.

## Capabilities

### New Capabilities

- `holly-deployment`: how the hosted VISTA is reached, kept running, backed up and upgraded
  on Holly behind Obsidian.

### Modified Capabilities

None.

## Non-goals

- Anything in the application itself beyond the Holly fixes above (change `multi-user-hosted`).
- Frontier credentials and a Moderate-enclave service (O4).
- Running VISTA on Slate or Kubernetes.
- Holly's Ansible itself: a follow-up, from this change's handoff note.
- Hosted Slack: OLCF's proxy drops WebSockets after 10–30 s, so Socket Mode reconnects
  constantly. Lived with for now; Sam is raising it with OLCF (follow-up).
- Monitoring (a metrics endpoint and dashboards): Holly has no shared Prometheus; a follow-up
  when usage justifies one.
- An off-host copy of the data: Holly has no `/ccs`, and its `/proj` NFS is not yet understood
  (follow-up).
- VISTAGuard.

## Impact

`deploy/image/` (TLS front, base path build argument, release tag, thread cap),
`deploy/holly/` (units, env, README runbook, and a living Ansible handoff note recording every
host change made by hand with sudo: units, storage, user namespace, ZFS dataset and snapshot
timer), the dev MCP server and backend (sandbox start failures), `scripts/dev-gateway.py` and
the build's smoke test, Jesse's APISIX image repo and the Obsidian Keycloak admins (route,
redirect URI, certificate verification), and Lawrence for the Ansible follow-up only.
Acceptance needs `multi-user-hosted` complete.
