# Support matrix and release gates

Use this table to decide what still needs a lab test. It describes the
source alongside this guide, not a released wheel. **Tested** means the linked
report exercised that particular path on its own candidate. **Unverified**
means no matching live result here, even if the API exists. **Unsupported**
means outside the design or rejected by a feature gate. A refusal is not a
successful feature test. Do not combine passes from different builds into a
release qualification.

## Windows Minion and local Database Engine

| SQL Server | Edition and instance | Microsoft ODBC | Result and boundary |
| --- | --- | --- | --- |
| 2017 (14.x) | All, default or named | 17 / 18 | Unverified; native S3 unsupported. |
| 2019 (15.0.2000.5) | Standard, default `MSSQLSERVER` | 17 (17.10.5.1) | Tested on Windows Server 2019, Salt 3008.2: [inventory and disposable database](https://github.com/glebrodionov94/saltext-mssql/issues/7#issuecomment-8107698178), [driver and local facts](https://github.com/glebrodionov94/saltext-mssql/issues/15#issuecomment-8108631721). Native S3 unsupported. |
| 2019 | Same Standard default instance | 18 | Unverified; native S3 unsupported. |
| 2019 | Other builds, editions, named or side-by-side instances | 17 / 18 | Unverified; native S3 unsupported. |
| 2022 (16.x) | Standard, Enterprise, Developer, Evaluation, Web | 17 / 18 | Unverified, including positive native S3 backup and restore. |
| 2025 (17.x) | Non-Express editions | 17 / 18 | Unverified; confirm exact edition and live capabilities. |
| 2022 / 2025 | Express, including Express with Advanced Services | 17 / 18 | General operations unverified; native S3 unsupported. No substitute scheduler for missing Agent. |
| Any | Remote engine or non-Windows Minion | Any | Unsupported. The Master dispatches Salt jobs, not SQL connections. |

Unlisted combinations are unverified. Automatic selection prefers Driver 18
then 17; that order is not test evidence. The lab rejected an untrusted
certificate by default and used an explicit lab trust exception for positive
connections. This is **not** a trusted-chain pass. The [identity checks](https://github.com/glebrodionov94/saltext-mssql/issues/22#issuecomment-8108777972)
covered interactive Windows access and a limited SQL login, not a live domain,
gMSA or service file ACL. Review [permission checks](security.md) per operation.

## What the tests established

These are historical results from the linked changes. Unless a row says
otherwise, live SQL evidence below is limited to SQL Server 2019. See the
[runbook](operations.md) for what to verify on your own target.

| Area | Observed | Still unverified or simulated |
| --- | --- | --- |
| Database | [Preview, apply, verified properties, repeat and cleanup](https://github.com/glebrodionov94/saltext-mssql/issues/17#issuecomment-8108117950); invalid compatibility 160 refused | Partial-write and readback failures simulated; storage is a separate state |
| [Storage](storage.md) | [SQL Server 2019 file and filegroup lab](https://github.com/glebrodionov94/saltext-mssql/issues/16) | Not a shrink, relocation or AG workflow; check edition limits and disk access separately |
| [Principals](principals.md) | [SQL Server 2019 drift and membership lab](https://github.com/glebrodionov94/saltext-mssql/issues/26) | Direct membership does not establish effective access; no password rotation on repeat |
| [Connection profiles](security.md) | [Synthetic SDB and error handling](https://github.com/glebrodionov94/saltext-mssql/issues/8) | Not live secret-provider, event bus or third-party log qualification |
| [SQL calls](query.md) | [Restricted SELECT and confirmed execution](https://github.com/glebrodionov94/saltext-mssql/issues/10) | Check database user, object grants and timeouts on each deployment; no end-to-end job deadline |
| Configuration | [ODBC reads](https://github.com/glebrodionov94/saltext-mssql/issues/33#issuecomment-8107860509), [dynamic change and advanced flag recovery](https://github.com/glebrodionov94/saltext-mssql/issues/4#issuecomment-8107870421), [normalized active value](https://github.com/glebrodionov94/saltext-mssql/issues/35#issuecomment-8107933632) | Double failure simulated; no restart qualification |
| Disk recovery | [Checksummed full COPY_ONLY, VERIFYONLY, non-overwriting restore and CHECKDB](https://github.com/glebrodionov94/saltext-mssql/issues/38#issuecomment-8108305474) | [Replacement guards](https://github.com/glebrodionov94/saltext-mssql/issues/3#issuecomment-8107659127) tested with captured SQL only; not a chain test |
| [Restore chains](restore.md) | [Disk preview and recovery](https://github.com/glebrodionov94/saltext-mssql/issues/14) | Separate SQL Server 2022+ `stop_at` and native S3 acceptance required; no overwrite or resume |
| Native S3 | [Unsupported capability and refused credential preview](https://github.com/glebrodionov94/saltext-mssql/issues/9#issuecomment-8108268918) | Credential creation and rotation simulated; no live keys or object I/O |
| Agent | [Disabled backup job and calendar](https://github.com/glebrodionov94/saltext-mssql/issues/13#issuecomment-8109433156), [empty history query](https://github.com/glebrodionov94/saltext-mssql/issues/18#issuecomment-8109433971) | No scheduled execution or notification delivery; shared conflicts simulated |
| Audit | [Disabled FILE audit and group specifications](https://github.com/glebrodionov94/saltext-mssql/issues/12#issuecomment-8109432327) | No enabled collection or event delivery |
| Monitoring | [Freshness transitions](https://github.com/glebrodionov94/saltext-mssql/issues/11#issuecomment-8108544450), [six workload probes](https://github.com/glebrodionov94/saltext-mssql/issues/24#issuecomment-8109435569), [disabled audit and local endpoint/security checks](https://github.com/glebrodionov94/saltext-mssql/issues/25#issuecomment-8109436558) | AG and replication unconfigured; [missing replication components](https://github.com/glebrodionov94/saltext-mssql/issues/20#issuecomment-8109434758) do not validate a Distributor |
| Fleet | [Installed runner and returner with controlled transport and JSONL writes](https://github.com/glebrodionov94/saltext-mssql/issues/27#issuecomment-8109437531); [offline example compilation](https://github.com/glebrodionov94/saltext-mssql/issues/28#issuecomment-8109438566) | No live fleet, Reactor dispatch or cross-node convergence |

## Remaining gates for 1.0

Keep [the release tracker](https://github.com/glebrodionov94/saltext-mssql/issues/1) open. The [porting matrix](feature-matrix.md)
is not proof of parity. In particular:

- Finish [upstream traceability](https://github.com/glebrodionov94/saltext-mssql/issues/5), [installed loader tests on Salt 3006,
  3007 and 3008](https://github.com/glebrodionov94/saltext-mssql/issues/6) and [the Windows SQL integration matrix](https://github.com/glebrodionov94/saltext-mssql/issues/7), including
  unavailable services, missing drivers, permission loss and timeouts.
- Recheck credentials, restricted queries, files and principals on the
  candidate under the intended identities. Prove [point-in-time recovery](restore.md)
  with transaction markers and verify native S3 reads on a supported engine.
- Exercise [multi-node WSFC](https://github.com/glebrodionov94/saltext-mssql/issues/19), [configured replication](https://github.com/glebrodionov94/saltext-mssql/issues/20),
  [SSRS and PBIRS](https://github.com/glebrodionov94/saltext-mssql/issues/21), [service identity and TLS changes](https://github.com/glebrodionov94/saltext-mssql/issues/23) and
  [topology monitoring](https://github.com/glebrodionov94/saltext-mssql/issues/25) on dedicated hosts.
- Complete [packaging, Copier and strict documentation checks](https://github.com/glebrodionov94/saltext-mssql/issues/29) and
  [operator documentation and private reporting](https://github.com/glebrodionov94/saltext-mssql/issues/30). Recheck the
  [public loader reference](migration.md) against the installed artifacts.

## Reproducing evidence

In a development environment with the test dependencies installed, run
`python -m pytest -q tests/unit` for offline contracts, including
`tests/unit/test_examples.py`. The opt-in inventory comparison in
`tests/integration/modules/test_win_mssql_inventory.py` requires an approved
stable Windows instance (`SALTEXT_MSSQL_INVENTORY_TEST_INSTANCE`), integrated
access and trusted TLS. It uses empty Pillar. Do not enable write fixtures on
shared systems or expose secrets to untrusted revisions.

Use [installed loader and package checks](loader-checks.md) for a wheel, not
as evidence of SQL access. Review [native scenario requirements](native-qualification.md)
and [dedicated host checks](lab-gates.md) before any live qualification.
A successful preflight is not a successful change.

Record the commit, wheel digest, Windows, Salt, Python, driver, SQL build,
edition, instance type, authentication mode and TLS policy. Separate passed,
failed, skipped and unavailable checks. Require actual executed tests in
each requested lane. For changes, record independent before/after reads,
repeat results and owned-resource cleanup. Publish only sanitized evidence.
