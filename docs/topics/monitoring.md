# Локальный мониторинг SQL Server

```yaml
beacons:
  win_mssql_instance:
    - instance_name: MSSQLSERVER
    - interval: 30
    - timeout: 5
    - threshold: 500
    - tag: sessions
    - emit_recovery: true
  win_mssql_database:
    - databases: [master, msdb]
    - interval: 30
  win_mssql_storage:
    - databases: [master]
    - threshold: 10240
    - interval: 300
  win_mssql_performance:
    - threshold: 10
    - interval: 30
  win_mssql_blocking:
    - threshold: 30000
    - interval: 15
  win_mssql_transaction_log:
    - databases: [master]
    - threshold: 1024
    - interval: 60
```

Для второго экземпляра добавьте отдельный ключ, например `sql02_sessions`,
с первым элементом `- beacon_module: win_mssql_instance` и `- instance_name: SQL02`.
Локальное имя экземпляра по умолчанию `MSSQLSERVER`, параметры подключения из
`win_mssql:instances:<имя>` в Pillar. Не передавайте пароли в конфигурации маяка.
Для проверок баз обязательны 1–32 уникальных точных имени в `databases` с учётом регистра.

| Суффикс | Метрика и условие по умолчанию | Права помимо подключения к master |
|---|---|---|
| instance | user_sessions: пользовательские сеансы, включая мониторинг, ≥500 | DMV |
| database | not_online: состояние не ONLINE, флаг 1; порог фиксирован | видимость строки sys.databases; для OFFLINE нужны CREATE DATABASE в master или ALTER ANY DATABASE |
| storage | allocated: суммарный выделенный размер файлов данных и журнала ≥10240 МиБ, не свободное место диска | VIEW ANY DEFINITION |
| performance | runnable_tasks: сумма готовых к выполнению задач видимых активных планировщиков ≥10 | DMV |
| blocking | max_blocked_wait: максимальное текущее ожидание с ненулевым blocking_session_id ≥30000 мс | DMV |
| transaction_log | active_log: активная часть журнала ≥1024 МиБ, sys.dm_db_log_stats (2016 SP2+) | DMV и доступ к базе |

DMV: VIEW SERVER STATE, с SQL Server 2022 — VIEW SERVER PERFORMANCE STATE.
`threshold` — целое 1–2147483647, срабатывает при равенстве или превышении.
Salt управляет `interval` (1–86400 с; задавайте отдельным элементом, иначе действует
частота цикла Salt). `timeout` (1–30 с, обычно 5) отдельно ограничивает вход и запрос.
Первый вызов запускает чтение в фоне, следующий забирает готовый результат.
До четырёх потоков и 16 незавершённых заданий на процесс. Ошибка, перегрузка,
отсутствие строки или прав — `unavailable`, не подтверждение исправности.
Если готовый результат уже дал событие, а следующий запрос не удалось
поставить в очередь, маяк сообщит о пропуске при следующем опросе.

Для `storage` и `transaction_log` отрицательные значения, дубли строк,
нечисловые и неконечные показания дают `unavailable`, а не `recovery`.
Размер `storage` берётся из `sys.master_files`: для `tempdb` это начальный
размер файлов, а не текущий размер после автоматического роста.

Тег `salt/beacon/<minion>/<ключ>/<tag>/<экземпляр>/<status>`; `tag` по умолчанию
равен суффиксу, допускает 1–64 латинских буквы, цифры, `_`, `-`. Данные: `instance_name`,
`resource`, `metric`, `unit`, `threshold`, `value` (null при недоступности), `status`.
Первое нарушение даёт `incident`, повторы подавляются даже через потерю связи;
подтверждённая норма после сбоя даёт `recovery`, если `emit_recovery: true` (по умолчанию).
Состояние хранится в памяти отдельно для каждого маяка, экземпляра и ресурса;
при смене фильтра результаты старого запроса отбрасываются. Нет исправлений,
текстов SQL и сообщений драйвера в событиях. Ограничьте доступ к шине: имена баз видны.

## Топология и безопасность

```yaml
beacons:
  win_mssql_ag:
    - target: FinanceAG
    - tag: group01
    - interval: 30
  win_mssql_replication:
    - target: 1
    - distribution_database: distribution
    - threshold: 30000
    - max_age: 300
    - interval: 30
  win_mssql_endpoint:
    - target: TSQL Default TCP
    - interval: 30
  win_mssql_security:
    - target: xp_cmdshell
    - expected: false
    - interval: 60
  win_mssql_audit:
    - target: ComplianceAudit
    - interval: 60
```

Каждый блок проверяет один `target`. Для нескольких ресурсов задайте разные
ключи Salt с `beacon_module` и разные нейтральные `tag`. Например, `group01`
вместо имени группы. Не включайте имена узлов, пользователей и секреты в теги.
Параметры `instance_name`, `timeout`, `interval`, `emit_recovery` те же, что выше.
Мониторинг обращается только к локальному экземпляру. Общие требования:
SQL Server 2012+, доступ к master и VIEW ANY DEFINITION для проверки видимости.

| Маяк | Сигнал и дополнительные требования |
|---|---|
| ag | Только локальная реплика; `unhealthy` при resolving (даже без данных о синхронизации) или известном synchronization_health не HEALTHY. Отдельно `role_changed` с previous_role и role (primary, secondary, resolving). Требуются DMV и поддержка AG редакцией. |
| replication | Целый ID агента локального Distributor; Проверяются состояние агента и задержка доставки от Distributor до подписчика, а не размер очереди. Нужны VIEW ANY DATABASE и SELECT на dbo.MSdistribution_agents и dbo.MSdistribution_history в указанной базе распространения. |
| endpoint | `not_started` при STOPPED или DISABLED. Норму подтверждает только STARTED. С SQL Server 2022 нужен VIEW SERVER SECURITY STATE. |
| security | `drift`, если действующее значение sys.configurations отличается от expected (по умолчанию false). С SQL Server 2022 нужен VIEW SERVER PERFORMANCE STATE. Разрешены xp_cmdshell, clr enabled, Ad Hoc Distributed Queries, Ole Automation Procedures, cross db ownership chaining. |
| audit | Серверный аудит отключён (`disabled`) либо включён и получен известный статус, отличный от STARTED (`failed`). Если аудит включён, но строка sys.dm_server_audit_status недоступна, результат — `unavailable`. Нужен VIEW SERVER STATE, с SQL Server 2022 — VIEW SERVER SECURITY STATE. |

`resource` содержит безопасную метку `tag`, `metric` — тип проверки, `condition` —
причину инцидента. Числа `value`, `unit`, `threshold` передаются только при `lag`.
`unsupported` означает неподдерживаемую версию или редакцию, `unconfigured` —
отсутствие указанного объекта или отключённый Always On, `unavailable` — отказ
чтения, недостаток прав либо неполные данные. Эти статусы не означают норму.
Проверяйте видимость объектов под учётной записью Minion: адресные DENY могут
скрыть объект даже при наличии общих прав. Смена роли не отменяет инцидент.

Для `ag`, `audit` и `endpoint` неизвестные коды состояния, неверный формат строки
или неизвестная версия сервера дают `unavailable`, а не `recovery`. Для `ag`
так же обрабатываются отсутствующие сведения о редакции или `IsHadrEnabled`.
Восстановление группы подтверждают локальная роль primary или secondary и
`synchronization_health = 2` (HEALTHY) в одной строке. Известная роль может
измениться и при неизвестном состоянии синхронизации. Для восстановления
аудита нужны одновременно признак включения и статус STARTED.

Одинаковые статусы не повторяются. Если после `incident` пропали права, маяк
один раз сообщает `unavailable`. Повтор той же проблемы после возврата доступа
не создаёт второй `incident`. Новая причина (например, `disabled` → `failed`)
даёт новый инцидент. Только подтверждённая норма завершает сбой и даёт одно
`recovery`. При `emit_recovery: false` сбой тоже завершается, но без события.

Для `replication` видимая база не в состоянии ONLINE или неизвестный признак
`is_distributor` дают `unavailable`. Если строка базы не видна, результат может
быть `unconfigured`: даже VIEW ANY DATABASE не гарантирует видимость OFFLINE.

Маяк берёт `runstatus` и `current_delivery_latency` из одной последней строки
[MSdistribution_history](https://learn.microsoft.com/en-us/sql/relational-databases/system-tables/msdistribution-history-transact-sql).
Если истории нет, запись датирована будущим или старше `max_age` (1–86400 с),
маяк сообщает `unavailable` и не закрывает инцидент. Для свежей записи:

- `5` (повторная попытка) и `6` (ошибка) дают `retry` и `failed` соответственно,
  даже если задержка мала или отсутствует.
- `2` (успех), `3` (в работе) и `4` (простой) допускают оценку задержки с момента
  предыдущей записи. При значении ≥ `threshold` мс возникает `lag`. Только
  неотрицательное значение ниже порога подтверждает восстановление.
- `1` (запуск), неизвестный статус или непригодная для оценки задержка при
  статусах `2`–`4` дают `unavailable`.

Для различения `missing_components`, `unconfigured`, неполной видимости и
ошибок агентов используйте `win_mssql_replication.report` и проверяйте
`status`, `issues` и `agents[].outcome`.

## Контроль подключения

```yaml
beacons:
  win_mssql_connection:
    - instance_name: MSSQLSERVER
    - timeout: 5
    - interval: 30
    - emit_initial_down: true
    - emit_recovery: true
```

Первое успешное чтение не создаёт события. `emit_initial_down` (по умолчанию
`false`) включает однократное уведомление при первой неудаче. Далее публикуются
переходы `<instance_name>/down` и при `emit_recovery: true` — `<instance_name>/up`.
`down` означает неуспех пробы, включая перегрузку пула, а не доказанную остановку
службы. `error` — фиксированное сообщение или `null`, без текста драйвера.
Для независимых политик задайте разные имена маяков через `beacon_module`.

Все маяки принимают локальные имена из 1–16 символов ASCII: латинские буквы,
цифры, `_`, `$`, `#`. Имя маяка и пользовательский `tag` проверяются отдельно:
1–64 латинские буквы ASCII, цифры, `_` или `-`. Дубли параметров запрещены.
Чтение подключения и истории теперь выполняется в том же ограниченном пуле,
что и метрики. `timeout` — целое 1–30 с, по умолчанию 5, отдельно для входа
и SQL. Это не предел общего времени ожидания: пока драйвер занят, повторная
проба не запускается. При смене фильтра результат старого задания отбрасывается.

## Контроль резервных копий

```yaml
beacons:
  win_mssql_backup:
    - database_name: Finance
    - full_max_age: 86400
    - log_max_age: 1800
    - emit_recovery: true
    - interval: 300
  win_mssql_s3:
    - database_name: Finance
    - max_age: 86400
    - interval: 300
```

Оба маяка читают `msdb` в фоне. Для разных политик используйте
отдельные ключи Salt с `beacon_module`: каждый ключ хранит своё состояние.
Задавайте пороги в целых положительных секундах, а флаги — как `true` или
`false` без кавычек. Равенство порогу допустимо, `stale` означает превышение.
При `emit_recovery: false` маяки резервных копий не публикуют `healthy`, но
обновляют состояние.

- **Backup**: без `database_name` проверяются видимые пользовательские базы
  по отдельности. Для ONLINE проверяется Full, для FULL и BULK_LOGGED также
  Log. Учитываются завершённые копии без признаков повреждения и `COPY_ONLY`.
  Нет копии — `missing`. Возраст берётся из SQL Server в секундах. Ошибка
  запроса, дубли баз, некорректная пара даты и возраста или отрицательный возраст дают
  `history/unavailable` без изменения состояния Full и Log. `history/healthy`
  подтверждает только возобновление чтения. Недоступная база даёт
  `database/unavailable`; переход в SIMPLE снимает требование Log.
- **S3**: проверяется последняя запись `s3://` любого типа в пределах 1000 строк
  истории, без обращения к объектному хранилищу. Без фильтра это один результат
  на экземпляр. Если окно заполнено и записи S3 не видно, данных недостаточно
  для `missing`. В этом случае, при ошибке чтения или дате из будущего маяк
  по умолчанию не создаёт события и сохраняет предыдущее состояние.
  `emit_unavailable: true` добавляет одно `unavailable` на период потери видимости.
  Тот же `stale` после отказа не повторяется; только свежая копия даёт `healthy`. Время без смещения
  считается местным временем Minion. Свежая запись не доказывает доступность
  объекта или возможность восстановления.
