# Local availability database readiness

After the [Always On setup](always-on.md), check **each Minion separately**.
Use an isolated WSFC lab with quorum, DNS and listener permissions, working
endpoints and CONNECT rights for the partner service accounts. SQL01 owns
the group, replica definition, database addition and listener. SQL02 owns
its join and local database join. For manual seeding, restore the approved
full backup and log chain WITH NORECOVERY on SQL02 before joining the database.
This check neither seeds databases nor grants permissions.

```bash
# SQL02: wait only for an already joined, synchronizing database
salt-call --local win_mssql_readiness.ag_database group=SalesAG database=Sales expected_role=SECONDARY instance_name=MSSQLSERVER timeout=120 poll_interval=5
# SQL01: take a fresh local observation
salt-call --local win_mssql_readiness.ag_database group=SalesAG database=Sales expected_role=PRIMARY instance_name=MSSQLSERVER
```

The local connection uses the existing instance profile and master database.
Require active Always On, VIEW ANY DEFINITION, VIEW SERVER STATE and, on
SQL Server 2022+, VIEW SERVER PERFORMANCE STATE. Pass exact catalog names
and an explicit PRIMARY or SECONDARY role. No remote target, DDL, failover,
service restart or automatic retry of a change is involved.

`result` and `ready` are true **only** for `status: ready`: the expected
local WSFC replica is connected, and the matching local database is online,
not suspended, HEALTHY and SYNCHRONIZED. SYNCHRONIZING is not sufficient,
even for asynchronous commit. A primary result alone does not establish
secondary readiness, listener reachability or safe failover. Check the
listener independently and recheck roles before any subsequent operation.

`timeout=0` (default) checks once. A positive integer timeout (1–600 seconds)
includes login and reads; `poll_interval` is an integer from 1 to 60 seconds
(default 5). Only healthy or partially healthy SYNCHRONIZING progress permits
another observation. The monotonic deadline limits sleeps and rejects late
success. Login and each statement have individual ODBC limits of at most
10 seconds, rounded up to whole seconds for remaining time. Driver cancellation
and cleanup can delay return past the deadline.

Record the node alias, intended role, `status`, `attempts` (local snapshot
attempts), `result` and `ready`, not raw SQL, configuration or driver output.
On any false result, stop downstream work. `attempts: 0` means that no
local database snapshot was attempted, not that synchronization timed out.
Preflight failures do not poll or attach evidence.

- `hadr_disabled`: the instance reported `IsHadrEnabled = 0`. Review Always
  On configuration and any pending restart; this check does neither.
- `hadr_unknown`: the instance did not report a valid 0 or 1. Do not infer
  that Always On is disabled.
- `permission_denied`: verify the visibility grants above under the actual
  connection identity. A recognized SQL permission denial during a snapshot
  also has this status, with a nonzero attempt count.
- `read_failed`: the connection or read failed unexpectedly or the result
  was ambiguous. Inspect protected diagnostics; do not infer missing membership.

- `synchronizing` (single check) or `timeout`: inspect both nodes for progress.
  Start a new bounded check only after confirming ownership.
- `wrong_role`, `identity_mismatch`, `not_visible` or `disconnected`: verify
  quorum, roles, endpoints and database membership on both nodes. During one
  wait the group, local replica, group database and local database IDs must
  remain stable. An interrupted rejoin needs a new review, not a blind replay.
- `invalid_input`, `unsupported` or `unavailable`: check the arguments,
  engine version and edition, WSFC group type and database suspension.
  Missing rows do not prove absence. Never drop or restore based on this check.

For lab acceptance, record a no-write preview and an empty second apply per
node, verify listener resolution and routing separately, and test interrupted
join and role changes under supervision. For authorized teardown verify ownership
again and remove the listener, database membership, partner and group in
dependency order. Do not remove shared endpoints or database files. Offline
fixtures are not evidence of two-node convergence.

## Compare independent observations offline

Choose the expected primary and **all** expected secondaries from a trusted
inventory, not from the replies received. Use SQL Server replica names (for
example `SQL02` or `SQL02\DEV`), not Salt IDs, listener names or connection
strings. Synchronize clocks on the collectors and verifier. Once the local
waits above finish, collect again in a short window on **each** node:

```bash
# On SQL01 only
salt-call --local --out=json win_mssql_readiness.ag_database group=SalesAG database=Sales expected_role=PRIMARY include_evidence=True
# On SQL02 only
salt-call --local --out=json win_mssql_readiness.ag_database group=SalesAG database=Sales expected_role=SECONDARY include_evidence=True
```

Only a successful opt-in read adds `observation`. It contains the server and
catalog names, membership IDs, local state, the node's view of the primary
and `observed_at_ms` (Unix milliseconds at the start of the final local
snapshot, not the end of transport). Query and transfer time count against
freshness. Missing or malformed evidence can return `incomplete`; a local role
that contradicts the reported primary returns `primary_mismatch`. Neither
failure exports an observation. Protect these identifiers. Preserve the
original returns and verify their provenance through your trusted collection
channel; the checker cannot authenticate, sign or prevent replay of a report.

For example, save the two JSON outputs privately as `sql01.json` and
`sql02.json`. In a Bash shell with `jq` on the Windows verifier, strip only
the Salt `local` envelopes. Pass the full results, not just `observation` or
`ready`. Neither the list order nor the local integer database IDs must match.

```bash
REPORTS=$(jq -cs 'map(.local)' sql01.json sql02.json)
salt-call --local win_mssql_readiness.ag_peers group=SalesAG database=Sales primary=SQL01 secondaries='["SQL02"]' observations="$REPORTS" max_age=60
```

`ag_peers` opens no connection and does not poll. It returns `result`, `ready`
and `status`. Both flags are true only for `ready`. Each expected server
(case-insensitive) and replica GUID must occur once. Group and database names
are exact, group and group-database GUIDs must agree, and all nodes must
identify the intended primary. The checker repeats the local role, WSFC,
connection, availability, health and synchronization checks on the evidence.
The default maximum age is 60 seconds (integer 1–600, inclusive boundary).

- `invalid_input`: correct the roster, names or age bound.
- `incomplete`, `duplicate`, `future` or `stale`: stop, check provenance,
  completeness and clocks, then recollect **all** nodes. Do not edit timestamps.
- `primary_mismatch`, `wrong_role`, `identity_mismatch` or a local health
  failure: resolve the discrepancy on the nodes before collecting again.

**Readiness is not failover permission.** These observations are not atomic;
roles can change immediately. The check cannot discover omitted replicas,
prove quorum, synchronous commit mode, zero data loss or listener routing,
or authorize or initiate a switch. Follow the separate approved runbook and
revalidate live conditions before any operation.
