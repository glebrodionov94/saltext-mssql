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
| 2019 (15.0.2000.5) | Standard, default `MSSQLSERVER` | 17 | Tested on Windows Server 2019, Salt 3008.2: [inventory and disposable database](https://github.com/glebrodionov94/saltext-mssql/issues/7#issuecomment-8107698178), [driver and local facts](https://github.com/glebrodionov94/saltext-mssql/issues/15#issuecomment-8108631721). Native S3 unsupported. |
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

## How much of the matrix passed?

The [Windows lab report for #7](https://github.com/glebrodionov94/saltext-mssql/issues/7#issuecomment-8111792360)
covers `04b979e` (Salt 3008.2, Python 3.14.6), not a release baseline.
The archived reports for wheel SHA-256
`694606d5d945e75309567093c4147e2794db446dbff3f3bfae1b57003244590d`
cover **one** profile: SQL Server 2019 Standard `15.0.2000.5`, default instance,
no side-by-side installation, Driver 17 (DLL file version `2017.1710.5.1`),
lab certificate trust enabled.

| Passed on that wheel | What the result does not cover |
| --- | --- |
| `windows`, `sql`, `limited-sql` | A restricted Windows service identity, gMSA, domain access or trusted certificate chain |
| `statement-timeout` (`HYT00`, same-session recovery verified) | Login timeout, a stopped service, a missing driver or rollback of a timed-out write |
| `database` (cleanup verified) | Upgrade of an existing production database, other editions or database recovery |

The same report records a Salt state preview, apply, unchanged preview and
repeat, and removal on a disposable database. Missing Driver 18 was a
negative check, not a successful connection. The [package report](https://github.com/glebrodionov94/saltext-mssql/issues/29#issuecomment-8111791697)
separates installed loader, archive and documentation checks from hosted jobs.

Rechecking these reports against a matching five-scenario plan gives
`complete: true`. Adding `--require-all-years` gives `complete: false`:
`missing_windows_years` contains 2017, 2022 and 2025. Even a Windows pass for
every year would not test each driver, edition, instance type or failure mode.
Define the required [environment profiles](native-qualification.md) before
testing and compare the digest with the wheel you intend to deploy.

## What the tests established

These are historical results from the linked changes. Unless a row says
otherwise, live SQL evidence below is limited to SQL Server 2019. See the
[runbook](operations.md) for what to verify on your own target.

| Area | Observed | Still unverified or simulated |
| --- | --- | --- |
| Database | [Preview, apply, verified properties, repeat and cleanup](https://github.com/glebrodionov94/saltext-mssql/issues/17#issuecomment-8108117950); invalid compatibility 160 refused | Partial-write and readback failures simulated; storage is a separate state |
| [Storage](storage.md) | [SQL Server 2019 file and filegroup lab](https://github.com/glebrodionov94/saltext-mssql/issues/16) | Not a shrink, relocation or AG workflow; check edition limits and disk access separately |
| [Principals](principals.md) | [SQL Server 2019 drift and membership lab](https://github.com/glebrodionov94/saltext-mssql/issues/26) | Direct membership does not establish effective access; no password rotation on repeat |
| [Connection profiles](security.md) | [Local Pillar and env SDB, isolated login and captured logs](https://github.com/glebrodionov94/saltext-mssql/issues/8#issuecomment-8110559820) | Not Vault, master event bus or third-party log qualification |
| [SQL calls](query.md) | [Restricted SELECT and confirmed execution](https://github.com/glebrodionov94/saltext-mssql/issues/10) | Check database user, object grants and timeouts on each deployment; no end-to-end job deadline |
| Configuration | [ODBC reads](https://github.com/glebrodionov94/saltext-mssql/issues/33#issuecomment-8107860509), [dynamic change and advanced flag recovery](https://github.com/glebrodionov94/saltext-mssql/issues/4#issuecomment-8107870421), [normalized active value](https://github.com/glebrodionov94/saltext-mssql/issues/35#issuecomment-8107933632) | Double failure simulated; no restart qualification |
| Disk recovery | [Checksummed full COPY_ONLY, VERIFYONLY, non-overwriting restore and CHECKDB](https://github.com/glebrodionov94/saltext-mssql/issues/38#issuecomment-8108305474) | [Replacement guards](https://github.com/glebrodionov94/saltext-mssql/issues/3#issuecomment-8107659127) tested with captured SQL only; not a chain test |
| [Restore chains](restore.md) | [Full, differential and two logs: four markers and CHECKDB; incompatible base refused; interruption between steps](https://github.com/glebrodionov94/saltext-mssql/issues/14#issuecomment-8111791086) | Not an interruption within a statement. SQL Server 2022+ `stop_at` and native S3 pending; no overwrite or resume |
| Native S3 | [Unsupported capability and refused credential preview](https://github.com/glebrodionov94/saltext-mssql/issues/9#issuecomment-8108268918) | Credential creation and rotation simulated; no live keys or object I/O |
| Agent | [Disabled backup job and calendar](https://github.com/glebrodionov94/saltext-mssql/issues/13#issuecomment-8109433156), [empty history query](https://github.com/glebrodionov94/saltext-mssql/issues/18#issuecomment-8109433971) | No scheduled execution or notification delivery; shared conflicts simulated |
| Audit | [Disabled FILE audit and group specifications](https://github.com/glebrodionov94/saltext-mssql/issues/12#issuecomment-8109432327) | No enabled collection or event delivery |
| Monitoring | [Freshness transitions](https://github.com/glebrodionov94/saltext-mssql/issues/11#issuecomment-8108544450), [six workload probes](https://github.com/glebrodionov94/saltext-mssql/issues/24#issuecomment-8109435569), [disabled audit and local endpoint/security checks](https://github.com/glebrodionov94/saltext-mssql/issues/25#issuecomment-8109436558) | AG and replication unconfigured; [missing replication components](https://github.com/glebrodionov94/saltext-mssql/issues/20#issuecomment-8109434758) do not validate a Distributor |
| Fleet | [Installed runner and returner with controlled transport and JSONL writes](https://github.com/glebrodionov94/saltext-mssql/issues/27#issuecomment-8109437531); [offline example compilation](https://github.com/glebrodionov94/saltext-mssql/issues/28#issuecomment-8109438566) | No live fleet, Reactor dispatch or cross-node convergence |
| [Snapshots](snapshots.md) | [Snapshot creation and isolation changes](https://github.com/glebrodionov94/saltext-mssql/issues/52#issuecomment-8110262692) | No revert, refresh or overwrite |
| [Database state](database-state.md) | [Offline and online lifecycle; busy database refused](https://github.com/glebrodionov94/saltext-mssql/issues/53#issuecomment-8110263398) | No forced rollback or session termination |
| [Local facts](facts.md) | [Clock, service and feature probes](https://github.com/glebrodionov94/saltext-mssql/issues/54#issuecomment-8110264171) | Other versions and side-by-side installations |
| [Backup media](media.md) | [Checksums, description, retention and overwrite refusal](https://github.com/glebrodionov94/saltext-mssql/issues/56#issuecomment-8110265016) | Local disk only |
| [Sizing](sizing.md) | [Read-only calculation with unchanged settings](https://github.com/glebrodionov94/saltext-mssql/issues/59#issuecomment-8110265862) | Not a performance benchmark or a configuration change |
| [Audit options](audit-options.md) | [Disabled FILE target, numeric filter and rotation](https://github.com/glebrodionov94/saltext-mssql/issues/50#issuecomment-8110486324) | No Event Log writes or enabled-target updates |
| [Database options](database-options.md) | [Defaults, scoped MAXDOP, statistics and change tracking](https://github.com/glebrodionov94/saltext-mssql/issues/51#issuecomment-8110487228) | Missing full-text and FILESTREAM refused; positive cases pending |
| [Identities](identity.md) | [Signing principal checks and SID-pinned language changes](https://github.com/glebrodionov94/saltext-mssql/issues/55#issuecomment-8110488025) | Not a grant or identity replacement |
| [Scripts](scripts.md) | [Unique markers from text and pinned files](https://github.com/glebrodionov94/saltext-mssql/issues/58#issuecomment-8110488811) | No general batch interpreter |
| [Network](network.md) | [Local inventory and repeated read-only keepalive plan](https://github.com/glebrodionov94/saltext-mssql/issues/57#issuecomment-8110679254) | [Absent SSIS, SSRS and PBIRS refused](https://github.com/glebrodionov94/saltext-mssql/issues/57#issuecomment-8111788451); no proof of effective firewall policy, per-IP writes or client access |
| [AG routing](routing.md) | [Disabled HADR and absent primary](https://github.com/glebrodionov94/saltext-mssql/issues/66#issuecomment-8110680193) | No live AG routes, [two-node database readiness](ag-readiness.md) or topology changes |
| [FCI](fci.md) | [Standalone refusal](https://github.com/glebrodionov94/saltext-mssql/issues/67#issuecomment-8110489605) | No positive clustered owner evidence or service control |
| Reporting preflight | [Package](https://github.com/glebrodionov94/saltext-mssql/issues/60#issuecomment-8110680945), [web](https://github.com/glebrodionov94/saltext-mssql/issues/61#issuecomment-8110681718), [catalog](https://github.com/glebrodionov94/saltext-mssql/issues/62#issuecomment-8110682324), [keys](https://github.com/glebrodionov94/saltext-mssql/issues/63#issuecomment-8110683224), [identity](https://github.com/glebrodionov94/saltext-mssql/issues/64#issuecomment-8110683987), [operations](https://github.com/glebrodionov94/saltext-mssql/issues/65#issuecomment-8110684671) | SSRS and PBIRS absent; these probes observed absence or provider refusals, not a working installation |

### Reporting: review versus change

- [Edition lookup](https://github.com/glebrodionov94/saltext-mssql/issues/60#issuecomment-8111789177)
  resolved known codes without an installation. It validates neither licensing
  nor setup. [Media preflight](rs-package.md) does not perform upgrades.
- [Binding removal review](https://github.com/glebrodionov94/saltext-mssql/issues/61#issuecomment-8111789772)
  refused absent products. [Replacement plans](rs-web.md) do not change HTTP.sys.
- [Execution counts](https://github.com/glebrodionov94/saltext-mssql/issues/65#issuecomment-8111790419)
  used real SQL Server with a **synthetic** `ExecutionLog3` view and simulated
  CIM binding. This is not a report server availability test.
- The source includes [service controls](rs-ops.md), [catalog timeouts](rs-catalog.md)
  and [unattended account removal](rs-identity.md). Do not use the earlier
  absence checks to authorize these writes. Qualify each on the intended product.

## Remaining gates for 1.0

Use [the release tracker](https://github.com/glebrodionov94/saltext-mssql/issues/1) to review outstanding criteria.
The [porting matrix](feature-matrix.md)
is not proof of parity. In particular:

- Use the [upstream mapping report](https://github.com/glebrodionov94/saltext-mssql/issues/5#issuecomment-8111792965)
  and [coverage ledger](../coverage/README.md) to identify partial behavior
  and gaps. Mapping an API does not qualify it. Require [installed loader tests on Salt 3006,
  3007 and 3008](https://github.com/glebrodionov94/saltext-mssql/issues/6) and [the Windows SQL integration matrix](https://github.com/glebrodionov94/saltext-mssql/issues/7), including
  unavailable services, missing drivers, restricted Windows access, login
  timeouts and statement timeouts on the intended builds.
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
A successful preflight is not a successful change. Binding examples to
loader signatures checks argument names and required inputs, not runtime
validation, permissions or SQL behavior. A state preview with `result: null`
is a plan, not an apply. Record the [unchanged preview and repeat](operations.md#before-any-write)
separately for declarative changes. Do not replay a backup, restore or other
one-shot action to demonstrate convergence.

Record the commit, wheel digest, Windows, Salt, Python, driver, SQL build,
edition, instance type, authentication mode and TLS policy. Separate passed,
failed, skipped and unavailable checks. Require actual executed tests in
each requested lane. For changes, record independent before/after reads,
repeat results where applicable and owned-resource cleanup. Publish only sanitized evidence.
