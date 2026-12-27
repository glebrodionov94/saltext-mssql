---
orphan: true
---

# Проверка установленного расширения на Windows

Запускайте проверки только для доверенных артефактов в одноразовом окружении Windows.
Тестируется установленный пакет, не `pip install -e .`. Нужны совместимые Python,
Salt с его зависимостями, `pytest`, `pytest-salt-factories` с зависимостями и `pip`.
Для проверки дистрибутивов также нужны `pyodbc`, `PyYAML`, `packaging`, `build`,
`setuptools`, `setuptools-scm` и `wheel`. Используйте Python выбранного окружения
на каждом этапе; не устанавливайте инструменты в рабочую службу Salt.

## Запуск из корня чистого checkout (PowerShell)

```powershell
$ErrorActionPreference = 'Stop'
$work = New-Item -ItemType Directory -Path (Join-Path $env:TEMP ([guid]::NewGuid().ToString()))
$dist = Join-Path $work.FullName 'dist'
python -m build --no-isolation --sdist --wheel --outdir $dist
if ($LASTEXITCODE) { exit $LASTEXITCODE }
$wheel = @(Get-ChildItem $dist -Filter '*.whl')
if ($wheel.Count -ne 1) { throw 'Expected one wheel' }
python tools/check_loaders.py $wheel[0].FullName --work-dir $work.FullName
if ($LASTEXITCODE) { exit $LASTEXITCODE }
```

Отдельный строгий аудит архивов (не входит в проверку загрузчиков, завершится
ошибкой при устаревших тегах платформы):

```powershell
python tools/check_packages.py $dist --work-dir $work.FullName --strict-platform
if ($LASTEXITCODE) { exit $LASTEXITCODE }
```

Сохраните версии инструментов, имена файлов и SHA-256 из журнала вместе с ревизией.
`--work-dir` должен быть приватным каталогом вне checkout. В нём остаётся `dist`,
но временные установки удаляются. Оба скрипта используют `pip --target --no-index
--no-deps --ignore-installed` в разных каталогах. Это не проверка разрешения зависимостей.
Дочерние процессы не наследуют `PYTHONPATH`. Для зависимостей из отдельных каталогов
повторите `--deps C:/lab/deps --deps C:/lab/qa`; не передавайте `src` или прежнюю
установку расширения. Принимаются только доверенные каталоги вне checkout, без
`sitecustomize`, подмены пространства имён `saltext`, копии `saltext.mssql`, её
метаданных или конфликтующей точки входа `salt.loader`. Эти ограничения применяются
при подготовке окружения обоих скриптов до запуска `pip`. Это не песочница для
проверки недоверенного кода. Самому `check_packages.py` инструменты сборки и проверки должны
быть видны до запуска. Не передавайте пароли или рабочие конфигурации.

## Что именно проверяется

- `check_loaders.py` запускает отдельный pytest вне checkout. Код завершения должен
  быть нулевым, а отчёт JUnit — содержать ровно по одному успешному результату
  для каждого из 11 тестов, включая пять вариантов `test_loader`. Пустой или
  частичный набор, дубликат, лишний тест, ошибка, пропуск или `xfail` не проходят.
  При изменении состава проверок пересмотрите `EXPECTED` в `tools/check_loaders.py`
  отдельно от снимка сигнатур. Временный `pytest.ini` исключает
  фильтры из родительских папок. Плагины pytest не подгружаются
  автоматически: используются `saltfactories.utils.functional.Loaders` и загрузчики
  Salt в процессе, без запуска служб. Config, cache, PKI, файловые корни и Pillar
  временные; `file_client: local` сам по себе не защищает SQL Server от изменений.
- До загрузки точки входа в процессе pytest проверяются фактические пути импорта
  и единственность установленного дистрибутива. Даже вторая копия `saltext.mssql`
  после приватного каталога в `sys.path` считается ошибкой. Если в Python службы
  уже есть расширение, используйте отдельное чистое окружение, не удаляйте рабочий
  пакет. Другие расширения в общем пространстве имён (например, `saltext.vault`)
  допустимы, если `saltext` ещё не импортирован.
- `tests/loader_checks/signatures.json` фиксирует публичные имена и сигнатуры по
  типам загрузчиков. Добавление и удаление функций также нарушает контракт.
  При согласованном изменении API проверьте разницу с выводом загрузчиков установленного
  wheel и обновите снимок отдельно. Тест не перезаписывает его. Для каждой функции
  проверяется путь к файлу.
  Запрет вне Windows проверяется подменой результата `platform.system()` в guard,
  а не запуском на другой ОС.
- Для grain используется подставной снимок. Импорт `pyodbc` блокируется, а для одного
  SLS подставляется драйвер в памяти. Настоящие `state.show_sls` и `state.apply`
  проверяют рендер, план без записи, одну запись при применении, повтор без изменений
  и отказ чтения. При отказе проверяется безопасное сообщение `ODBC statement failed`,
  без исходного текста драйвера. Это не проверка реального SQL, прав или служб.
- Runner `win_mssql.compliance` вызывает `status` и `inventory`. Вместо подключения к
  master подставляется `LocalClient` с ответом одного узла и таймаутом другого.
  Проверяются аргументы `cmd_iter` и результат по каждому узлу. Returner
  `win_mssql.returner` пишет сводку `win_mssql.ping` в приватный файл JSONL;
  проверяется версия схемы и отсутствие контрольной строки из исходного ответа.
- `check_packages.py` сверяет часть ответов Copier и требования проекта, содержимое
  обоих архивов с `src`, метаданные, точку входа и импорт из каждой свежей установки.
  `--strict-platform` отклоняет `Platform: any` и устаревшие теги Python 2; без флага
  эти проблемы выводятся как предупреждение. Это не `copier update`, не проверка
  публикации и не подтверждение совместимости всей заявленной матрицы.

## Отдельная проверка в GitHub Actions

The workflow is a proposal in `examples/ci/installed.yml.example`, not an active check.
After review and authorization, place it in `.github/workflows/installed.yml`.
It checks Windows-hosted Python 3.11 and 3.12 without SQL access or secrets.
The installed package is removed after resolving the test extra. Only the private
installation is available during loader verification. This does not pin all Salt versions.

Проверки документации, линтеры и
`towncrier build --draft --version 0.0.0` выполняются отдельно. В выводе Towncrier
проверьте наличие текста фрагмента, а не только код возврата.

## Что проверяет изолированный Master

В дополнительном тесте Salt читает отдельный `conf/master` с путями внутри
временного каталога. Загрузчик Runner получает настройки Master и вызывает
настоящий `LocalClient.cmd_iter`. Публикация, транспорт событий и выдача
ответов заменены локальными объектами. Тест различает успешный ответ,
ошибку, тайм-аут и узел вне публикации, а также проверяет, что код не
возвращает исходный текст ошибки. Службы Master и Minion не запускаются.
Это не подтверждает работу распределённой сети или других версий Salt.

Для каждого модуля состояний проверяется `__virtual__` в контексте Salt
и отдельно отказ при пустом наборе execution-функций. Сигнатуры и источник
функций по-прежнему проверяются по установленному wheel, а не по checkout.
