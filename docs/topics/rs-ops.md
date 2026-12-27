# Локальная диагностика и управление SSRS и PBIRS

## Состояние службы и метаданные файлов

```powershell
salt-call --local win_mssql_rs_ops.diagnostics name=SSRS limit=32
salt-call --local win_mssql_rs_ops.diagnostics name=PBIRS limit=8
```

Только Windows Minion на самом узле, с pywin32. Цель — отдельная установка
версии 14+ со стандартным идентификатором `SSRS` или `PBIRS`, независимо
от редакции. Нужны `SC_MANAGER_CONNECT`, `SERVICE_QUERY_STATUS`, чтение
64-битного HKLM, атрибутов файлов и списка каталога. Не нужны права на
управление службой, SQL или DSC. Не передавайте путь, URL или учётные данные.

* `installed: false` означает, что нет ни записи `Instance Names\RS`, ни
  одноимённой службы продукта. Несогласованность, неподдерживаемая версия
  и отказ доступа дают `result: false`, а не заключение об отсутствии.
* `status` — состояние Windows-службы, `version` — зарегистрированная
  `CurrentVersion`. `web_accessible: null` означает «не проверялось» даже
  при `running`. Нет HTTP-запросов, обращения к каталогу или чтения ExecutionLog.
* По `Setup\RsConfigFilePath` и `CPE\ErrorDumpDir` проверяются только
  метаданные `rsreportserver.config` и `LogFiles` на фиксированном локальном
  томе. Нужны канонические абсолютные пути REG_SZ без точек повторной обработки.
  Защитите их и родительские каталоги от подмены на время проверки.
  При ошибке метаданных сохраняется подтверждённый статус службы.
* `configuration.bytes`, `configuration.mtime` не доказывают корректность XML.
  `logs.count`, `logs.bytes`, `logs.latest_mtime` относятся к обычным файлам
  `.log` среди первых `limit` записей (1–128, по умолчанию 32) в порядке
  перечисления, без рекурсии. Ещё одна запись проверяется только на наличие:
  `truncated: true` означает неполную выборку, не самые свежие файлы на узле.
  Время — секунды Unix, для пустой выборки `latest_mtime: null`.
  Имена файлов, пути и содержимое не выдаются. Файлы не открываются для чтения.

## Управление службой Windows

```powershell
salt-call --local win_mssql_rs_ops.service name=SSRS status=running test=True
salt-call --local win_mssql_rs_ops.service name=PBIRS status=stopped confirm=True test=True
salt-call --local win_mssql_rs_ops.restart name=SSRS timeout=90 confirm=True test=True
```

```yaml
report-server:
  win_mssql_rs_ops.running:
    - name: SSRS
    - timeout: 60

report-server-maintenance:
  win_mssql_rs_ops.stopped:
    - name: PBIRS
    - confirm: true
```

Только локальная отдельная установка 14+ с регистрацией, как для `diagnostics`.
Редакция не влияет на операции SCM. Цель фиксирована: `SQLServerReportingServices`
для SSRS, `PowerBIReportServer` для PBIRS. Произвольные имена, удалённое
управление, приостановленные и переходные состояния не поддерживаются.
Для изменения нужны также `SERVICE_QUERY_CONFIG`, для запуска — `SERVICE_START`
и `SERVICE_QUERY_STATUS` для зависимостей, для остановки — `SERVICE_STOP`
и `SERVICE_ENUMERATE_DEPENDENTS`. Проверяются права открытия ещё до команды,
для перезапуска — сразу на обе операции. Нужен отдельный процесс службы.

* `service` и состояния сверяют текущий статус. При совпадении `result: true`
  и `changes: {}`. При расхождении в тестовом режиме `result: null` и план
  без записи. Остановка требует `confirm=True` даже в тестовом режиме.
* `restart` — только разовая команда с `confirm=True` для работающей службы.
  Без `test=True` каждый вызов прерывает работу. После подтверждённой остановки
  повторно проверяются условия запуска. При сбое служба может остаться остановленной.
* В отличие от принудительной остановки в `Restart-SqlDscRSService`, активные
  зависимые службы блокируют остановку. Нет каскада, принудительного завершения,
  изменения типа запуска или автоматического повтора. Для запуска разрешён
  только автоматический или ручной тип; до 64 прямых зависимостей должны уже
  работать, группы не допускаются. Исключите параллельное администрирование:
  проверка не блокирует SCM, а Windows может запустить зависимость при гонке.
* `timeout` — целые 1–300 секунд, обычно 60, общий бюджет ожидания для всех
  этапов. Нативный вызов SCM сам может блокироваться дольше: отмена не гарантируется.
  После каждой команды проверяется статус той же службы. При `result: false`
  проверьте SCM вручную, даже если `changes` пуст: результат записи может быть неизвестен.

## Веб-служба отдельно от Windows

```powershell
salt-call --local win_mssql_rs_ops.web_service name=SSRS enabled=True confirm=True test=True
```

```yaml
report-web:
  win_mssql_rs_ops.web_service:
    - name: SSRS
    - enabled: true
    - confirm: true
```

Нужны работающая служба Windows, инициализированный собственный режим,
Windows PowerShell, локальный администратор и доступ к единственному CIM-провайдеру
`RS_SSRS` или `RS_PBIRS` v14+ с правами чтения и вызова методов. Для обеих
редакционных линеек требуется этот же контракт; конкретные сборки не квалифицированы.
`enabled` — логическое значение, `confirm=True` обязательно в обоих направлениях.
Проверка и повтор без расхождений не вызывают метод изменения.

В отличие от управления процессом через SCM, здесь используется
[SetServiceState](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/configurationsetting-method-setservicestate)
по схеме `Get-RSServiceState` из SqlServerDsc `e7eef6a`: сохраняется
`IsWindowsServiceEnabled=true`, `EnableWebService` и устаревший `EnableReportManager`
получают одно значение. Это не независимое управление порталом. Проверяются
нулевой `HRESULT`, свежие `IsWebServiceEnabled`, `IsWindowsServiceEnabled`
и состояние SCM. На каждый процесс PowerShell отводится 45 секунд. После ошибки
проверьте оба компонента, не повторяйте вызов вслепую. Никаких HTTP-проб,
изменений URL или проверки доступности отчётов. Для квалификации нужны
отдельные тестовые SSRS и PBIRS, окно обслуживания, сверка SCM и CIM при
остановке, запуске, перезапуске и смене флага, отказах доступа и повторном применении.

## Сводка запусков из локального каталога

```powershell
salt-call --local win_mssql_rs_ops.execution_summary database=ReportServer name=SSRS hours=24
```

В отличие от `diagnostics`, для этой функции нужны чтение локального CIM
(`MSReportServer_ConfigurationSetting`), pyodbc, Microsoft ODBC Driver 17/18,
доступ к базе и `SELECT` на
[представлении dbo.ExecutionLog3](https://learn.microsoft.com/en-us/sql/reporting-services/report-server/report-server-executionlog-and-the-executionlog3-view).
Используется профиль локального экземпляра `win_mssql:instances` из Pillar,
по умолчанию — Windows-аутентификация Minion, а не пароль службы отчётов.

Подходит инициализированный SSRS или PBIRS в собственном режиме с провайдером
v14+ и этим представлением, без отбора по редакции. Укажите точное имя базы
из настроек, включая регистр (до 100 латинских букв, цифр или `_`, не начиная
с цифры). SQL-экземпляр определяется по привязке CIM к имени этого компьютера.
Удалённый сервер, псевдоним или переопределение экземпляра не поддерживаются.

`hours` — целое от 1 до 168, по умолчанию 24. Учитываются записи `TimeStart`
от начала окна включительно до текущего времени SQL Server исключительно.
`total` — число записей всего каталога, `succeeded` — со статусом `rsSuccess`,
`other` — все прочие, включая `NULL`. Нули не доказывают отсутствие запусков:
проверьте, включено ли журналирование и каков срок хранения.

SQL возвращает только счётчики. Имена пользователей, пути, параметры, содержимое
отчётов, коды ошибок и сообщения драйвера не выдаются. При несовпадении привязки,
ошибке доступа, тайм-ауте запроса (15 с) или более 10 000 записей возвращается
`result: false` без частичных чисел. При превышении лимита сократите окно.
Для проверки на реальном продукте сопоставьте счётчики с журналом тестовой
установки; имитация представления не подтверждает совместимость с SSRS или PBIRS.
