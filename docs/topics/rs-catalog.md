# Локальный каталог Report Server (#62)

`win_mssql_rs_catalog.info` и `plan` только читают локальные метаданные CIM.
`manage_timeouts` и состояние `timeouts` меняют только таймауты через Windows
PowerShell и WMI. Модуль не открывает соединений SQL, не создаёт удалённых
сеансов, не читает паролей, не генерирует и не выполняет SQL-скрипты,
не устанавливает DSC или компоненты сервера и не перезапускает службу.

```powershell
salt-call --local win_mssql_rs_catalog.info name=SSRS
salt-call --local win_mssql_rs_catalog.plan name=SSRS action=timeouts 'settings={"logon_timeout":30,"query_timeout":120}'
salt-call --local win_mssql_rs_catalog.plan name=SSRS action=rights
salt-call --local win_mssql_rs_catalog.plan name=SSRS action=initialize
salt-call --local win_mssql_rs_catalog.plan name=SSRS action=upgrade
salt-call --local win_mssql_rs_catalog.plan name=SSRS action=rebind instance_name=ERP database=ReportsNew
salt-call --local win_mssql_rs_catalog.plan name=PBIRS action=create instance_name=MSSQLSERVER database=ReportServer
```

## Что именно проверяется

Нужны Windows Minion, Windows PowerShell с CIM и права чтения классов и
экземпляров в локальном пространстве `root\Microsoft\SQLServer\ReportServer`.
Проверяйте доступ от имени Minion, а не только интерактивного администратора.
Подходят только имена `SSRS` и `PBIRS`, единственное пространство
`RS_<имя>\vN\Admin` с N ≥ 14 и единственный соответствующий экземпляр
`MSReportServer_ConfigurationSetting` в native mode. Это фильтр метаданных,
не гарантия соответствия версии продукта. Редакция и лицензия не определяются;
ни одна комбинация версии и редакции здесь не квалифицирована для записи.

`info` возвращает `item.state` и `item.metadata.advertised_methods`. Непустую
`item.settings` передавайте как `settings` в `plan action=timeouts` или
`manage_timeouts`. При совпадении Execution вернёт `status: noop`; при дрейфе
в режиме `test=True` — `status: planned`, `plan` и `changes: {}`. `installation` означает
только наличие непустого `InstallationID`; сам ID не выводится. `initialized`
берётся из `IsInitialized`. `database` и `instance_name` описывают локальную
привязку, а не существование базы. Сервер должен совпасть с коротким именем
машины, допускается суффикс `\INSTANCE`; нет разрешения DNS, проверки SQL-алиасов
или перехода по ссылке. FQDN, IP, `.` и иные обозначения отклоняются. Пустая
привязка допустима только до инициализации. `DatabaseLogonType` — 0 (Windows),
1 (SQL) или 2 (служба); планы для существующей привязки требуют 2. Таймауты
`DatabaseLogonTimeout` и `DatabaseQueryTimeout` — секунды входа и запросов к
каталогу, не к источникам отчётов. Проверка не перечисляет регистрации в БД:
`ListReportServersInDatabase` требует доступа к каталогу и не вызывается.

`plan` всегда оставляет `changes: {}`. При доступном плане `proposed` содержит
только различия в заданных свойствах. Пустое поле не свидетельствует о наличии
прав или подходящей версии схемы. `result: true` означает лишь отсутствие
выявленных локальных препятствий. Проверьте `manual_checks` независимо;
`blockers` и `missing_methods` запрещают считать план успешным. Наличие имени в
`Get-CimClass` не подтверждает сигнатуру, разрешение на вызов или совместимость.
При отказе см. `error`; текст исключений и содержимое stderr не возвращаются.

| Действие | Граница проверки |
| --- | --- |
| `timeouts` | Хотя бы одно целое значение 1…2147483647; ноль можно прочитать, но не предложить. Для различий проверяются имена `SetDatabaseLogonTimeout` и/или `SetDatabaseQueryTimeout`. |
| `create` | Только без привязки. Проверяются имена `GenerateDatabaseCreationScript`, `GenerateDatabaseRightsScript`, `SetDatabaseConnection`. Независимо исключите конфликт имён обеих БД. |
| `rebind` | Только с существующей привязкой. Сравнение имени базы точное, экземпляра — без учёта регистра. При различии проверяется имя `SetDatabaseConnection`. Нужны проверенные резервные копии пары БД и ключа, проверка всех узлов, владельца и плана отката. |
| `rights` | `GenerateDatabaseRightsScript` — только наличие в схеме WMI. Сверьте учётную запись службы и фактические SQL-права для каждой БД отдельно. |
| `initialize` | Если уже инициализировано, изменений не предлагается. Иначе план заблокирован: до `InitializeReportServer` нужны подтверждение регистрации открытого ключа и доверенный узел с доступом к защищённым данным. |
| `upgrade` | Всегда заблокирован. Документация `GenerateDatabaseUpgradeScript` описывает старые схемы, не доказывает пригодность для современных версий. |

Для `create` и `rebind` обязательны оба имени. База: `[A-Za-z_][A-Za-z0-9_]{0,99}`,
кроме `master`, `model`, `tempdb`, `msdb`, `resource`, `distribution`. Экземпляр:
`[A-Za-z_][A-Za-z0-9_$]{0,15}`; `MSSQLSERVER` — основной. Параметры адреса,
учётных данных и применения для этих планов не предусмотрены.

## Изменение таймаутов

```powershell
salt-call --local win_mssql_rs_catalog.manage_timeouts name=SSRS 'settings={"query_timeout":60}' test=True
```

```yaml
report_catalog_limits:
  win_mssql_rs_catalog.timeouts:
    - name: SSRS
    - settings:
        query_timeout: 60
    - confirm: true
```

Сначала выполните состояние с `test=True`. Предпросмотр возвращает `result: null`
и различия `old`/`new`, при совпадении — `true` и `{}`. Без `confirm=True`
изменение запрещено. Оба флага строго логические. Укажите хотя бы один таймаут:
`logon_timeout` и/или `query_timeout`, целые секунды 1…2147483647. Ноль не
устанавливается (для входа это бесконечное ожидание). Оба текущих значения
должны быть в диапазоне 0…2147483647. Пропущенное свойство не меняется.

Для `plan action=timeouts` и `manage_timeouts` нужны инициализация, локальная привязка от имени службы,
подходящие сигнатуры всех требуемых методов, для записи — права Execute Methods
в пространстве WMI и разрешение провайдера на изменение конфигурации. До записи
проверьте редакцию и сборку, права Minion, ограничения нагрузки, необходимость
перезапуска и способ восстановления настроек. Исключите параллельную запись:
проверка и вызов не атомарны.

Сначала `SetDatabaseLogonTimeout`, затем `SetDatabaseQueryTimeout`, только при
различиях. Ожидается один вход `SInt32` и выход `HRESULT` типа `SInt32`.
В документации Microsoft оба входа названы `LogonTimeout`; для запроса также
допускается `QueryTimeout`, как в SqlServerDsc, только если его объявляет CIM.
Подбора повторными вызовами нет. Перед каждым вызовом сверяются установка,
привязка и текущие значения. Успех требует `HRESULT=0` и независимого чтения
обоих значений. При отказе, таймауте или расхождении выполнение прекращается;
`changes` содержит только ранее подтверждённые изменения. Последний вызов мог
изменить настройку. Отката и автоматического повтора нет: снова проверьте `info`.

## План обновления

`plan action=upgrade` показывает в `script_inputs` только проверенные входы
`DatabaseName` и `ServerVersion` из `DatabaseName` и `Version` одного экземпляра.
При отсутствии корректной версии `Major.Minor.Build.Revision` входы пусты.
Это не версия схемы базы и не номер пространства WMI. Microsoft описывает
`GenerateDatabaseUpgradeScript` для старых схем SQL Server 2000/2005/2008
с целью SQL Server 2008. Для современных SSRS/PBIRS совместимость не доказана:
`result: false` даже при наличии метода и параметров. Метод не вызывается.

## Квалификация (#7)

Модульные тесты, в том числе с подменёнными CIM-командами Windows PowerShell,
не подтверждают работоспособность на SSRS или PBIRS. Нужны отдельные одноразовые
стенды обоих продуктов с известными сборкой, редакцией и локальным SQL Server.
Проверить загрузку установленного wheel, фактическое пространство WMI и свойства
под учётной записью Minion до и после привязки, сопоставить с Configuration
Manager, отличить отказ доступа от отсутствия, проверить остановленную службу,
неоднозначный провайдер и повтор без записи. Отдельно подтвердить отсутствие
сетевых обращений со стороны самого провайдера. Регистрации в БД, права, скрипты,
инициализация, изменение таймаутов, миграция и перепривязка остаются открытыми.
Для будущих операций нужны отдельное разрешение, проверка совместимости и прав,
предпросмотр без записи, чтение после применения, повтор без записи и проверка
восстановления. Не используйте рабочий каталог для таких испытаний.

- [Свойства и методы WMI](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/msreportserver-configurationsetting-members)
- [InitializeReportServer](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/configurationsetting-method-initializereportserver)
- [GenerateDatabaseUpgradeScript](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/configurationsetting-method-generatedatabaseupgradescript)
- [SetDatabaseLogonTimeout](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/configurationsetting-method-setdatabaselogontimeout?view=sql-server-ver17)
- [SetDatabaseQueryTimeout](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/configurationsetting-method-setdatabasequerytimeout?view=sql-server-ver17)
- [Version](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/configurationsetting-property-version)
