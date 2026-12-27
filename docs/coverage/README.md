# SqlServerDsc evidence ledger

[Issue 5](https://github.com/glebrodionov94/saltext-mssql/issues/5) · [Family matrix](../topics/feature-matrix.md) · [Boundaries](../topics/architecture.md)

Join {download}`upstream.tsv <upstream.tsv>` and {download}`ledger.tsv <ledger.tsv>` by **kind + name**.
The baseline is [SqlServerDsc at e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21](https://github.com/dsccommunity/SqlServerDsc/tree/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21).
Paths in the first table are relative to that tree. For a permalink use
`https://github.com/dsccommunity/SqlServerDsc/blob/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21/` plus the path.
Paths in the second table are case-sensitive, use `/` and are relative to the Salt repository root.

## Denominator

| Kind | Count | Inclusion rule |
|---|---:|---|
| mof | 32 | FriendlyName in a resource schema with matching module source |
| class | 7 | Actual DscResource declaration, not a helper class or data type |
| function | 170 | Top-level Public scripts with matching function declarations |
| common | 24 | Nested SqlServerDsc.Common Public scripts, not root exports |
| manifest | 3 | Additional Common manifest names without matching Public files |

The first three rows are the root surface. The last two are a separate audit
of helpers, not extra root commands. The [source manifest](https://github.com/dsccommunity/SqlServerDsc/blob/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21/source/SqlServerDsc.psd1)
contains empty export arrays before [ModuleBuilder](https://github.com/dsccommunity/SqlServerDsc/blob/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21/build.yaml).
This inventory measures **source export candidates**, not commands observed in
a published PowerShell package. Common export spelling is preserved separately:
`Restart-SqlClusterService` has source but no explicit Common manifest entry.
`Format-Path`, `Compare-ResourcePropertyState` and `Test-DscPropertyState` are
manifest-only. The main and nested manifests must not be added together blindly.

`tests` lists matching upstream unit/integration paths by name; `examples` lists
resource examples or `inline` for command help. `declared_names` indexes MOF
field lines (including embedded types), class-local DSC properties (not base
classes) or documented command parameters. These are navigation aids, not a
parser for all parameter sets or evidence that upstream tests ran. A dash
means no matching evidence under the stated rule, not guaranteed absence.

## Reading a mapping

- `e:` means execution, `s:` state. Multiple verbs may share one Salt planner.
  For each cited loader the checker compares the source parameter list (including
  defaults and keyword-only arguments) with the corresponding `modules` or
  `states` entry in `tests/loader_checks/signatures.json`. It reads literal
  `__virtualname__`, `__load__` and `__func_alias__` declarations. This is not
  [installed loader verification](../topics/loader-checks.md). `supported`
  describes the overlap; other upstream
  properties are not credited. `EE` means SQL Server EngineEdition number.
  Gates describe known constraints, not proof every call enforces them.
- `partial`: some behavior or related inspection exists. A `test` is a nearby
  regression witness (file and test function/method), sometimes only a guard,
  planner or shared executor. It does **not** prove the whole row. Every partial
  row must cite a test. The doc can be a family-level guide, not a per-verb manual.
- Cite a test as `tests/.../test_file.py::test_function` or
  `tests/.../test_file.py::ClassName::test_method`. A bare method name is accepted
  only when unique in the file. The checker indexes top-level tests and methods
  of `Test*` classes or direct `unittest.TestCase` subclasses. It does not import
  tests or determine skips, collection hooks or parameterized case IDs.
- `gap`: no dedicated safe equivalent identified. Cite a scoped issue in
  `follow_up`; the lab matrix (#7) or a pending key alone is insufficient.
  Arbitrary SQL is not parity.
  `excluded`: rationale in `difference`. Engine setup and maintenance are out;
  standalone report products are not. All rows exclude remote connections,
  remote WMI and PowerShell remoting. Work must run on the owning Minion.
- Reserve `implemented` for a reviewed scoped contract with documented gates
  and tests. `live-verified` additionally requires a report under `docs/coverage/live/` naming build,
  edition, driver, permissions and observed results. No row is promoted on the
  strength of a path or a family smoke test. These are not readiness scores.

## Follow-up index

Space-separated issue numbers in `follow_up` resolve below. The lab matrix is not a substitute for tracking missing functionality.

| Key | Link | Scope |
|---|---|---|
| 7 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/7) | Native version and edition matrix; this does not cover missing features. |
| 8 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/8) | Credential resolution, local ODBC failures and redaction. |
| 10 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/10) | Read-only contract and statement timeouts. |
| 14 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/14) | Backup metadata, MOVE, restore chains and recovery proof. |
| 16 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/16) | Data files, log files, growth, filegroups and default selection. |
| 19 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/19) | WSFC two-node convergence, endpoint ownership and bounded joins. |
| 20 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/20) | Local replication topology and Agent health. |
| 21 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/21) | Standalone report product setup, fresh catalog and web qualification. |
| 23 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/23) | Windows identity and TLS changes with active-state checks. |
| 26 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/26) | Login, user, role and membership drift; visibility and effective grants. |
| 50 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/50) | Add guarded filters, GUID and file/queue/failure controls; evaluate Windows log targets and incremental specification groups. #12 only established a subset. |
| 51 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/51) | Define ALTER/property and compatibility inventory by engine build, including tracking, scoped optimizer settings, defaults and full-text/FILESTREAM prerequisites. |
| 52 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/52) | Separate database snapshots from isolation options; plan sparse files and check transaction/state prerequisites. |
| 53 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/53) | Guard ONLINE/OFFLINE transitions, refuse unsafe session disruption and verify recovery. |
| 54 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/54) | Add typed server-clock reads, complete local service enumeration and a tested per-feature version/edition report. |
| 55 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/55) | Review key/certificate principals, SID/language and impersonation checks separately from ordinary account drift. |
| 56 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/56) | Define backup description, retention and guarded media initialization; prove overwrite refusal and header readback. |
| 57 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/57) | Plan per-IP bindings, keepalive and pipe settings; qualify SSRS/SSIS firewall scope separately from engine rules. |
| 58 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/58) | Design bounded Get/Test/Set text and file contracts with safe variables and explicit mutation consent. |
| 59 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/59) | Specify dynamic MAXDOP and memory sizing, percentage inputs and deterministic preview. |
| 60 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/60) | Qualify package/edition inventory, licensed upgrades, controlled repair and uninstall for report products only. |
| 61 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/61) | Inventory certificates and addresses, manage bindings and guarded URL removal; verify effective TLS. |
| 62 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/62) | Inspect registrations, initialize, set timeouts, and plan catalog rights, upgrades and safe rebinding. |
| 63 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/63) | Protect key backup, rotation and recovery; specify destructive cleanup guards separately. |
| 64 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/64) | Manage report service, unattended execution and SMTP identities without leaking credentials. |
| 65 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/65) | Add local service controls, accessibility probes, configuration and log diagnostics. |
| 66 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/66) | Plan read-only routing, replica connection policies, DTC and database health trigger options; separate configuration from WSFC lab acceptance. |
| 67 | [issue](https://github.com/glebrodionov94/saltext-mssql/issues/67) | Review local FCI owner detection and explicitly guarded cluster-service control. Do not introduce remote owner connections. |

## Reproduce from the repository root

```bash
python tools/coverage/dsc.py
python -m pytest -q --noconftest tests/unit/test_dsc_ledger.py
```

The first command needs only Python 3.10+ and local files. It checks inventory
integrity (UTF-8, normalized LF), exact coverage, duplicate keys and loaders,
signature and issue references, local evidence paths and test names. It rejects
partial mappings without tests and reports pending keys separately. It cannot verify issue
state, live behavior or semantic equivalence. The second command needs pytest;
`--noconftest` bypasses unrelated Salt integration fixtures for this file only.
No runtime Salt module imports these tools.

Run the following separately in the Windows test environment with the project
source and test dependencies on the import path. It runs the unit, offline
qualification, native harness **guard tests** and package check suites, not
`qualify.py` or a live SQL connection. Use a single local pytest process without
selection filters or rerun plugins.

```powershell
python tools/coverage/witnesses.py
```

This also runs the static check and compares each distinct ledger test reference
with collected pytest node IDs. Missing or ambiguous references, skips,
deselection, failures and expected-failure outcomes do not count as passing
witnesses. All collected parameter cases for a reference must pass. Shared
witnesses count once, not once per mapped function. This checks execution of
the cited tests, not the breadth of their assertions or native SQL parity.

Optional independent check, with GitHub access and a binary-safe pipe (Bash):

```bash
gh api repos/dsccommunity/SqlServerDsc/zipball/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21 | python tools/coverage/inventory.py
```

The generator checks the archive commit comment and scans in memory without
running or extracting PowerShell. Use `--write` only for intentional refresh.
For a rebase update both pins and the source links, inspect the upstream diff,
review the exact inventory and its printed SHA-256, then update the digest,
counts, mappings and tests together. Never regenerate coverage claims by name.
