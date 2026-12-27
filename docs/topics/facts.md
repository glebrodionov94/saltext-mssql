---
orphan: true
---

# Локальные сведения о SQL Server (`win_mssql_facts`)

Команды только читают данные на Windows Minion. Они не устанавливают SQL
Server, не загружают DSC и не меняют часы, службы или настройки. Укажите
имя локального экземпляра без имени узла, обратной косой черты и порта.
`MSSQLSERVER` — экземпляр по умолчанию. При ошибке проверяйте `result: false`
и `error`: текст исключений провайдера и SQL не возвращается.

```bash
salt-call --local sys.list_functions win_mssql_facts
salt-call --local sys.doc win_mssql_facts
salt-call --local win_mssql_facts.clock instance_name=MSSQLSERVER function=SYSDATETIMEOFFSET statement_timeout=15
salt-call --local win_mssql_facts.services
salt-call --local win_mssql_facts.services instance_name=MSSQLSERVER service_type='[DatabaseEngine, SQLServerAgent]'
salt-call --local win_mssql_facts.features instance_name=MSSQLSERVER
salt-call --local win_mssql_facts.features instance_name=MSSQLSERVER source=registry
```

## Время экземпляра

`clock` и `features source=server` выполняют по одному фиксированному
`SELECT` в `master`. Нужны Microsoft ODBC 17/18, доступ к экземпляру и
`master` (обычно достаточно `public`). Используется [профиль](security.md)
из Pillar; не передавайте пароль в командной строке. Таймаут входа — 5 с.
Для `clock` таймаут запроса `statement_timeout` — целое число 1–3600 с
(по умолчанию 600), для `features` — 15 с.

`clock` возвращает `instance_name`, `function`, `sql_type`, `zone` и `value`.
В `value` — строка ISO 8601, без потери седьмого знака дробной секунды.
Часовой пояс Minion или Master не подставляется. Для сравнения разных узлов
используйте UTC или явное смещение, а не местное время без смещения.

| `function` | `sql_type` | `zone` |
| --- | --- | --- |
| `SYSDATETIME` (по умолчанию) | `datetime2(7)` | `local` |
| `SYSDATETIMEOFFSET` | `datetimeoffset(7)` | `offset` (смещение сервера) |
| `SYSUTCDATETIME` | `datetime2(7)` | `utc` (`Z`) |
| `GETDATE` | `datetime` | `local` |
| `GETUTCDATE` | `datetime` | `utc` (`Z`) |

## Службы

`services` не требует входа в SQL. Нужен доступ на чтение к локальным
CIM-классам `Win32_Service` и `SqlService` во всех пространствах
`root/Microsoft/SqlServer/ComputerManagement*`, Windows PowerShell и права
на перечисление служб. Отсутствие SQL WMI или конфликт записей означает
ошибку, а не пустой список. Повторные записи одного типа объединяются по
имени службы. Включены остановленные и отключённые службы.

`services` в ответе — список записей `name`, `instance_name`, `service_type`,
`sql_service_type` (числовой код WMI), `state`, `start_mode`, `process_id`.
Путь запуска, параметры и учётная запись не выводятся. Типы WMI по кодам 1–12:
`DatabaseEngine`, `SQLServerAgent`, `Search`, `IntegrationServices`,
`AnalysisServices`, `ReportingServices`, `SQLServerBrowser`, `NotificationServices`,
`FullTextLauncher`, `PolyBaseEngine`, `PolyBaseDataMovement`, `Launchpad`.
Другие коды сохраняются с типом `Unknown`. Список дополнен из SCM службами
`SQLWriter`, `SQLTELEMETRY` (включая именованные, тип `Telemetry`),
`SQLServerReportingServices` и `PowerBIReportServer` (тип `ReportingServices`);
для них при отсутствии записи WMI код равен `null`.

`instance_name` и `service_type` принимают строку или непустой список точных
имён без учёта регистра. Фильтры применяются одновременно. Суффикс `$APP`
означает экземпляр `APP`, но не `APP2`. У общих служб (например, Browser)
экземпляр равен `null`, и фильтр экземпляров их исключает.

## Версия и ограничения редакции

`features` читает `SERVERPROPERTY` (`source=server`) либо заново проверяет
64-битные ключи HKLM `Instance Names/SQL` и `Setup` (`source=registry`, нужны
права чтения реестра, подключение к SQL не требуется). Автоматической подмены
источника нет. Реестр пригоден для остановленного экземпляра, но не доказывает,
что эта сборка сейчас запущена. В ответе — `source`, `instance_name`,
`product_version`, целое `major_version`, `edition`, `features` и `setup_flags`.

Поддержаны версии 14–17 (2017–2025) и редакции ниже. `result: true` означает,
что отчёт получен. Перед операцией проверяйте `features.<ключ>.supported`;
при `false` см. `reason`. Неизвестную версию, редакцию или отсутствующий ключ
не считайте разрешением. Наличие компонента, лицензия, права, конфигурация
и возможность выполнить операцию проверяются отдельно.

| Ключ | Допустимые редакции |
| --- | --- |
| `agent` | Все указанные, кроме Express |
| `basic_ag` | Standard |
| `availability_groups` | Enterprise (полные группы) |
| `backup_compression` | Standard, Enterprise |
| `tde` | Enterprise; Standard с 2019 |
| `s3_backup` | С 2022, кроме Express; общий критерий `win_mssql_backup.capabilities` |

Developer, Enterprise Developer и Evaluation приравнены к Enterprise,
Standard Developer — к Standard. Web учитывается только до 2022 включительно.
Для Express все шесть проверок отрицательны. См. таблицы Microsoft для
[2017](https://learn.microsoft.com/en-us/sql/sql-server/editions-and-components-of-sql-server-2017),
[2019](https://learn.microsoft.com/en-us/sql/sql-server/editions-and-components-of-sql-server-2019),
[2022](https://learn.microsoft.com/en-us/sql/sql-server/editions-and-components-of-sql-server-2022) и
[2025](https://learn.microsoft.com/en-us/sql/sql-server/editions-and-components-of-sql-server-2025).

`setup_flags` — отдельная проверка только по версии, по правилам
[SqlServerDsc](https://github.com/dsccommunity/SqlServerDsc/blob/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21/source/Public/Test-SqlDscIsSupportedFeature.ps1).
Она описывает ключи установщика, а не права редакции или доступность продукта.
Например, `RS: false` не исключает отдельно установленный Reporting Services.
`SSMS`, `ADV_SSMS`, `RS`, `RS_SHP`, `RS_SHPWFE` исключены во всём диапазоне;
`PolyBaseCore` и `SQL_INST_JAVA` доступны с 15, `PolyBaseJava` только в 15.
С 16 исключены `Tools`, `BC`, `CONN`, `DREPLAY_CTLR`, `DREPLAY_CLT`, `SNAC_SDK`,
`SDK`, `SQL_INST_MR`, `SQL_INST_MPY`, `SQL_SHARED_MPY`, `SQL_SHARED_MR`;
с 17 — `DQ`, `DQC`, `MDS`. Неизвестным ключам модуль не назначает `true`.

Границы натурной проверки приведены в [матрице](support.md). Проверка
ограничения редакции не доказывает успешный запуск самой функции SQL Server.
