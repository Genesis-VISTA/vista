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

## 2. Beam's unit

- **What:** vLLM serving Beam on `127.0.0.1:8100`; VISTA wants it (`Wants=`), so starting VISTA
  starts it, and it can be stopped alone.
- **File:** `deploy/holly/vllm-beam.service` → `/etc/systemd/system/vllm-beam.service` (root,
  0644), then `systemctl daemon-reload`. It runs `deploy/holly/vllm-beam.sh` from the checkout
  at `/scratch/baumannsk/vista` as `baumannsk`, which sources `/scratch/baumannsk/env.sh`.
- **After a reboot:** `systemctl is-active vllm-beam`, then
  `curl --noproxy '*' -s http://127.0.0.1:8100/v1/models` lists `beam` (it takes a while to
  load).
- **Status:** in use since the step-2 pilot.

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
- **Status:** in use from the hosted install. To be replaced by a ZFS dataset (group 4).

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
  range free: never give it to a user in the `subuid.j2`/`subgid.j2` templates (which start at
  3000000, one 65536 block a user) or to an account. If Ansible would rather own it, a
  `containers:9000000:65536` line in both templates lets the unit use `UserNS=auto` instead.
- **After a reboot:** `ps -o user= -p "$(pgrep -f vista-backend | head -1)"` shows 9001000, and
  `stat -c %u /scratch/vista/data` too.
- **Status:** made 2026-12-03 (holly-deployment 1.2). The `vista` account (uid 910) stays the
  collaboration server's; VISTA's container does not use it.

Still to come, each with its own entry when its step lands: the firewall rule for `:8443`
(group 2), the data dataset and its snapshot and backup timers (group 4), the Prometheus scrape
(group 6), and, when the note is finished (group 3), `nvidia-fabricmanager` and the
collaboration server's unit.
