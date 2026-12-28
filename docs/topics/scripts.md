# `win_mssql_script`: проверка и изменение одной записи

## Trusted SQL files

Unlike the restricted marker API below, a trusted file has **all privileges of the connection**. Only use reviewed files from controlled directories or a trusted fileserver. No templating, SQLCMD variable expansion or external commands. Pin the SHA-256 of the bytes with `source_hash` when possible. Preview parses batches, not SQL syntax or permissions. A file can change databases using `USE`.

```powershell
salt-call --local win_mssql_script.execute_file source='C:\Scripts\SQL\bootstrap.sql' database=master test=True
```

```yaml
install-admin-procedures:
  win_mssql_script.applied:
    - source: salt://mssql/files/sql/bootstrap.sql
    - database: master
    - run_on_change: true
    - timeout: 300
```

Direct calls with `confirm=True` execute each time. The state records success locally in the minion cache by instance, database and state name. A changed file runs again only with `run_on_change: true`. Cache loss can replay SQL; a restored database can still have an old marker. Protect the cache. Use independently idempotent scripts. A failure can leave completed batches committed. Inspect the database before clearing an uncertain marker; never blindly retry. `GO` separates batches on one session, preserving temporary tables and Agent tokens. The ODBC budget is not a hard process deadline.

Execution previews return `result: true`, a `plan` and empty `changes`.
On success `changes.file` describes the one-shot `execute` action, digest and
batch count. This is not a database diff. Failures include `error.code` and
`error.stage`; batch counters stay outside `changes`.

`phase` identifies validation, preview, connection or execution (`validate`,
`preview`, `connect`, `execute`). `status` is `planned`, `applied`, `failed`
before submission or `uncertain` after a possible submission. `batches` counts
planned batches; `batches_completed` counts those whose ODBC results were
fully drained. Neither counter proves commit or application-level success.
For example, failure while draining batch two can leave one completed batch
and an unknown second outcome. Inspect the database; do not replay automatically.

### Inspect the local file marker

```powershell
salt-call --local win_mssql_script.history name=install-admin-procedures database=master instance_name=MSSQLSERVER
```

`result` reports whether the lookup succeeded, not whether SQL succeeded.
`marker` is null if missing. Otherwise it contains `status` and `sha256` only.
The state writes `uncertain` before execution, then `applied` on success.
An unresolved `uncertain` blocks automatic retries. Invalid markers fail the lookup.

`transitions` lists the last 16 marker writes, oldest first, without SQL text.
Legacy markers have no backfill. Missing history returns `[]`; unreadable or
invalid history returns null. Direct calls, previews and unchanged runs add nothing.
The private cache files are replaced atomically but separately. History may lag,
have gaps or outlive a removed marker. It is not an audit log and never controls
execution. This read-only command neither contacts SQL Server nor changes the cache.

## Restricted markers

Это ограниченная замена `Invoke-SqlScript`, `SqlScript` и `SqlScriptQuery`,
а не интерпретатор произвольных сценариев. Работает на Windows Minion с
локальным SQL Server 2017–2025 (версии 14–17, `EngineEdition` 2, 3 или 4,
включая Express), Microsoft ODBC 17/18. Не устанавливает сервер и не запускает
DSC, `sqlcmd` или оболочку. Это границы API, а не подтверждение испытаний
всех версий и редакций. См. [матрицу испытаний](support.md).

## Условия и права

* Задайте пользовательскую `database` в точном регистре: 1–128 латинских
  букв, цифр, `_` или `-`. `master`, `model`, `msdb`, `tempdb` запрещены.
  `instance_name` по умолчанию `MSSQLSERVER`, без имени хоста.
* Нужен доступ к `master` для `win_mssql.server_info` и к целевой базе.
  Настройте [ограниченного читателя](query.md): `saltext_mssql_reader` без
  логина, прямой `SELECT` на проверенную таблицу и `IMPERSONATE` этого
  пользователя у логина. Нет чтения с повышенными правами при отказе.
* Для Set логину отдельно нужны `INSERT` либо `UPDATE` и `SELECT` по
  условию `WHERE` для изменения. Не выдавайте `sysadmin`. Разрешайте
  `apply` и состояние через Salt ACL только доверенным администраторам.
  Подтверждение не заменяет авторизацию. Не включайте секреты в SQL,
  параметры, пути или ID состояний: аргументы заданий Salt видимы.
  Аутентификация — через [профиль подключения](security.md).
* Работайте с проверенной локальной таблицей и уникальным ключом, без
  конкурирующих изменений, синонимов, перенаправления, триггеров или
  скрытых побочных эффектов. Грамматика не проверяет схему, уникальность,
  зависимости и права записи. Их проверяет администратор до применения.

## Интерфейс

| Вызов | SQL и параметры | Успех |
| --- | --- | --- |
| `win_mssql_script.get` | `get_sql`, `parameters` | `result: true`, `value` — число строк |
| `win_mssql_script.test` | `test_sql`, `parameters` | `compliant: true` при одной строке, `false` при нуле; больше одной — ошибка |
| `win_mssql_script.apply` | `test_sql`, `set_sql`, `test_parameters`, `set_parameters` | `plan` — план, `changes` — проверенное изменение; `{}` при соответствии |
| `win_mssql_script.applied` (state) | те же поля и `name` (метка Salt) | `result: null` только для запланированного изменения, `true` при успехе и повторе |

Общие тайм-ауты в секундах: `timeout=5` на подключение, `statement_timeout=30`
на оператор, целые 1–86400. Отдельная проверка версии через `server_info`
использует собственные лимиты 5 с. Это не общий дедлайн задания.
Перед выполнением SQL модуль сверяет установленный тайм-аут оператора,
а перед записью проверяет исходный `autocommit=True`, отключает его на
выделенном соединении и проверяет новый режим. Без подтверждения режима
запись не запускается. Нет повтора после тайм-аута или отмены.

Поддерживается один оператор ASCII до 65536 байт с необязательной конечной
`;`. Имена схемы, таблицы и столбцов — латинские буквы, цифры и `_`,
без цифры в начале, не длиннее 128 символов. Только `?` для значений:
список или кортеж до 32 целых (signed bigint) или строк до 4000 единиц
UTF-16 без NUL, в порядке маркеров. Без `GO`, комментариев, литералов,
подстановок, переменных SQLCMD, DDL, `EXEC`, `DELETE` и нескольких пакетов.

* Get и Test: `SELECT COUNT(*) AS value FROM dbo.Markers` с необязательным
  `WHERE id = ?` и дополнительными сравнениями `AND label = ?`.
  Ожидается одна строка с единственным полем `value` и неотрицательным
  целым значением. Лишнее поле или неоднозначный результат не разрешает Set.
  Для обычного `win_mssql.query` выбирайте уникальные имена столбцов через
  `AS`: одинаковые имена даже в разном регистре приводят к `SQLError`,
  а не к перезаписи одного значения другим.
* Для Set обязателен Test с `WHERE`. Схема, таблица, порядок и регистр
  имён столбцов и значения параметров должны совпадать. Не повторяйте столбцы.
  Допускается вставка одной строки `INSERT INTO dbo.Markers (id) VALUES (?)`
  или обновление одного поля существующей записи:
  `UPDATE TOP (1) dbo.Markers SET label = ? WHERE id = ?`. Для обновления
  используйте Test с `WHERE label = ? AND id = ?` и оба списка `['ok', 7]`.
  Это не upsert: отсутствующий ключ не создаётся при `UPDATE`.
  Если Test вернул ноль, перед планированием или выполнением `UPDATE`
  модуль проверяет ключ отдельно: в этом примере он выполняет
  `SELECT COUNT(*) AS value FROM dbo.Markers WHERE id = ?` с параметром `7`.
  Нужна ровно одна строка. При отсутствии ключа, дубликатах или ошибке
  чтения модуль возвращает `ReadError` без записи. Предварительная проверка
  не блокирует конкурентов и не заменяет уникальное ограничение таблицы.

В отличие от `SqlScript` и `SqlScriptQuery` в DSC, где отсутствие результата
Test (`$null`) означает соответствие, здесь нужен явный счётчик `1`.
Ошибка Test или отсутствие файла не разрешают Set. Вместо подстановки
`Variable` используются только позиционные параметры ODBC.

Пример: в базе `Reports` заранее создана таблица `dbo.Markers` с первичным
ключом `id int`. Команды только читают или строят план:

```bash
salt-call --local win_mssql_script.get database=Reports get_sql="SELECT COUNT(*) AS value FROM dbo.Markers"
salt-call --local win_mssql_script.test database=Reports test_sql="SELECT COUNT(*) AS value FROM dbo.Markers WHERE id = ?" parameters='[7]'
salt-call --local win_mssql_script.apply database=Reports test_sql="SELECT COUNT(*) AS value FROM dbo.Markers WHERE id = ?" test_parameters='[7]' set_sql="INSERT INTO dbo.Markers (id) VALUES (?)" set_parameters='[7]' test=True
```

## Локальные файлы и состояние

Вместо любой строки SQL можно передать ровно `path` и `sha256`.
Заранее разместите доверенные файлы `.sql` на фиксированном локальном диске.
Ограничьте ACL исходных файлов и всех каталогов, не меняйте пути во время
работы. Запрещены UNC, сетевые диски, потоки ADS, переходы через `..`,
точки повторной обработки и удалённая загрузка. Абсолютный путь с буквой
диска короче 260 единиц UTF-16. SHA-256 — 64 шестнадцатеричные цифры из
доверенного источника, по исходным байтам UTF-8 (допустим BOM). Файлы до
65536 байт читаются один раз на аргумент до обращения к SQL; проверенный
текст используется и для повторного чтения.

Для `probe.sql` и `insert.sql` здесь взяты точные значения `test_sql` и
`set_sql` из команды `apply` выше без кавычек, BOM и конечного перевода строки.

```yaml
reports-marker:
  win_mssql_script.applied:
    - database: Reports
    - test_sql:
        path: C:/Approved/probe.sql
        sha256: '82832a70a5502e793bf74a073e361e1d12a320366d7aaabbefe9790866c12973'
    - set_sql:
        path: C:/Approved/insert.sql
        sha256: '85c54500f8ff329d452cfdbd4260ae2d9f4838a13bebe4e89769bc01d3a7063f'
    - test_parameters: [7]
    - set_parameters: [7]
    - confirm: true
```

Сначала выполните `state.apply` с `test=True`. Для фактического применения
нужен логический `confirm: true`; для execution-функции — одновременно
`test=False confirm=True`. При совпадении запись не выполняется. При нуле
строк модуль открывает транзакцию и берёт эксклюзивную блокировку
`sys.sp_getapplock` для всех ограниченных записей в этой базе (ожидание
ограничено `statement_timeout`). Он повторяет проверку с `HOLDLOCK`, включая
проверку ключа `UPDATE`. Если конкурент уже установил маркер, записи нет.
Иначе Set выполняется один раз, с проверкой счётчика до фиксации. Эти
внутренние проверки используют только сгенерированный запрос с параметрами
от имени проверенного `saltext_mssql_reader` с последующим `REVERT`.
Исходный Test до транзакции и повторное независимое чтение после фиксации
выполняются через `win_mssql.query` с `WITH NO REVERT`.
Для успеха Test должен найти одну строку, а Set —
сообщить об одной затронутой строке либо вернуть `rowcount: -1` (число
неизвестно). Ноль или несколько затронутых строк означают ошибку проверки,
даже если повторное чтение обнаружило маркер.

Состояние возвращает только проверенный переход `compliant` от `false` к
`true` или пустой `changes`; в предварительном просмотре оно никогда не
сообщает о выполнении Set. При отказе возвращается `result: false`; после
выполненного Set execution сообщает `set_executed: true` вне `changes`.
Это свидетельство исполнения, не подтверждение фиксации. При неопределённом исходе и после
отката State оставляет `changes` пустым.
В execution поле `phase` указывает этап, `status` — `planned`, `noop`,
`applied`, `failed` или `uncertain` (например, при ошибке фиксации,
отката или контрольного чтения после фиксации).
Ошибка драйвера или тайм-аут не доказывают откат. Проверьте запись вручную
перед повтором: автоматического повтора или компенсации нет.
