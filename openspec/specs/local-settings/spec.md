# local-settings Specification

## Purpose
One VISTA installation serves one researcher. Their settings and credentials live in a single
local settings row that every part of VISTA reads, with no login and no identity per request.

## Requirements

### Requirement: One settings row per installation

The backend SHALL keep the installation's server settings in exactly one local settings row,
created at startup when missing, and each user's settings in a row of their own (see
`user-accounts`). On a desktop install there SHALL be exactly one user, the implicit user
`local`, whose settings are the researcher's, so no request needs an identity. Credentials
SHALL stay encrypted at rest and SHALL NOT be returned by any route.

#### Scenario: First start

- **WHEN** the backend starts with an empty database
- **THEN** one settings row and the user `local` exist, and `GET /settings` returns the merged settings without credential values

#### Scenario: A second start keeps it

- **GIVEN** settings saved on an earlier run
- **WHEN** the backend restarts
- **THEN** the same settings, with the same values, are returned and no second settings row or `local` user exists

#### Scenario: No identity needed

- **GIVEN** a desktop install
- **WHEN** a client calls any route without an identity header
- **THEN** the route answers as it would for the user `local`

#### Scenario: Settings from before this change

- **GIVEN** a desktop settings row from before user settings existed
- **WHEN** the new version starts
- **THEN** the researcher's fields are copied into `local`'s user settings, and every field shows the value it had

### Requirement: The installation has an identity of its own

The settings row SHALL carry an `install_id`, a UUID generated once when the row is created
and never changed by any update, and an editable `display_name`.

#### Scenario: The install id is stable

- **GIVEN** an installation that has started once
- **WHEN** it restarts, or the researcher saves other settings
- **THEN** `install_id` is unchanged

#### Scenario: The install id cannot be set

- **WHEN** a client sends an `install_id` in an update
- **THEN** the stored `install_id` is unchanged

### Requirement: Settings are served under `/settings`

The backend SHALL serve the settings as `GET` and `PUT /settings`, the inference view as
`GET /settings/inference`, cluster status as `GET /settings/hpc-status`, and Globus
connection as `POST /settings/globus/{cluster}/login` and `/code`. The `/users` routes SHALL
NOT exist.

#### Scenario: The old route is gone

- **WHEN** a client calls `GET /users/me`
- **THEN** it receives `404`
