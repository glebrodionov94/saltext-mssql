# Native backup policies with SQL Server Agent

Run on the Windows SQL host. No Windows task, uploader, job invocation or
service change is performed. Requires SQL Server 2012+ with Agent running,
Agent XPs, visibility of `sys.dm_server_services`, msdb catalog access and
permission to manage the jobs. The job owner needs backup rights. Use an
online user database. Prepare the directory and grant the SQL Server service
account write access. Save as `backup.sls` (replace App and paths):

```yaml
app-full:
  win_mssql_backup_policy.managed:
    - database: App
    - destination: 'D:\Backup\App-full'
    - backup_type: full
    - enabled: false

app-full-calendar:
  win_mssql_backup_schedule.managed:
    - name: app-full
    - frequency: daily
    - start_time: "02:00:00"
    - require:
      - win_mssql_backup_policy: app-full
```

Preview with `salt-call --local state.apply backup test=True`. Apply without
`test=True` and repeat to check convergence. The job defaults to disabled;
review its owner and step before enabling. The schedule defaults to enabled.
Use the same `instance_name` on both states. Each state verifies changes in
its own transaction. Only the dedicated backup calendar is managed here.
Use a separate policy per schedule and backup type.

- `full` and `log` accept `copy_only: true`; `differential` does not. Log
  backups require FULL or BULK_LOGGED recovery. Establish a normal full backup
  before relying on differential or log backups. A copy-only full does not
  establish a differential base. The state does not inspect the backup chain.
- `destination` is a prefix, not a file. Each run appends a new GUID and
  `.bak` or `.trn`. Use a drive-qualified Windows prefix or a credential-free
  native S3 prefix such as `s3://storage.example.org:9000/backups/App-full`
  (supported SQL Server 2022+ edition required). Provision the matching SQL
  credential, TLS trust and object permissions separately. No embedded keys,
  query strings, UNC paths or SQL Agent tokens. Limit prefixes to 218 UTF-16
  units. Retention and remote lifecycle rules are external.
- Policy names use ASCII letters, digits, underscores and hyphens (1-90).
  Reserve `Salt backup: NAME`, the matching ` calendar` suffix and the job
  description marker exclusively for this provider. Do not edit them or
  attach unrelated schedules. Unexpected steps, markers and links block
  reconciliation. Do not share calendars; shared drift is rejected. Removal
  detaches only this job and retains a shared calendar.

Remove in this order, in place of the creation SLS:

```yaml
remove-calendar:
  win_mssql_backup_schedule.absent:
    - name: app-full
    - allow_drop: true

remove-backup:
  win_mssql_backup_policy.absent:
    - name: app-full
    - allow_drop: true
    - require:
      - win_mssql_backup_schedule: remove-calendar
```

For removal previews run the calendar state first; the job refuses deletion
while still attached. Removing configuration does not delete media. A green
state verifies only configuration. Inspect Agent history and backup metadata
for actual completion. `WITH CHECKSUM` is not media verification: separately
run `win_mssql_backup.verify_backup` on the generated file and test restores.

## Владелец и проверка расписания

Используйте один и тот же логин SQL Server для создания, изменения и удаления
политики. SID владельца задания должен совпадать с `SUSER_SID()` текущего
подключения, а SID владельца календаря — с владельцем задания. Для проверки
нужен доступ и к `msdb.dbo.sysalerts`. Маркера в описании недостаточно.
После смены учётной записи проверьте владельца вручную: модуль не меняет
его и не принимает чужое задание под управление. Задания с автоудалением,
привязкой к оповещению, отсутствующим шагом или изменённым контекстом
исполнения требуют отдельной проверки администратора.

Перед настройкой календаря модуль повторно проверяет команду шага, доступность
базы, модель восстановления и поддержку S3, если она нужна. Если команда
изменена, сначала сверьте её с SLS и приведите в соответствие саму политику.
Календарь проверяет формат команды, но не знает, какая база и какой префикс
заданы в SLS. Сохраняйте `require` из примера. Предпросмотр не резервирует
объекты; каждая операция заново читает каталог. Для обоих `enabled` укажите
логическое значение или опустите параметр, не передавайте `null`.

## Срок хранения и удаление

Общий календарь блокирует `managed`. Для `absent` разрешено только
отсоединение своего задания: до фиксации транзакции модуль сверяет
идентификатор, параметры и оставшееся число привязок общего календаря.
Для личного календаря он проверяет удаление самого календаря.

Политика не задаёт `RETAINDAYS`, не удаляет файлы и не управляет сроком
жизни объектов S3. Для разовой полной копии в новый файл с проверкой
срока в заголовке см. [разовое копирование](media.md). Срок в заголовке
не защищает от удаления средствами ОС или хранилища. До очистки независимо
проверьте восстановление нужной цепочки, включая базовую полную копию и
необходимые журналы. Успешный повтор состояния не подтверждает свежесть
последней копии или возможность восстановления.

## Readback and failure handling

`win_mssql_backup_policy.info name=app-full` returns `exists`, `settings` and
`schedule_settings`. Pass `settings` unchanged alongside the same `name` and
`instance_name` to `manage(test=True)`. For a private attached calendar, pass
`schedule_settings` to `manage_schedule(test=True)`; otherwise it is null.
Times and dates are SQL Agent local strings, weekdays are named, and the
reported calendar includes reproducible catalog defaults, not the original
omissions. No SQL text is exported. A modified step that cannot be reproduced
exactly fails inspection; reconciliation can still repair an owned step.
For recognizable commands, `changes.step` includes changed backup parameters
alongside the opaque command flag. `parent_missing: true` means create the
policy before applying its calendar.

Native S3 prefixes use the same endpoint, port and bucket rules as credential
creation. The endpoint/bucket URI must fit 128 characters; the generated URL,
including the GUID and extension, must fit 259. Copy-only logs are not valid
inputs for `win_mssql_restore.restore_chain`.

Execution reports `phase` and `outcome_unknown` on transaction errors. A failed
commit or rollback is not evidence that the catalog was unchanged. Inspect the
policy before retrying. `committed: true` with `phase: close` means the verified
transaction committed but cleanup failed. Only confirmed changes are reported
on failure. No transaction spans the separate policy and calendar operations.
