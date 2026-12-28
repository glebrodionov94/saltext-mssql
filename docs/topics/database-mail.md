# Database Mail: account and profile ownership

Use [the instance prerequisites](instance-settings.md#database-mail) first.
These calls inspect the local default instance and preview a change;
neither sends a message or enables a server feature.

```powershell
salt-call --local win_mssql_database_mail.info name=Ops profile_name=Alerts
salt-call --local win_mssql_database_mail.manage name=Ops profile_name=Alerts settings='{"email_address":"ops@example.org","mail_server_name":"smtp.example.org"}' test=True
```

Use the exact account and profile names. A case, spacing, width or accent
collision can cause refusal even on a case-sensitive server. The collision
check does not emulate every SQL collation. Do not manage lookalike names.
`info` returns `result`, `exists` and `item`. Only two missing objects yield
`exists: false` and `item: null`. A survivor is visible, not safe to delete.
`item.id` holds `name` and `profile_name`; `item.scope` holds `instance_name`.
`item.state` reports whether a stored SMTP user exists (`external_credentials`),
not its name or password. Check `linked` and `sequence_number` (null if
unlinked), not `next_sequence`, to verify an existing association. `granted`
includes private grants. Check `public_profile` for a direct public grant,
`default_profile` for its default bit and `private_grants` for any other
direct grants. A private default does not count as a public default. These
reads are not atomic and do not establish effective access.
Addresses, descriptions and host names are visible in inventory and changes;
keep secrets out of those fields.

## Reusing settings

For the linked `Ops` / `Alerts` pair, pass `info.item.settings` unchanged to
`manage("Ops", "Alerts", settings=settings, test=True)` on the same instance.
This mapping uses `reply_to_address`, `mail_server_name` and `tcp_port`;
it excludes global `logging_level`, grants, identities and secrets. Null
means no standalone projection (unlinked, external credentials or unsupported
settings). For bulk inventory use linked `items`; `relationships` holds the full
account, profile, link and grant catalogs, including unused objects; `external_credentials` reports
presence only. Do not create new links by combining unrelated inventory rows.

Use `account_description` and `profile_description` separately to preserve
different descriptions. Omission preserves the corresponding value; `""`
clears it. Alternatively, set `description` for both, never together with
an individual description. `ensure=absent` rejects present-only settings
before connecting, even with `allow_drop=True` or when both objects are absent.

The `settings` mapping requires `email_address` and `mail_server_name`.
Optional keys are `display_name`, `reply_to_address`, `tcp_port` (1–65535),
`enable_ssl`, `use_default_credentials`, the descriptions above, `logging_level`
(normal, extended or verbose), `public_profile` and `default_profile`.
Unknown keys and null values fail before connection. Keep credentials and
`update_password` outside `settings`. Do not pass settings for removal.

```yaml
operations-mail:
  win_mssql_database_mail.managed:
    - name: Ops
    - profile_name: Alerts
    - settings:
        email_address: ops@example.org
        mail_server_name: smtp.example.org
        enable_ssl: true
        tcp_port: 587
```

## Preview and apply

Execution `manage` returns boolean `result`. Drift in preview produces
`status: planned`, a `plan` and empty `changes`. Verified apply moves the delta
to `changes` (`applied`); repeat yields `noop` unless rotating. Check `error.code`
and `error.stage` on failure. A lost commit or rollback is `uncertain`.

Both `managed` and `absent` return `result: true` and empty `changes` on a
no-op. In test mode a planned change returns `result: null` without a write.
Direct execution requires `confirm=True` to apply. Run with exclusive access
and review `logging_level` separately: it affects the entire instance.

By default the module refuses to change a pair if another profile uses the
account, the profile has grants or the account stores an SMTP username.
Appending to a private profile without stored credentials preserves the other
accounts and their sequence numbers; the module will not change a shared
profile description. It verifies the planned values, preserved settings,
existing IDs and associations before committing. Updates to existing objects
use the observed numeric IDs. An unresolved link or non-integer sequence
stops reconciliation before any Database Mail procedure writes.

## SMTP authentication

`managed` and `manage` accept `username` and `password` together (nonempty
strings, up to 128 UTF-16 code units each). Supply them through protected
inputs, never command arguments. Keep `use_default_credentials` false and
`enable_ssl` true. New accounts default to SSL; existing settings are
preserved if omitted. Verify the SMTP host and port independently.

The SQL driver binds both inputs; the module omits them from plans,
returns and errors. Protect rendered state data, job caches, logs and
traces separately. No secret store lookup or test message is performed.
Use a new pair or an exclusive linked pair with the exact SMTP user and
host. The module refuses identity changes and unlinked survivors.

With `update_password=False` (default), creation writes the password once.
Changing only the supplied password does nothing on repeat. For rotation
or an authenticated account setting change, preview and apply once with
`update_password=True`, then reset it. Every such apply writes even if
metadata matches. Keep this flag out of persistent Pillar. For an existing
account `plan.password_rotation` records the `rotate` action; execution reports
`password_rotation: submitted`
after the procedure and commit, not a password comparison. Verification covers the account settings and identity,
not the stored password, TLS negotiation or delivery. For a public pair,
include `public_profile: true` during rotation too. Preview first, then
apply only if the expected account, grant and rotation changes are listed.
After resetting `update_password`, repeat with the same protected inputs
and check for empty `changes`.

## Public access

Omit `public_profile` to leave grants unmanaged. `public_profile=True`
allows all eligible Database Mail users to send through the profile.
It requires an exclusive pair without private grants. A new public grant
is non-default unless `default_profile=True` is also specified. Omission
preserves an existing default. Promotion never displaces another public
default. Explicit false values assert absence of the grant or default;
they never revoke access or demote a default. Specify `public_profile`
when setting `default_profile`.

Neither granted profiles nor accounts with stored SMTP users can be
removed by this module. Review and retire them separately.

## Removal

```powershell
salt-call --local win_mssql_database_mail.manage name=Ops profile_name=Alerts ensure=absent allow_drop=True test=True
```

Check SQL Agent and application consumers separately. A dedicated link is
not evidence of who created the pair or whether an application still uses it.
Even preview requires `allow_drop=True`. Both objects must be absent or form
one exclusive link without profile grants. An unlinked survivor, ambiguous
metadata or a shared object stops removal. Apply removes the link, then the
profile and account by their verified IDs in one transaction.

A provider failure returns `result: false` without raw diagnostics. Empty
changes on failure do not prove rollback: inspect both objects and their
membership before retrying, especially after a lost connection at commit.

## Inventory

`win_mssql_database_mail.list` requires sysadmin and reports accounts, profiles, links, direct grants, Database Mail XPs and Broker status. Reads are not atomic. Stored SMTP usernames are represented by presence only. No messages or passwords are returned.

## Operational checks

Database Mail history is limited to 1–168 hours and 1–500 rows. Use `win_mssql_database_mail.history` and `win_mssql_database_mail.queue` to inspect status, not message content. `win_mssql_database_mail.send_test` with `test=True` performs preflight only. With `confirm=True` it queues one fixed message to one explicit recipient. `status: accepted` and `mailitem_id` confirm queue acceptance, not delivery; never retry an uncertain submission blindly.
