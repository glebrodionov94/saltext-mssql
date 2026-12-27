# Оценка последствий удаления в Report Server (#63)

`win_mssql_rs_keys.assess_retirement` только читает сведения о локальном
экземпляре и регистрациях в его каталоге. Удаление недоступно. Обычный
[план работы с ключом](rs-keys.md) по-прежнему отклоняет обе операции до CIM.

## Как проверить установку

Передайте `InstallationID` локального экземпляра из независимой инвентаризации
вместо условного GUID ниже. Нужен ненулевой GUID с дефисами, без скобок;
регистр не важен. Это идентификатор установки, **не ключ**. Salt может сохранить
аргументы задания. Не передавайте секреты, пути к копиям или пароли.

```powershell
salt-call --local win_mssql_rs_keys.assess_retirement action=remove_key installation_id=10101010-aaaa-bbbb-cccc-111111111111 name=SSRS
salt-call --local win_mssql_rs_keys.assess_retirement action=remove_encrypted_information installation_id=10101010-aaaa-bbbb-cccc-111111111111 name=SSRS
```

Допустимы `SSRS` и `PBIRS`. Нужны Windows PowerShell, доступ Minion к локальному
CIM и право на чтение списка регистраций. Используется единственный native-mode
провайдер `MSReportServer_ConfigurationSetting` v14+ с локальной привязкой
каталога от имени службы (`DatabaseLogonType=2`) и `IsInitialized=true`.
Вызов [ListReportServersInDatabase](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/configurationsetting-method-listreportserversindatabase)
читает сведения через провайдер. Модуль сам не выполняет SQL и не обращается
к таблицам каталога. Не вызываются методы работы с ключами или службами.

`identity_verified: true` означает, что [InstallationID](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/configurationsetting-property-installationid)
провайдера совпал с заданным GUID, а в согласованных массивах найдена ровно одна
инициализированная регистрация с этим GUID, локальным именем машины и экземпляром.
При ошибке доступа, несовпадении, дубликатах или неполных данных нет частичных
счётчиков. Перепроверьте инвентаризацию, права и привязку, а не подбирайте GUID.

## Почему результат всегда отрицательный

`read_only: true`, `result: false`, `changes: {}` и `proposed: {}` не зависят
от числа регистраций. Нет режима применения, подтверждения или обхода блокировок.
При совпадении смотрите `scope`, `blockers`, `missing_methods` и `manual_checks`.
Имена методов сверяются только со схемой, не подтверждают сигнатуры или права.

- `remove_key` — отдельная регистрация (`local_registration`), а не очистка
  каталога. Нужны адресное согласие, проверенный откат и доказательство доступа
  оставшихся узлов. Последняя инициализированная регистрация — отдельная
  блокировка. В [справке Microsoft](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/configurationsetting-method-deleteencryptionkey)
  заголовок `DeleteEncryptionKey` и синтаксис `DeleteEncryptionKeys` расходятся;
  проверяется только имя из заголовка, подстановки альтернативы нет.
- `remove_encrypted_information` — весь каталог (`entire_catalog`). GUID лишь
  проверяет исходный узел, **не ограничивает последствия**. [DeleteEncryptedInformation](https://learn.microsoft.com/en-us/sql/reporting-services/wmi-provider-library-reference/configurationsetting-method-deleteencryptedinformation)
  удаляет защищённые сведения источников данных и подписок и все записи ключей.
  Нужны отдельное согласие на потерю данных, план повторной инициализации всех
  узлов, ввода защищённых сведений и проверки подписок. Это не запасной путь
  после ошибки восстановления.

`member_count` включает неинициализированные регистрации. `initialized_count`
не доказывает доступность узлов и расшифровку данных. Для scale-out независимо
сверьте состав и доступ каждого узла. В обоих сценариях обязательны согласованные
копии каталога и ключа и испытанное восстановление в изолированной среде.
Модуль не открывает копии и не может снять эту блокировку. Имена машин, GUID,
привязка каталога и исходные ошибки провайдера не возвращаются.

Проверено на фикстурах. На изолированных стендах SSRS и PBIRS ещё нужны сверка
схемы и результатов под учётной записью Minion, отказ в доступе, одиночный узел
и scale-out. Проверка не квалифицирует никакие операции записи или восстановления.
