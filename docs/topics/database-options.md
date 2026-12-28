# Параметры существующей базы SQL Server

`win_mssql_database_options` работает на Windows Minion с локальным экземпляром
через [профиль ODBC](security.md). Он не устанавливает SQL Server или DSC, не меняет
службы, параметры экземпляра или состав файлов. Для создания БД, владельца,
модели восстановления и начальной сортировки используйте `win_mssql_database.present`.
Дождитесь создания базы до предварительной проверки её параметров.

`win_mssql_database.absent` не удаляет системные базы. Для удаления существующей
БД требуется явное `allow_drop: true`. В режиме `test=True` состояние только
показывает план. После `DROP DATABASE` оно повторно проверяет каталог того же
экземпляра. Если база всё ещё видна или проверка завершилась ошибкой, состояние
возвращает `result: false` и не повторяет команду. Перед повторным запуском
проверьте наличие базы под учётной записью с правами просмотра каталога.

```bash
salt 'sql-minion' win_mssql_database_options.info name=Lab instance_name=MSSQLSERVER
salt 'sql-minion' win_mssql_database_options.manage name=Lab instance_name=MSSQLSERVER settings='{"maxdop":2}' test=True
```

`info` возвращает `result`, `exists` и `item`. В `item.state` находятся `database` (включая `version`, `engine`, права и
доступность компонентов), `compatibility_levels`, `properties`, `filegroups` и
`fulltext_catalogs`. Сравнивайте точные имена, включая регистр. `manage` возвращает
`result`, `status`, план в `plan` или подтверждённые `changes` с `old`/`new`, при отказе — также `error`. По умолчанию это
план без записи. Для прямого применения обязательны `test=False confirm=True`.

```yaml
Lab:
  win_mssql_database_options.managed:
    - instance_name: MSSQLSERVER
    - settings:
        maxdop: 2
        auto_update_statistics: true
        auto_update_statistics_async: true
        page_verify: CHECKSUM
        auto_shrink: false
        auto_close: false
    - confirm: true
```

Сначала выполните `state.apply <имя_SLS> test=True`. При расхождении ожидайте
`result: null`, при совпадении — `true` и пустой `changes`. В обычном режиме
нужен явный `confirm: true`, даже для повторного запуска. Применяйте один раз
в согласованное окно без параллельного администрирования. Изменение уровня
совместимости или оптимизатора может сбросить планы и изменить поведение запросов.

## Условия допуска

Только локальные семейства `EngineEdition` 2 (Standard/Web), 3 (Enterprise,
Developer, Evaluation), 4 (Express). Пределы определяются по полному
`ProductVersion` и фактическому каталогу, а не по версии клиента.

| SQL Server | Нижняя граница сборки | Уровень совместимости, шаг 10 |
| --- | --- | --- |
| 2017 | 14.0.1000.169 | 100–140 |
| 2019 | 15.0.2000.5 | 100–150 |
| 2022 | 16.0.1000.6 | 100–160 |
| 2025 | 17.0.1000.7 | 100–170 |

Для инвентаризации нужны подключение к БД, `VIEW DEFINITION` и владение БД
либо `VIEW ANY DATABASE` для видимости change tracking. Для плана и записи
дополнительно требуются `CONTROL` и `ALTER` базы. Это консервативная проверка
модуля, а не рекомендация выдавать расширенные права. Поддерживается только
пользовательская БД `ONLINE` с записью, вне AG, не снимок, не дистрибьютор
и не ledger. Не используйте для зеркалирования или переключения реплик.

## Поля `settings`

Задавайте непустой словарь. Пропущенные параметры не меняются. Числа задавайте
целыми, флаги — `true` или `false`, не строками.

- `compatibility_level` — один из `compatibility_levels`. `page_verify` — только
  `CHECKSUM`, без отключения защиты.
- `auto_shrink` и `auto_close` принимают только `false` (не строку и не число).
  Первый отключает автоматическое сжатие файлов базы, второй — закрытие базы
  после отключения последнего пользователя. В отличие от `AutoShrink` и
  `AutoClose` в DSC `SqlDatabase`, включить эти режимы нельзя. `info` показывает
  оба флага в `properties`; проверяйте `is_auto_shrink_on` и `is_auto_close_on`
  в `sys.databases`.
- `auto_create_statistics`, `auto_update_statistics`, `auto_update_statistics_async` —
  флаги. Асинхронный режим требует автообновления. Нельзя менять автосоздание
  при включённой инкрементальной статистике.
- `maxdop` (0–32767), `legacy_cardinality_estimation`, `parameter_sniffing`,
  `query_optimizer_hotfixes` (флаги) — только текущая БД, без `FOR SECONDARY`.
  Нужны соответствующая строка в `sys.database_scoped_configurations` и
  `ALTER ANY DATABASE SCOPED CONFIGURATION`.
- `change_tracking` — например, `{enabled: true, retention_period: 3, units: DAYS, auto_cleanup: true}`.
  Обязательны все четыре поля. Период 1–3650, единицы `MINUTES`, `HOURS` или
  `DAYS`. Модуль не включает отслеживание на таблицах, не отключает его на БД,
  не сокращает срок хранения и не включает очистку существующей истории.
  При отключённой очистке контролируйте рост данных.
- `default_filegroup` и `default_filestream_filegroup` — точное имя существующей
  доступной для записи группы с файлами онлайн типа `FG` и `FD` соответственно.
  Для `FD` нужен действующий `FilestreamEffectiveLevel` 1 или 2. Создание файлов
  см. в [управлении хранилищем](storage.md); не задавайте один и тот же параметр
  в двух состояниях.
- `default_fulltext_catalog` — имя существующего каталога. Нужны установленный
  Full-Text, `ALTER` каталога и `CREATE FULLTEXT CATALOG` базы. Отсутствие
  компонента, в том числе в базовой Express, не устраняется автоматически.

`snapshot_isolation`, `read_committed_snapshot`, `ledger` (до 2022 — `null`)
доступны только для чтения. Неизвестные свойства, включая попытки задать
произвольный SQL, шифрование, `TRUSTWORTHY`, удаление объектов или режим доступа,
отклоняются до первого изменения.

## Проверка и ошибки

Каждый `ALTER` фиксируется отдельно. Модуль сверяет идентификатор, дату создания,
сборку и оставшийся план после каждого шага. При ошибке `result: false`,
в `changes` остаются только подтверждённые шаги. Последняя операция могла
выполниться: нет автоматического повтора или отката. Проверьте `sys.databases`,
`sys.database_scoped_configurations`, `sys.change_tracking_databases`, `sys.filegroups`
и `sys.fulltext_catalogs` в нужной БД. После успешной сверки повторите тот же
план и применение: ожидается пустой `changes`.

Матрица выше описывает допуск к операции, а не пройденные испытания. Для
нативной квалификации нужны одноразовая БД, отдельные уже настроенные группы
ROWS и FILESTREAM с файлами и установленный Full-Text с тестовым каталогом.
Проверяйте отсутствие изменений после предварительного запуска и отказов,
состояние после применения и неизменный повтор отдельно от модульных тестов.

## Повторное применение

`item.settings` — подмножество `properties`, которое проходит
планировщик без изменений на том же снимке. Если `settings` пуст, не вызывайте
`manage`. Иначе передайте `settings=item["settings"]` и то же имя БД с `test=True`.
`item.metadata.omitted` объясняет пропуски: например, отключённый tracking, `auto_close: true`
и `page_verify: NONE` нельзя подменять разрешёнными значениями при экспорте.
Назначьте `compatibility_level` (только целое число) одному владельцу —
этому модулю или lifecycle. Аналогично, `default_filegroup` задавайте либо
здесь, либо в storage. Простой и права проверяются отдельно при изменении.
При `uncertain: true` проверьте состояние БД до повторного запуска.
