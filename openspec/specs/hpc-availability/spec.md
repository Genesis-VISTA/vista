# hpc-availability Specification

## Purpose
Show each researcher, per HPC cluster, whether VISTA can actually use that
cluster for them right now — verified by live, read-only calls to the facility
rather than inferred from which credentials happen to be saved.

## Requirements

### Requirement: Per-cluster S3M credentials
The system SHALL store a separate S3M token for Odo and for Frontier. Each
field SHALL accept a token from any OLCF project, including two different
projects for the two clusters. Job submission and file operations for each cluster SHALL use only
that cluster's token. The legacy single S3M token SHALL NOT be read, shown, or
sent anywhere, and SHALL NOT be migrated into either cluster's field.

#### Scenario: Both clusters connected
- **WHEN** a researcher saves an Odo token minted in one project and a Frontier token minted in another
- **THEN** jobs can be submitted to both clusters, each using its own token and charged to its own token's project

#### Scenario: Legacy token ignored
- **WHEN** a researcher has only the legacy single S3M token saved
- **THEN** Odo and Frontier are Not connected, and job submission to either reports that no token is configured for that cluster

#### Scenario: Clearing one token
- **WHEN** a researcher clears the Frontier token and saves
- **THEN** the Odo token and Odo job submission are unaffected

### Requirement: Supported clusters
The system SHALL report availability for exactly these clusters: Frontier,
Odo, Perlmutter, and Lux. Frontier and Odo SHALL be checked with that cluster's
S3M token and Globus connection. Perlmutter SHALL be checked with the
researcher's NERSC IRI token. Lux SHALL be checked without any credential,
because a researcher signs in to it interactively from a chat and nothing is
stored.

#### Scenario: Cluster list
- **WHEN** a signed-in researcher with no clusters hidden requests HPC status
- **THEN** the response contains one entry each for Frontier, Odo, Perlmutter, and Lux, and no others

### Requirement: Facility check
For Frontier, Odo, and Perlmutter, the system SHALL determine whether the
facility reports the cluster's compute resource as up, using the facility's
resource status list. It SHALL treat the facility as degraded when the resource
is not up, or when an incident naming it is currently open. An incident that
has ended SHALL NOT affect the result.

For Lux, which is in no facility status list, the system SHALL instead open a
connection to the configured Lux host's SSH port and wait for its SSH greeting,
within the check timeout. It SHALL then send its own SSH identification line,
naming itself as a VISTA status probe, and close the connection. It SHALL NOT
begin key exchange or authenticate. Any failure SHALL be reported as unreachable, never as
degraded, because the probe cannot tell an outage from a network path that
does not reach it. When the configured hops include a jump host, only the
first hop SHALL be probed. If no Lux host is configured, Lux SHALL be Couldn't verify, and no failure of
the Lux check SHALL prevent the other clusters' status from being returned.

Every probe is a pre-login connection from VISTA's host, so the system SHALL
share one probe among concurrent requests and SHALL NOT probe the Lux host more
than once every 10 seconds, even for a fresh check. A failed probe SHALL be
reused for no longer than 10 seconds.

The facility check SHALL NOT require any credential.

#### Scenario: Facility up, no open incidents
- **WHEN** the facility lists the cluster's compute resource as `up` and no open incident names it
- **THEN** the facility check passes

#### Scenario: Resolved incident is ignored
- **WHEN** the only incident naming the resource has an end time in the past
- **THEN** the facility check passes

#### Scenario: Facility reports down or maintenance
- **WHEN** the resource is listed as anything other than `up`, or an open incident names it
- **THEN** the facility check fails with the facility's status and, when present, the incident's name and time window

#### Scenario: Facility unreachable
- **WHEN** the facility's status endpoint does not answer within the check timeout
- **THEN** the facility check fails as unreachable, and the cluster is not reported Ready

#### Scenario: Lux host answers
- **WHEN** the Lux host accepts the connection and sends a line beginning `SSH-` within the timeout
- **THEN** Lux's facility check passes, and names the Lux host it reached

#### Scenario: Lux host does not answer
- **WHEN** the Lux host's name does not resolve, the connection is refused or times out, or the first line is not an SSH greeting
- **THEN** Lux's facility check fails as unreachable, and Lux is Couldn't verify, not Degraded

#### Scenario: Lux probe is shared
- **WHEN** two researchers request status within the result reuse window
- **THEN** the Lux host is probed once, unless one of them requests a fresh check more than 10 seconds after the last probe

#### Scenario: Repeated rechecks
- **WHEN** a researcher presses Recheck on Lux several times within 10 seconds
- **THEN** the Lux host is probed once

#### Scenario: Transient failure
- **WHEN** one probe fails and the Lux host answers again
- **THEN** Lux is Ready again on the first status request more than 10 seconds after the failure

#### Scenario: No Lux host configured
- **WHEN** the Lux host list is empty
- **THEN** Lux is Couldn't verify, and Frontier, Odo, and Perlmutter are reported as usual

### Requirement: Credential check
For each cluster with a saved credential, the system SHALL verify it with an
authenticated, read-only call to the cluster's IRI service that the facility
refuses for an invalid token. Merely having a credential saved SHALL NOT count
as passing. For Odo and Frontier the system SHALL also introspect the S3M
token, and SHALL report the token's project and planned expiration. It SHALL
NOT compare the token's project with any configured account. An answer that
is neither success nor 401 SHALL be reported as unverifiable, not as rejected.

For Lux, the credential check SHALL always pass without any call. It SHALL say
that the researcher signs in with a PIN and RSA passcode when a chat first uses
Lux, and SHALL name the researcher's Lux account when one is set. No outcome
of a chat's sign-in SHALL change it.

#### Scenario: Token accepted
- **WHEN** the IRI service answers the authenticated call successfully
- **THEN** the credential check passes and, for Odo/Frontier, reports the token's project and planned expiration

#### Scenario: Token for another project
- **WHEN** an Odo S3M token is valid and belongs to a project VISTA has no configuration for
- **THEN** the credential check passes, reporting that project, and there is no Wrong project outcome

#### Scenario: No credential saved
- **WHEN** the researcher has no token for the cluster
- **THEN** the cluster is Not connected, and no authenticated call is made

#### Scenario: Token rejected
- **WHEN** the IRI service or S3M introspection answers 401
- **THEN** the credential check fails as rejected

#### Scenario: Token not yet active
- **WHEN** introspection reports a delayed start whose time is still in the future
- **THEN** the credential check fails as rejected, with the reason "not active until" that time

#### Scenario: Unexpected answer
- **WHEN** the IRI service answers with a status other than success or 401
- **THEN** the credential check is unverifiable, and reports that HTTP status

#### Scenario: Lux sign-in is described, not checked
- **WHEN** any researcher's Lux status is checked
- **THEN** Lux's credential check passes, says sign-in happens in a chat with a PIN and RSA passcode, names the researcher's Lux account if set, and makes no outbound call

#### Scenario: A failed chat sign-in does not reject Lux
- **WHEN** a researcher's Lux sign-in failed in a chat and the Lux host still answers
- **THEN** Lux is Ready

### Requirement: Globus check for OLCF clusters
For Odo and Frontier the system SHALL verify the Globus connection the
cluster's file operations would use. It SHALL choose the same credential
source, in the same order, that those operations choose. Only credentials the
researcher connected count; there is no deployment-wide credential. It SHALL
verify the connection with a live call to the cluster's collection, so that an
expired High Assurance session is detected rather than reported as connected.
It SHALL NOT estimate when a session will lapse.

The check SHALL fail as Session expired whenever Globus refuses in a way that
reconnecting Globus fixes: a refusal that asks the researcher to authenticate
again, whatever its HTTP status, or a refresh token Globus will no longer
exchange. Its detail SHALL say to connect Globus again for that cluster and,
when Globus names the login it requires, name that login. Any other failure
SHALL be Couldn't verify, with a detail that says what Globus answered or that
it did not answer in time; it SHALL NOT be reported as Session expired. Every
failure SHALL be logged with Globus's HTTP status, error code and the start of
its response, and no detail or log line SHALL carry a token.

#### Scenario: Globus verified
- **WHEN** the researcher has a complete Globus credential for the cluster and a read-only call to its collection succeeds
- **THEN** the Globus check passes

#### Scenario: Globus missing or incomplete
- **WHEN** none of the researcher's sources holds both the Transfer and the collection token for the cluster
- **THEN** the Globus check fails as Not connected

#### Scenario: Deployment credential does not count
- **WHEN** the researcher has connected no Globus account and `VISTA_MCP_ODO_GLOBUS_REFRESH_TOKEN` and `VISTA_MCP_ODO_GLOBUS_HTTPS_REFRESH_TOKEN` are set in the environment
- **THEN** Odo's Globus check fails as Not connected

#### Scenario: Globus session expired
- **WHEN** the collection answers 401
- **THEN** the Globus check fails as Session expired, distinct from Not connected

#### Scenario: High Assurance login lapsed
- **WHEN** the token exchange succeeds and Globus refuses the call to Odo's collection with HTTP 502, code `ExternalError.DirListingFailed.LoginFailed`, asking for a new session in `opensso.ccs.ornl.gov`
- **THEN** the Globus check fails as Session expired, and its detail says to connect Globus again for Odo and that Globus needs a login with opensso.ccs.ornl.gov

#### Scenario: Saved connection no longer accepted
- **WHEN** Globus refuses to exchange the researcher's refresh token for Frontier with HTTP 400 `invalid_grant`
- **THEN** the Globus check fails as Session expired, and its detail says Globus no longer accepts the saved Frontier connection and to connect Globus again

#### Scenario: Globus fails otherwise
- **WHEN** Globus answers the token exchange or the call to the collection with HTTP 503, or does not answer within the check's time limit
- **THEN** the Globus check fails as Couldn't verify, not Session expired, and its detail names the HTTP status or says Globus did not answer in time

### Requirement: Cluster state
The system SHALL resolve each cluster to exactly one state, by taking the first
that applies in this order: Checking, Degraded, Couldn't verify, Not connected,
Token rejected, Globus not connected, Globus session expired, Ready. A cluster
SHALL be Ready only when every check that applies to it passes. For Odo and
Frontier that includes the Globus check, and for every cluster the settings
check. A failed settings check SHALL make the cluster Not connected. Lux SHALL
have no state of its own; it uses the same order.

#### Scenario: Odo without Globus
- **WHEN** Odo's facility, credential and settings checks pass but the Globus check fails
- **THEN** Odo's state is Globus not connected (or Globus session expired), not Ready

#### Scenario: Perlmutter ready
- **WHEN** Perlmutter's facility, credential and settings checks pass
- **THEN** Perlmutter's state is Ready, with no Globus check applied

#### Scenario: Lux ready
- **WHEN** the Lux host answers the probe and the researcher has set a Lux account and remote directory
- **THEN** Lux's state is Ready, with no Globus check applied

#### Scenario: Token but no remote directory
- **WHEN** Frontier's facility, credential and Globus checks pass but no Frontier remote directory is set
- **THEN** Frontier's state is Not connected, not Ready

#### Scenario: Facility down outranks credentials
- **WHEN** a cluster's facility check fails and its credential check also fails
- **THEN** its state is Degraded

#### Scenario: Unverifiable credential
- **WHEN** the facility is up and the credential check is unverifiable
- **THEN** the state is Couldn't verify, neither Ready nor Token rejected

### Requirement: Status endpoint
The backend SHALL expose the current researcher's per-cluster status at an
authenticated endpoint. Each entry SHALL include:
- the state;
- the result of each individual check, with a short human-readable reason;
- the time the checks ran.

The response SHALL NOT include any token value or token-derived secret. The
endpoint SHALL check clusters concurrently and bound each outbound call with a
timeout. It SHALL reuse a recent result for a short time, unless the caller
asks for a fresh check of all clusters or of one named cluster.

#### Scenario: No secrets in the response
- **WHEN** the endpoint returns any result, including errors from a facility
- **THEN** the body contains no token, refresh token, or authorization header value

#### Scenario: Recheck bypasses the cache
- **WHEN** the caller requests a fresh check
- **THEN** all checks run again, even though a cached result exists

#### Scenario: Single-cluster recheck
- **WHEN** the caller requests a fresh check of one cluster
- **THEN** only that cluster's checks run again, and the other entries come from the cache

#### Scenario: Hidden clusters are not checked
- **WHEN** a cluster is hidden in the researcher's settings
- **THEN** no outbound call is made for it

### Requirement: Cluster visibility setting
The researcher SHALL be able to choose which clusters appear in the NavRail.
The choice SHALL persist in the installation's settings, and all clusters SHALL be shown by
default, including a cluster added after the researcher last changed the setting.
Hiding a cluster SHALL NOT delete or change any of its credentials.

#### Scenario: Hide Perlmutter
- **WHEN** a researcher turns off "Show in sidebar" for Perlmutter
- **THEN** the rail no longer shows Perlmutter, including after a reload, and the saved NERSC IRI token is unchanged

#### Scenario: New user
- **WHEN** a researcher has never changed the setting
- **THEN** Frontier, Odo, Perlmutter, and Lux all appear

#### Scenario: Lux appears for an existing choice
- **WHEN** a researcher hid Perlmutter before Lux was supported
- **THEN** Lux appears and Perlmutter stays hidden

#### Scenario: Hide Lux
- **WHEN** a researcher turns off "Show in sidebar" for Lux
- **THEN** the rail no longer shows Lux, and the Lux host is not probed for that researcher

#### Scenario: All hidden
- **WHEN** every cluster is hidden
- **THEN** the rail's Resources section is not shown

### Requirement: Settings modal organisation
Each supported cluster SHALL have its own section in the settings modal's
resource tree, under its institution and facility: Odo, Frontier and Lux under
ORNL › OLCF, and Perlmutter under LBNL › NERSC. Each cluster's section SHALL
contain:
- its institution and facility, its status dot and word as the rail shows
  them, and its "Show in sidebar" switch;
- all of its settings: for Odo and Frontier, the S3M token, the remote
  directory, and its own Globus connection; for Perlmutter, the NERSC account,
  remote directory, and IRI token; for Lux, the Lux account and remote directory.

The S3M token fields SHALL say that a token from any OLCF project with S3M
access works. The Odo and Frontier remote directory fields SHALL say that VISTA
keeps `<dir>.<user>.jobs` and `<dir>.out` beside the directory, and that the
folder containing them must be writable by the project's group. A Globus
connection SHALL belong to its cluster's section only; there SHALL be no
separate Globus section.

Opened from a cluster's details, the modal SHALL show that cluster's section.
Saving a cluster's credentials, or connecting its Globus account, SHALL trigger
a fresh check of that cluster.

#### Scenario: Deep link from a card
- **WHEN** a researcher opens Frontier's details and follows its Settings link
- **THEN** the settings modal opens showing Frontier's section

#### Scenario: Default open
- **WHEN** a researcher opens settings from the rail's settings button
- **THEN** the modal opens on the Agent section, with every cluster listed in the resource tree and none of their sections shown

#### Scenario: Fix and see it
- **WHEN** a researcher pastes a new Odo token
- **THEN** Odo is rechecked immediately, and its status in the modal and its rail card update without waiting for the next poll

#### Scenario: Globus connected from the cluster
- **WHEN** a researcher connects Globus from Frontier's section
- **THEN** Frontier's Globus check passes on its recheck, and Odo's Globus state is unchanged

#### Scenario: Lux section
- **WHEN** a researcher opens the Lux section
- **THEN** it shows the "Show in sidebar" switch, the Lux account and the Lux remote directory, and no credential fields

#### Scenario: Remote directory saved
- **WHEN** a researcher enters a Frontier remote directory
- **THEN** it is stored for that researcher, and a cleared field is stored as not set

### Requirement: NavRail presentation
The expanded rail SHALL show a Resources section with one card per visible
cluster, grouped under a header naming each cluster's facility (OLCF, NERSC),
in the same facility order as the settings tree. A facility with no visible
cluster SHALL have no header. Each card SHALL show a status dot, whose shape
differs between states as well as its color, and a status word. Clicking any
card, in any state, SHALL open a details view containing:
- each check with its reason;
- for Odo and Frontier, the S3M token's project and planned expiration;
- the settings check, with the remote directory once it is set;
- when the checks ran;
- a Recheck control;
- a link to that cluster's settings.

No other credential expiry SHALL be shown. Hovering a card that is not Ready
SHALL show why, from the message of each check that failed, in both the
expanded and the collapsed rail. The collapsed rail SHALL show each
visible cluster's dot with a short label, grouped under a short facility label,
and an accessible name that includes the state. The rail SHALL run checks on
load, on Recheck, and every 5 minutes while the page is visible. While a check
runs it SHALL keep showing the last known state.

If the status request itself fails, the rail SHALL keep showing the last known
states, noting how long ago they were checked. Once that result is more than
15 minutes old, it SHALL show every visible cluster as Couldn't verify.

#### Scenario: Ready card
- **WHEN** a cluster's state is Ready
- **THEN** its card shows a filled green dot and the word "Ready"

#### Scenario: Grouped by facility
- **WHEN** Odo, Frontier, Lux and Perlmutter are all visible
- **THEN** the rail's Resources section shows Odo, Frontier and Lux under OLCF, then Perlmutter under NERSC

#### Scenario: Facility with nothing visible
- **WHEN** Perlmutter is hidden
- **THEN** the Resources section has no NERSC header

#### Scenario: Details explain a failure
- **WHEN** a researcher opens a card whose state is not Ready
- **THEN** the details show which check failed and why, and link to where it can be fixed

#### Scenario: Not connected still shows the facility
- **WHEN** a researcher opens a Not connected card
- **THEN** the same details view opens, showing the facility's status and the Settings link

#### Scenario: Hover names a missing setting
- **WHEN** a researcher hovers the Odo card and no Odo remote directory is set
- **THEN** the card says "No Odo remote directory is set." without being opened

#### Scenario: Lux details
- **WHEN** a researcher opens the Lux card
- **THEN** the details show the Lux host's reachability and the sign-in note with the Lux account, with no Globus row and no expiry

#### Scenario: Collapsed rail is labelled
- **WHEN** the rail is collapsed
- **THEN** each cluster's control has an accessible name such as "Frontier: Ready"

#### Scenario: Recheck
- **WHEN** the researcher presses Recheck
- **THEN** a fresh check runs and the card updates without a page reload

#### Scenario: Backend briefly unavailable
- **WHEN** a poll fails and the last successful result is 6 minutes old
- **THEN** the cards keep their last states with a "checked 6 min ago" note

#### Scenario: Backend unavailable for long
- **WHEN** polls have failed and the last successful result is more than 15 minutes old
- **THEN** every visible card shows Couldn't verify

#### Scenario: Hermetic coverage
- **WHEN** PR CI runs
- **THEN** the endpoint, the settings modal, and the rail are tested against faked facility, S3M, Globus, and Lux host responses with no network access, and any live check is marked `live` and excluded from PR CI

### Requirement: Settings check
The system SHALL check, for every visible cluster, that the researcher has set
what a submission to it needs: a remote directory on every cluster, plus the
NERSC account on Perlmutter and the Lux account on Lux. The check SHALL fail as
not connected, naming each missing setting, when one is unset. It SHALL fail as
invalid when a value would be refused at submission: a remote directory that is
not absolute, is `/`, or holds characters other than letters, digits and
`. _ + , : = @ - /` (such as a `<project>` placeholder left in), or a Lux
account that is not a plain project name. The check SHALL read only the user's
settings, make no outbound call, and reflect a saved change on the next status
request even while the facility checks are cached.

#### Scenario: Remote directory missing
- **WHEN** a researcher has an Odo S3M token and Globus but no Odo remote directory
- **THEN** the settings check fails as not connected with "No Odo remote directory is set."

#### Scenario: Placeholder left in
- **WHEN** the Frontier remote directory is `/lustre/orion/<project>/proj-shared/vista`
- **THEN** the settings check fails as invalid, saying to replace `<project>` with the project's name

#### Scenario: Saved setting shows at once
- **WHEN** a researcher saves the missing remote directory and the status is requested within the facility cache's lifetime
- **THEN** the cluster's settings check passes without the facility, S3M or Globus checks running again

### Requirement: Hosted supports only allowed clusters

A hosted deployment SHALL support only the clusters in the server's allowed-clusters setting,
which SHALL default to Odo alone. Status, settings fields, credential saves, Globus logins,
job submission and file transfer SHALL refuse any other cluster, in the backend and in the MCP
server, whatever the agent or a client asks. A researcher's hidden-clusters preference SHALL
stay a display choice and SHALL NOT be how this is enforced. A desktop install keeps every
supported cluster.

#### Scenario: Hosted cluster list

- **GIVEN** a hosted deployment with the default allowed clusters
- **WHEN** a researcher requests HPC status
- **THEN** the response contains Odo only

#### Scenario: A Frontier job asked for on hosted

- **GIVEN** a hosted deployment
- **WHEN** the agent calls the job submission tool for Frontier
- **THEN** the tool refuses with the reason that only Odo is available here, and nothing is submitted

### Requirement: Hosted checks a token's enclave on save

On a hosted deployment, saving an S3M token SHALL introspect it with S3M first and SHALL refuse
it unless its security enclave is the open enclave, with the reason. Saving the shared Globus
pair (the one used for every OLCF cluster) SHALL be refused; only a cluster's own pair is
accepted.

#### Scenario: A moderate-enclave token

- **GIVEN** a hosted deployment
- **WHEN** a researcher saves an S3M token whose introspection reports a moderate security enclave
- **THEN** the token is not stored, and the reason says only open-enclave tokens are accepted here

#### Scenario: S3M unreachable

- **WHEN** introspection cannot reach S3M
- **THEN** the token is not stored, and the reason says it could not be checked
