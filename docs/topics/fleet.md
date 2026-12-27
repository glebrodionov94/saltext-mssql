# Сводка по узлам SQL Server

Установите расширение на Master и на Windows Minion. Master через LocalClient
вызывает только `win_mssql.inventory`; подключение к SQL остаётся локальным.

```bash
salt-run win_mssql.inventory tgt='sql-*' timeout=15
salt-run win_mssql.status tgt='sql-01,sql-02' expr_form=list
salt-run win_mssql.compliance tgt='sql-*' required_version=16.0.1000.6
```

Ключ результата — исходный ID Minion. Вместо сырого ответа теперь возвращаются
`timestamp` (UTC), `instances` и `outcome`: `success` — получена корректная
инвентаризация, `failed` — ошибка или неверный ответ, `missing` — ID из явного
списка не попал в публикацию либо Salt сообщил об отсутствии, `timed_out` —
узел попал в публикацию, но не ответил до завершения ожидания Salt. `timeout`
задаётся в секундах; Salt может продлить ожидание выполняющейся задачи.
При пустом ответе публикации Salt нельзя отличить отсутствие совпадений от
сбоя публикации; проверьте журнал Master. Для контроля полного состава задайте список.
`healthy` требует хотя бы один экземпляр и доступность всех; `compliant`
дополнительно проверяет точное совпадение версии каждого экземпляра, если
задано. При отсутствии успешного ответа эти оценки равны `null`.

## Локальный JSONL

В конфигурации Minion укажите локальный путь с ограниченными ACL:

```yaml
win_mssql.returner.path: 'C:\ProgramData\Salt\var\log\win_mssql-returns.jsonl'
```

```bash
salt 'sql-01' win_mssql.inventory --return win_mssql
```

Схема `schema_version: 1`: `timestamp` (UTC), `id`, цифровой `jid` (строка),
`fun`, `success`. Для `win_mssql.inventory` добавляется `instances` (только
`name`, `probe_status`, необязательные `instance_id`, `product_version`), для
`win_mssql.ping` и `win_mssql.server_info` — `instance_name`. Для `state.apply`,
`state.sls`, `state.highstate`, `state.single`, `state.orchestrate` записывается
`failed_states` — число вложенных `result: false`; `null` при preview не ошибка.
Остальные функции игнорируются. Не помещайте секреты в идентификаторы.
Аргументы, SQL, комментарии, изменения и произвольные поля не сохраняются.
Эта фильтрация не меняет собственный кэш Salt. Запись сериализуется через
соседний `.lock`, не удаляйте его во время работы. Ошибки ввода-вывода
передаются вызывающему коду без повторной записи.
