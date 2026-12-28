# Планирование маршрутизации Always On

`win_mssql_routing.info` читает настройки локальной группы доступности (AG).
`win_mssql_routing.plan` на текущей первичной реплике сравнивает их с заданными
параметрами. Обе функции выполняют только `SELECT` через локальный ODBC в
`master`. Они не вызывают WSFC или MSDTC, не подключаются к партнёрам,
не устанавливают SQL Server или DSC и не генерируют SQL для применения.
Нет режима записи, `confirm`, `test` или состояния Salt для применения плана.

## Условия

- Windows Minion, локальный экземпляр SQL Server 2017–2025 (14–17), включённый
  Always On, обычная WSFC AG с репликами данных. Для активной AG нужен
  `EngineEdition=3` (Enterprise, Developer или Evaluation). Standard/Basic,
  распределённые, автономные и содержащиеся (contained) группы, реплики
  `CONFIGURATION_ONLY` и неопределённые роли не поддерживаются.
- Учётная запись должна подключаться к `master`, иметь `VIEW ANY DEFINITION`
  и `VIEW SERVER STATE`, а для SQL Server 2022 и новее также
  `VIEW SERVER PERFORMANCE STATE`. Права изменения объектов не нужны.
  Используйте доверенный сертификат и локальный профиль экземпляра. Не
  передавайте пароль в CLI. Имя реплики не выбирает сервер подключения.
- Функция `info` допускает локальные роли `PRIMARY` и `SECONDARY`. Для
  выключенного Always On (в том числе на Standard) возвращает `status: disabled`,
  для отсутствующей локальной группы — `status: absent`; в обоих случаях
  `result: true`, `exists: false`. Это **не** проверка наличия группы в кластере.
  Ошибка чтения, неоднозначность и неподдерживаемые метаданные дают `result: false`.

## Примеры для PowerShell

Укажите точные имена группы и реплик из локального каталога. Вместо
`MSSQLSERVER` для именованного экземпляра используйте только имя, например `ERP`.

```powershell
salt-call --local win_mssql_routing.info group=SalesAG instance_name=MSSQLSERVER
```

Следующие примеры сравнения предназначены для подтверждённой `PRIMARY`:

```powershell
salt-call --local win_mssql_routing.plan group=SalesAG instance_name=MSSQLSERVER 'settings={dtc_support: PER_DB, db_failover: true}'
salt-call --local win_mssql_routing.plan group=SalesAG instance_name=MSSQLSERVER 'settings={replicas: {SQL01: {read_only_routing_list: [SQL02]}, SQL02: {secondary_role_allow_connections: READ_ONLY, read_only_routing_url: TCP://sql02.example.org:1433}}}'
```

При `exists: true` смотрите `item.state.local_role` и `item.state.properties`. Для `plan` нужен
непустой словарь `settings`. Пропущенные поля не меняют сравнение,
но все маршруты проверяются с учётом сразу всех предложенных параметров.
Неизвестные поля, `null` и пустые словари не принимаются.
Для повторного сравнения на PRIMARY передайте `item.settings` из `info` в
`settings` функции `plan`. Проекция сохраняет уровни и пустые списки,
но пропускает ненастроенные URL. Их владельцы перечислены в
`item.state.unset_routing_urls`. Это не сброс и не обход проверки целей маршрута.

| Поле | Допустимые значения |
| --- | --- |
| `dtc_support` | `NONE` или `PER_DB`: режим DTC для баз AG, не состояние службы. |
| `db_failover` | Только логическое `true` или `false`: учитывать ли состояние баз при отработке отказа. Это не результат диагностики баз и не команда переключения. |
| `replicas` | Словарь по точным именам существующих реплик. Внутренние поля перечислены ниже. |
| `primary_role_allow_connections` | `ALL` или `READ_WRITE`. |
| `secondary_role_allow_connections` | `NO`, `READ_ONLY` или `ALL`. В YAML заключите строку `'NO'` в кавычки. |
| `read_only_routing_url` | `TCP://host:port` (порт клиента 1–65535, не порт зеркалирования). Имя узла сравнивается в нижнем регистре. Отсутствующий URL в каталоге виден как `null`; сброс URL не поддерживается. |
| `read_only_routing_list` | Приоритеты по порядку, без повторов. `[[SQL02, SQL03], SQL01]` означает одинаковый приоритет SQL02 и SQL03, затем SQL01. Внутри уровня имена сортируются. `[]` означает сравнение с пустым списком. |

У каждой цели должен быть URL. Другая реплика должна разрешать чтение во
вторичной роли; для маршрута на саму себя первичная должна принимать `ALL`.
План не проверяет работоспособность DNS, слушателя или порта. Результат
`noop` означает пустой `changes`; `planned` содержит в `plan` только различия
`old`/`new`. Оба имеют `result: true`, **ничего не применено**. Если группа
недоступна, локальная роль не `PRIMARY` либо итоговая политика противоречива,
план возвращает `result: false`, `changes: {}`. После смены роли перечитайте
каталог: план не резервирует топологию.

## Проверка на WSFC без изменения конфигурации

[Протокол №66](https://github.com/glebrodionov94/saltext-mssql/issues/66#issuecomment-8110680193):
на отдельном SQL Server 2019 Standard без кластера проверены `disabled` и отказ
планировщика без локальной первичной реплики. Порядок маршрутов, равные
приоритеты, политики подключений, DTC и `db_failover` проверялись на фикстурах.
Это не подтверждает прохождение клиентских соединений через слушатель.

### 1. Сверить роли и каталог

Для [приёмки №7](https://github.com/glebrodionov94/saltext-mssql/issues/7)
используйте выделенный WSFC с кворумом, уже настроенной обычной AG,
синхронизированной тестовой базой, доверенными сертификатами, слушателем
и доступными клиентскими портами. Для равного приоритета нужны две читаемые
вторичные реплики. Не включайте HADR и не меняйте права ради проверки.

На каждом узле выполните `info` из примера выше. Независимо прочитайте
каталог в `master` того же локального экземпляра. Подставьте имя своей AG:

```sql
SELECT g.group_id, s.role_desc AS local_role, g.dtc_support, g.db_failover,
       r.replica_server_name AS list_owner, r.primary_role_allow_connections_desc,
       r.secondary_role_allow_connections_desc, r.read_only_routing_url,
       l.routing_priority, t.replica_server_name AS route_target
FROM sys.availability_groups AS g
JOIN sys.dm_hadr_availability_replica_states AS s
  ON s.group_id = g.group_id AND s.is_local = 1
JOIN sys.availability_replicas AS r ON r.group_id = g.group_id
LEFT JOIN sys.availability_read_only_routing_lists AS l ON l.replica_id = r.replica_id
LEFT JOIN sys.availability_replicas AS t
  ON t.group_id = g.group_id AND t.replica_id = l.read_only_replica_id
WHERE g.name = N'SalesAG'
ORDER BY list_owner, l.routing_priority, route_target;
```

Требуйте один `group_id` на всех узлах, ровно одну `PRIMARY` и ожидаемые
`SECONDARY`. Для каждого `list_owner` сравните цели по возрастанию приоритета,
объединяя одинаковые приоритеты в один уровень. Сверьте URL **у цели**, а не
у владельца списка. Отдельно проверьте состояние базы и подключение реплик
по [процедуре для стенда](lab-gates.md). При неполной картине остановитесь.

### 2. Проверить сравнение, не применяя план

На первичной с согласованными маршрутами выполните обе команды. Для текущего
`db_failover` ожидайте `noop` и `changes: {}`, для противоположного —
`planned` и только `plan.db_failover` с правильными `old` и `new`.

```powershell
salt-call --local win_mssql_routing.plan group=SalesAG instance_name=MSSQLSERVER 'settings={db_failover: true}'
salt-call --local win_mssql_routing.plan group=SalesAG instance_name=MSSQLSERVER 'settings={db_failover: false}'
```

Для проверки списка, режимов подключений и DTC подставьте в примеры выше
фактические значения стенда. Для списка `[[SQL02, SQL03], SQL01]` перестановка
SQL02 и SQL03 внутри уровня не должна давать различий, а замена уровня
на две последовательные цели меняет приоритеты. Повторите планы и запрос:
при стабильной роли результаты должны повториться, каталог — остаться прежним.
На вторичной и под заранее подготовленной учётной записью без нужных прав
ожидайте отказ `plan`, а не `noop`. Пустой `changes` без `status: noop`
не означает совпадения. При отказе проверьте `info`, права и все списки целей.

### 3. Проверить фактический маршрут отдельно от Salt

Из разрешённого тестового клиента откройте несколько **новых** соединений
без пула через DNS-имя и порт слушателя с `ApplicationIntent=ReadOnly` и
`Initial Catalog` тестовой базы AG. В каждом соединении выполните:

```sql
SELECT SERVERPROPERTY('ServerName') AS connected_replica, DB_NAME() AS connected_db;
```

Сверьте базу и реплику с доступными целями первого подходящего уровня
**текущего** списка. Если маршрут неожиданный, проверьте DNS, TLS, порты
слушателя и целевого URL, намерение клиента и доступность базы на цели.
Одно подключение не доказывает балансировку; непроверенный резервный путь
отметьте отдельно. Не отключайте реплики для его проверки. После согласованной
внешней смены роли начните с шага 1. Применение политик, чтение после изменения,
проверка сходимости, транзакции MSDTC и реакция на отказ базы требуют отдельных
сценариев и разрешений. См. [решение о продолжении](operations.md#wsfc-go-no-go)
и [этапы работы с Always On](always-on.md).
