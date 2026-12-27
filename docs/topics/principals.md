# Управление логинами, пользователями и ролями

Выполняйте от имени администратора нужной локальной инстанции, без параллельных
изменений прав. Нужны `VIEW ANY DEFINITION` на сервере и/или `VIEW DEFINITION`
в БД для соответствующего каталога и права на конкретные DDL. Не используйте
учётную запись с запретом видимости отдельных объектов. Для сопоставления
пользователя с логином нужны оба уровня. Указывайте имена в регистре каталога.

```yaml
app:
  win_mssql_login.present:
    - login_type: sql
    - password_profile: app
    - default_database: Lab
    - check_policy: true
    - check_expiration: false
  win_mssql_database_user.present:
    - database: Lab
    - login_name: app
    - default_schema: dbo
    - require:
      - win_mssql_login: app

report_readers:
  win_mssql_database_role.present:
    - database: Lab
    - owner: dbo
    - members: [app]
    - require:
      - win_mssql_database_user: app
```

Сначала проверьте `state.apply ... test=True`, затем примените один раз,
проверьте каталоги и повторите. Предварительный просмотр не создаёт зависимые
объекты: если логина ещё нет, проверяйте цепочку по этапам. Вызов
`win_mssql_security.manage_principal` по умолчанию только строит план;
для записи нужны `test=False confirm=True`. Типы `kind`: `login`, `user`,
`database_role`, `server_role`. Для пользователя и роли БД задайте `database`.
В `options` передавайте управляемые параметры состояния без `name`, `database`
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
- Для `win_mssql_role` и `win_mssql_database_role` поле `members` добавляет
  только перечисленные прямые связи. Для `remove_members` и `member_absent`
  требуется `allow_remove: true`. Состояния `member_present` и `member_absent`
  требуют существующую роль. Перед переносом владельца разберите разрешения
  **на саму роль**: SQL Server может сбросить их при `ALTER AUTHORIZATION`.
- Для `absent` нужен `allow_drop: true`. Сначала явно удалите связи роли.
  Встроенные роли не удаляются, управлять их обычными членами можно.
- Проверяйте прямые разрешения отдельно через `win_mssql_permission.info` и
  [состояния разрешений](permissions.md). Сравните `GRANT`, `DENY` и `REVOKE`
  в `sys.database_permissions` по `grantee_principal_id` пользователя и роли
  раздельно. Отзыв прямого разрешения не отменяет унаследованное право.
  Для проверки эффективного доступа используйте отдельную сессию пользователя.
