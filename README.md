# ShiftLens AI

**От производственных потерь — к обоснованному решению мастера.** ShiftLens AI связывает производственный план, выпуск, интервалы простоя и исходные свидетельства. Мастер видит, где смена потеряла выпуск, открывает сообщение контроллера и заметку смены, вручную подтверждает причину остановки и может проверить сохранённое решение после перезагрузки.

Проект AI Industry Hackathon для кейса **«OEE термопластавтоматов · анализ смены с помощью ИИ»** (Raduga KDR и Арида).

**[Открыть публичный прототип](https://shiftlens-ai.pages.dev/)** · [Готовность API](https://shiftlens-cloud-rehearsal.onrender.com/readyz) · [Маршрут эксперта](docs/JURY-GUIDE.md) · [Итог приёмки](docs/PUBLIC-FINAL-ACCEPTANCE.md)

![Дашборд S01 с OEE, выпуском и хронологией](docs/screenshots/01-s01-dashboard.png)

## Попробуйте самостоятельно

1. Откройте приложение. Смена **S01** доступна сразу. Найдите **OEE 76%**, **50 минут простоя** и **132 шт. недовыпуска**. 132 — разница между планом в 1 500 годных изделий и фактом в 1 368. **432 шт. потерь** — разница между теоретической мощностью 1 800 и тем же годным выпуском. У показателей разные базы.
2. Нажмите «Перейти к остановкам». Выберите интервал **09:40–10:10** на шкале или в таблице. В режиме **«Мастер»** сопоставьте сообщение контроллера, заметку смены и сохранённое решение. При согласованном действии мастер может сохранить свою категорию. Распределение причин меняется, общий STOP и OEE сохраняются.
3. Войдите с отдельным доступом чтения и откройте **«Историю смен»**. В списке десять смен на двух страницах. Используйте фильтр по станку и изделию, затем откройте детали по номеру смены. На мобильном номер остаётся видимым при прокрутке.
4. Сравните два диагностических случая. **S06** — 153 бракованных изделия из 3 828, **4,00%**. Серии замедленных циклов показаны отдельно. **S10** — **100 минут NO_SIGNAL**, **78,77% наблюдаемого OEE** и **неизвестный полный OEE**. Зафиксированный STOP в S10 — 38 минут. Отсутствие сигнала не считается простоем.

S01 открывается в режиме **«Посетитель»**. Для защищённых сценариев выберите **«Мастер»** или **«История смен»** и введите выданный командой код соответствующей роли. Сервер проверяет права при входе. Сохранение доступа при обновлении вкладки включается до входа, по умолчанию оно выключено. Если браузер блокирует `sessionStorage`, после обновления потребуется повторно ввести код. [Маршрут эксперта](docs/JURY-GUIDE.md)

| Сценарий | Реальные экраны |
|---|---|
| Остановка, свидетельства и ручное решение | [Карточка мастера](docs/screenshots/02-master-manual-review.png) |
| История и узкий экран | [История на desktop](docs/screenshots/03-history-desktop.png) · [Мобильная история](docs/screenshots/07-mobile-history-scrolled.png) · [Мобильный дашборд](docs/screenshots/08-mobile-dashboard.png) |
| Качество, замедления и телеметрия | [S06 и брак](docs/screenshots/04-s06-quality.png) · [Серии S06](docs/screenshots/05-s06-slow-cycles.png) · [S10 и пропуск сигнала](docs/screenshots/06-s10-observed.png) |

## Evidence-First и участие мастера

В сессии MASTER откройте остановки S01-D0 и S01-D2. Приложение покажет сохранённые `BREAKDOWN` и `MATERIAL_WAIT` с дословными цитатами и пояснением того, на какие источники опирается предложение. [Синтетический случай DEMO-D0](https://shiftlens-ai.pages.dev/?shift_id=3641e189-15ea-4120-a2e4-27486d0fe53e) доступен после входа с MASTER и показывает `NEEDS_REVIEW` без категории, с конкретными вопросами мастеру. Открытие карточки читает сохранённый ответ. Для утверждения причины мастер отдельно сохраняет решение. Три сценария прошли живую демонстрационную приёмку, полная квалификация модели **не завершена**. [Контракт Evidence-First](docs/DEMO-EVIDENCE-FIRST.md)

## Как устроено

React в Cloudflare Pages обращается по HTTPS к FastAPI на Render Free. FastAPI обслуживает токенные роли и читает Render PostgreSQL 16 через TLS с проверкой имени сервера. Публичный стенд работает независимо от компьютера владельца. OEE рассчитывается детерминированно в backend. Публичный S01, ограниченное чтение истории и запись решения мастера имеют разные права. Изменение причины остановки сохраняет исходные длительности и OEE.

После простоя первая загрузка может занять около 40–60 секунд. Бесплатная база действует до 30 декабря 2026 года. На стенде доступны три сохранённых ответа Evidence-First и ручная классификация. Новые запросы Groq отключены. [Развёртывание и ограничения Free](docs/DEPLOYMENT.md)

| Технология | Зачем она нужна ShiftLens AI |
|---|---|
| **PostgreSQL 16** | Реляционная модель связывает смены, интервалы, свидетельства и решения внешними ключами. Транзакции позволяют целиком записать партию импорта и атомарно добавить новую версию решения мастера с проверкой предыдущей версии. Исходные байты CSV и история решений доступны для сверки. |
| **SQLAlchemy Core** | Backend выполняет явные параметризованные SQL-запросы через Engine и Connection. Прикладной код задаёт транзакции для импорта и изменения решений. Таблицы определены миграциями, а результаты запросов читаются как строки и отображения. |
| **Psycopg** | Драйвер PostgreSQL для SQLAlchemy Core. Передаёт запросы и параметры в PostgreSQL и поддерживает TLS с проверкой сертификата и имени сервера. |
| **Alembic** | Хранит схему и её обновления в версионированных миграциях. Одна и та же последовательность воспроизводит структуру БД на локальном и облачном стендах. |
| **FastAPI и Pydantic** | FastAPI предоставляет маршруты импорта, чтения смен и записи решений. Pydantic проверяет типы и ограничения входных данных, в том числе запроса на решение мастера. |
| **React, TypeScript, Vite и Apache ECharts** | React собирает интерфейс из компонентов, TypeScript описывает ответы API, Vite запускает локальную разработку и собирает статический frontend. ECharts рисует интерактивную временную шкалу смены. |
| **Groq и GPT-OSS-20B** | Внешний провайдер для структурированной классификации свидетельств. Три демонстрационных ответа прошли живую приёмку. Новые отправки закрыты в штатном режиме, решение мастера доступно. |

[Схема БД и связи таблиц](docs/DATABASE.md) · [Архитектура](docs/ARCHITECTURE.md) · [Контракт API](docs/API.md) · [Аудит OEE](docs/OEE-AUDIT.md) · [Правила ИИ-агентов](AGENTS.md)

## Расчёт OEE

Норматив на изделие равен нормативу цикла, делённому на число активных гнёзд. Доступность A = время работы / наблюдаемое плановое время. Производительность P = фактический выпуск × норматив на изделие / время работы. Качество Q = годный выпуск / фактический выпуск. OEE = A × P × Q. Годный выпуск — фактический выпуск за вычетом брака. Показатели с нулевым знаменателем могут быть неизвестны.

| Проверка S01 | Значение |
| --- | ---: |
| Плановое время / RUN / STOP | 450 / 400 / 50 мин |
| A / P / Q | 88,89% / 90% / 95% |
| OEE | 76% |
| План / фактический / годный / брак | 1 500 / 1 440 / 1 368 / 72 |
| Недовыпуск к плану / потери от теоретической мощности | 132 / 432 шт. |

В S10 интервал NO_SIGNAL исключён из наблюдаемого планового времени. Он не увеличивает STOP. Полный OEE и окончательный недовыпуск остаются неизвестны. [Схема PostgreSQL](docs/DATABASE.md) · [Формулы в коде](backend/app/oee/__init__.py) · [Происхождение полей в UI](docs/OEE-METRIC-PROVENANCE.md)

## Структура проекта

| Каталог | Назначение |
|---|---|
| [backend/app/](backend/app/) | FastAPI, импорт, расчёт OEE и доступ к PostgreSQL. Основные точки чтения — [формулы OEE](backend/app/oee/__init__.py), [серии замедлений](backend/app/oee/slow_cycles.py), [продуктовый адаптер ИИ](backend/app/analysis.py), [демонстрационный допуск Evidence-First](backend/app/groq_demo.py) и [запросы и транзакции БД](backend/app/persistence.py). |
| [backend/alembic/versions/](backend/alembic/versions/) | Версионированные миграции PostgreSQL. |
| [frontend/src/](frontend/src/) | Дашборд, история, временная шкала ECharts и клиент API. |
| [frontend/tests/](frontend/tests/) и [tests/backend/](tests/backend/) | Браузерные сценарии и проверки backend. Примеры — [OEE](tests/backend/test_oee.py), [доступ и контракт истории](tests/backend/test_history_api.py), [офлайн-контракт Groq](tests/backend/test_product_groq_wire.py). |
| [participant-data/](participant-data/) | Разрешённые синтетические CSV участников и контрольные суммы. |
| [scripts/](scripts/) и [docs/](docs/) | Служебные команды и документация по запуску, данным, проверкам и развёртыванию. |

## Локальный запуск

Нужны Python 3.12, Node.js 24, npm и Docker Compose. Команды выполняются из корня в PowerShell. PostgreSQL 16 слушает только loopback. Смена S01 доступна без токена, история и решение мастера требуют разных полномочий.

```powershell
$ErrorActionPreference = 'Stop'
python -m venv .venv
$py = Join-Path (Get-Location) '.venv/Scripts/python.exe'
& $py -m pip install -r backend/requirements-test.txt
if ($LASTEXITCODE) { throw 'Не установились зависимости Python' }
npm.cmd --prefix frontend ci
if ($LASTEXITCODE) { throw 'Не установились зависимости Frontend' }

$env:POSTGRES_DB = 'shiftlens_rc_local'
$env:POSTGRES_USER = 'shiftlens'
$env:POSTGRES_HOST = '127.0.0.1'
$env:POSTGRES_PORT = '55432'
$env:POSTGRES_PASSWORD = [Net.NetworkCredential]::new('', (Read-Host 'Пароль для выделенного локального тома' -AsSecureString)).Password
$env:VITE_AI_ANALYSIS_ENABLED = 'false'
$env:VITE_AI_DEMO_ENABLED = 'false'
Remove-Item Env:DATABASE_URL,Env:GROQ_API_KEY,Env:GEMINI_API_KEY,Env:SHIFTLENS_GROQ_ADMISSION,Env:SHIFTLENS_GROQ_CLOUD_GRANTS -ErrorAction SilentlyContinue
docker compose -p shiftlens-final-rc up -d --wait db
if ($LASTEXITCODE) { throw 'Не запущен PostgreSQL' }
& $py -m alembic upgrade 0005_history_read_grants
if ($LASTEXITCODE) { throw 'Не применены миграции' }

$csvFiles = Get-Content -LiteralPath 'participant-data/SHA256SUMS.txt'
if ($csvFiles.Count -ne 14) { throw 'Неполный набор CSV' }
foreach ($line in $csvFiles) {
    $expected,$name = $line -split '  ',2
    if ((Get-FileHash -LiteralPath $name -Algorithm SHA256).Hash -ne $expected) { throw "SHA-256 не совпал для $name" }
}
$basic = & $py -m backend.app.local_admin seed participant-data/basic/S01 | ConvertFrom-Json
if ($LASTEXITCODE -or -not $basic.bundle_sha256) { throw 'Не импортирована S01' }
$env:SHIFTLENS_HISTORY_MAINTAINER_TOKEN = & $py -m backend.app.local_admin issue-token MAINTAINER
if ($LASTEXITCODE -or -not $env:SHIFTLENS_HISTORY_MAINTAINER_TOKEN) { throw 'Не подготовлен локальный импорт' }
try {
    $advanced = & $py -m backend.app.local_admin import-history participant-data/advanced | ConvertFrom-Json
    if ($LASTEXITCODE -or $advanced.shifts.Count -ne 9) { throw 'Не импортированы S02–S10' }
} finally { Remove-Item Env:SHIFTLENS_HISTORY_MAINTAINER_TOKEN }
$env:PUBLIC_BUNDLE_SHA256 = $basic.bundle_sha256
$env:SHIFTLENS_HISTORY_READ_BUNDLE_SHA256 = "$($basic.bundle_sha256),$($advanced.bundle_sha256)"
```

Для истории сгенерируйте новый независимый URL-safe токен не короче 43 символов в менеджере паролей. Запустите следующие команды в том же терминале. CLI принимает секрет только скрытым интерактивным вводом и возвращает UUID записи. Для ручного решения повторите `issue` с ролью MASTER и другим секретом. Гранты истории для MASTER зависят от отдельного разрешения.

```powershell
$starts = [DateTimeOffset]::UtcNow.ToString('o')
$expires = [DateTimeOffset]::UtcNow.AddHours(1).ToString('o')
$readerId = & $py -m scripts.manage_history_access --database $env:POSTGRES_DB issue --role HISTORY_READER --label 'Local history reader' --starts-at $starts --expires-at $expires
if ($LASTEXITCODE) { throw 'Не выдан локальный токен' }
foreach ($bundle in @($basic.bundle_sha256,$advanced.bundle_sha256)) {
    & $py -m scripts.manage_history_access --database $env:POSTGRES_DB grant --token-id $readerId --bundle-sha256 $bundle --expires-at $expires
    if ($LASTEXITCODE) { throw 'Не выдан грант истории' }
}
& $py -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

Из второго терминала с корнем проекта:

```powershell
$env:VITE_AI_ANALYSIS_ENABLED = 'false'
$env:VITE_AI_DEMO_ENABLED = 'false'
Remove-Item Env:VITE_API_BASE_URL -ErrorAction SilentlyContinue
npm.cmd --prefix frontend run dev -- --host 127.0.0.1
```

Откройте локальный интерфейс на порту 5173. API `/readyz` на порту 8000 должен вернуть `ready`. В S01 ожидаются OEE 76%, простой 50 мин, план 1 500, годный выпуск 1 368 и недовыпуск 132. В режиме «История смен» войдите с ограниченным кодом читателя. В истории S06 показывает 4,00% брака, S10 — 100 мин без сигнала, 78,77% наблюдаемого OEE и неизвестный полный OEE. Остановка локальной БД с сохранением тома — `docker compose -p shiftlens-final-rc stop db`.

## Регрессия

Из первого терминала подготовьте отдельную тестовую БД PostgreSQL 16 с именем `shiftlens_eval` на loopback и задайте `POSTGRES_TEST_URL` на неё с учётной записью, которая может создавать схемы и роли. Укажите каталоги CSV, затем запустите pytest и Playwright. Установите Edge для браузерного теста. Браузерный прогон создаёт временные схемы и использует синтетический офлайн-сценарий для проверки конфликтующих свидетельств. Продуктовые провайдеры остаются выключенными.

```powershell
$env:S01_CSV_DIR = (Resolve-Path 'participant-data/basic/S01').Path
$env:HISTORY_CSV_DIR = (Resolve-Path 'participant-data/advanced').Path
& $py -m pytest -p no:cacheprovider -q -rs tests/backend
& $py -m scripts.run_integrated_rc_e2e --database '<имя выделенной тестовой БД>' --screenshots test-results
npm.cmd --prefix frontend run test
npm.cmd --prefix frontend run build
```

## Приёмка

Финальный кандидат прошёл 203 pytest с PostgreSQL 16. Для интерфейса пройдены 3 Vitest, TypeScript и Vite Build. Публичная повторная приёмка подтвердила обе экспертные роли, восстановление сеанса, ширину 390 px и чтение трёх сохранённых результатов без отправок. FastAPI запустился по минутному триггеру Windows. Живая демонстрационная приёмка — 3 HTTP 200 и 3 139 токенов на Free, стоимость 0 ₸. [Публичный отчёт](docs/PUBLIC-FINAL-ACCEPTANCE.md)

## Нагрузка и пилотный импорт

В коротком локальном тесте на отдельной PostgreSQL и FastAPI под ролью `MAINTAINER` проверены 10, 100 и 300 синтетических смен с 1, 5 и 10 параллельными клиентами. Каждый профиль включал три замера по 5 секунд. Всего **23 995 HTTP-запросов, 0 ошибок**. На 300 сменах с 10 клиентами — **216,09 запроса/с**, p95 **41,81 мс**. Изоляция HISTORY_READER проверена отдельно, нагрузочный замер этой роли на синтетических сменах заблокирован allowlist.

Пилотная смена из семи собственных CSV появилась в истории с **OEE 79,83%**. Точный повтор сохранил UUID, изменённый комплект получил 409, ошибка сверки ОТК — 422. После отказов количество записей осталось прежним. [Измерения и ограничения](docs/SCALABILITY-REPORT.md) · [План пилота](docs/PILOT.md)

## Ограничения

Данные синтетические. Прототип разбирает завершённые смены. Данные S06 не связывают брак с конкретными замедленными циклами. В S10 недоступна часть телеметрии. В публичном интерфейсе MASTER доступны три принятых сохранённых результата. Дневные разрешения на новые отправки неактивны, `APPROVED_REPORT_SHA256 = None`. Конфликт свидетельств проверен офлайн; DEMO-D0 проверяет недостаточность данных. Эмулятор ТПА не реализован. Локальная установка без приватного операторского комплекта воспроизводит данные, расчёт, историю и ручное решение. Промышленное внедрение и экономический эффект предстоит проверить в пилоте.

[Бизнес-обоснование](docs/BUSINESS.md) · [План пилота](docs/PILOT.md) · [Чек-лист кейса](docs/CHECKLIST.md) · [Действующий стенд](docs/DEPLOYMENT.md) · [Эксплуатация](docs/DEPLOYMENT-RUNBOOK.md)
