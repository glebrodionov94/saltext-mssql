# Пакет и редакция сервера отчётов

```powershell
salt-call --local win_mssql_rs_package.inventory name=PBIRS
salt-call --local win_mssql_rs_package.inventory name=PBIRS media_path='D:\Media\PowerBIReportServer.exe'
```

Запускайте на самом Windows Minion с pywin32 и Windows PowerShell 5.1.
Поддерживается отдельная установка 14+ со стандартным идентификатором
`SSRS` или `PBIRS`, без интеграции с SharePoint. Нужны права запроса
состояния службы, чтения 64-битного HKLM и, для установленного продукта,
локального `MSReportServer_Instance` в соответствующем пространстве WMI.
Права SQL и DSC не нужны. Не передавайте ключ продукта или учётные данные.

`installed: false` означает отсутствие обеих регистраций (SCM и HKLM).
Частичная регистрация — ошибка. При ошибке чтения редакции сохраняются
сведения об установке, но `result: false`. `version` — зарегистрированная
версия, `edition_id` — числовой код WMI без знака.

## Определение редакции по коду

```powershell
salt-call --local win_mssql_rs_package.edition_name name=SSRS edition_id=-2117995310
salt-call --local win_mssql_rs_package.edition_name name=PBIRS edition_id=1369084056
```

`edition_name` работает по таблице, не обращается к WMI, реестру, службам
или SQL и не требует установки сервера отчётов. Укажите `SSRS` или `PBIRS`
без учёта регистра. Коды и названия сверены с [контрольными данными
ConvertTo-SqlDscEditionName в SqlServerDsc `e7eef6a`](https://github.com/dsccommunity/SqlServerDsc/blob/e7eef6a22ee8ed56ef55cb9d316322c1e84d8c21/tests/Integration/Commands/ConvertTo-SqlDscEditionName.Integration.Tests.ps1).
Это не справочник редакций ядра SQL Server.

| `name` | `edition_id` | `edition` | `edition_name` |
| --- | ---: | --- | --- |
| SSRS | 2176971986 | Developer | SQL Server Developer |
| PBIRS | 2017617798 | Developer | Power BI Report Server - Developer |
| PBIRS | 1369084056 | Evaluation | Power BI Report Server - Evaluation |

Передайте целое число от `-2147483648` до `4294967295`. Только эта
функция принимает знаковое представление: к отрицательному значению
прибавляется `4294967296`, поэтому первый пример возвращает `2176971986`.
В `plan` используйте беззнаковый код из `inventory`.

- Для пары из таблицы `result: true`, `known: true`.
- Если кода нет в таблице, `result: true`, `known: false`, а оба названия —
  `Unknown`. Это не означает отсутствия установки. `plan` такой код отклоняет.
- Код другого продукта, неподдерживаемое имя, строка вместо числа, дробное
  или логическое значение и выход за диапазон дают `result: false` и `error`.

Название не подтверждает лицензию или право на обновление. По коду нельзя
определить, разрешено ли использовать продукт в конкретной среде.

## Проверка файла в `inventory`

Для проверки файла нужны права
чтения оригинального `SQLServerReportingServices.exe` или `PowerBIReportServer.exe`
на локальном фиксированном томе. Укажите канонический путь без точек повторной
обработки, защитите носитель и его каталоги от подмены. Проверяются только
имя продукта в ресурсах и числовые версии продукта и файла. Нет запуска,
загрузки, обращения к сетевой службе доверия или проверки подлинности.

## Проверка плана, не применение

Сначала сверьте `version` и `edition_id` инвентаризации с согласованным
изменением. Ниже пример фиктивной версии. Подставьте **проверенные** значения.

```powershell
salt-call --local win_mssql_rs_package.plan name=PBIRS action=upgrade expected_version=15.0.1.4 expected_edition_id=2017617798 media_path='D:\Media\PowerBIReportServer.exe'
salt-call --local win_mssql_rs_package.plan name=PBIRS action=repair expected_version=15.0.1.4 expected_edition_id=2017617798 media_path='D:\Media\PowerBIReportServer.exe'
salt-call --local win_mssql_rs_package.plan name=PBIRS action=uninstall expected_version=15.0.1.4 expected_edition_id=2017617798
```

`plan` повторно читает инвентарь. Требуется известная редакция, точное
совпадение обоих параметров и состояние `running` или `stopped`. Для
`upgrade` версия продукта из ресурсов должна быть выше, для `repair` —
равна установленной (отсутствующий четвёртый компонент считается нулём).
Для `uninstall` путь запрещён. Сопоставимость версий конкретной сборки
надо проверить отдельно. `result: true` означает только, что подготовлен
список обязательных проверок `required_checks`. Всегда `review_only: true`
и `changes: {}`. Ни команд установки, ни режима применения здесь нет.

До любых работ отдельно согласуйте окно и зависимости, проверьте резервные
копии каталога и ключа шифрования, восстановление, лицензию, подлинность
носителя и поддерживаемый путь обновления. Платные редакции, смена редакции,
ремонт и удаление **не выполняются**. Для квалификации нужны одноразовые
узлы с обоими продуктами, разрешённые носители и права лицензирования,
сверка фактических кодов и версий, проверка отказов, восстановления,
повторного запуска и перезагрузки. Тестовые данные не заменяют эту проверку.
