---
orphan: true
---

# Предварительный расчёт MAXDOP и памяти SQL Server

`win_mssql_sizing.plan` читает параметры локального экземпляра и показывает,
чем расчёт отличается от заданных значений. Это **не применение**: у функции
нет `test`, `confirm`, `apply` или произвольного SQL. Она выполняет только
`SELECT`, не включает расширенные параметры, не запускает DSC, не ставит
SQL Server и не меняет службы. Существующие [состояния настройки](configuration.md)
принимают явные значения и не вызываются планировщиком.

```bash
salt 'sql-lab' win_mssql_sizing.plan instance_name=MSSQLSERVER
salt 'sql-lab' win_mssql_sizing.plan instance_name=MSSQLSERVER min_memory_percent=10 max_memory_percent=70
salt 'sql-lab' win_mssql_sizing.plan instance_name=MSSQLSERVER maxdop=2 min_memory_mb=0 max_memory_mb=4096
```

## Условия запуска

- Windows Minion на самом узле SQL Server. `instance_name` — локальное имя
  (`MSSQLSERVER` по умолчанию), не адрес. Используется обычный профиль
  `win_mssql` из Pillar и зашифрованное подключение Microsoft ODBC 17/18 к
  `master`. Перед расчётом сверяются имя компьютера и экземпляр.
- Допускаются автономные экземпляры SQL Server 2017–2025 (14–17), редакции
  Standard, Enterprise, Developer (включая варианты Standard/Enterprise
  Developer) и Evaluation. Express, Web, неизвестные редакции, FCI и удалённые
  цели не поддерживаются. Это границы алгоритма, не перечень проверенных
  сборок. Роли реплик AG не определяются.
- Нужны вход в экземпляр, доступ к `master`, чтение `sys.configurations`,
  `sys.dm_os_sys_info`, `sys.dm_os_nodes` и `sys.dm_os_schedulers`. Для этих DMV нужны
  `VIEW SERVER STATE` на 2017/2019 или `VIEW SERVER PERFORMANCE STATE` с 2022.
  Права `ALTER SETTINGS` и `sysadmin` для расчёта не требуются.

## Правила расчёта

Все числовые параметры — целые числа, не строки, дроби или логические значения.
Отсутствующее значение и `null` означают одно и то же.

| Параметр | Если задан | Если пропущен |
| --- | --- | --- |
| `maxdop` | От 0 до числа доступных планировщиков. 0 — штатный режим SQL Server, не автоматический расчёт. | Расчёт по узлам NUMA. |
| `min_memory_mb` или `min_memory_percent` | Неотрицательное число МБ либо 0–99% физической памяти. | Сохранить заданный минимум, даже если фактический отличается. |
| `max_memory_mb` или `max_memory_percent` | Положительное число МБ либо 1–99% физической памяти. | 75% остатка после резерва стеков с учётом ограничения Standard. |

Для MAXDOP учитываются узлы SQL Server, в том числе soft-NUMA. На единственном
узле предел — восемь планировщиков или ширина узла, если она меньше. Для
нескольких узлов предел рассчитывается **по каждому узлу**: до 16 включительно —
вся ширина, свыше 16 — половина с округлением вниз, но не больше 16.[1]
Модуль выбирает наименьший из пределов: для ширин 16 и 17 это 8, а не 16.

И при `AUTO`, и при `MANUAL` (`affinity_type_desc`) считаются только
`VISIBLE ONLINE` с `is_online = 1` по `parent_node_id`. Поэтому привязка
процессоров может уменьшить ширину узла. `cpu_count` и `scheduler_count` —
верхние границы, а не замена доступных планировщиков.[3][4]
Модуль проверяет число активных узлов без DAC и сверяет ширину каждого с
`online_scheduler_count` из `sys.dm_os_nodes`.[5] При расхождении расчёта
не будет даже для явно заданного MAXDOP. Маски привязки не меняются.

База для обоих **явных** процентов — `physical_memory_kb` из SQL Server, делённое на
1024 с округлением вниз, а не свободная память. Результат в МБ также
округляется вниз. Для каждой границы выберите одну единицу. Для Standard и
Standard Developer действует консервативный предел политики 128 ГиБ, а не
утверждение о пределе редакции или всего процесса. Автоматический максимум
ограничивается этим значением; явный запрос сверх него отклоняется.
Проверяются границы `sys.configurations`, число планировщиков и условие
`минимум <= максимум < физическая память`.

Если максимум не задан, модуль оценивает бюджет одного экземпляра по схеме
Microsoft: из физической памяти вычитается резерв стеков, затем от остатка
отводится 25% на прочие расходы.[2] Резерв `worker_stack_reserve_mb` равен
`max_workers_count × stack_size_in_bytes` с округлением вверх до целых МБ.[3]
Оставшиеся 75% округляются вниз. Максимум меньше 128 МБ или автоматический
максимум, равный минимуму, отклоняется. Без достоверных данных о стеках
план не строится. Явные значения в МБ и процентах не уменьшаются скрыто.

Это отправная точка для выделенного сервера, а не гарантия достаточного
резерва для ОС. На общем узле оцените другие экземпляры, процессы и нагрузку
вручную: каждый расчёт видит всю физическую память. В отличие от `SqlMaxDop`
и `SqlMemory` из SqlServerDsc здесь нет `Ensure`, `ProcessOnlyOnActiveNode`
или переключателя `DynamicAlloc`; правила используют доступные SQL Server
планировщики и явный бюджет памяти, не воспроизводят формулы DSC.

## Как читать результат

При `result: true` смотрите `instance_name`, `inputs`, `evidence` (версия,
редакция, признак кластера, память и упорядоченные узлы), `current` (имена
опций, `value`, `value_in_use`, границы), `recommended` и `changes`.
`sources` показывает происхождение каждого значения: `automatic` — расчёт,
`configured` — сохранённый минимум, `explicit` — заданное число, `percent` —
явная доля физической памяти. Проверьте `warnings`: MAXDOP 0 или выше расчётного,
превышение бюджета памяти и равенство явно заданного максимума минимуму требуют
ручной оценки. Одинаковые и близкие границы памяти нежелательны.[2]

`changes` — **предложения** `old`/`new`, не журнал выполненных действий.
Сравнение с `value` исключает ложное изменение при минимуме 0 и действующем
значении 16. Если все заданные значения совпадают, `changes: {}`. При одинаковых
входах и показаниях результат повторяется; три чтения не образуют атомарный
снимок. После смены нагрузки или настроек выполните расчёт снова.

Например, для одного узла с четырьмя планировщиками, 8191 МБ памяти и заданным
минимумом 0 при 512 рабочих потоках со стеком 2 МБ первый вызов предложит
`maxdop: 4`, `min_memory_mb: 0`, `max_memory_mb: 5375`. Второй даст минимум 819 и
максимум 5733 МБ с предупреждением о превышении расчётного бюджета.

При `max_memory_mb=4096 max_memory_percent=70` ответ приходит до подключения:

```yaml
result: false
changes: {}
error: Choose MB or percent for max_memory, not both
```

Для неподдерживаемой версии, редакции или FCI при успешном чтении сведений
об экземпляре возвращаются `result: false`, `reason: unsupported` и пустые
`changes`. Это не совпадение текущих и желаемых значений.

При ошибке подключения, неоднозначных данных или отсутствии прав также нет
частичного плана. Не используйте пустые `changes` как признак успеха без
проверки `result`. Текст исключений драйвера и содержимое Pillar не возвращаются.

## Источники Microsoft Learn

- [1] <https://learn.microsoft.com/en-us/sql/database-engine/configure-windows/configure-the-max-degree-of-parallelism-server-configuration-option?view=sql-server-ver17>
- [2] <https://learn.microsoft.com/en-us/sql/database-engine/configure-windows/server-memory-server-configuration-options?view=sql-server-ver17>
- [3] <https://learn.microsoft.com/en-us/sql/relational-databases/system-dynamic-management-views/sys-dm-os-sys-info-transact-sql?view=sql-server-ver17>
- [4] <https://learn.microsoft.com/en-us/sql/relational-databases/system-dynamic-management-views/sys-dm-os-schedulers-transact-sql?view=sql-server-ver17>
- [5] <https://learn.microsoft.com/en-us/sql/relational-databases/system-dynamic-management-views/sys-dm-os-nodes-transact-sql?view=sql-server-ver17>
