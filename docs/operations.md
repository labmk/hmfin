# Running HMFin

## Install

From HMC's App Store page (`hm-deploy.json`). The app refuses to start without the four
`HMFIN_HMC_*` values HMC sets; it keeps no account, passphrase or settings table of its own.

## Configuration

| Variable | |
|---|---|
| `HMFIN_DATA` | data directory (`/data`): `hmfin.db` and the originals under `files/` |
| `HMFIN_BASE_PATH` | empty, or `/<name>` when HMC mounts it; the name is what this install calls itself in its contract, uris and access check |
| `HMFIN_DISPLAY_NAME` | the name a person sees for this install, `HMFin` when unset |
| `HMFIN_HMC_URL`, `HMFIN_HMC_APP_KEY` | HMC's address and this app's key; the settings are pulled with them |
| `HMFIN_HMC_JWKS`, `HMFIN_HMC_AUD` | HMC's public key and this app's audience |
| `HMFIN_WORKER` | `0` turns the reading queue and price fetches off |
| `HMFIN_BACKUP_KEEP` | routine snapshots kept |
| `HMFIN_BACKUP_DIR` | snapshot folder, default `$HMFIN_DATA/backups` |

Settings (model purposes, reminder window) are edited in HMC under Apps, hmfin, pulled by a long
poll and held in memory only; until the first copy every value is its default.

## A large import, read by an agent

Give the files to an agent connected to HMC's MCP server (HMC's operations page). It hands each one in
and reads it; no setting changes and no AI call is made. For files uploaded to the app instead:

1. HMC, Apps, HMFin, App settings: set **Who reads new documents** to the agent. Do this before uploading.
2. Upload the documents. They wait; the work strip says so.
3. Connect an agent to HMC's MCP server with a token of the scope `readings` (HMC's operations page), and ask it
   to read what waits in this app.
4. Set the setting back when the list is empty: whatever still waits then goes to the AI models.

HMC's AI usage shows no call of this app while the agent reads. Another app that holds the same file,
such as HMArchivist, reads it on its own account.

## Backup and restore

HMC asks for a snapshot before an update and nightly (`POST api/admin/hmc/backup`), then backs up
`/data`. The snapshot is `hmfin.db` through SQLite's online backup API into `/data/backups`; the
originals under `files/` are backed up from `/data`. A snapshot taken before a pending schema
migration is kept outside the routine count. By hand:

    HMFIN_DATA=/data python -m hmfin.snapshots snapshot

Restore: put `/data` back and start, or copy a snapshot over `hmfin.db` with the app stopped. Phones
that read later changes are told to read everything again; nothing has to be done for that.

## Monitoring

- `/healthz` answers with the version.
- The badge counts proposals waiting, reminders due, a group far over plan and a depot statement
  the trades do not explain.
- The Portfolio page shows the last price fetch's report (`GET api/portfolio/prices/fetch`).

## Upgrade

HMC updates the image by tag after a snapshot. Schema migrations run on start.
