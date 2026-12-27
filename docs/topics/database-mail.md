# Database Mail: account and profile ownership

Use [the instance prerequisites](instance-settings.md#database-mail) first.
These calls inspect the local default instance and preview a change;
neither sends a message or enables a server feature.

```powershell
salt-call --local win_mssql_database_mail.info name=Ops profile_name=Alerts
salt-call --local win_mssql_database_mail.manage name=Ops profile_name=Alerts email_address=ops@example.org mail_server_name=smtp.example.org test=True
```

Use the exact account and profile names. A case, spacing, width or accent
collision can cause refusal even on a case-sensitive server. The collision
check does not emulate every SQL collation. Do not manage lookalike names.
`info` reports whether a stored SMTP user exists, not its name or password.
Addresses, descriptions and host names are visible in inventory and changes;
keep secrets out of those fields.

## Preview and apply

Both `managed` and `absent` return `result: true` and empty `changes` on a
no-op. In test mode a planned change returns `result: null` without a write.
Direct execution requires `confirm=True` to apply. Run with exclusive access
and review `logging_level` separately: it affects the entire instance.

The module refuses to change a pair if another profile uses the account or
principals have access to the profile. Accounts with stored SMTP usernames
are outside management. Appending to a private profile preserves the other
accounts and their sequence numbers; the module will not change a shared
profile description. It verifies the planned values, preserved settings,
existing IDs and associations before committing.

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
