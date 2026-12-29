# VISTA on Holly (hosted)

The hosted VISTA ([docs/hosted.md](../../docs/hosted.md)) on Holly: one container serving
several researchers, who sign in through Obsidian's gateway. Until Obsidian's route is live it
is tried through an SSH tunnel with the development sign-in (below).

Three system services:

- `vista.service`, from the Quadlet file `vista.container`: the `vista-server` image with
  host networking. The MCP server (`:8000`), backend (`:8001`), UI (`:3001`, `PORT` in
  `vista.env`; Grafana has `:3000`) and TLS front (`:8443`) listen on loopback only. Enabled
  at boot.
- `vista-front.service`, from `vista-front.container`: nginx on `:8081`, the one port
  Obsidian's gateway reaches, in front of the collaboration server (`/api/`, on
  `127.0.0.1:8082`) and VISTA (`/ui`) (step 9).
- `vllm-inkling.service`: Inkling 2 Mini on `127.0.0.1:8100`, GPU 0 alone, the server model.
  VISTA wants it: starting VISTA starts it, and stopping it leaves VISTA serving, with the
  server model shown as unavailable. `vllm-beam.service` (Beam, all 8 GPUs, the same port) is
  the model it replaced; see "The server model and the GPUs".

Everything is under `/scratch/vista`, the service's own ZFS dataset (`nvme_pool/scratch/vista`,
step 8), snapshotted nightly:

| Path | What | Owner, mode |
| --- | --- | --- |
| `/scratch/vista/data` | the data folder (`/data` in the container): database, files, knowledge bases | the container's `ubuntu`, host uid 9001000 (step 6) |
| `/scratch/vista/vista.env` | non-secret settings, from `vista.env.example` | root, 0644 |
| `/scratch/vista/secrets/vista.secrets` | encryption key and MCP secret, from `vista.secrets.example` | root, 0600 |
| `/scratch/vista/secrets/slack` | Slack's two token files (`/secrets` in the container) | the container's user, 0700 |
| `/scratch/vista/secrets/tls` | the TLS front's `cert.pem` and `key.pem` (`/tls`), self-signed on first start | the container's user, 0700 |
| `/scratch/vista/front/nginx.conf` | the shared front's config, from `vista-front.nginx.conf` | root, 0644 |
| `/scratch/vista/secrets/front-tls` | the shared front's `server.crt` and `server.key`, copied from the collaboration server's | the front's root, host uid 9065536, 0700 |

Holly's root is tmpfs, so every change outside `/scratch` and `/proj` is gone after a reboot
until Ansible owns it: each one is listed in [ANSIBLE-HANDOFF.md](ANSIBLE-HANDOFF.md), and
"After a reboot" below puts them back. Commands that start with `sudo` are typed by hand.

## 1. Survey (read-only)

What the later steps depend on. Nothing here changes anything.

```bash
systemctl status vllm-inkling vista --no-pager | head -20     # the step-2 pilot, if running
nvidia-smi --query-gpu=index,memory.used --format=csv,noheader | paste -sd' '
ss -ltn | grep -E ':(3000|3001|3100|8000|8001|8081|8100|8443) '
id vista; loginctl show-user vista -p Linger
findmnt -no SOURCE,FSTYPE,TARGET /scratch; zfs list 2>/dev/null | head
sudo podman info --format '{{.Store.GraphRoot}}'            # root's image store
```

Record what changes a step below (root's image store, the account) in `ANSIBLE-HANDOFF.md`.

What it showed on 2026-11-30:

- `/scratch` is the ZFS dataset `nvme_pool/scratch`; root's image store is its own local volume
  (`/var/lib/containers`, mounted by `fstab`), so the image outlives a reboot.
- `vista` is uid 910, with no linger.
- **No host firewall**: no nftables rules, iptables accepting everything. Anything listening on
  `0.0.0.0` is reachable from the facility network, which is why every VISTA port binds
  loopback (the step-2 pilot's UI on `0.0.0.0:3001` predates that). The one port beyond
  loopback, nginx's `:8081` (step 9), admits only Obsidian's gateway.
- No snapshot or backup timers, no `sqlite3` on the host, no Prometheus unit; Grafana is a
  process on `127.0.0.1:3000`.

## 2. The service's folder

```bash
sudo install -d -m 0755 /scratch/vista
sudo install -d -m 0750 /scratch/vista/data
sudo install -d -o root -g root -m 0700 /scratch/vista/secrets /scratch/vista/secrets/slack /scratch/vista/secrets/tls
```

## 3. Secrets

Made on Holly, once, without printing them. Keep a copy of the encryption key off Holly (a
password manager): credentials saved under it cannot be read without it, and a new one is not a
fix.

```bash
umask 077; key=$(head -c 32 /dev/urandom | base64 | tr '+/' '-_'); mcp=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
printf 'VISTA_BACKEND_ENCRYPTION_KEY=%s\nVISTA_MCP_SECRET=%s\n' "$key" "$mcp" | sudo tee /scratch/vista/secrets/vista.secrets >/dev/null; unset key mcp
sudo chmod 0600 /scratch/vista/secrets/vista.secrets
```

## 4. Build the image

From a checkout at `/scratch/baumannsk/vista` (`vllm-inkling.service` runs
`deploy/holly/vllm-inkling.sh` from there). The image bakes in the olcf-docs corpus from
`Genesis-VISTA/vista-build-inputs`, the private repository CI's release builds use, at the
commit CI pins:

```bash
git clone https://github.com/Genesis-VISTA/vista-build-inputs.git /scratch/baumannsk/vista-build-inputs
git -C /scratch/baumannsk/vista-build-inputs checkout "$(sed -n 's/^BUILD_INPUTS_COMMIT=//p' .github/build-inputs.env)"
```

`build-image.sh` builds only a release: a git tag on the checked-out commit, with a clean
tree. On `main` that is a release tag (`git switch --detach v0.2.5`); for a branch not yet
released, tag its commit locally (`git tag holly-$(date +%Y%m%d)`, not pushed). The UI is built
for `/vista/ui`, the Obsidian route's path.

```bash
export BUILD_INPUTS_DIR=/scratch/baumannsk/vista-build-inputs CONTAINER_RUNTIME=podman
./deploy/image/build-image.sh <tag>                   # vista-server:<tag> and :latest
podman save vista-server:<tag> | sudo podman load      # into root's store
sudo podman tag localhost/vista-server:<tag> localhost/vista-server:latest
```

It builds into your own (rootless) image store; the service runs rootful podman, so `podman
save | sudo podman load` copies the image into root's (`podman image scp` needs `machinectl`,
which Holly lacks). The version route then names the tag:
`curl --noproxy '*' -s http://127.0.0.1:8001/version`.

## 5. Install

Stop the step-2 pilot first if it runs (its data, in `/scratch/baumannsk/vista-holly`, is left
alone).

```bash
sudo systemctl stop vista
sudo install -m 0644 deploy/holly/vista.env.example /scratch/vista/vista.env   # then edit, see below
sudo install -m 0644 deploy/holly/vllm-inkling.service deploy/holly/vllm-beam.service /etc/systemd/system/
sudo install -m 0644 deploy/holly/vista.container /etc/containers/systemd/
sudo systemctl daemon-reload
sudo systemd-analyze verify /run/systemd/generator/vista.service
sudo systemctl start vista
sudo journalctl -u vista -u vllm-inkling -f
```

Inkling takes about 4 minutes to load; until it answers, VISTA is up and its server model unavailable.

## 6. Unprivileged, in its own user namespace

Root's podman runs the unit, but the container has a user namespace of its own:
`UIDMap=0:9000000:65536` and `GIDMap=` the same in `vista.container`. Its root is host uid
9000000 and its `ubuntu` user (uid 1000) is host uid 9001000, so a process that escapes it is
nobody on Holly. Host networking (the model on `127.0.0.1:8100`), `/dev/kvm` (world-rw on Holly) and
the unit are unchanged; nothing needs linger. The first start after the change re-owns
`/scratch/vista/data` and `/scratch/vista/secrets/slack` to 9001000 (`:U`; 1.1 GB on
2026-12-03, a few seconds). The range is fixed rather than `UserNS=auto`, which would need a
`containers` line in Holly's Ansible-managed `/etc/subuid` (`ANSIBLE-HANDOFF.md`, entry 6).

Check:

```bash
ps -o user=,pid=,args= -p "$(pgrep -f vista-backend | head -1)"   # 9001000, not root
sudo podman inspect vista --format '{{.HostConfig.IDMappings.UidMap}}'
stat -c '%u %n' /scratch/vista/data
```

then a chat that runs a command in the sandbox (it needs `/dev/kvm`) and reaches the model.

## 7. Try it through a tunnel

Before Obsidian's route is live, the development sign-in (`scripts/dev-gateway.py`) runs in the
container on `127.0.0.1:3100`, in front of the UI, and the backend trusts it instead of
Obsidian. It signs anyone in as any name typed, so it is only ever reached through an SSH tunnel
to Holly's loopback, and it is turned off before anyone else signs in.

On: add `VISTA_DEV_GATEWAY=1` to `/scratch/vista/vista.env`, then
`sudo systemctl restart vista`. From your laptop:

```bash
ssh -N -L 3100:127.0.0.1:3100 -J baumannsk@hub.ccs.ornl.gov baumannsk@holly
```

and open http://127.0.0.1:3100/vista/ui, signing in as `alice`; a private window as `bob`.
Check: Settings → Research profile names each, neither sees the other's projects, a chat runs on
the Server model, a dry-run Odo job submits with the user's own S3M token, and with
`sudo systemctl stop vllm-inkling` VISTA keeps serving and the model picker shows the server model
unavailable (`sudo systemctl start vllm-inkling` brings it back). Collaboration does not work here:
the collaboration server accepts Obsidian's tokens, not the development sign-in's.

Through the TLS front too (`VISTA_TLS_PORT=8443` in `vista.env`, which fronts the development
sign-in while it is on): add `-L 8443:127.0.0.1:8443` to the tunnel, open
https://127.0.0.1:8443/vista/ui, accept the self-signed certificate, and run a chat; its reply
streams in as it is written. The front logs to the unit's journal, each line starting `[tls]`
(`sudo journalctl -u vista | grep '\[tls\]'`).
The front listens on loopback only (`VISTA_TLS_HOST=127.0.0.1` in `vista.env`, and always while
the development sign-in is on, since that hands anyone a token): Obsidian reaches it through the
shared front on `:8081` (step 9).

Off, for Obsidian: remove the `VISTA_DEV_GATEWAY` line, set `VISTA_BACKEND_SIGN_OUT_URL` to the
gateway's logout, `sudo systemctl restart vista`, and check that
`ss -ltn | grep ':3100 '` prints nothing. Only then open `/ui` in the shared front (step 9).

## Upgrade

A new release, with about a minute down and no work lost (design D4; the spec's "Upgrades do
not lose work"). What a restart does to work in progress:

- **Job watches** survive: each resumes at startup and reads its job at once, so a job that
  ended while VISTA was down is still reported in its conversation.
- **Queued messages** survive: every inbox with something queued may start a turn after the
  start.
- **A turn running at the restart** is cut off, and its conversation shows it as interrupted.
- **Background commands in a sandbox** do not survive: each is recorded as interrupted, and the
  agent is told on the researcher's next message.

1. **Announce** it to the researchers, with the time, about a minute down, and that running
   turns and background commands are cut off while job watches carry on.
2. **Build** the release while VISTA keeps serving (`git pull` through OLCF's proxy is
   sometimes reset; run it again):

   ```bash
   git pull --ff-only && git tag <new-tag>        # or check out the release tag
   BUILD_INPUTS_DIR=/scratch/baumannsk/vista-build-inputs CONTAINER_RUNTIME=podman ./deploy/image/build-image.sh <new-tag>
   podman save vista-server:<new-tag> | sudo podman load
   ```

3. **Wait until idle**: `sudo python3 deploy/holly/vista-idle.py` prints the turns running,
   background commands and job watches, and says `IDLE` once a restart cuts nothing short. Run
   it again until it does, or go ahead at the announced time.
4. **Snapshot**, so the data can go back if the release goes wrong:
   `sudo zfs snapshot nvme_pool/scratch/vista@before-<new-tag>`.
5. **Switch and restart.** Install the unit too if the release changed it:

   ```bash
   sudo podman tag localhost/vista-server:<new-tag> localhost/vista-server:latest
   sudo install -m 0644 deploy/holly/vista.container /etc/containers/systemd/ && sudo systemctl daemon-reload
   sudo systemctl restart vista
   ```

   If it changed `vista-front.nginx.conf`, copy it in and reload that too (step 9, "The config
   is the repo's"); nginx reloads without a restart.

6. **Check recovery**: `curl -s --noproxy '*' http://127.0.0.1:8001/version` names `<new-tag>`;
   `sudo podman exec vista grep 'Background tasks:' /app/logs/backend.log` says how many
   commands were interrupted and watches resumed; a chat runs, and a watched job's conversation
   gets its result when the job ends.

**The server model and the GPUs.** `vista.container` wants `vllm-inkling.service`, so starting or
restarting VISTA starts Inkling too if it is stopped: about 68 GB on GPU 0, which the rest of the
team shares. To free it, `sudo systemctl stop vllm-inkling`; VISTA keeps serving and shows the
server model as unavailable until `sudo systemctl start vllm-inkling`.

To go back to Beam (about 70 GB on every GPU, so all 8 must be free apart from Inkling's),
`sudo systemctl start vllm-beam`: the two units conflict, so it stops Inkling. While
`VISTA_BACKEND_SERVER_INFERENCE_MODEL` is empty, VISTA takes up the new name within a minute,
with no restart. Restarting VISTA starts Inkling again, and so stops Beam, unless
`vista.container` names `vllm-beam.service` instead.

**Back to the previous release**: `sudo podman tag localhost/vista-server:<old-tag>
localhost/vista-server:latest` and `sudo systemctl restart vista`. The data stays as the new
release left it; only if that release damaged it, stop VISTA and
`sudo zfs rollback -r nvme_pool/scratch/vista@before-<new-tag>` (everything since the snapshot is
lost), then start. Remove a `before-*` snapshot once the release has settled:
`sudo zfs destroy nvme_pool/scratch/vista@before-<new-tag>`.

## 8. Data on its own dataset, with snapshots

`/scratch/vista` is a ZFS dataset of its own, `nvme_pool/scratch/vista`, a child of `/scratch`'s
(`nvme_pool/scratch`), so it can be snapshotted alone (design D7). It inherits its mountpoint
and compression from `/scratch`, and shares the pool's space. Holly's Ansible imports the pool at
boot and leaves child datasets alone (`nvme_pool/perf_testing`, made by hand, outlived three
boots), so a reboot keeps it.

Moving an existing install onto it, once (about five minutes down). The old folder stays until
VISTA is checked on the dataset:

```bash
sudo systemctl stop vista
sudo mv /scratch/vista /scratch/vista.old
sudo zfs create nvme_pool/scratch/vista              # mounts at /scratch/vista
sudo cp -a /scratch/vista.old/. /scratch/vista/
sudo diff -rq /scratch/vista.old /scratch/vista && echo same
sudo systemctl start vista
```

Back out before `vista.old` is removed: `sudo systemctl stop vista`,
`sudo zfs destroy -r nvme_pool/scratch/vista`, `sudo mv /scratch/vista.old /scratch/vista`,
start. Once VISTA is checked on the dataset: `sudo rm -rf /scratch/vista.old`.

The nightly snapshot keeps the newest 14 named `auto-*` (`vista-snapshot.service`, run at 03:17
by `vista-snapshot.timer`). VISTA keeps running: a snapshot is atomic, and SQLite in WAL mode
recovers from one as from a power cut.

```bash
sudo install -m 0644 deploy/holly/vista-snapshot.service deploy/holly/vista-snapshot.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now vista-snapshot.timer
sudo systemctl start vista-snapshot.service                        # one now, to check
zfs list -t snapshot -o name,creation,used -r nvme_pool/scratch/vista
```

A snapshot taken by hand (`sudo zfs snapshot nvme_pool/scratch/vista@before-<tag>`, before an
upgrade) is never pruned; remove it with `sudo zfs destroy`.

**Restore.** A file, from a snapshot's read-only copy:
`sudo cp -a /scratch/vista/.zfs/snapshot/<name>/<path> <somewhere>`. Everything, back to a
snapshot (later snapshots are destroyed with `-r`): `sudo systemctl stop vista`,
`sudo zfs rollback -r nvme_pool/scratch/vista@<name>`, `sudo systemctl start vista`. To check a
snapshot without touching the live data, clone it and look:
`sudo zfs clone -o mountpoint=/scratch/vista-check nvme_pool/scratch/vista@<name> nvme_pool/scratch/vista-check`,
then `sudo zfs destroy nvme_pool/scratch/vista-check`.

**The encryption key, off Holly.** A snapshot is on the same pool, so the key is copied to
Sam's password manager by hand. Print it in an SSH session of your own, **not** a shared or
recorded terminal (an agent reading the pane would read the key), copy it, then clear the screen:

```bash
sudo grep '^VISTA_BACKEND_ENCRYPTION_KEY=' /scratch/vista/secrets/vista.secrets; echo 'Press Enter once copied.'; read -r _; clear
```

Who holds it: Sam (baumannsk), in his macOS login keychain as "VISTA Holly encryption key"
(saved with `security add-generic-password -U -a vista-holly -s "VISTA Holly encryption key" -w`,
which prompts for it). To check the copy matches without showing either, compare
`security find-generic-password -s "VISTA Holly encryption key" -w | tr -d '\n' | shasum -a 256 | cut -c1-12`
with the same prefix of the key on Holly (`sudo grep '^VISTA_BACKEND_ENCRYPTION_KEY=' … | cut -d= -f2- | tr -d '\n' | sha256sum`).
A lost Holly copy is restored from it into `vista.secrets`.

## 9. The shared front on :8081

Obsidian's gateway sends both routes to one port on Holly, `:8081`, and takes `/vista` off the
path: `https://obsidian.ccs.ornl.gov/vista/api/x` arrives as `/api/x`, and `.../vista/ui...` as
`/ui...` (design D1, amended 2026-12-04). nginx on `:8081` (`vista-front.container`, config
`vista-front.nginx.conf`) sends `/api/` to the collaboration server on `127.0.0.1:8082` with
`/api` taken off, and `/ui` to VISTA's TLS front on `127.0.0.1:8443` with `/vista` put back,
streaming both ways. The config opens `/ui`, so turn the development sign-in off first (step 7,
"Off"): with it on, `:8443` fronts the name picker, which signs anyone in as any name.

```bash
sudo https_proxy=http://proxy.ccs.ornl.gov:3128 podman pull docker.io/library/nginx:1.28.0-alpine
sudo install -d -m 0755 /scratch/vista/front
sudo install -m 0644 deploy/holly/vista-front.nginx.conf /scratch/vista/front/nginx.conf
sudo install -d -m 0700 /scratch/vista/secrets/front-tls
for f in server.crt server.key; do cat /sw/holly/apps/vista/var/tls/$f | sudo tee /scratch/vista/secrets/front-tls/$f >/dev/null; done
```

`/sw` is NFS and squashes root, so root cannot read the collaboration server's certificate:
`cat` reads it as you (in the `vista` group) and `tee` writes it as root, 0600 in the 0700
folder.

Move the collaboration server off `:8081`: in `/sw/holly/apps/vista/etc/env` set
`VISTA_COLLAB_HOST=127.0.0.1` and `VISTA_COLLAB_PORT=8082` (as its `env.example` now has), then

```bash
sudo systemctl restart vista-collab
sudo install -m 0644 deploy/holly/vista-front.container /etc/containers/systemd/
sudo systemctl daemon-reload && sudo systemctl start vista-front
```

Check: `curl -sk --noproxy '*' https://127.0.0.1:8081/api/version` answers the collaboration
server's version, `.../ui/` answers 308 (the UI dropping the trailing slash), and
`ss -ltn | grep -E ':(8081|8082|8443) '` shows `:8081` on every address and the other two on
`127.0.0.1`. Then, signed in, `https://obsidian.ccs.ornl.gov/vista/api/sign-in` shows a token
and `https://obsidian.ccs.ornl.gov/vista/ui` opens VISTA. nginx logs each request to the unit's
journal (`sudo journalctl -u vista-front`); it logs a request when it ends, so a slow one shows
at its end.

**Only the gateway gets in.** The config's `allow` lines admit Obsidian's gateway
(`128.219.132.70` and `.71`, as Holly saw them on 2026-12-15) and Holly itself; anyone else
gets `403` before either server sees the request. Check from a laptop on the ORNL network:
`curl -sk -o /dev/null -w '%{http_code}\n' https://holly.ccs.ornl.gov:8081/api/version` prints
`403`, while the Obsidian address still opens VISTA. If VISTA through Obsidian starts answering
`403`, the gateway has a new address: find it with
`ss -tn '( sport = :8081 )'` while signed in (or the first field of `sudo journalctl -u vista-front`
lines), add an `allow` line, and install the config as below.

**The config is the repo's.** Change `deploy/holly/vista-front.nginx.conf` and install it, never
the copy on Holly alone, which the next install would overwrite:

```bash
sudo cp deploy/holly/vista-front.nginx.conf /scratch/vista/front/nginx.conf
sudo podman exec vista-front sh -c 'grep -c "^ *allow" /etc/nginx/nginx.conf && nginx -t' && sudo systemctl reload vista-front   # no connection dropped
```

`cp`, not `install`: the container mounts this one file, and `install` puts a new file in its
place, which a running container never sees, so `nginx -t` and the reload pass on the old
config (2026-12-15: found only because `:8081` still answered `200` from Holly's own address).
`cp` rewrites the same file. The `grep` prints the new config's `allow` lines as the container
reads them, so a stale copy shows before the reload. If it was installed with `install` anyway,
`sudo systemctl restart vista-front` mounts the new file, dropping open connections for a few
seconds. `sudo diff deploy/holly/vista-front.nginx.conf /scratch/vista/front/nginx.conf` prints
nothing while the two match.

## After a reboot

Until Ansible owns them, the units and (unless root's image store was moved to `/scratch`) the
image are gone; `/scratch/vista`, its dataset and its snapshots are not.

```bash
sudo install -m 0644 deploy/holly/vllm-inkling.service deploy/holly/vllm-beam.service /etc/systemd/system/
sudo install -m 0644 deploy/holly/vista.container deploy/holly/vista-front.container /etc/containers/systemd/
sudo https_proxy=http://proxy.ccs.ornl.gov:3128 podman pull docker.io/library/nginx:1.28.0-alpine   # if root's store was emptied
sudo install -m 0644 deploy/holly/vista-snapshot.service deploy/holly/vista-snapshot.timer /etc/systemd/system/
podman save vista-server:<tag> | sudo podman load        # if root's store was emptied
sudo podman tag localhost/vista-server:<tag> localhost/vista-server:latest
sudo systemctl daemon-reload && sudo systemctl start vista vista-front && sudo systemctl enable --now vista-snapshot.timer
```

Check the snapshots are still being taken, since a timer left out stops them silently:
`systemctl list-timers vista-snapshot.timer` names the next run, and the newest `auto-*` in
`zfs list -t snapshot -r nvme_pool/scratch/vista` is less than a day old.

## Back to the step-2 pilot

`sudo systemctl stop vista`, copy `vista.container` from the `holly-staging` branch into
`/etc/containers/systemd/`, `sudo systemctl daemon-reload`, `sudo systemctl start vista`.

## Not here yet

VISTA behind the Obsidian route: the route reaches `:8081` (step 9), and `/ui` opens with
holly-deployment 7.0. An off-host copy of the data is a follow-up (design D7).
