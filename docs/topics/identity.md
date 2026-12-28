---
orphan: true
---

# Проверка идентичности и языка SQL Server

`win_mssql_identity` работает только через локальный Windows Minion и его
профиль `instance_name` (по умолчанию `MSSQLSERVER`). DSC и установка движка
не нужны. Фильтр: SQL Server 2017–2025 (14–17), `EngineEdition` 2, 3 или 4
(Standard/Web, Enterprise/Developer/Evaluation, Express). Это границы кода,
не подтверждение испытаний каждой редакции. Для чтения нужны подключение к
целевой БД и видимость проверяемых объектов: например, `VIEW ANY DEFINITION`
на сервере или `VIEW DEFINITION` в БД. Проверьте адресные запреты. При
неполной видимости нельзя заключить, что объекта нет.

## Проверки без записи

```powershell
salt-call win_mssql_identity.principal_info name=app expected_type=sql expected_language=us_english
salt-call win_mssql_identity.principal_info name=Signer expected_type=certificate expected_source=Signing
salt-call win_mssql_identity.principal_info name=Signer database=Lab expected_type=asymmetric_key expected_source=SigningKey
salt-call win_mssql_identity.impersonation_info
salt-call win_mssql_identity.impersonation_info name=app
salt-call win_mssql_identity.impersonation_info name=reader database=Lab
```

`principal_info` без `database` читает логин, с ней — пользователя БД.
Возвращает `exists: true` и `item`: `id.name`, `scope.instance_name`, для БД
также `scope.database`. В `state` находятся тип (`sql`, `windows`,
`windows_group`, `certificate`, `asymmetric_key`), `sid` в виде `0x…`,
`default_language` (может быть `null`) и `source` для подписи. Проверки
`expected_type`, `expected_sid`, `expected_language`, `expected_source`
необязательны. Регистр имён должен совпадать с каталогом. Несовпадение,
неоднозначность или невидимость дают `result: false`.

Для подходящего SQL-логина `item.settings` содержит `language` для
`manage_language`; в остальных случаях `settings: null`. Единственный параметр
языка передавайте без вложенности: `manage_language(**item["id"], **item["scope"],
**item["settings"], expected_sid=trusted_sid, test=True)`. Не заменяйте доверенный
SID текущим значением из каталога.

Для типов C/K связь с `sys.certificates` или `sys.asymmetric_keys`
проверяется по SID в `master` для логина и в указанной БД для пользователя.
Ключ без видимого SID (например, EKM) не подходит. Проверка не доказывает
пригодность подписи, не читает ключевой материал и не создаёт, не заменяет
и не перепривязывает объекты. SID только проверяется. Создание обычных
учётных записей описано [отдельно](principals.md).

`impersonation_info` вызывает только `HAS_PERMS_BY_NAME` для текущего
SQL-сеанса: без имени — `IMPERSONATE ANY LOGIN`, с именем — `IMPERSONATE`
на отдельный логин или, с `database`, на пользователя. Цель — SQL или
Windows (не группа, роль или подписант). Общие права не подменяют проверку
конкретной цели. `result: true, allowed: false` означает отсутствие права;
при `result: false` вывод о праве делать нельзя. Модуль не меняет контекст,
не выдаёт разрешения и не проверяет вход от чужого имени. Интерактивный
`salt-call` может работать под другой учётной записью, чем служба.

## Язык существующего SQL-логина

Укажите каноническое имя из `sys.syslanguages.name`, не `alias`. Возьмите
16-байтовый SID из доверенного реестра, а не из текущего поиска по имени.
Замените пример, сохранив кавычки: YAML может разобрать `0x…` как число.

```yaml
app:
  win_mssql_identity.language:
    - language: Deutsch
    - expected_sid: '0x00112233445566778899AABBCCDDEEFF'
    - allow_change: true
```

Для изменения и его предварительного просмотра требуется `ALTER ANY LOGIN`.
Исключите параллельное администрирование: повторная проверка в пакете DDL
не блокирует метаданные. Системные логины (`principal_id` 1 или префикс
`##`), Windows и C/K не поддерживаются для изменения. Сначала выполните
`state.apply ... test=True`: при отличии языка результат `null`, без записи.
После проверки примените один раз, сверьте SID, `principal_id` и язык в
`sys.server_principals`. Повтор должен вернуть `true` и пустые `changes`.
Новый язык влияет на следующие сеансы, в том числе на формат дат.

Вызов `win_mssql_identity.manage_language` по умолчанию только строит план;
запись требует `test=False confirm=True`. Поле `status` отличает
план (`planned`) от подтверждённого изменения (`applied`) и совпадения (`noop`).
`plan` есть только при `planned` (`result=true`, `changes={}`). В `changes`
попадают только сверенные изменения, в том числе при `partial` из-за ошибки
закрытия соединения. Этап сбоя указан в `error.stage`. При `uncertain`
после отправки команды
проверьте каталог вручную: автоматического повтора или отката нет. Для
проверки на стенде нужны отдельный SQL-логин с известным SID, две доступные
локализации, видимые C/K-объекты и сеанс с ограниченными правами. Тесты
с подменённым драйвером не подтверждают работу на реальном экземпляре.
