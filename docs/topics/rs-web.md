# Локальная проверка URL и привязок Report Server

`win_mssql_rs_web` только читает данные. Нужен Windows Minion на самом
сервере, Windows PowerShell 5.1 и доступ к локальному WMI (чтение пространства
Admin и выполнение методов List; обычно локальный администратор). Цель —
один native-mode экземпляр SSRS или PBIRS с единственной версией провайдера
v14+ под `root\Microsoft\SQLServer\ReportServer\RS_SSRS` или `RS_PBIRS`.
Редакция и лицензия не проверяются; ни одна редакция пока не квалифицирована
на реальном сервере. SharePoint, старые версии, другие имена и удалённые
узлы не поддерживаются. DSC, установка и подключение к SQL не нужны.

```powershell
salt-call --local win_mssql_rs_web.info name=SSRS
salt-call --local win_mssql_rs_web.plan_binding name=SSRS application=ReportServerWebService ip_address=192.0.2.1 port=443 certificate_hash=abababababababababababababababababababab
salt-call --local win_mssql_rs_web.plan_url_removal name=SSRS application=ReportServerWebApp url=http://localhost:8080 allow_remove=True
```

Замените примеры на данные `info`. В результате — признак инициализации,
`SecureConnectionLevel`, каталоги `ReportServerWebService` и `ReportServerWebApp`,
префиксы `ListReservedUrls`, адреса и DHCP `ListIPAddresses`, только открытые
отпечатки `ListSSLCertificates` и строки `ListSSLCertificateBindings`.
Нужны согласованные массивы WMI, простые имена каталогов, URL с явным портом,
IP без зоны, отпечатки SHA-1 (40 шестнадцатеричных цифр). Ошибка метода,
неполная строка или чужое приложение прерывает весь запрос: `result: false`
не означает отсутствие привязок. Чтение нескольких списков не атомарно.

Обе команды `plan_*` возвращают `result: null` и `changes` для предлагаемого
изменения, `true` без изменений при совпадении и `false` при отказе. Режима
применения нет. Для добавления нужен уникальный статический адрес и отпечаток,
единственный HTTPS-префикс приложения на порту с этим IP. Конфликтующие,
общие и wildcard-привязки не заменяются. Для удаления укажите ровно один
HTTP-префикс (без пути, нормализуются регистр хоста, порт и завершающий `/`),
включая буквальные `+` и `*`, и `allow_remove=True`. Должен остаться другой
HTTP-префикс того же приложения. HTTPS не удаляется: `RemoveURL` может
затронуть сертификат и перезапускает домены приложения.

`tls_verified: null` — доступность, HTTP.sys, ключ, срок, SAN и цепочка доверия
не проверены. Перед изменениями отдельно подтвердите доступность оставшегося
адреса клиентам. Для #7 нужны одноразовые стенды SSRS и PBIRS с известными
сборками, статическим IP, сертификатом и обоими приложениями. Сверьте строки
WMI с Configuration Manager и HTTP.sys, отдельно проверьте TLS для обоих URL.
Изменение и удаление привязок, применение плана, повторное чтение и повтор
после записи остаются за рамками этой проверки.

[Свойства и методы Microsoft](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/msreportserver-configurationsetting-members) ·
[Ограничения привязок](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/configurationsetting-method-createsslcertificatebinding) ·
[Удаление URL](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/configurationsetting-method-removeurl)
