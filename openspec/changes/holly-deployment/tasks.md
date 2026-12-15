<!--
Groups run through apply-in-groups-delegate where they are code; groups marked EXTERNAL are
requests to other teams, tracked on the dashboard. Nothing here runs in PR CI unless stated.
Host changes on Holly are made by hand with sudo (typed by Sam in the holly pane), and every
one lands in deploy/holly/ANSIBLE-HANDOFF.md in the same commit that needs it.

Order agreed with Sam on 2026-12-01: 8, then 1.2, then 2, then 4, then 6, then 3 last.
Dropped on 2026-12-01: the firewall (old 2.2, design D1), the /proj backup copy (old 4.2) and
the metrics endpoint (old 6.2); the last two are follow-ups (design, Follow-ups).
-->

## 1. Unit and image (needs multi-user-hosted groups 1, 2)

- [x] 1.1 `vista.container`: `Wants=`/`After=vllm-beam.service` instead of `Requires=`; `[Install] WantedBy=multi-user.target`; service-owned data and secrets paths; README install and reinstall-after-reboot steps; verify with `systemd-analyze verify` on the generated unit and an install from the README (on Holly, hands-on)
- [x] 1.2 Run the container unprivileged in its own user namespace (design D3): a fixed `UIDMap`/`GIDMap` (`0:9000000:65536`; not `UserNS=auto`, Holly's `/etc/subuid` is Ansible's and has no `containers` line) in `vista.container`, with the `:U` volumes, `/dev/kvm` and Beam's loopback checked under it, and the outcome in the README and `ANSIBLE-HANDOFF.md`; verify on Holly that the container's processes are an unprivileged host uid and that a chat with a sandbox command runs (hands-on) (done 2026-12-03 on holly-20261203c: the backend runs as host uid 9001000, the data is 9001000's, and alice's chat ran `id`, `uname -r` and Python in the sandbox)
- [x] 1.3 `build-image.sh` takes a release tag, refuses a dirty tree, passes `--base-path` to the UI build, and records the tag for the version route; verify by building and calling `/version`
- [x] 1.4 `vista.env.example` split into non-secret env and a root-owned secrets file (encryption key, MCP secret, Slack tokens, server model key); verify the hosted startup refusal from multi-user-hosted 1.3 fires when the secrets file is missing (the split is done; the check on Holly waits for the next time the unit is stopped). Found 2026-12-03: with the development sign-in on, `launch.sh --hosted` made up a fresh key when none was set, so the server image's entrypoint now refuses a hosted start without both secrets; verified on Holly 2026-12-03 (an empty secrets file: the unit never became active, the entrypoint naming `VISTA_BACKEND_ENCRYPTION_KEY`)
- [x] 1.5 Start `deploy/holly/ANSIBLE-HANDOFF.md`: one entry per host change (what, the exact command or file with its repo source and target, how to check it after a reboot), beginning with this group's units, `storage.conf` and the `vista` account; verify every sudo step in the README has an entry
- [x] 1.6 Dev-sign-in test mode on Holly (design D8): README steps that start `scripts/dev-gateway.py` on Holly's loopback and set the backend's issuer and sign-out to it; verify by signing in as `alice` and `bob` through `ssh -L 3100:localhost:3100 holly` and running a chat on Beam and a dry-run Odo job (hands-on)

## 2. TLS front (needs 1)

- [x] 2.1 `deploy/image/tls-front.mjs` on `:8443` piping to the UI on loopback, certificate from the secrets folder (self-signed made on first start, as the collab server's `launch.sh` does); verify with a test in `deploy/image/` that streams SSE and a websocket through it (runs in PR CI) (done 2026-12-03: `tls-front.test.mjs` in the new `image:test` job; on Holly, `holly-20261203e`, a chat streamed through `https://127.0.0.1:8443` over the tunnel. While the development sign-in is on, the front fronts it on loopback only)

## 3. Finish the Ansible handoff note (needs 7)

- [ ] 3.1 Complete `deploy/holly/ANSIBLE-HANDOFF.md`: add `nvidia-fabricmanager`, the collab server's unit, the ZFS dataset and its snapshot timer, and `vista.container`'s uid range and `PidsLimit`, and note that Holly's Ansible runs once at boot (`ansible-run.service`); check it against the README by walking it once and ticking each host change off the note; then give Sam the note to hand to Lawrence (the Ansible change itself is a follow-up, outside this change)

## 4. Data and the encryption key (needs 1)

- [ ] 4.1 VISTA's ZFS dataset (design D7): `nvme_pool/scratch/vista` mounted at `/scratch/vista`, the data moved in during a short stop, and a timer unit for nightly snapshots kept 14 days, made by hand with sudo and recorded in `ANSIBLE-HANDOFF.md`, with restore steps (a file from `.zfs/snapshot/`, or a rollback) in `deploy/holly/README.md`; verify by listing snapshots after two nights and restoring the last one onto an empty folder and starting VISTA from it (hands-on) (dataset, move and timer done 2026-12-03; the first snapshot, `auto-20261203-1245`, cloned with `integrity ok`, 3 projects and 3 users; waits for two nightly snapshots)
- [x] 4.2 A copy of `VISTA_BACKEND_ENCRYPTION_KEY` in Sam's password manager: a README step that prints it on Holly for Sam to copy (never into a session or a file), and the runbook naming who holds it; verify by Sam confirming the copy (hands-on) (done 2026-12-03: in Sam's macOS login keychain as "VISTA Holly encryption key"; its SHA-256 prefix matches Holly's, 38d6cf894941)

## 5. Obsidian route — EXTERNAL: Jesse's APISIX image repo, Obsidian Keycloak admins (Sam sends it)

- [x] 5.1 Request the route at `/vista/ui` (O1, settled with Jesse on 2026-11-24) per design D6 with the Keycloak redirect URI, batched with `proxy_ssl_verify on` for both Holly upstreams; verify by Jesse's acknowledgement recorded on the dashboard (2026-12-04: both routes now reach Holly's `:8081`, with `/vista` taken off the path, so `:8081` is a shared nginx front, README step 9, design D1 amended; done 2026-12-04: Jesse opened it, logout at `https://obsidian.ccs.ornl.gov/logout`; `proxy_ssl_verify on` was left out of the request, a follow-up once Holly's certificates name its address)
- [x] 5.2 Route live; verify by signing in at the Obsidian address and seeing an empty project list (hands-on) (done 2026-12-04: Sam signed in at `https://obsidian.ccs.ornl.gov/vista/ui` and saw his projects; a skill published to the collaboration server once Obsidian was in `no_proxy`)
- [ ] 5.3 `:8081` admits only Obsidian's gateway (design D1, amended 2026-12-15): `allow` lines for the gateway's addresses (`128.219.132.70`, `.71`, seen on 2026-12-15) and `127.0.0.1` in `vista-front.nginx.conf`, installed and reloaded per README step 9; verify on Holly that `nginx -t` passes, `https://127.0.0.1:8081/api/version` still answers, `https://obsidian.ccs.ornl.gov/vista/ui` still opens VISTA, and the same `/api/version` from a laptop on the ORNL network answers `403` (hands-on); ask Jesse whether the gateway's addresses are fixed (installed 2026-12-15: the container mounts the file alone, so `install` and a reload left nginx on the old config until `systemctl restart vista-front`; README step 9 now copies with `cp`. After the restart the container reads 3 `allow` lines, `127.0.0.1:8081/api/version` answers 200, and `holly.ccs.ornl.gov:8081` answers 403 for `/api/version` and `/ui`. Waits for the Obsidian route and a laptop check)

## 6. Upgrade runbook (needs 1)

- [x] 6.1 Upgrade runbook in `deploy/holly/README.md` (announce, wait for turns, restart, check recovery), including that starting VISTA starts Beam and how to free the GPUs (design D4); verify by rehearsing it once with a watched short real job (hands-on; not a dry-run job, which lives only in the MCP server's memory and is forgotten by the restart) (done 2026-12-03, `53ebefd2`: with Odo job 46448 (sleep 300) watched, the idle check showed 0 turns, 0 commands, 1 watch; snapshot `before-rehearsal`; restart; `Background tasks: 0 interrupted by the last quit, 1 watches resumed.`; the result arrived in alice's conversation by itself)

## 7. Two-user acceptance (needs multi-user-hosted complete, 1, 2, 4, 5, 6, 8)

- [x] 7.0 Switch from the dev sign-in to Obsidian (issuer, sign-out address, stop the dev gateway) from the README; verify `/version` reports no dev issuer and `:3100` is closed on Holly, a hard check since there is no firewall (design D1) (hands-on, before 7.1) (done 2026-12-04: `VISTA_DEV_GATEWAY` removed, `VISTA_BACKEND_SIGN_OUT_URL` set; `/version` reports `deployment: hosted` and the sign-out URL, no dev issuer; `ss` shows nothing on `:3100`; the TLS front on `127.0.0.1:8443` in front of the UI, nginx's `/ui` opened after)
- [ ] 7.1 Two researchers sign in through Obsidian; check isolation, an Odo job with a watch, collaboration publish, concurrent conversations with sandboxes, Beam stopped and started; verify with a written checklist ticked by Sam (hands-on, not in PR CI; hosted Slack is out, proposal Non-goals)

## 8. Fixes found on Holly (needs 1)

- [x] 8.1 Threads on a many-core host (design D9): `TOKIO_WORKER_THREADS=4` in the server image, passed through the backend's sandbox environment allowlist, and `PidsLimit=8192` in `vista.container`; verify with `test_sandbox_env_keeps_the_runtime_thread_cap` (PR CI) and five concurrent sandbox conversations on Holly (done 2026-12-01, `516f80c1`, peak 1,061 threads)
- [x] 8.2 A sandbox that cannot start fails fast (design D10): the dev MCP server bounds its image check and sandbox launch with a timeout and exits with the reason; the backend reports a dev server that ends during start as the code sandbox being unavailable, with that message on the turn; verify with a dev MCP server test (a launch that never returns) and a backend test (a dev server that exits during start gives the sandbox message within a minute) (PR CI) (done 2026-12-03: `VISTA_DEV_MCP_SANDBOX_START_TIMEOUT`, 25 s each for the image check and the launch, exit status 3; `agents/sandbox_start.py`; `test_sandbox_start.py` in both)
- [x] 8.3 `scripts/dev-gateway.py` redirects `/` to the UI's base path when one is set; verify with a test that `GET /` answers a redirect to `/vista/ui/` (PR CI) (done 2026-12-03: `--base-path`, default `$VISTA_BASE_PATH`; `dev_gateway_test.py`, now run in PR CI by `backend/tests/test_dev_gateway_script.py`)
- [x] 8.4 The build's smoke test keeps each phase's logs instead of the later phase overwriting the earlier one's; verify by a smoke-test run whose log folder holds both phases' logs (done 2026-12-03: the first launch's service logs move to `logs/first-launch/`)
