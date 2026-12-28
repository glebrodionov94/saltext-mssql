# Имена учётных записей и параметры SMTP Report Server

`win_mssql_rs_identity` сравнивает метаданные и позволяет отдельно удалить запись для автоматического выполнения. Запускайте на самом
Windows Minion с Windows PowerShell 5.1 и правом чтения локального пространства
Admin провайдера WMI (обычно локальный администратор). Цель — один native-mode
экземпляр `SSRS` или `PBIRS`, с одной версией провайдера v14+ в соответствующем
`RS_SSRS` или `RS_PBIRS`. Редакция и лицензия не проверяются; нативная проверка
редакций ещё не проводилась. SharePoint, другие имена и удалённые цели не
поддерживаются. Установка, DSC и соединение с SQL не требуются.

```powershell
salt-call --local win_mssql_rs_identity.info name=SSRS
salt-call --local win_mssql_rs_identity.plan name=SSRS 'settings={"service_account":"LAB\\Reports","unattended_account":"LAB\\Reader"}'
salt-call --local win_mssql_rs_identity.plan name=SSRS 'settings={"smtp_server":"mail.example.org","sender_email_address":"reports@example.org"}'
salt-call --local win_mssql_rs_identity.plan_unattended_removal name=SSRS expected_account='LAB\Reader' allow_remove=True
```

Передавайте только имена: Salt может сохранить аргументы и результат в истории
заданий. Не указывайте пароли, URI с авторизацией, ключи и строки подключения.
Модуль не запрашивает секреты, не читает файл конфигурации, не проверяет вход,
не подключается к SMTP и не отправляет письма.

Наблюдения находятся в `item.state`. Передавайте непустой `item.settings`
в `plan` как `settings`, без `null`, паролей и дополнительных ключей.
`info` читает из `MSReportServer_ConfigurationSetting`:

- `WindowsServiceIdentityActual` и `WindowsServiceIdentityConfigured` отдельно.
  План по `service_account` требует совпадения непустых значений. Сравнение
  имён без учёта регистра не проверяет SID, права, тип учётной записи или gMSA.
- `UnattendedExecutionAccount`: простое имя `ДОМЕН\пользователь`.
  Для плана удаления нужны `allow_remove=True` и ожидаемое имя; несовпадение
  запрещает план. Пустая строка означает отсутствие, `null` — неизвестно.
- `SendUsingSMTPServer`, `SMTPServer`, `SenderEmailAddress`. Задавайте узел
  без схемы и порта и простой адрес отправителя только вместе. Это сравнение
  с режимом SMTP (`true`); адрес отправителя сравнивается с учётом регистра.
  Узел — DNS-имя или IPv4 в полной десятичной записи, без ведущих нулей.
  Для домена отправителя нужно имя, не IP-адрес.
  Аутентификация SMTP, шифрование, порт и доставка не оцениваются.

В плане пропущенные поля не управляются. Неизвестное запрошенное значение,
неподдерживаемый формат, отсутствующее свойство или ошибка чтения дают
`result: false` без сырых ошибок. При совпадении `result: true`, `changes: {}`;
при расхождении `status: planned`, `result: true` и пары `old`/`new` в `plan`. Это не разрешение на запись.

## Удаление записи для автоматического выполнения

Метод WMI [RemoveUnattendedExecutionAccount](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/configurationsetting-method-removeunattendedexecutionaccount)
удаляет запись из конфигурации Report Server, **не** пользователя Windows.
Зависимые отчёты могут перестать работать. До запуска сохраните ключ шифрования,
подготовьте возврат записи через Configuration Manager и исключите параллельное
администрирование: WMI не предоставляет атомарной проверки имени при удалении.
Используйте только отдельную установку, не scale-out: состав фермы не проверяется.
Нужны права чтения и выполнения методов WMI Admin, а также изменения конфигурации
Report Server. Предварительная проверка не гарантирует право записи.

Как и `plan_unattended_removal`, следующий просмотр проверяет
наличие метода, `IsInitialized=true`, GUID `InstallationID` и строку
`UnattendedExecutionAccount`. Параметры SMTP и службы для удаления не нужны.

```powershell
salt-call --local win_mssql_rs_identity.remove_unattended_account name=SSRS expected_account='LAB\Reader' allow_remove=True test=True
```

Пустая строка даёт `result: true` без записи; неизвестное или отличающееся имя
останавливает операцию. Для применения вместо `test=True` укажите `confirm=True`.
В режиме `test=True` запись запрещена даже при подтверждении. В состоянии
подтверждение определяется режимом запуска Salt; `allow_remove: true` обязательно:

```yaml
remove-report-reader:
  win_mssql_rs_identity.unattended_account_absent:
    - name: SSRS
    - expected_account: 'LAB\Reader'
    - allow_remove: true
```

Перед единственным вызовом модуль повторно сверяет версию провайдера, GUID и имя.
Успех требует `HRESULT=0` и пустой строки при независимом чтении той же установки.
После ошибки вызова или тайм-аута результат остаётся `false` даже при отсутствии
записи. `readback` показывает `absent` (наблюдаемое изменение включено в `changes`),
`unchanged`, `unexpected` или `unknown`. Проверьте конфигурацию вручную, не
повторяйте вызов вслепую. Автоматического отката и перезапуска службы нет.

## Нативная проверка

Для #7 нужны отдельные стенды SSRS и PBIRS с известными версиями и редакциями,
тестовой записью и почтовым приёмником. Проверьте отказ без прав, просмотр,
удаление, пустое значение WMI, повтор без записи, восстановление и запуск отчёта.
Пока проверены только имитаторы. Смена службы, установка учётных данных,
применение SMTP и доставка письма этим модулем не выполняются.

[Справочник WMI Microsoft](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/msreportserver-configurationsetting-members)
