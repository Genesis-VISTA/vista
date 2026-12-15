## Context

See proposal.md. Before this change (`holly-staging`): rootful podman Quadlet
`deploy/holly/vista.container` with `Network=host`, `Requires=vllm-beam.service`, `/dev/kvm`,
data at `/scratch/baumannsk/vista-holly/data`, env at `…/vista.env`, no `[Install]`. Holly's
root is a tmpfs overlay, so anything under `/etc` not managed by Ansible is gone at reboot;
Ansible runs once at boot (`ansible-run.service`) and imports the ZFS pool
(`zfs-import-cache.service`). The collaboration server already runs on Holly as user `vista`
(uid 910), as a plain system unit with no container, and terminates TLS itself on `:8081` with
a self-signed certificate; APISIX reaches it with `proxy_ssl_verify` off. APISIX routes are
baked into its image (standalone mode) in Jesse's repo. Holly has no host firewall (nftables
empty, iptables accepting), 224 cores, and reaches the internet only through OLCF's proxy
`proxy.ccs.ornl.gov:3128` (squid).

Group 1 is done (2026-12-01): VISTA runs on Holly as `vista.service` from
`/etc/containers/systemd/vista.container`, image `vista-server:<release tag>`, data in
`/scratch/vista/data`, secrets in `/scratch/vista/secrets`, tried through the tunnel with the
development sign-in (D8).

## Goals / Non-Goals

**Goals:** the same container as step 2, closed to Holly, durable, backed up, reachable at an
Obsidian address. **Non-Goals:** high availability, more than one instance, Kubernetes,
monitoring, hosted Slack (proposal, Non-goals).

## Decisions

### D1. Loopback plus one TLS port, no host firewall

Keep `Network=host` (Beam is on host loopback) and rely on `multi-user-hosted`'s loopback binds
and MCP shared secret. A small TLS front in the image (`deploy/image/tls-front.mjs`, Node's
`https` piping to the UI on loopback, ~60 lines, no new dependency) listens on one port
(`:8443`) with a certificate in the secrets folder.

No firewall restricts `:8443` to Obsidian's addresses. Anything that reaches the port directly
still needs a valid Obsidian token: the backend verifies every request's token itself
(signature, issuer, `typ`, `azp`, the `apisix/vista` role), as the collaboration server does on
`:8081`, which is also left open. What a firewall would add (the routes that need no token,
`/version`, health and the UI's static pages, kept private; a bug in the token check out of
reach) does not justify a host change for Ansible to carry. The one exposure specific to VISTA
is the development sign-in, which hands anyone a token: it never runs in production, and 7.0
checks that it is stopped and `:3100` closed. Decided with Sam, 2026-12-01. *Alternatives:* an
nftables table admitting only Obsidian's gateway to `:8443` (and `:8081`), rejected above; Caddy
or nginx in the image (another component to patch); a private podman network (Beam on host
loopback is then unreachable without more plumbing).

*Amended 2026-12-04:* Obsidian's gateway reaches one port on Holly, `:8081`, for both routes,
and takes `/vista` off the path (`/vista/api/x` arrives as `/api/x`, `/vista/ui` as `/ui`). So
`:8081` is now a shared front, nginx in a container of its own (`deploy/holly/vista-front.container`):
`/api/` to the collaboration server, moved to `127.0.0.1:8082`, and `/ui` to the TLS front,
which now listens on loopback only (`VISTA_TLS_HOST=127.0.0.1`). The TLS front stays, so a
tunnel to `:8443` still works without nginx. nginx in its own container rather than in VISTA's
image, so either restarts alone, and rather than VISTA's TLS front routing `/api` too, which
would take the collaboration server down with every VISTA upgrade. Still no firewall: `:8081`
was already open, and each server behind it verifies the token as before.

*Amended 2026-12-15:* `:8081` admits only Obsidian's gateway, by `allow` lines in
`vista-front.nginx.conf` (`128.219.132.70` and `.71`, seen on `:8081` on 2026-12-15, and
`127.0.0.1`), everyone else answered `403`. The objection above was to a host change for Ansible
to carry; this is not one: the config is the repo's, on `/scratch`, and reloads without dropping
a connection. Once nginx fronts both routes, what the gateway skips matters more: the UI's
pages, both `/version` routes and the collaboration server's API docs need no token, and nginx
would forward `/ui` to the development sign-in if it were ever turned on. The cost: a new
gateway address is refused until it is listed (README step 9 says how to find it). Still no
host firewall.

### D2. By hand now, Ansible as a follow-up

This change installs on Holly by hand with sudo, from `deploy/holly/README.md`: units copied
to `/etc/containers/systemd/` and `/etc/systemd/system/`, podman's `graphroot` on `/scratch`
through `/etc/containers/storage.conf`, the ZFS dataset and its snapshot timer.
`deploy/holly/ANSIBLE-HANDOFF.md` is a living file, started in group 1: every host change gets
an entry (what, the exact command or file with its repo source and target, how to check it
after a reboot) in the same commit as the step that makes it, so nothing done by hand exists
only on Holly. Group 3 adds `nvidia-fabricmanager` and the collaboration server's unit, checks
it against the README, and it goes to Lawrence. The README's reinstall steps cover a reboot
until his follow-up lands. *Alternative:* Ansible inside this change, or Lawrence making each
host change (rejected by Sam: it would gate the change on another team's queue; get it working
first, keep the record in git).

### D3. Unprivileged in its own user namespace; release image

Root's podman keeps running the unit, in a user namespace of its own: the container gets its own
range of host uids, so a process that escapes it is an unprivileged nobody on Holly. Host
networking, `/dev/kvm` and the unit stay as they are, and nothing needs linger. Volume ownership
(`:U`) is re-checked under the new uid range. Decided with Sam, 2026-12-01. The range is fixed,
`UIDMap`/`GIDMap` `0:9000000:65536`, rather than `UserNS=auto` as first planned: auto takes its
range from a `containers` line in `/etc/subuid`, which on Holly is written by Ansible from a
template (users from 3000000 upward) and has none, and a fixed range keeps `:U` from re-owning
the data on a start that picks another (found 2026-12-03). The handoff note asks Ansible to
keep the range free. *Alternatives:* rootless
podman under `vista` (needs `loginctl enable-linger vista` for its user systemd and
`/run/user/910`, cgroup delegation, and more host changes for Ansible); running VISTA like the
collaboration server, a system unit with `User=vista` and no container (loses the image's
pinned build, tagged releases and rollback, and puts node, uv and microsandbox on the host).

`build-image.sh` takes a release tag and refuses a dirty tree; the image records the tag for
the version route.

### D4. Beam soft

`Wants=vllm-beam.service` and `After=`; drop `Requires=`. The Server provider's availability
probe (`multi-user-hosted` D10) reports Beam down. Starting VISTA, at boot or on a restart,
starts Beam too, which takes about 70 GB on each of Holly's shared GPUs; whoever needs them
stops `vllm-beam`, as the runbook says. Kept by Sam, 2026-12-01.

### D5. Base path

`build-image.sh --base-path /vista/ui` passes `VISTA_BASE_PATH` to the UI build. O1 is
settled at `/vista/ui` (Sam with Jesse, 2026-11-24); a host of its own later would only build
with an empty base path. `next start` reads its config again at start, so the image keeps
`VISTA_BASE_PATH` in its runtime environment too.

### D6. Route

One APISIX route for the UI path with `openid-connect` in browser mode (`bearer_only` false,
session cookie, `set_access_token_header` true), the same Keycloak client `apisix` so the
collab server accepts the forwarded token, `proxy_buffering off` and a one-hour read timeout,
upstream `https://<holly>:8443`. Batch with `proxy_ssl_verify on` and a Holly certificate with
an IP SAN for both upstreams.

### D7. Backups: a dataset with snapshots, the key off Holly

VISTA's data moves to its own ZFS dataset, `nvme_pool/scratch/vista` mounted at
`/scratch/vista` (pool `nvme_pool`, where `/scratch` is `nvme_pool/scratch`). A dataset shares
the pool's space but can carry its own quota and be snapshotted alone. Snapshots are atomic and
copy-on-write: each costs about a day's changes, and a running SQLite database in WAL mode
recovers from one as from a power cut, so they need no downtime. A timer unit takes one nightly
and keeps 14 days; restore is a file copied out of `.zfs/snapshot/<name>/` or a rollback of the
dataset. The dataset lives in the pool, which Ansible only imports at boot, so a reboot keeps
it; Sam has root, so it is ours to make. Moving the data in takes about five minutes of
downtime (stop, move the folder aside, create the dataset, copy back, start).

`VISTA_BACKEND_ENCRYPTION_KEY` unlocks every researcher's saved credentials, so a copy lives
off Holly in Sam's password manager, copied by hand (printed on Holly for him, never into a
session), and the runbook names who holds it.

Snapshots do not survive losing the pool. An off-host copy (SQLite's backup API to network
storage) is a follow-up: Holly has no `/ccs`, and `/proj` (NFS `10.40.2.1:/proj`, with
`/proj/gen150` root-owned, mode 755) is not documented by OLCF, so who manages it, its quota and
its backups are unknown. Decided with Sam, 2026-12-01.

### D8. A tunnel test before the route

Until the Obsidian route is live, the Holly install is tried through an SSH tunnel
(`ssh -L 3100:localhost:3100 holly`) with `scripts/dev-gateway.py` running on Holly in front of
the UI and the backend's issuer pointed at it, as `./launch.sh --hosted` does. People sign in as
`alice`/`bob` against the real install: Beam on loopback, Odo, the user namespace, the data
dataset. It is temporary and dev-only: switching to Obsidian means setting the issuer to
Obsidian's realm and the sign-out address to its gateway's logout, and stopping the dev gateway,
written as a README step. It exercises H1, H2 (the TLS front through the tunnel), H4 and H6
before H5. What it cannot prove (Obsidian's login and redirect URI, the gateway's real headers
and `proxy_ssl_verify`) stays in H7. Decided with Sam, 2026-11-25. *Alternatives:* waiting for
the route (holds everything on another team's queue), or a pasted real token (needs a header
injector, proves no more).

### D9. Threads on a many-core host

microsandbox's runtimes (the SDK in each dev MCP server, and each sandbox's `msb machine`) start
a tokio worker per core. On Holly's 224 cores a conversation cost about 450 threads, VISTA uses
about 900 at rest, and podman's default pids limit (2048, which counts threads) filled at the
third or fourth open conversation: the next sandbox start waited forever for threads and the
backend's MCP timeout ended the turn after 120 s. The image sets `TOKIO_WORKER_THREADS=4`
(about 40 threads a conversation), the backend passes it through the sandbox's environment
allowlist, and the unit sets `PidsLimit=8192`, room for the hosted pool's 40 sandboxes.
Verified on Holly with five concurrent conversations (peak 1,061). Found and fixed 2026-12-01.

### D10. A sandbox that cannot start fails fast

When the dev MCP server cannot start its sandbox, the turn fails within seconds with a message
that names the sandbox, not after the backend's 120 s MCP timeout as a generic "unhandled errors
in a TaskGroup". The dev server bounds its image check and launch with a timeout and exits with
the reason; the backend reports a dev server that ended during start as the sandbox being
unavailable. The sandbox still starts with the conversation, not on its first tool call: Sam
kept that, 2026-12-01, so start failures stay loud and early.

## Delivery plan

```
needs multi-user-hosted G1, G2 ──► H1 unit + image + handoff file ✓
H1 ──► H8 fixes found on Holly ──► H1.2 user namespace ──► H2 TLS front
ask now ───────────────────────────────────────────► H5 route at /vista/ui ◆ Jesse / Obsidian admins
H1 ──► H4 dataset, snapshots, key copy (sudo)       H1 ──► H6 upgrade runbook
multi-user-hosted complete + H1, H2, H4, H5, H6, H8 ──► H7 switch to Obsidian, then two-user acceptance ◆ Sam
H7 ──► H3 finish the handoff note ──► ◆ change 2 done ──► follow-ups: Ansible (Lawrence), off-host
backups, monitoring, hosted Slack
```

Order of the rest, agreed with Sam on 2026-12-01: H8, then 1.2, then H2, then H4, then H6, then
H3 last once host changes have stopped moving. Only the route (H5) is another team's queue
inside this change; Sam sends it. Host changes on Holly are ours, recorded as they are made. The
MR to main, carrying this change and `multi-user-hosted`, opens after H7.

## Risks / Trade-offs

- [The route's rollout affects every tenant on Obsidian] → batch it with the certificate fix,
  in one MR to Jesse's repo, tested on a staging tenant first if one exists.
- [A Node TLS front mishandles SSE or websockets] → a streaming test through it in group 2.
- [The container's own uid range breaks `/dev/kvm` or the volumes' ownership] → group 1.2 checks
  both; fall back to rootless under `vista` (D3).
- [Ansible later hands 9000000-9065535 to a user] → the handoff note asks it to keep the range
  free (entry 6).
- [`:8443` reachable from the facility network] → every API request needs a verified token
  (D1); the development sign-in is checked off before acceptance (7.0).
- [Losing Holly's pool loses everything since the last off-host copy, and there is none yet] →
  accepted for the pilot; off-host copies are a follow-up (D7).
- [Hosted Slack replies late, and Confirm buttons can fail] → out of acceptance; Sam has the
  evidence for OLCF (proposal, Non-goals).
- [Backups of a live SQLite file are torn] → ZFS snapshots are atomic.

## Migration Plan

Fresh data folder (pilot data stays where it is). Cut-over: stop the pilot unit, install the
units from the README, start, check `/version` through Obsidian. Moving `/scratch/vista` onto
its dataset (group 4) is a five-minute stop. Rollback: stop `vista`, start the pilot unit from
`holly-staging` again.

## Follow-ups (outside this change)

- Ansible for every host change in `ANSIBLE-HANDOFF.md` (Lawrence).
- Off-host backups, once Holly's `/proj` is understood (D7).
- Monitoring: a metrics endpoint and dashboards, when usage justifies them.
- Hosted Slack: OLCF's answer on WebSocket lifetimes through the proxy; staggered Socket Mode
  connections or a relay if it is no.
