# Имена учётных записей и параметры SMTP Report Server

`win_mssql_rs_identity` сравнивает только метаданные. Запускайте на самом
Windows Minion с Windows PowerShell 5.1 и правом чтения локального пространства
Admin провайдера WMI (обычно локальный администратор). Цель — один native-mode
экземпляр `SSRS` или `PBIRS`, с одной версией провайдера v14+ в соответствующем
`RS_SSRS` или `RS_PBIRS`. Редакция и лицензия не проверяются; нативная проверка
редакций ещё не проводилась. SharePoint, другие имена и удалённые цели не
поддерживаются. Установка, DSC и соединение с SQL не требуются.

```powershell
salt-call --local win_mssql_rs_identity.info name=SSRS
salt-call --local win_mssql_rs_identity.plan name=SSRS service_account='LAB\Reports' unattended_account='LAB\Reader'
salt-call --local win_mssql_rs_identity.plan name=SSRS smtp_server=mail.example.org sender_email_address=reports@example.org
salt-call --local win_mssql_rs_identity.plan_unattended_removal name=SSRS expected_account='LAB\Reader' allow_remove=True
```

Передавайте только имена: Salt может сохранить аргументы и результат в истории
заданий. Не указывайте пароли, URI с авторизацией, ключи и строки подключения.
Модуль не запрашивает секреты, не читает файл конфигурации, не проверяет вход,
не подключается к SMTP и не отправляет письма.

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
  Аутентификация SMTP, шифрование, порт и доставка не оцениваются.

В плане пропущенные поля не управляются. Неизвестное запрошенное значение,
неподдерживаемый формат, отсутствующее свойство или ошибка чтения дают
`result: false` без сырых ошибок. При совпадении `result: true`, `changes: {}`;
при расхождении `result: null` и пары `old`/`new`. Это не разрешение на запись.

Для #7 нужны отдельные стенды SSRS и PBIRS с известными версиями и редакциями,
тестовыми именами и почтовым приёмником. Сверьте результат с Configuration
Manager и фактической службой. Перед отдельной квалификацией записи подготовьте
резервную копию ключа шифрования, безопасную передачу секретов и план отката.
Смена службы и паролей, применение параметров, удаление, повторное чтение после
записи, проверка отчёта и доставка письма этим модулем не выполняются.

[Справочник WMI Microsoft](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/msreportserver-configurationsetting-members)
