# Лабораторные сценарии SQL Server

Поместите каталоги `examples/sql_lab`, `examples/orch` и `examples/reactor`
рядом в корне `file_roots: base`. Не публикуйте исходный Pillar в файловом
корне. Скопируйте `examples/pillar.example` в `pillar_roots` как `sql_lab.sls`.
В `top.sls` Pillar назначьте его только выделенным узлам, например:

```yaml
base:
  'sql01,sql02,sql-check':
    - match: list
    - sql_lab
```

Master должен видеть тот же словарь `sql_lab` в Pillar оркестрации. Например,
на Master передайте несекретную конфигурацию из доверенного файла (Bash):

```bash
lab=$(python3 -c 'import json,yaml; print(json.dumps(yaml.safe_load(open("/srv/pillar/sql_lab.sls"))))')
salt-run state.orchestrate orch.compliance pillar="$lab"
```

Установите расширение с runner `win_mssql.compliance` на Master, а на Windows
Minion — расширение и поддерживаемый ODBC-драйвер. Проверьте TLS, локальные
права службы, `win_mssql.inventory`, соответствие ID Minion реальным серверам,
имена экземпляров, сборку, пути и свободное место. Секреты в примерах не нужны.
Не используйте общий `highstate` для разовых операций. Ограничьте ACL Salt:
вызывающий `state.sls` с подменой Pillar может обойти флаги примера.

## Порядок

Все разрешения по умолчанию выключены. Разрешайте по одному флагу, обновляйте
Pillar на нужных Minion и перечитывайте `lab` после каждого изменения. Сначала
проверяйте цель и план. Для применения повторите **только выбранную** команду
без `test=True` после проверки. Рендер оркестрации, в том числе preview,
запускает чтение на Minion. Не запускайте его без разрешения на опрос.

```bash
salt 'sql01' state.apply sql_lab test=True
salt-run state.orchestrate orch.ag pillar="$lab" test=True
salt-run state.orchestrate orch.backup pillar="$lab" test=True
salt-run state.orchestrate orch.restore pillar="$lab" test=True
```

- `allow_formula`: создаёт недостающие БД по карте `databases[ID][экземпляр]`.
  В примере `MSSQLSERVER` — основной, `DEV` — именованный. Удалите ненужные строки.
- `orch.compliance` опрашивает ровно primary и secondary. Все сценарии требуют
  доступности всех экземпляров на выбранных узлах, точной версии `version`
  и наличия `instance`. Ошибка, пропуск или тайм-аут блокирует следующие шаги.
- `allow_ag`: до запуска подготовьте WSFC, кворум, Always On после перезапуска,
  endpoints и разрешения по [инструкции](always-on.md). На primary создаются
  группа и реплика, затем secondary ждёт видимости, присоединяется и проверяет
  роль. Базы и синхронизация не настраиваются. После смены ролей пересмотрите карту.
- `allow_backup`: после проверки обоих узлов проверьте членство БД в AG.
  Сценарий повторно проверяет роль PRIMARY, делает полную COPY_ONLY с CHECKSUM
  в **новый** файл и запускает VERIFYONLY. Это разовая операция, не расписание.
  Существующий носитель может получить дополнительный набор резервной копии.
- `allow_restore`: вручную перенесите проверенный файл в `source` на отдельной
  изолированной VM с ID `validation`. Проверьте контрольную сумму файла, доверие
  источнику, исходные физические пути и отсутствие конфликтов файлов: MOVE нет.
  После проверки отсутствия `restore_as` выполняются VERIFYONLY и полное
  восстановление с `replace: false`. Не допускайте параллельных операций.
  Отдельно проверьте ONLINE, целостность и прикладные данные. Это не PITR.

При частичной ошибке остановитесь, проверьте JID, роли и фактические изменения.
Формулу и AG сначала повторно просмотрите в preview. Не повторяйте backup/restore
вслепую: дождитесь окончания SQL-задачи, выберите новое имя и путь. Снимите
флаги сразу после операции. Автоматического удаления и отката нет.

## Reactor

На Minion включите стандартный beacon:

```yaml
beacons:
  win_mssql_connection:
    - instance_name: MSSQLSERVER
    - emit_recovery: true
```

На Master привяжите переходы к отдельным событиям наблюдения:

```yaml
reactor:
  - 'salt/beacon/sql01/win_mssql_connection/MSSQLSERVER/down':
    - salt://reactor/incident.sls
  - 'salt/beacon/sql01/win_mssql_connection/MSSQLSERVER/up':
    - salt://reactor/recovery.sls
```

Первое чтение устанавливает исходное состояние. Реакции отправляют только
фиксированные `sql_lab/observed/incident` и `sql_lab/observed/recovery` без
данных исходного события. Событие не разрешает исправление, рестарт или
переключение ролей. Требуйте отдельного подтверждения оператора и проверки ACL.

`python -m pytest -q tests/unit/test_examples.py` проверяет SLS через локальные
рендереры и компилятор Salt с подменёнными ответами, без подключения к SQL.
