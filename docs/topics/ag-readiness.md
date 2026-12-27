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
On any false result, stop downstream work:

- `synchronizing` (single check) or `timeout`: inspect both nodes for progress.
  Start a new bounded check only after confirming ownership.
- `wrong_role`, `identity_mismatch`, `not_visible` or `disconnected`: verify
  quorum, roles, endpoints and database membership on both nodes. During one
  wait the group, local replica, group database and local database IDs must
  remain stable. An interrupted rejoin needs a new review, not a blind replay.
- `invalid_input`, `unsupported`, `unavailable` or `read_failed`: check the
  arguments, WSFC group type, suspension, HADR status and visibility grants.
  Missing rows do not prove absence. Never drop or restore based on this check.

For lab acceptance, record a no-write preview and an empty second apply per
node, verify listener resolution and routing separately, and test interrupted
join and role changes under supervision. For authorized teardown verify ownership
again and remove the listener, database membership, partner and group in
dependency order. Do not remove shared endpoints or database files. Offline
fixtures are not evidence of two-node convergence.
