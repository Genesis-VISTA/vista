# Holly host changes for Ansible

Holly's root is a tmpfs overlay: anything under `/etc` or `/var` that Ansible does not manage
is gone after a reboot. The hosted VISTA is installed by hand from [README.md](README.md), and
every change it makes to the host outside `/scratch` and `/proj` is listed here, in the same
commit as the README step that makes it, so that Holly's Ansible can own them and VISTA comes
back on its own after a reboot. Until it does, the README's "After a reboot" steps put them
back.

Each entry: what it is, the exact file or command (with its source in this repository and its
target on Holly), and how to check it after a reboot. **Status** is whether the hosted install
uses it yet.

## 1. VISTA's Quadlet unit

- **What:** the container unit that runs VISTA; Quadlet generates `vista.service` from it.
- **File:** `deploy/holly/vista.container` → `/etc/containers/systemd/vista.container`
  (root, 0644), then `systemctl daemon-reload`. Its `[Install] WantedBy=multi-user.target` is
  read by Quadlet's generator, so there is no `systemctl enable`.
- **After a reboot:** `systemctl is-active vista` is `active`, and
  `curl --noproxy '*' -s http://127.0.0.1:8001/version` names the release tag.
- **Needs:** entries 2, 3, 5 and 6.
- **Status:** in use from the hosted install.

## 2. The server model's unit

- **What:** vLLM serving Inkling 2 Mini on `127.0.0.1:8100`, on GPU 0; VISTA wants it (`Wants=`),
  so starting VISTA starts it, and it can be stopped alone. It replaced `vllm-beam.service`,
  which is optional: kept for going back to Beam, and never started by VISTA.
- **File:** `deploy/holly/vllm-inkling.service` → `/etc/systemd/system/vllm-inkling.service` (root,
  0644), then `systemctl daemon-reload`. It runs `deploy/holly/vllm-inkling.sh` from the checkout
  at `/scratch/baumannsk/vista` as `baumannsk`, which sources `/scratch/baumannsk/env.sh`.
- **After a reboot:** `systemctl is-active vllm-inkling`, then
  `curl --noproxy '*' -s http://127.0.0.1:8100/v1/models` lists `inkling-mini` (it takes
  about 4 minutes to load).
- **Status:** replaces Beam's unit, in use since the step-2 pilot.

## 3. The service's folder on `/scratch`

- **What:** `/scratch/vista`, VISTA's data, settings and secrets, outside any person's scratch.
  It survives a reboot; it is listed because making it is a host change, and the dataset and
  its snapshots (holly-deployment group 4) will be.
- **Commands:**
  `install -d -m 0755 /scratch/vista`,
  `install -d -m 0750 /scratch/vista/data`,
  `install -d -o root -g root -m 0700 /scratch/vista/secrets /scratch/vista/secrets/slack`.
  Which account owns `data` is entry 6.
- **After a reboot:** `ls -ld /scratch/vista/data /scratch/vista/secrets` shows the same owners
  and modes.
- **Status:** in use from the hosted install. Since group 4 it is a ZFS dataset (entry 7).

## 4. The secrets file

- **What:** `/scratch/vista/secrets/vista.secrets`, VISTA's encryption key and MCP secret, in
  the shape of `deploy/holly/vista.secrets.example`. Made once on Holly (README "Secrets"); it
  survives a reboot and is never in this repository. Listed because Ansible must not recreate
  it: a new encryption key makes every saved credential unreadable.
- **After a reboot:** `stat -c '%U %a' /scratch/vista/secrets/vista.secrets` is `root 600`.
- **Status:** in use from the hosted install.

## 5. Root's podman image store

- **What:** where root's podman keeps `vista-server`: `/var/lib/containers/storage`, on its own
  local volume (`/dev/holly_local/containers`, xfs, 512 GB), which Holly's `/etc/fstab` already
  mounts at boot. So the image survives a reboot, and nothing is changed here.
- **After a reboot:** `findmnt /var/lib/containers` shows the volume, and
  `sudo podman image exists vista-server:latest`.
- **Status:** nothing to do (survey of 2026-11-30); listed so it stays true.

## 6. The uid range VISTA's container runs in

- **What:** rootful podman runs `vista.container` in a user namespace of its own,
  `UIDMap=0:9000000:65536` and `GIDMap=0:9000000:65536` (the unit itself, entry 1): host uids
  and gids 9000000-9065535. No file on the host changes. The ask is that Ansible keep that
  range free: never give it to a user in `/etc/subuid` and `/etc/subgid` (open-ansible's
  `base_podman` role writes both from `base_podman_subid_data`, one 65536 block a user from
  3000000 on Holly) or to an account. If Ansible would rather own it, a `containers` entry in
  `base_podman_subid_data` at 9000000 lets the unit use `UserNS=auto` instead. Neither
  repository mentions the range (checked 2026-12-03).
- **After a reboot:** `ps -o user= -p "$(pgrep -f vista-backend | head -1)"` shows 9001000, and
  `stat -c %u /scratch/vista/data` too.
- **Status:** made 2026-12-03 (holly-deployment 1.2). The `vista` account (uid 910) stays the
  collaboration server's; VISTA's container does not use it.

## 7. VISTA's ZFS dataset

- **What:** `nvme_pool/scratch/vista`, a child of `nvme_pool/scratch` (`/scratch`), mounted at
  `/scratch/vista` by inheritance, holding what entry 3 lists. Made once with
  `zfs create nvme_pool/scratch/vista` (README step 8); it lives in the pool, so it survives a
  reboot. Holly's boot run (`ansible_node_run.sh`, playbook `h100.yml` in
  techint/ansible-inventory) only installs ZFS in its `apps_zfs` role, imports the pool
  (`zpool import -aN`) and starts `zfs-mount.service`, which mounts this dataset after
  `/scratch`; no role creates, changes or destroys a dataset (checked 2026-12-03). The ask is
  that it stay that way for `nvme_pool`'s children, as it has for `nvme_pool/perf_testing`
  since 2026-10-16.
- **After a reboot:** `zfs list nvme_pool/scratch/vista` shows it mounted at `/scratch/vista`.
- **Status:** made 2026-12-03 (holly-deployment 4.1).

## 8. The nightly snapshot timer

- **What:** `deploy/holly/vista-snapshot.service` and `deploy/holly/vista-snapshot.timer`, in
  `/etc/systemd/system/`, the timer enabled (`systemctl enable --now vista-snapshot.timer`). A
  snapshot `nvme_pool/scratch/vista@auto-<date>` at 03:17, the newest 14 kept. The root is
  tmpfs, so until Ansible installs them the README's "After a reboot" does, and snapshots stop
  silently if it is skipped.
- **After a reboot:** `systemctl list-timers vista-snapshot.timer` names the next run, and the
  newest `auto-*` snapshot is under a day old.
- **Status:** installed 2026-12-03 (holly-deployment 4.1).

## 9. The shared front on :8081

- **What:** nginx in a container, the one port Obsidian's gateway reaches for both VISTA
  routes: `/api/` to the collaboration server on `127.0.0.1:8082`, `/ui` to VISTA's TLS front
  on `127.0.0.1:8443` (design D1, amended 2026-12-04).
- **File:** `deploy/holly/vista-front.container` → `/etc/containers/systemd/vista-front.container`
  (root, 0644), then `systemctl daemon-reload`; Quadlet's generator reads its `[Install]`, as for
  entry 1. Its image, `docker.io/library/nginx:1.28.0-alpine`, is pulled through OLCF's proxy
  into root's store (entry 5): the unit never pulls (`Pull=never`). Its config
  (`/scratch/vista/front/nginx.conf`) and certificate (`/scratch/vista/secrets/front-tls`) are
  on `/scratch` and survive a reboot. Runs in its own uid range, `9065536` up, next to entry 6's.
- **After a reboot:** `systemctl is-active vista-front` is `active`, and
  `curl -sk --noproxy '*' https://127.0.0.1:8081/api/version` answers.
- **Needs:** entries 3 and 5, and the collaboration server on `127.0.0.1:8082`.
- **Status:** installed 2026-12-04, when Obsidian's routes began arriving on `:8081` with
  `/vista` taken off.

Still to come when the note is finished (group 3): `nvidia-fabricmanager` and the collaboration
server's unit. There is no firewall rule (design D1) and no metrics scrape (dropped, a
follow-up).
