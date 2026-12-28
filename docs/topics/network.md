---
orphan: true
---

# Сетевые параметры локального SQL Server

`win_mssql_network.info` читает реестр Windows, а `win_mssql_network.plan`
показывает разницу с желаемыми значениями. Для отдельных групп IP используйте
`set_tcp_bindings` и состояние `tcp_bindings`, для KeepAlive и имени канала —
`set_protocol_settings` и состояние `protocol_settings`. Нет подключения
к SQL, проверки порта, перезапуска, установки
компонентов или изменения правил брандмауэра. Результат не доказывает, что
процесс запущен, слушает порт или доступен клиенту.

## Инвентаризация

Запускайте под учётной записью Windows Minion на самом узле. Нужны чтение
и перечисление подразделов 64-разрядного `HKLM\SOFTWARE\Microsoft\Microsoft SQL Server`:
`Instance Names\SQL`, `Setup`, `MSSQLServer\SuperSocketNetLib` выбранного экземпляра,
а для плана — возможность проверить наличие `Cluster`. Для чтения и плана права на запись,
логин SQL, ODBC и DSC не нужны. Не передавайте имя хоста или `host\instance`.

```powershell
salt-call --local win_mssql_network.info instance_name=MSSQLSERVER
```

При `result: true`, `exists: true` проверьте в `item` поля `scope.instance_name`,
`id.instance_id`, `metadata.version`, `metadata.edition` и `state.protocols`.
Ошибка чтения не означает отсутствие экземпляра. Значение `enabled` у протокола не зависит от того, задан ли порт
или путь канала. Имя, короткое имя и подпись приведены в `name`, `short_name`,
`display_name`; это фиксированные соответствия, не перевод системных подписей.

| Ключ | Имя / сокращение | Дополнительные поля |
| --- | --- | --- |
| `tcp` | TcpIp / Tcp | `listen_on_all_ips`, `keep_alive_ms`, `bindings` |
| `named_pipes` | NamedPipes / Np | `pipe_name` |
| `shared_memory` | SharedMemory / Sm | — |

У `IPAll` только строки `tcp_port` и `dynamic_ports`. У `IP1`, `IP2` и других
групп также есть `ip_address`, `address_family`, `active`, `enabled`. `active` —
признак из реестра, а не проверка интерфейса. Пустая строка порта отличается от
`"0"` в `dynamic_ports` (запрошено динамическое назначение). Положительное число
в этом поле не означает переход на статический порт.

## План без применения

Примеры независимы. Сначала сверьте номера групп и адреса с `info`. В третьем
примере замените адрес из сети документации на текущий адрес вашей группы;
переключение режима меняет набор учитываемых групп, включая не перечисленные
в запросе. Четвёртый пример предполагает режим `listen_on_all_ips: true`.

```powershell
salt-call --local win_mssql_network.plan instance_name=MSSQLSERVER 'settings={keep_alive_ms: 45000}'
salt-call --local win_mssql_network.plan instance_name=MSSQLSERVER 'settings={pipe_name: \\.\pipe\lab\query}'
salt-call --local win_mssql_network.plan instance_name=MSSQLSERVER 'settings={listen_on_all_ips: false, bindings: {IP1: {ip_address: 192.0.2.1, enabled: true, tcp_port: 51433}}}'
salt-call --local win_mssql_network.plan instance_name=MSSQLSERVER 'settings={bindings: {IPAll: {use_dynamic_port: true}}}'
```

- В `settings` укажите только нужные поля. `keep_alive_ms` — целое от 0 до
  2147483647 мс. `pipe_name` — локальный путь с префиксом `\\.\pipe\`,
  до 256 символов; компоненты из латинских букв, цифр, `_`, `$`, `-`.
  Регистр канала несущественен. Смена имени не включает протокол.
- `listen_on_all_ips` и `enabled` принимают логические значения, не строки.
  В режиме `true` для всех адресов действуют порты `IPAll`, в режиме `false`
  выбирайте существующие активные группы `IPn`. Для каждой такой группы
  обязателен текущий `ip_address` (IPv4 или IPv6, зона только числом): это
  защита от перепутанных групп, а не переназначение адреса. У `IPAll` нет
  `enabled` и `ip_address`. Флаги протоколов доступны только для чтения.
- Задайте либо `tcp_port` (целое либо строка уникальных портов 1–65535 через
  запятую без пробелов и ведущих нулей, до 2047 символов), либо
  `use_dynamic_port: true`. Переход на статический режим очищает динамический
  порт и наоборот. Уже назначенный динамический порт сохраняется. Если оба
  параметра пропущены, порты не меняются. После выбора режима должен остаться
  хотя бы один применимый набор портов; для каждой выбранной группы нужен
  ровно один режим. План не проверяет конфликты с другими приложениями.
- У Execution `status: planned` означает `result: true`, `changes: {}` и непустой
  `plan` с вложенными парами `old` / `new`, например `plan.tcp.bindings.IP2.enabled`.
  При `noop` нет `plan` и записей, при `applied` в `changes` только проверенный diff.
  State возвращает предложение в `changes` с `result: null` только в тестовом режиме. `restart_required_if_applied` описывает последствия **будущего**
  изменения, а не текущее состояние службы. Повторный план на тех же данных
  показывает ту же разницу; при совпадении `status: noop`. При отказе нет
  частичного плана. Например, для `tcp_port: 65536` в применимой группе:

```yaml
result: false
status: failed
changes: {}
error:
  stage: plan
  code: invalid_configuration
  message: Expected unique TCP ports from 1 through 65535
  retryable: false
```

## Применение KeepAlive и имени канала

Только локальный автономный экземпляр с распознанной версией и редакцией
(см. ниже). Сверьте имя и точный `instance_id` в `info`. В 64-разрядном
реестре нужна регистрация `Instance Names\SQL` типа `REG_SZ`. В разделе
`MSSQLServer\SuperSocketNetLib` экземпляра должны существовать `Tcp\KeepAlive`
(`REG_DWORD`) и `Np\PipeName` (`REG_SZ`). Значения должны соответствовать
ограничениям плана, чтобы их можно было восстановить. Ключи и значения не
создаются. При неизвестной схеме, неоднозначной регистрации, наличии `Cluster`
или недоступных данных запись запрещена.

В `settings` задайте `keep_alive_ms`, `pipe_name` или оба параметра.
Пропущенные поля, режим IP, порты и флаги включения протоколов не меняются.
Допускается настройка выключенного протокола без его запуска. Убедитесь,
что имя канала свободно и клиенты готовы к смене адреса: функция не проверяет
конфликты имён. Обеспечьте независимый доступ к узлу, исключите одновременное
редактирование и перезапуски. Сначала выполните предпросмотр:

```powershell
salt-call --local win_mssql_network.info instance_name=ERP
salt-call --local win_mssql_network.set_protocol_settings instance_name=ERP instance_id=MSSQL15.ERP 'settings={keep_alive_ms: 45000, pipe_name: \\.\pipe\ERP\query}' test=True
```

```yaml
erp-network:
  win_mssql_network.protocol_settings:
    - instance_name: ERP
    - instance_id: MSSQL15.ERP
    - settings:
        keep_alive_ms: 45000
        pipe_name: '\\.\pipe\ERP\query'
    - confirm: false
```

В SLS используйте режим Salt `test=True`. Проверьте `changes` и сохраните
`rollback`. Предпросмотр не проверяет права записи. Для согласованного изменения
замените в вызове `test=True` на `confirm=True` или укажите в SLS `confirm: true`
вне тестового режима. До первой записи открываются все изменяемые подразделы
с `KEY_SET_VALUE`. Перед каждой записью заново проверяются регистрация и
настройки, после неё — значение и тип, в конце — вся конфигурация.

При `result: true` проверьте `info` и повторите предпросмотр: ожидается
`status: noop`, `changes: {}`. При `restart_required: true` согласуйте отдельный перезапуск
`service_name` (`MSSQL$ERP` в примере) и проверьте доступ клиентов. Пустой
повтор не отменяет необходимость активации. Автоматического перезапуска нет.

Записи не атомарны. При `status: uncertain` изменения не подтверждены или частичны.
Не повторяйте применение и не перезапускайте службу до сверки `info` с
`planned_changes` и `rollback`. Для ручного отката передайте проверенные
`instance_name`, `instance_id` и `settings` из `rollback` сначала в предпросмотр,
затем отдельно подтвердите восстановление. Автоматического отката нет.
Применение проверено только на фикстурах, не на действующем экземпляре.

## Применение для отдельных IP

Только локальный автономный экземпляр с распознанной версией и редакцией
(см. ниже). TCP уже включён, `listen_on_all_ips: false`. Функция не переключает
этот режим, не меняет `IPAll`, KeepAlive, каналы, адреса и флаги протоколов.
Для записи дополнительно нужно `KEY_SET_VALUE` на каждом изменяемом подразделе
`Tcp\IPn` в 64-разрядном реестре. Предпросмотр не проверяет права записи.

Сверьте `instance_name`, точный `instance_id`, активную группу и уникальный
адрес в `info`. Обеспечьте отдельный административный доступ на случай потери
связи и исключите параллельные изменения и перезапуски. Проверьте разницу
и сохраните `rollback` до изменения:

```powershell
salt-call --local win_mssql_network.info instance_name=ERP
salt-call --local win_mssql_network.set_tcp_bindings instance_name=ERP instance_id=MSSQL15.ERP 'bindings={IP2: {ip_address: 192.0.2.1, enabled: true, tcp_port: 51433}}' test=True
```

Для записи после согласования замените `test=True` на `confirm=True`.
В SLS сначала используйте режим Salt `test=True`; `confirm: false` блокирует
изменения вне предпросмотра. Правила для `enabled`, `tcp_port` или
`use_dynamic_port: true` те же, что для плана.

```yaml
erp-tcp:
  win_mssql_network.tcp_bindings:
    - instance_name: ERP
    - instance_id: MSSQL15.ERP
    - bindings:
        IP2:
          ip_address: 192.0.2.1
          enabled: true
          tcp_port: 51433
    - confirm: false
```

Перед каждой записью проверяется исходная конфигурация с учётом уже записанных
значений. После записи читается группа, в конце — вся конфигурация. Проверьте
`result: true`, повторите `info` и предпросмотр (`status: noop`, `changes: {}`). Перезапуск
`service_name` (здесь `MSSQL$ERP`) согласуйте отдельно. `restart_required`
относится к записи в этом вызове: пустой повтор не отменяет перезапуск.
После него отдельно проверьте доступность клиентов.

Записи не атомарны. При `result: false` и `status: uncertain` возможны частичные
изменения, даже если `changes` пуст. Не повторяйте вызов и не перезапускайте
службу вслепую. `planned_changes` — намерение, `rollback` — исходные значения,
не аргументы функции. Сверьте заново экземпляр, группу и адрес. В SQL Server
Configuration Manager восстановите прежние Enabled, TCP Port и TCP Dynamic
Ports из снимка, проверьте `info`, согласуйте перезапуск. Назначенный
динамический порт может смениться. Автоматического отката нет.

Применение проверено только на фикстурах. Для натурной проверки нужен отдельный
экземпляр в режиме IPn, разрешение на изменение и окно для перезапуска и отката.

## Границы проверки

Распознаётся схема `MSSQL<major>.<id>` с совпадающим `Setup\PatchLevel` 14–17
и `Setup\Edition` вида `Standard Edition`, `Developer Edition`, `Enterprise Edition`,
`Evaluation Edition`, `Web Edition` или `Express Edition`. Короткие локальные
имена экземпляров — до 16 символов (`A-Z`, `a-z`, `0-9`, `_`, `$`, `-`). При
неоднозначности, недоступных обязательных данных или другом формате функция
возвращает `result: false`, а не «протокол отключён». При наличии раздела
`Cluster` план запрещён. Удалённые узлы, FCI и слушатели групп доступности
вне области применения.

На Windows с SQL Server 2019 Standard 15.0.2000.5 (`MSSQLSERVER`) проверены из
исходного дерева чтение конфигурации, повторяемый план для петлевого адреса,
канала и KeepAlive, пустой план, отказ для неверного порта и совпадение
повторного чтения. Это не проверка установленного пакета, применения плана
или других редакций. Именованный экземпляр и динамический порт проверены
на фикстурах. Для расширения матрицы нужен отдельный стенд каждой версии
и редакции с независимым сравнением в SQL Server Configuration Manager.

## Область правил брандмауэра: SSRS, PBIRS и SSIS

```powershell
salt-call --local win_mssql_network.firewall_scope product=SSRS
salt-call --local win_mssql_network.firewall_scope product=PBIRS
salt-call --local win_mssql_network.firewall_scope product=SSIS service_name=MsDtsServer150
```

`result: true` означает, что определены продукт и требования, а **не доступность**.
Всегда `ready: null`, `applied: false`, `changes: {}`. Функция не читает и не
меняет правила, не запускает службы, не подключается к SQL и не проверяет сеть.
Если регистрация отсутствует, неоднозначна или недоступна, возвращается
`result: false` без частичного списка. `plan` не принимает параметры брандмауэра.

`separate_rules` напоминает, что [правила узла](windows-host.md) для движка
(`SQLENGINE`, в том числе доступ к SSISDB) и SQL Browser (`BROWSER`, обнаружение
экземпляров по UDP 1434) не открывают доступ к этим службам.

- **SSIS**. Нужен доступ на чтение к SQL WMI и диспетчеру служб Windows.
  При нескольких версиях укажите точное `service_name` из локального списка
  Integration Services. Без него требуется одна регистрация. `status` отражает
  состояние службы. Для удалённого управления `rpc` указывает TCP 135 для
  сопоставителя конечных точек, а не для всего обмена. Проверьте динамические
  или ограниченные политикой конечные точки RPC и права DCOM отдельно.
- **SSRS / PBIRS**. Нужны совпадающие записи 64-разрядного реестра и службы,
  запущенная служба и единственный локальный WMI-провайдер выбранного продукта
  в собственном режиме (v14+). `bindings.web_service` и `bindings.portal`
  содержат резервирования HTTP(S) с явным портом для каждого приложения.
  Если одного списка нет, функция не подставляет стандартный порт. Для HTTPS
  `certificate_port_listed` означает только наличие порта в списке привязок
  сертификатов этого приложения; для HTTP значение равно `null`. Даже при
  совпадении проверьте адрес, имя, доверие к сертификату и срок действия.

Проверено на фикстурах. Для натурной проверки нужны отдельные стенды,
сверка фактических привязок и эффективных правил с учётом GPO, профилей
и адресов клиентов. Изменения правил требуют отдельного разрешения.

## Как перенести результат чтения в план

`win_mssql_network.info instance_name=ERP include_settings=True` требует
автономный экземпляр. Передайте `item.settings` целиком в `plan` как `settings`.
Для записи используйте `item.settings.bindings` как `bindings` в `set_tcp_bindings`,
а `keep_alive_ms` и `pipe_name` из того же словаря как `settings` в `set_protocol_settings`.
Закрепите `item.id.instance_id` и `item.scope.instance_name` из того же ответа,
сначала задайте `test=True`. `item.metadata.omitted` объясняет пропуски: не заменяйте
отсутствующие настройки пустыми словарями. Назначенный динамический порт
проецируется как `use_dynamic_port: true`, а не как статический номер.
У `plan` поле `applicable` показывает, поддерживает ли один сетевой setter
всю запрошенную форму. Это не проверка доступа, совпадения регистрации
перед записью или работоспособности сервера. При неопределённом исходе State
оставляет `planned_changes`, `status: uncertain`, `restart_required: null`,
`rollback` и `service_name` вне `changes`. Не повторяйте запись автоматически.

## Флаги протоколов и IPAll

Для Windows-настроек используйте локальное имя из 1–16 латинских букв, цифр,
`_` и `$`. Discovery через ODBC также допускает `#`; Windows-планировщики
реестра его не поддерживают. Дефис в имени экземпляра не проходит discovery.

```yaml
erp-public-port:
  win_mssql_protocol_tcpip.managed:
    - instance_name: ERP
    - settings:
        enabled: true
        tcp_port: 51433
```

`erp-public-port` — метка Salt, не имя экземпляра. Равнозначный предпросмотр:
`salt-call --local win_mssql_windows.set_tcp_port instance_name=ERP 'settings={enabled: true, tcp_port: 51433}' test=True`.
Вместо `tcp_port` (целое 1–65535) можно указать `dynamic_ports` (строка из цифр
0–65535 без ведущих нулей; `'0'` сохраняет назначенный номер). Одновременно
оба параметра или пустая строка запрещены. Для IPAll требуется включённый
`ListenOnAllIPs`. Смена режима включает очистку противоположного поля.
Для изменения только флага предусмотрен `win_mssql_protocol.managed` с
`protocol: tcp`, `named_pipes` или `shared_memory` и логическим `enabled`.

У `win_mssql_windows.protocol_info instance_name=ERP include_settings=True`
передайте `item.settings.tcp` как `settings` в `set_tcp_port`, остальные ключи
используйте как `protocol` и соответствующий `enabled` в `set_protocol`.
Динамический режим в настройках — строка `'0'`, фактический номер остаётся в
`item.state`. Если IPAll неприменим, задано несколько статических портов или нет
однозначного режима, возвращается только флаг и `item.metadata.omitted.ip_all`.
Пустой словарь, `null` и неизвестные настройки запрещены. Пропуск поля не
меняет его, кроме описанной выше очистки противоположного режима.

Прямые вызовы `set_tcp_port` и `set_protocol` без `test=True` требуют
`confirm=True`. State подтверждает запись вне тестового режима. Каждый шаг
сверяется с реестром; при сбое `changes` содержит только проверенные изменения,
`status: uncertain` требует перечитать конфигурацию. Отката и автоматического
перезапуска нет. Повтор без расхождений не пишет, `changes: {}` не доказывает
активацию. Для TLS проверяйте отдельно `restart_pending`, включая `null`.

| Источник | Порты IPAll | Состояние службы |
|---|---|---|
| `win_mssql.discover` и `inventory`, элемент `instances` | `endpoints.TcpPort` / `endpoints.TcpDynamicPorts` → `ip_all.tcp_port` / `ip_all.dynamic_ports` | `service_state` → `state` (`starting` → `start_pending`, `stopping` → `stop_pending`) |
| `win_mssql_windows.protocol_info` | `item.state.protocols.tcp.ip_all.tcp_port` / `dynamic_ports` | не читается |
| `win_mssql_network.info` | `item.state.protocols.tcp.bindings.IPAll.tcp_port` / `dynamic_ports` | не читается |
| `win_mssql_windows.service_status` | не читаются | `state_code` и `state`: 1 `stopped`, 4 `running` |

`service_control` безусловно требует `confirm=True`. Неизвестный, переходный
или приостановленный начальный статус запрещает действие. После команды
ожидание учитывает общий `timeout` в секундах. `output: []` означает, что
команды не понадобились. После сбоя `confirmed` перечисляет проверенные
этапы, если команды уже отправлялись. `partial` означает подтверждённый этап
перед отказом, `uncertain` — неизвестный исход последней команды. Сверьте SCM
до следующего вызова. При `noop` повторные start/stop не отправляются. `restart` — разовое действие, не проверка SQL.

Для клиентских псевдонимов `win_mssql_instance.alias_info name=ERP include_settings=True`
возвращает `settings` для `manage_alias(name="ERP", test=True, **settings)`.
Если представления отсутствуют, различаются или не воспроизводятся, вместо
аргументов возвращаются `settings: null` и `reason`. Не передавайте сырые `views`.
