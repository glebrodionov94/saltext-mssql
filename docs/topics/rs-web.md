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
salt-call --local win_mssql_rs_web.portal_application_name name=SSRS
salt-call --local win_mssql_rs_web.plan_binding_removal name=SSRS application=ReportServerWebService ip_address=192.0.2.1 port=443 certificate_hash=abababababababababababababababababababab allow_remove=True
salt-call --local win_mssql_rs_web.plan_binding name=SSRS application=ReportServerWebService ip_address=192.0.2.1 port=443 certificate_hash=abababababababababababababababababababab
salt-call --local win_mssql_rs_web.plan_url_removal name=SSRS application=ReportServerWebApp url=http://localhost:8080 allow_remove=True
```

`portal_application_name` определяет имя приложения по версии локального
пространства WMI (`provider_version`). Для поддерживаемых версий v14+ это
`application: ReportServerWebApp`, а не имя виртуального каталога `Reports`.
Старый `ReportManager` не поддерживается. Команда не читает сертификаты и не
подтверждает наличие URL или доступность портала.

Непустой `item.settings` из `info` можно передать как `settings` в
`win_mssql_reporting.manage` на том же продукте. В `item.state` — признак инициализации,
`SecureConnectionLevel`, каталоги `ReportServerWebService` и `ReportServerWebApp`,
префиксы `ListReservedUrls`, адреса и DHCP `ListIPAddresses`, только открытые
отпечатки `ListSSLCertificates` и строки `ListSSLCertificateBindings`.
Нужны согласованные массивы WMI, простые имена каталогов, URL с явным портом,
IP без зоны, отпечатки SHA-1 (40 шестнадцатеричных цифр). Ошибка метода,
неполная строка или чужое приложение прерывает весь запрос: `result: false`
не означает отсутствие привязок. Чтение нескольких списков не атомарно.

Команды `plan_*` возвращают `result: true`, `status: planned`, `changes: {}` и `plan` для предлагаемого
изменения, `true` без изменений при совпадении и `false` при отказе. Режима
применения нет. Для добавления нужен уникальный статический адрес и отпечаток,
единственный HTTPS-префикс приложения на порту с этим IP. Для планов привязок
не используйте IPv4-mapped IPv6: укажите IPv4 напрямую. Конфликтующие,
общие и wildcard-привязки не заменяются. Для `plan_url_removal` укажите ровно один
HTTP-префикс (без пути, нормализуются регистр хоста, порт и завершающий `/`),
включая буквальные `+` и `*`, и `allow_remove=True`. Должен остаться другой
HTTP-префикс того же приложения. HTTPS не удаляется: `RemoveURL` может
затронуть сертификат и перезапускает домены приложения.

`plan_binding_removal` только показывает `plan.binding` (`old` → `null`). Обязательно
`allow_remove=True` (логическое значение). Нужны те же условия, что и при
добавлении, и ровно одна существующая строка с указанными приложением, IP,
портом и отпечатком. Отсутствие, несовпадение, дубликат, общая привязка,
`0.0.0.0` или `::` на том же порту дают `result: false` без изменений.
Даже при одной строке привязки другой HTTPS-префикс второго приложения на этом
порту блокирует план: исключить совместное использование нельзя. Это проверка
одного экземпляра, не всех пользователей HTTP.sys. Перед ручными действиями
проверьте другие службы и экземпляры, доступность резервного адреса и риск
потери HTTPS. Модуль не удаляет привязки, URL или сертификаты.

## Отбор сертификата и план замены

```powershell
salt-call --local win_mssql_rs_web.certificates name=SSRS
salt-call --local win_mssql_rs_web.plan_binding_replacement name=SSRS application=ReportServerWebService ip_address=192.0.2.1 port=443 old_certificate_hash=abababababababababababababababababababab new_certificate_hash=cdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcd allow_replace=True
```

Обе команды требуют права читать `Cert:\LocalMachine\My`. `certificates`
сопоставляет отпечатки из `ListSSLCertificates` с этим хранилищем Windows.
В `items[].id.certificate_hash` попадают только отпечатки WMI, без имён и данных ключа.
`candidate: true` означает, что для `certificate_hash` найдена одна запись
(`in_store`), `HasPrivateKey` истинен (`has_private_key`), текущий момент
между `NotBefore` включительно и `NotAfter` исключительно (`time_valid`),
а EKU явно содержит Server Authentication `1.3.6.1.5.5.7.3.1` (`server_auth`).
Если есть Basic Constraints, сертификат не должен быть сертификатом УЦ
(`end_entity`); при наличии Key Usage нужна цифровая подпись (`signing_allowed`).
Это консервативный фильтр, а не список всех режимов TLS, допустимых в Windows.
В `items[].scope.name` указан продукт. Без записи в хранилище пять проверок `items[].state` дают `null`, `candidate` — `false`.
Дубликаты и ошибки чтения прерывают запрос. Это предварительный отбор:
проверьте отдельно права службы на ключ, SAN, цепочку
доверия и отзыв. Ключи не открываются, не экспортируются и не меняются.

Для `plan_binding_replacement` нужны логическое `allow_replace=True`, разные
отпечатки без разделителей и те же ограничения на приложение, статический IP,
порт, резервирование и совместное использование, что и при плане удаления.
При точном совпадении старой привязки старый сертификат должен быть в WMI и
хранилище с признаком наличия ключа; истёкший срок не блокирует замену и не
гарантирует откат. Новый должен пройти отбор. Сравните `plan.binding.old`
и `plan.binding.new`. Если привязан уже новый сертификат и отбор
успешен, результат `true` без изменений, даже если старый уже убран. Отсутствие
привязки или третий отпечаток — отказ, а не план добавления.

`http_sys_ownership_verified: null` — план не подтверждает исключительное
владение IP и портом. Проверьте всех потребителей HTTP.sys на узле перед
ручной заменой; план не служит разрешением на удаление общей привязки.

## Границы проверки

`tls_verified: null` — фактический TLS и доступность не проверены. Перед изменениями отдельно подтвердите доступность оставшегося
адреса клиентам. Для #7 нужны одноразовые стенды SSRS и PBIRS с известными
сборками, статическим IP, двумя сертификатами и обоими приложениями. Сверьте строки
WMI с Configuration Manager и HTTP.sys, отдельно проверьте TLS для обоих URL.
Изменение и удаление привязок, применение плана, повторное чтение и повтор
после записи остаются за рамками этой проверки.

[Свойства и методы Microsoft](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/msreportserver-configurationsetting-members) ·
[Ограничения привязок](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/configurationsetting-method-createsslcertificatebinding) ·
[Удаление URL](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/configurationsetting-method-removeurl)
