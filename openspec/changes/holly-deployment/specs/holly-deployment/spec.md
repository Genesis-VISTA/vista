## Purpose

How the hosted VISTA runs on Holly behind Obsidian's gateway: who can reach it, how it
survives reboots and upgrades, and how researchers' data is kept.

## ADDED Requirements

### Requirement: Reachable through the gateway

On Holly, VISTA's UI, backend and MCP server SHALL listen on loopback only. The one port open
beyond loopback SHALL serve TLS, and every API request through it SHALL carry an access token
the backend verifies itself. Researchers SHALL reach VISTA at its Obsidian address, after
signing in. The development sign-in SHALL NOT run in production.

#### Scenario: Another Holly user

- **WHEN** another user on Holly connects to the backend's or MCP server's port
- **THEN** the connection is refused or carries no data without the shared secret and a verified token

#### Scenario: From the facility network without a token

- **WHEN** a machine other than Obsidian's gateway calls VISTA's API on its TLS port without a valid Obsidian access token
- **THEN** the request is refused and no researcher's data is returned

#### Scenario: From the facility network, around the gateway

- **WHEN** a machine other than Obsidian's gateway or Holly itself connects to the port Obsidian's gateway reaches
- **THEN** the request is refused before it reaches VISTA or the collaboration server, whether or not it carries a token

#### Scenario: Before the route is live

- **GIVEN** the Obsidian route is not live yet
- **WHEN** the install is tried with the development sign-in
- **THEN** it is reached only through an SSH tunnel to Holly's loopback, and the development sign-in is replaced by Obsidian's before the two-user acceptance

#### Scenario: In production

- **WHEN** VISTA is serving researchers through Obsidian
- **THEN** the development sign-in is not running, its port is closed, and the version route names no development issuer

### Requirement: Signed in through the browser

The Obsidian route SHALL sign a researcher in with Keycloak in the browser and keep a session,
and SHALL pass the access token upstream on every request, including streams. Streams SHALL
not be buffered and SHALL stay open for at least an hour.

#### Scenario: First visit

- **WHEN** a researcher with the `apisix/vista` role opens VISTA's Obsidian address
- **THEN** they sign in with Keycloak, return to VISTA, and see their projects

#### Scenario: A long chat turn

- **WHEN** a chat turn streams for 20 minutes
- **THEN** events arrive as they are produced and the stream is not cut by the gateway

### Requirement: Installed from a runbook, with a handoff for reboots

The deployment SHALL be installable on Holly by following `deploy/holly/README.md` alone, and
everything it puts outside `/scratch` (units, podman storage settings, the snapshot timer,
secrets location) and every change to Holly's ZFS pool SHALL be listed in a handoff note for
Holly's configuration management, so that a follow-up can make VISTA come back on its own after
a reboot. Until then, a reboot SHALL need only the runbook's reinstall steps: data, secrets and
the image SHALL survive it on `/scratch`.

#### Scenario: Fresh install from the runbook

- **WHEN** an operator follows the README on Holly from a tagged release
- **THEN** VISTA answers at its Obsidian address, with no step outside the README

#### Scenario: Reboot before the follow-up

- **GIVEN** researchers' projects and a watched Odo job
- **WHEN** Holly reboots and the operator runs the README's reinstall steps
- **THEN** the projects are there and the watch resumes

#### Scenario: The handoff is complete

- **WHEN** the handoff note's items are applied by configuration management and Holly reboots
- **THEN** VISTA comes back at the same address with no step by hand

### Requirement: Runs from a release, unprivileged

The deployed image SHALL be built from a tagged release and SHALL run in a user namespace of
its own, so that no process in it is root on Holly. It SHALL read its encryption key and server
secrets from a file readable only by root, outside the data folder.

#### Scenario: Which version is running

- **WHEN** an operator asks the version route
- **THEN** it names a release tag, not a working-copy build

#### Scenario: A process escapes the container

- **WHEN** a process inside the container is seen from Holly
- **THEN** it runs as an unprivileged host uid, not root

### Requirement: Data is snapshotted and the key kept off Holly

VISTA's data SHALL live in a ZFS dataset of its own on `/scratch`, snapshotted nightly with 14
days kept, with a documented, tested restore. A copy of the encryption key SHALL be kept off
Holly.

#### Scenario: Restore from a snapshot

- **WHEN** an operator follows the restore steps from the last snapshot onto an empty folder
- **THEN** VISTA starts with every researcher's projects and settings as of that snapshot

#### Scenario: Holly's copy of the key is lost

- **WHEN** the secrets file on Holly is lost and restored from the copy off Holly
- **THEN** researchers' saved credentials in the restored data can be read again

### Requirement: The server model can stop without VISTA

Stopping Beam SHALL NOT stop VISTA. Researchers SHALL see the server model as unavailable and
keep working with their own keys and everything else. Starting VISTA SHALL start Beam.

#### Scenario: Beam stopped for GPU work

- **WHEN** an operator stops Beam
- **THEN** VISTA keeps serving, and its running job watches continue

#### Scenario: Holly reboots

- **WHEN** VISTA starts after a reboot
- **THEN** Beam starts too, and the server model is available once Beam is ready

### Requirement: Concurrent conversations each get a sandbox

On Holly, conversations SHALL each get a code sandbox up to the pool's caps (4 per researcher,
40 in all), however many cores the host has. A sandbox that cannot start SHALL fail its turn
within a minute with a message that names the sandbox.

#### Scenario: Five conversations at once

- **WHEN** two researchers run five conversations at once, each using its sandbox
- **THEN** every turn runs its sandbox command and returns

#### Scenario: A sandbox that cannot start

- **WHEN** a conversation's sandbox cannot start
- **THEN** the turn ends within a minute, and the researcher sees that the code sandbox could not start

### Requirement: Upgrades do not lose work

An upgrade SHALL follow a runbook that announces it, waits for running turns, restarts the
service, and relies on startup recovery for queued messages and job watches.

#### Scenario: Upgrade with a watched job

- **GIVEN** a researcher's Odo job being watched
- **WHEN** VISTA is upgraded by the runbook
- **THEN** the watch resumes after the restart and reports the job's result
