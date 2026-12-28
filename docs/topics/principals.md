# Управление логинами, пользователями и ролями

Выполняйте от имени администратора нужной локальной инстанции, без параллельных
изменений прав. Нужны `VIEW ANY DEFINITION` на сервере и/или `VIEW DEFINITION`
в БД для соответствующего каталога и права на конкретные DDL. Не используйте
учётную запись с запретом видимости отдельных объектов. Для сопоставления
пользователя с логином нужны оба уровня. Указывайте имена в регистре каталога.

## Просмотр логинов, пользователей и ролей

Для чтения не нужны права на изменение объектов. Укажите `database` для
пользователей и ролей базы. В `info` первым аргументом идёт `name`.

```bash
salt-call --local win_mssql_login.list instance_name=ERP include_roles=True
salt-call --local win_mssql_database_user.info name=AppUser database=Sales instance_name=ERP include_roles=True
salt-call --local win_mssql_role.info name=Reporting instance_name=ERP include_members=True
salt-call --local win_mssql_database_role.list database=Sales instance_name=ERP include_members=True
```

Сначала проверьте `result`. При успехе `list` возвращает `items`,
а `info` — `exists` и `item` (`null` при подтверждённом отсутствии).
Каждая запись содержит `id.name`, `scope.instance_name`, для БД также
`scope.database`, наблюдаемые свойства в `state` и `settings` (по умолчанию
`null`). При `result=False` чтение не удалось, делать вывод об отсутствии нельзя.
Список ограничен видимостью каталога. Точечное чтение требует `VIEW ANY DEFINITION`
или `VIEW DEFINITION` соответствующего уровня; несовпадение типа, исключённое
из списка системное имя и неверный регистр дают ошибку, а не `exists=False`.
Локальные `DENY` могут по-прежнему скрывать объекты. Для `*_role_membership`
нужны обе видимые и подходящие записи; `is_member=False` относится к прямой
связи, не к существованию логина или роли.

С `include_settings=True` в `list` и `info` каждая запись содержит `settings`
для `present` или `null`, если нет безопасной проекции. Например, для
`win_mssql_login.info name=AppLogin instance_name=ERP include_settings=True`
передайте `item.settings` без преобразований в `settings` вызова
`win_mssql_security.manage_principal` с `kind=login`, тем же `name`,
`instance_name` и `test=True`. Не передавайте всю запись. `state.enabled` проверяется
отдельно, пароль и согласие на изменения не экспортируются. У роли читается
`owner`, а прямые связи запрашиваются отдельно и не становятся `exact`.
У пользователя `state.authentication_type=0` и `state.login_name=null` для SQL_USER
означают WITHOUT LOGIN. Такой `settings` не включает `login_name`. Для потерянной или невидимой привязки, внешней или
автономной аутентификации `settings=null`: не используйте `{}` вместо `null`.

Обе функции по умолчанию не запрашивают членство. С `include_roles=True`
у каждого логина или пользователя появляется список `relationships.roles`, а с
`include_members=True` у каждой роли — список `relationships.members`. В них входят только
видимые прямые связи. Вложенные роли не раскрываются, эффективные права
по этим спискам определить нельзя.

## Проверка цели перед изменением

`manage_principal` принимает `action=present` по умолчанию. В `settings`
передавайте только поля ресурса, как в примере ниже. Пропущенные поля при
обновлении сохраняются. `null`, неизвестные ключи и числа вместо флагов
не принимаются. `{}` обеспечивает наличие. `password_profile`, `allow_remap`,
`allow_remove` и `exact` — отдельные параметры. Для `create_login` используйте
те же `settings` и отдельный `password_profile`. Для удаления используйте
`action=absent allow_drop=True`, для существующего логина — `action=enabled`
или `action=disabled`, для связей существующей роли — `action=membership`
и `settings` с `members` или `remove_members`. `members: [App, app]`
отвергается до записи даже при разных ID.

При `status=planned` Execution возвращает `result=true`, `plan` и `changes={}`.
State показывает этот план в `changes` с `result=null`. Пример плана добавления:
`members: {app: {old: false, new: true}}`. Создание и удаление отражает `exists`.
При `applied` в `changes` только сверенные изменения, при `noop` — `{}`.
При `failed` или `uncertain` смотрите `error.code` и `error.stage`.
При `uncertain` проверьте каталог до повтора: предыдущие шаги могли сохраниться;
`changes` содержит только сверенный префикс.

`manage_principal` повторно проверяет план перед первой записью, а после
каждого шага сверяет оставшиеся действия. В пределах вызова проверяются
точное имя и ID базы, а для найденных участников — имя, тип, `principal_id`,
дата создания и SID. При `allow_remap: true` SID пользователя после изменения
должен совпасть с SID выбранного логина. При создании `WITHOUT LOGIN` проверяется
отсутствие привязки; после создания роли проверяется, что она не встроенная.
При расхождении проверок дальнейшие шаги не выполняются. Сверка и DDL идут
через отдельные соединения: это не блокировка и не защита от одновременного
изменения каталога. Не запускайте другие операции администрирования параллельно.

Прямые вызовы `create_*`, `drop_*`, `set_*` и `map_database_user` модуля
`win_mssql_security` тоже требуют видимости каталога и `confirm=True`.
Они проверяют допустимость именно запрошенной операции, но не выполняют
последующую сверку состояний. Например, `map_database_user` не создаёт
отсутствующего пользователя. Не передавайте пустую строку вместо пропущенного
имени владельца или логина. Для проверки результата используйте состояния.
У прямых действий `attempted` означает передачу в путь записи, `verified` —
проверенное соответствие при `noop`, но не результат DDL (`accepted`). Отказ до
отправки имеет статус `failed`, неопределённый исход — `uncertain`. Поле `name`
указывает цель, `rowcount` драйвера не подтверждает изменения и не возвращается
для `map_database_user` даже при отсутствии изменений.

## Пример

```yaml
app:
  win_mssql_login.present:
    - settings:
        login_type: sql
        default_database: Lab
        check_policy: true
        check_expiration: false
    - password_profile: app
  win_mssql_database_user.present:
    - database: Lab
    - settings:
        login_name: app
        default_schema: dbo
    - require:
      - win_mssql_login: app

report_readers:
  win_mssql_database_role.present:
    - database: Lab
    - settings:
        owner: dbo
        members: [app]
    - require:
      - win_mssql_database_user: app
```

Сначала проверьте `state.apply ... test=True`, затем примените один раз,
проверьте каталоги и повторите. Предварительный просмотр не создаёт зависимые
объекты: если логина ещё нет, проверяйте цепочку по этапам. Вызов
`win_mssql_security.manage_principal` по умолчанию только строит план;
для записи нужны `test=False confirm=True`. Типы `kind`: `login`, `user`,
`database_role`, `server_role`. Для пользователя и роли БД задайте `database`.
В `settings` передавайте управляемые параметры состояния без `name`, `database`
и `instance_name`. При ошибке в `changes` остаются подтверждённые операции;
проверьте текущее состояние, автоматического отката и повтора нет.

- `present` без параметров сохраняет существующие свойства. При создании
  логина по умолчанию используется Windows и `master`. Для SQL пароль нужен
  только при создании из защищённого `win_mssql:security:sql_logins:<профиль>:password`
  (по умолчанию профиль совпадает с именем); не передавайте пароль в SLS/CLI.
  Повтор не меняет пароль. Тип нельзя заменить. Параметры политики доступны
  только SQL; отключая политику, явно отключите действующий срок пароля.
- Пользователь без `login_name` создаётся `WITHOUT LOGIN`; у существующего
  привязка сохраняется. Для смены привязки совместимого пользователя к логину
  нужен `allow_remap: true`. Смена типа аутентификации не поддерживается.
  При смене логина Windows для пользователя или группы состояние явно
  сохраняет имя в базе (`WITH NAME`), даже если новый логин называется иначе.
- Для `win_mssql_role` и `win_mssql_database_role` поле `members` добавляет
  только перечисленные прямые связи. Для `remove_members` и `member_absent`
  требуется `allow_remove: true`. Состояния `member_present` и `member_absent`
  требуют существующую роль. Перед переносом владельца разберите разрешения
  **на саму роль**: SQL Server может сбросить их при `ALTER AUTHORIZATION`.
  Перенос блокируется, если есть строки с `major_id` роли в классе 101
  (`sys.server_permissions`) или 4 (`sys.database_permissions`) соответственно.
  Это не проверка разрешений, выданных роли как получателю.
- Для `absent` нужен `allow_drop: true`. Сначала явно удалите связи роли.
  Встроенные роли не удаляются, управлять их обычными членами можно.
- Проверяйте прямые разрешения отдельно через `win_mssql_permission.info` и
  [состояния разрешений](permissions.md). Сравните `GRANT`, `DENY` и `REVOKE`
  в `sys.database_permissions` по `grantee_principal_id` пользователя и роли
  раздельно. Отзыв прямого разрешения не отменяет унаследованное право.
  Для проверки эффективного доступа используйте отдельную сессию пользователя.

Если при чтении состава роли и поиске участника один `principal_id` встречается
под разными именами, Salt отклоняет изменение роли. Проверьте, не переименовали
ли участника и доступны ли метаданные. `members` добавляет участников, а не
заменяет весь список, в отличие от `Members` в DSC.

## Exact direct membership

For user-defined server and database roles, `members` remains additive by default.
Set `exact: true` with an explicit `members` list to manage all direct members
(DSC `Members`). Do not combine with `remove_members`. Removing extra members
requires `allow_remove: true`; an empty list with that consent clears direct
membership. Fixed roles and protected principals are not supported in exact mode.
Reserve exclusive access. Changes are verified individually, not atomic.

```yaml
manage_report_readers:
  win_mssql_database_role.present:
    - name: app_readers
    - database: ERP
    - settings:
        members: [app]
    - exact: true
    - allow_remove: true
```

## Find orphaned SQL users after a restore

```bash
salt-call --local win_mssql_database_user.orphaned database=Sales instance_name=ERP
```

This read-only check follows Microsoft's [orphaned user query](https://learn.microsoft.com/en-us/sql/sql-server/failover-clusters/troubleshoot-orphaned-users-sql-server).
It compares instance-authenticated SQL users in `sys.database_principals`
with SQL logins in `sys.server_principals` by SID, not name. A renamed or
disabled login still matches. A recreated login with a different SID does not.
Built-ins, contained users, `WITHOUT LOGIN`, Windows users and groups,
certificate and key principals are out of scope.

Use an account with server `VIEW ANY DEFINITION` and database `VIEW DEFINITION`
and no individual metadata denials. The two scope checks cannot detect every
object-level `DENY`; hidden logins could otherwise look missing. Avoid concurrent
principal changes. Failed checks return `result: false` and `error`, not an empty
inventory. On success, `database` identifies the target and `items` lists
`id.name` with `state.orphaned: true` in database sort order. An empty list means no matching orphans.
The bulk query returns no SIDs and never repairs mappings.
